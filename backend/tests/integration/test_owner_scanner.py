# ruff: noqa: F811  (pytest fixtures imported from other test modules)
"""Owner market scanner routes over real sessions (contract 0.16.0): access
and the order of checks, shapes against the contract, paging and errors."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]
from fastapi.testclient import TestClient

from app.market.scanner.service import MarketScanner
from app.market.stream.ticks import Tick
from tests.integration.test_market_stream import owner_stream  # noqa: F401
from tests.integration.test_paper import CONTRACT_PATH, check
from tests.integration.test_tester_sign_in import client, signed_in  # noqa: F401
from tests.support import OTHER_PHONE, PHONE, Browser, FakeClock

pytestmark = pytest.mark.integration

STATUS = "/api/v1/market/owner/scanner"
SIGNALS = "/api/v1/market/owner/scanner/signals"
WATCHED = "NSE:RELIANCE,NSE:NIFTY50"
ENABLED: dict[str, Any] = {
    "market_scanner_enabled": True,
    "market_scanner_instruments": WATCHED,
}

OwnerFactory = Callable[..., tuple[TestClient, Browser]]


@pytest.fixture
def contract() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(CONTRACT_PATH.read_text())
    return loaded


def scanner_of(client: TestClient) -> MarketScanner:
    scanner: MarketScanner = client.app.state.market_scanner  # type: ignore[attr-defined]
    return scanner


def feed_ticks(
    client: TestClient,
    clock: FakeClock,
    prices: list[float],
    instrument_id: str = "NSE:RELIANCE",
) -> None:
    """Hand the scanner fresh ticks directly (the mock walk rarely moves
    enough to fire a rule)."""
    scanner = scanner_of(client)
    for price in prices:
        tick = Tick(
            instrument_id=instrument_id,
            price=price,
            open=100,
            high=max(price, 100),
            low=min(price, 100),
            previous_close=100,
            volume=1,
            exchange_time=clock(),
            best_bid=round(price - 0.6, 2),
            best_ask=round(price + 0.6, 2),
        )
        client.portal.call(scanner.on_tick, tick)  # type: ignore[union-attr]
        clock.advance(1)


def test_owner_reads_status_matching_the_contract(
    owner_stream: OwnerFactory, contract: Any
) -> None:
    _, browser = owner_stream(**ENABLED)
    response = browser.get(STATUS)
    assert response.status_code == 200, response.text
    body = response.json()
    check(contract, "OwnerScannerStatus", body)
    assert body["source"] == "market" and body["role"] == "advisory"
    assert [i["instrumentId"] for i in body["instruments"]] == WATCHED.split(",")
    assert body["staleAfterSeconds"] == 15 and len(body["rules"]) == 4
    assert response.headers["X-Request-ID"]


def test_signals_page_through_and_validate(
    owner_stream: OwnerFactory, contract: Any, clock: FakeClock
) -> None:
    client, browser = owner_stream(**ENABLED)
    feed_ticks(client, clock, [100.0, 102.0, 104.0, 106.0])
    first = browser.get(f"{SIGNALS}?limit=2")
    assert first.status_code == 200, first.text
    body = first.json()
    check(contract, "OwnerScannerSignalPage", body)
    assert len(body["items"]) == 2 and body["nextCursor"]
    signal = body["items"][0]
    assert signal["instrumentId"] == "NSE:RELIANCE" and signal["kind"] == "rule"
    assert signal["feedStatus"] == "live" and signal["dataAgeMs"] == 0
    rest = browser.get(f"{SIGNALS}?limit=100&cursor={body['nextCursor']}").json()
    check(contract, "OwnerScannerSignalPage", rest)
    seqs = [s["seq"] for s in body["items"] + rest["items"]]
    assert seqs == sorted(set(seqs), reverse=True) and rest["nextCursor"] is None
    assert {s["ruleId"] for s in body["items"] + rest["items"]} >= {"PRICE_MOVE", "WIDE_SPREAD"}
    # The mock feed also walks NIFTY50 in the background, so its signal count
    # is not fixed; give it a move of its own and check the filter returns
    # NIFTY50 signals and nothing else.
    feed_ticks(client, clock, [100.0, 102.0, 104.0], instrument_id="NSE:NIFTY50")
    nifty = browser.get(f"{SIGNALS}?instrumentId=NSE:NIFTY50").json()
    check(contract, "OwnerScannerSignalPage", nifty)
    assert nifty["items"]
    assert all(s["instrumentId"] == "NSE:NIFTY50" for s in nifty["items"])
    assert nifty["runId"] == body["runId"]


@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=101",
        "instrumentId=reliance",
        "cursor=",
        "cursor=!!",
        "cursor=" + "a" * 129,
    ],
)
def test_bad_parameters_are_400(owner_stream: OwnerFactory, query: str) -> None:
    _, browser = owner_stream(**ENABLED)
    response = browser.get(f"{SIGNALS}?{query}")
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "INVALID_REQUEST"


def test_a_cursor_for_another_instrument_is_400(
    owner_stream: OwnerFactory, clock: FakeClock
) -> None:
    client, browser = owner_stream(**ENABLED)
    feed_ticks(client, clock, [100.0, 102.0, 104.0])
    cursor = browser.get(f"{SIGNALS}?limit=1").json()["nextCursor"]
    response = browser.get(f"{SIGNALS}?limit=1&cursor={cursor}&instrumentId=NSE:RELIANCE")
    assert response.status_code == 400 and response.json()["code"] == "INVALID_REQUEST"


def test_scanner_off_is_404_before_401(
    owner_stream: OwnerFactory, make_app: Callable[..., TestClient]
) -> None:
    client, browser = owner_stream()  # stream on, scanner off
    for url in (STATUS, f"{SIGNALS}?limit=0"):
        assert browser.get(url).json()["code"] == "NOT_FOUND"
    client.cookies.clear()
    assert client.get(STATUS).status_code == 404
    assert make_app().get(STATUS).status_code == 404  # stream off too


def test_signed_out_is_401(owner_stream: OwnerFactory) -> None:
    client, _ = owner_stream(**ENABLED)
    client.cookies.clear()
    response = client.get(STATUS)
    assert response.status_code == 401 and response.json()["code"] == "UNAUTHENTICATED"


def test_other_accounts_are_403_before_400(owner_stream: OwnerFactory) -> None:
    _, other = owner_stream(phone=OTHER_PHONE, owner_phone=PHONE, **ENABLED)
    response = other.get(f"{SIGNALS}?limit=0")
    assert response.status_code == 403 and response.json()["code"] == "MARKET_OWNER_FORBIDDEN"


def test_a_session_pending_authenticator_setup_is_403(owner_stream: OwnerFactory) -> None:
    _, pending = owner_stream(ready=False, **ENABLED)
    assert pending.get(STATUS).json()["code"] == "MARKET_OWNER_FORBIDDEN"


def test_tester_is_denied_first(signed_in: Browser) -> None:
    for url in (STATUS, f"{SIGNALS}?limit=0"):
        response = signed_in.get(url)
        assert response.status_code == 403 and response.json()["code"] == "TESTER_ACCESS_DENIED"


def test_routes_are_get_only(owner_stream: OwnerFactory) -> None:
    _, browser = owner_stream(**ENABLED)
    for path in (STATUS, SIGNALS):
        assert browser.post(path).status_code in (403, 404, 405)


def test_the_live_scanner_reads_mock_ticks(owner_stream: OwnerFactory, clock: FakeClock) -> None:
    client, browser = owner_stream(**ENABLED)
    scanner = scanner_of(client)

    async def wait() -> None:
        import asyncio

        for _ in range(100):
            if scanner._latest:
                return
            await asyncio.sleep(0.02)

    client.portal.call(wait)  # type: ignore[union-attr]
    states = {i["instrumentId"]: i["quoteState"] for i in browser.get(STATUS).json()["instruments"]}
    assert states["NSE:RELIANCE"] == "fresh"
