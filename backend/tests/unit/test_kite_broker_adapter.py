from __future__ import annotations

import inspect
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from app.brokers import kite
from app.brokers.adapter import (
    BrokerAuthInvalidError,
    BrokerAuthorizationFailedError,
    BrokerCapabilityUnsupportedError,
    BrokerMalformedResponseError,
    BrokerRateLimitedError,
    BrokerUnavailableError,
)
from app.brokers.kite import KITE_CAPABILITIES, KiteBrokerAdapter

OWNER = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
NOW = datetime(2026, 12, 2, 4, 0, tzinfo=UTC)  # 09:30 IST
SECRET_VALUES = ("key-123", "secret-456", "tok-789")


def make(
    tmp_path: Path, routes: dict[tuple[str, str], Any], seen: list[httpx.Request] | None = None
):
    token = tmp_path / "token"
    token.write_text("tok-789")

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        reply = routes.get((request.method, request.url.path))
        if reply is None:
            return httpx.Response(404, json={})
        if isinstance(reply, int):
            return httpx.Response(reply, json={})
        return httpx.Response(200, json={"data": reply})

    adapter = KiteBrokerAdapter(
        api_key="key-123",
        api_secret="secret-456",
        token_file=str(token),
        owner_user_id=OWNER,
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return adapter, token


PROFILE = {("GET", "/user/profile"): {"user_id": "AB1234"}}
FULL = {
    **PROFILE,
    ("GET", "/portfolio/holdings"): [
        {
            "tradingsymbol": "RELIANCE",
            "exchange": "NSE",
            "quantity": 10,
            "average_price": 2450.5,
            "last_price": 2500,
        },
        {
            "tradingsymbol": "UNKNOWNCO",
            "exchange": "NSE",
            "quantity": 1,
            "average_price": 10,
            "last_price": 0,
        },
    ],
    ("GET", "/portfolio/positions"): {
        "net": [
            {
                "tradingsymbol": "SBIN",
                "exchange": "NSE",
                "product": "MIS",
                "quantity": -5,
                "average_price": 800.25,
                "realised": 0,
                "unrealised": -12.5,
            }
        ],
        "day": [],
    },
    ("GET", "/orders"): [
        {
            "order_id": "2201",
            "tradingsymbol": "TCS",
            "exchange": "NSE",
            "transaction_type": "BUY",
            "order_type": "SL-M",
            "quantity": 3,
            "filled_quantity": 0,
            "price": 0,
            "status": "TRIGGER PENDING",
            "order_timestamp": "2026-12-02 09:20:00",
        },
    ],
    ("GET", "/user/margins/equity"): {
        "available": {"live_balance": 1000.5},
        "utilised": {"debits": 99.5},
    },
}


async def test_portfolio_maps_to_canonical_shapes(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    adapter, _ = make(tmp_path, FULL, seen)
    data = await adapter.fetch_portfolio("zerodha", "AB1234", KITE_CAPABILITIES, NOW)
    assert data.holdings == [
        {
            "instrument": {"instrumentId": "NSE:RELIANCE", "providerSymbol": "NSE:RELIANCE"},
            "quantity": "10",
            "averagePrice": "2450.5",
            "lastPrice": "2500",
        },
        {
            "instrument": {"instrumentId": None, "providerSymbol": "NSE:UNKNOWNCO"},
            "quantity": "1",
            "averagePrice": "10",
            "lastPrice": None,
        },
    ]
    assert data.positions and data.positions[0]["quantity"] == "-5"
    assert data.positions[0]["product"] == "intraday"
    assert data.positions[0]["unrealisedPnl"] == "-12.5"
    assert data.orders and data.orders[0]["status"] == "open"
    assert data.orders[0]["orderType"] == "stop" and data.orders[0]["price"] is None
    assert data.orders[0]["placedAt"] == "2026-12-02T03:50:00Z"
    assert data.funds == {"available": "1000.5", "used": "99.5", "total": "1100"}
    assert {r.method for r in seen} == {"GET"}
    assert all(r.headers["Authorization"] == "token key-123:tok-789" for r in seen)


async def test_only_granted_sections_are_fetched(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    adapter, _ = make(tmp_path, FULL, seen)
    data = await adapter.fetch_portfolio("zerodha", "AB1234", ["holdings_read"], NOW)
    assert data.positions is None and data.orders is None and data.funds is None
    assert {r.url.path for r in seen} == {"/user/profile", "/portfolio/holdings"}


async def test_token_of_another_account_is_refused(tmp_path: Path) -> None:
    adapter, _ = make(tmp_path, FULL)
    with pytest.raises(BrokerAuthInvalidError):
        await adapter.fetch_portfolio("zerodha", "ZZ9999", KITE_CAPABILITIES, NOW)


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, BrokerAuthInvalidError),
        (403, BrokerAuthInvalidError),
        (429, BrokerRateLimitedError),
        (500, BrokerUnavailableError),
    ],
)
async def test_http_failures_map_to_adapter_errors(
    tmp_path: Path, status: int, error: type[Exception]
) -> None:
    adapter, _ = make(tmp_path, {("GET", "/user/profile"): status})
    with pytest.raises(error):
        await adapter.fetch_portfolio("zerodha", "AB1234", ["holdings_read"], NOW)


async def test_missing_or_empty_token_file_means_expired(tmp_path: Path) -> None:
    adapter, token = make(tmp_path, FULL)
    token.write_text("  ")
    with pytest.raises(BrokerAuthInvalidError):
        await adapter.fetch_portfolio("zerodha", "AB1234", ["holdings_read"], NOW)
    token.unlink()
    with pytest.raises(BrokerAuthInvalidError):
        await adapter.fetch_portfolio("zerodha", "AB1234", ["holdings_read"], NOW)


async def test_malformed_rows_are_reported_not_invented(tmp_path: Path) -> None:
    routes = {**FULL, ("GET", "/portfolio/holdings"): [{"exchange": "NSE", "quantity": 1}]}
    adapter, _ = make(tmp_path, routes)
    with pytest.raises(BrokerMalformedResponseError):
        await adapter.fetch_portfolio("zerodha", "AB1234", ["holdings_read"], NOW)


def test_authorize_url_carries_state_and_no_secret(tmp_path: Path) -> None:
    adapter, _ = make(tmp_path, {})
    url = adapter.authorize_url("zerodha", "state-abc", "/brokers/callback")
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    assert parts.netloc == "kite.zerodha.com" and query["api_key"] == ["key-123"]
    assert parse_qs(query["redirect_params"][0]) == {"state": ["state-abc"]}
    assert "secret-456" not in url


async def test_exchange_rejects_incomplete_login(tmp_path: Path) -> None:
    adapter, _ = make(tmp_path, {})
    for params in ({}, {"status": "error", "request_token": "x"}, {"status": "success"}):
        with pytest.raises(BrokerAuthorizationFailedError):
            await adapter.exchange("zerodha", params, NOW)


async def test_exchange_refusal_is_authorization_failure(tmp_path: Path) -> None:
    adapter, _ = make(tmp_path, {("POST", "/session/token"): 403})
    with pytest.raises(BrokerAuthorizationFailedError):
        await adapter.exchange("zerodha", {"status": "success", "request_token": "rt"}, NOW)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
async def test_exchange_stores_token_server_side_only(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    routes = {("POST", "/session/token"): {"access_token": "new-tok", "user_id": "AB1234"}}
    adapter, token = make(tmp_path, routes, seen)
    grant = await adapter.exchange("zerodha", {"status": "success", "request_token": "rt"}, NOW)
    # Staged, not written: the service publishes only an accepted grant.
    assert token.read_text() == "tok-789" and grant.credential == "new-tok"
    await adapter.publish("zerodha", grant)
    assert token.read_text() == "new-tok" and token.stat().st_mode & 0o777 == 0o600
    assert grant.account_ref == "AB1234" and grant.masked_account_id.startswith("•••• ")
    assert "new-tok" not in repr(grant) and "rt" not in repr(grant)
    assert grant.expires_at.astimezone(kite.IST).hour == 6
    body = parse_qs(seen[0].content.decode())
    assert body["checksum"] != ["secret-456"] and "api_secret" not in body


def test_expiry_is_next_six_am_ist() -> None:
    assert kite.next_expiry(datetime(2026, 12, 2, 4, 0, tzinfo=UTC)) == datetime(
        2026, 12, 3, 0, 30, tzinfo=UTC
    )
    assert kite.next_expiry(datetime(2026, 12, 2, 0, 0, tzinfo=UTC)) == datetime(
        2026, 12, 2, 0, 30, tzinfo=UTC
    )


def test_adapter_has_no_write_methods_and_blocks_other_requests(tmp_path: Path) -> None:
    names = {n for n, _ in inspect.getmembers(KiteBrokerAdapter, inspect.isfunction)}
    assert not {n for n in names if any(w in n for w in ("order", "place", "cancel", "modify"))}
    adapter, _ = make(tmp_path, {})
    for method, path in (
        ("POST", "/orders/regular"),
        ("DELETE", "/orders/regular/1"),
        ("PUT", "/orders/regular/1"),
    ):
        with pytest.raises(BrokerCapabilityUnsupportedError):
            import asyncio

            asyncio.run(adapter._request(method, path, token="t"))


@pytest.mark.parametrize(
    ("raw", "text"), [(1e-7, "0"), ("12.340000", "12.34"), (-0.0, "0"), (5, "5")]
)
def test_decimal_string_matches_contract_pattern(raw: object, text: str) -> None:
    assert kite.decimal_string(raw) == text


def test_provider_is_live_readonly_and_owner_only(tmp_path: Path) -> None:
    adapter, _ = make(tmp_path, {})
    (spec,) = adapter.providers()
    assert spec.environment == "LIVE_READONLY" and spec.max_connections == 1
    assert spec.usable_by(OWNER)
    assert not spec.usable_by(uuid.UUID(int=7))


def test_kite_broker_needs_owner_and_credentials(make_settings: Any) -> None:
    with pytest.raises(ValueError, match="BROKER_PROVIDER=kite needs"):
        make_settings(broker_provider="kite")
    settings = make_settings(
        broker_provider="kite",
        kite_api_key="k",
        kite_api_secret="s",
        kite_access_token_file="/run/kite/access-token",
        market_stream_owner_user_id=str(OWNER),
    )
    assert settings.broker_provider == "kite"


@pytest.mark.parametrize("raw", ["1000000000000000", "NaN", "sNaN", "Infinity", True, "abc"])
def test_decimal_string_rejects_values_outside_the_contract(raw: object) -> None:
    with pytest.raises(BrokerMalformedResponseError):
        kite.decimal_string(raw)


@pytest.mark.parametrize("path", ["/user/profile", "/portfolio/positions", "/user/margins/equity"])
async def test_non_object_bodies_are_malformed(tmp_path: Path, path: str) -> None:
    adapter, _ = make(tmp_path, {**FULL, ("GET", path): []})
    with pytest.raises(BrokerMalformedResponseError):
        await adapter.fetch_portfolio("zerodha", "AB1234", KITE_CAPABILITIES, NOW)


async def test_one_token_is_used_for_the_whole_fetch(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    token_file = tmp_path / "token"

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/user/profile":
            # Another login replaces the shared token right after the check.
            token_file.write_text("other-account-token")
        return httpx.Response(200, json={"data": FULL[(request.method, request.url.path)]})

    token_file.write_text("tok-789")
    adapter = KiteBrokerAdapter(
        api_key="key-123",
        api_secret="secret-456",
        token_file=str(token_file),
        owner_user_id=OWNER,
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    await adapter.fetch_portfolio("zerodha", "AB1234", KITE_CAPABILITIES, NOW)
    assert {r.headers["Authorization"] for r in seen} == {"token key-123:tok-789"}


async def test_publish_without_a_credential_is_refused(tmp_path: Path) -> None:
    adapter, token = make(tmp_path, {})
    grant = kite.AccountGrant("•••• 0001", KITE_CAPABILITIES, NOW, "AB1234")
    with pytest.raises(BrokerMalformedResponseError):
        await adapter.publish("zerodha", grant)
    assert token.read_text() == "tok-789"


async def test_check_passes_for_the_connected_account(tmp_path: Path) -> None:
    adapter, _ = make(tmp_path, FULL)
    await adapter.check("zerodha", "AB1234")


async def test_check_reports_a_token_the_broker_ended(tmp_path: Path) -> None:
    adapter, _ = make(tmp_path, {("GET", "/user/profile"): 403})
    with pytest.raises(BrokerAuthInvalidError):
        await adapter.check("zerodha", "AB1234")


async def test_check_refuses_another_account_and_a_missing_token(tmp_path: Path) -> None:
    adapter, token = make(tmp_path, FULL)
    with pytest.raises(BrokerAuthInvalidError):
        await adapter.check("zerodha", "ZZ9999")
    token.unlink()
    with pytest.raises(BrokerAuthInvalidError):
        await adapter.check("zerodha", "AB1234")
    with pytest.raises(BrokerCapabilityUnsupportedError):
        await adapter.check("fyers", "AB1234")


@pytest.mark.parametrize("profile", [{}, {"user_id": ""}, {"user_id": None}, {"user_id": 7}])
async def test_a_profile_without_a_user_id_is_malformed_not_a_mismatch(
    tmp_path: Path, profile: dict[str, Any]
) -> None:
    adapter, _ = make(tmp_path, {("GET", "/user/profile"): profile})
    with pytest.raises(BrokerMalformedResponseError):
        await adapter.check("zerodha", "AB1234")
    with pytest.raises(BrokerMalformedResponseError):
        await adapter.fetch_portfolio("zerodha", "AB1234", ["holdings_read"], NOW)
