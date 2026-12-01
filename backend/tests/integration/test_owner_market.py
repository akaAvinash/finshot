# ruff: noqa: F811  (pytest fixtures imported from other test modules)
"""Owner-only batched quotes and instrument search over real sessions
(contract 0.15.0): who may call them, the order of the checks, the shapes and
the error mapping."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]
from fastapi.testclient import TestClient

from app.market.owner import build_catalog, current_session, quote_from_row, search_catalog
from app.market.schemas import Instrument, OwnerQuotes
from app.market.stream.kite import _CANONICAL_IDS
from app.market.stream.source import MockTickSource, SourceUnavailableError
from tests.integration.test_market_stream import owner_stream  # noqa: F401
from tests.integration.test_paper import CONTRACT_PATH, check
from tests.integration.test_tester_sign_in import client, signed_in  # noqa: F401
from tests.support import OTHER_PHONE, PHONE, Browser
from tests.unit.test_market_owner import CSV_TEXT, NOW, quote_row

pytestmark = pytest.mark.integration

QUOTES = "/api/v1/market/owner/quotes"
SEARCH = "/api/v1/market/owner/instruments"


class FakeOwnerSource(MockTickSource):
    """A mock feed that also serves owner reads from a fixed catalog."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.catalog = build_catalog(CSV_TEXT, _CANONICAL_IDS)
        self.fail = False
        self.calls = 0

    async def search_instruments(self, query: str, limit: int) -> tuple[list[Instrument], bool]:
        if self.fail:
            raise SourceUnavailableError("down")
        return search_catalog(self.catalog, query, limit)

    async def owner_quotes(self, instrument_ids: Sequence[str]) -> OwnerQuotes:
        self.calls += 1
        if self.fail:
            raise SourceUnavailableError("down")
        by_id = {entry.instrument.id: entry for entry in self.catalog}
        quotes = [
            quote
            for instrument_id in instrument_ids
            if instrument_id in by_id
            and (quote := quote_from_row(by_id[instrument_id], quote_row())) is not None
        ]
        unknown = [i for i in instrument_ids if i not in by_id]
        return OwnerQuotes(session=current_session(NOW), quotes=quotes, unknown=unknown)


@pytest.fixture
def contract() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(CONTRACT_PATH.read_text())
    return loaded


OwnerFactory = Callable[..., tuple[TestClient, Browser]]


def owner(factory: OwnerFactory, **kw: Any) -> tuple[TestClient, Browser, FakeOwnerSource]:
    source = FakeOwnerSource(lambda: NOW)
    client, browser = factory(source=source, **kw)
    return client, browser, source


def test_owner_gets_batched_quotes_and_unknown_ids(
    owner_stream: OwnerFactory,
    contract: Any,
) -> None:
    _, browser, source = owner(owner_stream)
    response = browser.get(f"{QUOTES}?instrumentIds=NSE:RELIANCE,NSE:NIFTY50,NSE:NOSUCH")
    assert response.status_code == 200, response.text
    body = response.json()
    check(contract, "OwnerQuotes", body)
    assert body["source"] == "market" and body["unknown"] == ["NSE:NOSUCH"]
    assert [q["instrumentId"] for q in body["quotes"]] == ["NSE:RELIANCE", "NSE:NIFTY50"]
    assert (
        body["quotes"][0]["asOf"] == "2026-11-27T05:59:58Z" and body["session"]["status"] == "open"
    )
    assert (body["quotes"][0]["bestBid"], body["quotes"][0]["bestAsk"]) == (1382.55, 1382.65)
    assert source.calls == 1  # one batch, one source call
    assert response.headers["X-Request-ID"]


def test_owner_searches_the_catalog(owner_stream: OwnerFactory, contract: Any) -> None:
    _, browser, _ = owner(owner_stream)
    response = browser.get(f"{SEARCH}?query=reliance&limit=1")
    assert response.status_code == 200, response.text
    body = response.json()
    check(contract, "OwnerInstrumentList", body)
    assert [i["id"] for i in body["instruments"]] == ["NSE:RELIANCE"]
    assert body["truncated"] is True and body["source"] == "market"
    assert browser.get(f"{SEARCH}?query=!!").json()["instruments"] == []


@pytest.mark.parametrize(
    "query",
    [
        "",
        "instrumentIds=",
        "instrumentIds=NSE:RELIANCE,NSE:RELIANCE",
        "instrumentIds=reliance",
        "instrumentIds=NSE:RELIANCE,",
        "instrumentIds=" + ",".join(f"NSE:S{i}" for i in range(101)),
    ],
)
def test_bad_quote_parameters_are_400(owner_stream: OwnerFactory, query: str) -> None:
    _, browser, _ = owner(owner_stream)
    response = browser.get(f"{QUOTES}?{query}")
    assert response.status_code == 400 and response.json()["code"] == "INVALID_REQUEST"


@pytest.mark.parametrize(
    "query", ["", "query=", "query=a&limit=0", "query=a&limit=51", "query=" + "a" * 101]
)
def test_bad_search_parameters_are_400(owner_stream: OwnerFactory, query: str) -> None:
    _, browser, _ = owner(owner_stream)
    response = browser.get(f"{SEARCH}?{query}")
    assert response.status_code == 400 and response.json()["code"] == "INVALID_REQUEST"


def test_signed_out_is_401(owner_stream: OwnerFactory) -> None:
    client, _, _ = owner(owner_stream)
    client.cookies.clear()
    for url in (f"{QUOTES}?instrumentIds=NSE:RELIANCE", f"{SEARCH}?query=a"):
        response = client.get(url)
        assert response.status_code == 401 and response.json()["code"] == "UNAUTHENTICATED"


def test_other_accounts_are_403(owner_stream: OwnerFactory) -> None:
    _, other, _ = owner(owner_stream, phone=OTHER_PHONE, owner_phone=PHONE)
    for url in (f"{QUOTES}?instrumentIds=NSE:RELIANCE", f"{SEARCH}?query=a"):
        response = other.get(url)
        assert response.status_code == 403 and response.json()["code"] == "MARKET_OWNER_FORBIDDEN"


def test_a_session_pending_authenticator_setup_is_403(owner_stream: OwnerFactory) -> None:
    _, pending, _ = owner(owner_stream, ready=False)
    response = pending.get(f"{SEARCH}?query=a")
    assert response.status_code == 403 and response.json()["code"] == "MARKET_OWNER_FORBIDDEN"


def test_feed_disabled_is_404_for_everyone(
    make_app: Callable[..., TestClient],
    owner_stream: OwnerFactory,
) -> None:
    client = make_app()  # market_stream_enabled stays false
    browser = Browser(client)
    browser.login_ready()
    urls = (f"{QUOTES}?instrumentIds=NSE:RELIANCE", f"{SEARCH}?query=a")
    for url in urls:
        response = browser.get(url)
        assert response.status_code == 404 and response.json()["code"] == "NOT_FOUND"
    client.cookies.clear()  # signed out: 404 still comes before 401
    for url in urls:
        response = client.get(url)
        assert response.status_code == 404 and response.json()["code"] == "NOT_FOUND"


def test_tester_session_is_denied_first_even_when_the_feed_is_off(signed_in: Browser) -> None:
    # The feed is off on this app; a tester session is still refused first.
    for url in (f"{QUOTES}?instrumentIds=NSE:RELIANCE", f"{SEARCH}?query=a"):
        response = signed_in.get(url)
        assert response.status_code == 403, response.text
        assert response.json()["code"] == "TESTER_ACCESS_DENIED"


def test_source_failures_and_unsupported_sources_are_503(
    owner_stream: OwnerFactory,
    contract: Any,
) -> None:
    _, browser, source = owner(owner_stream)
    source.fail = True
    for url in (f"{QUOTES}?instrumentIds=NSE:RELIANCE", f"{SEARCH}?query=a"):
        response = browser.get(url)
        assert response.status_code == 503 and response.json()["code"] == "MARKET_DATA_UNAVAILABLE"
    # The plain mock feed has no live reads.
    _, mock_browser = owner_stream()
    assert mock_browser.get(f"{SEARCH}?query=a").status_code == 503


def test_owner_routes_are_get_only(owner_stream: OwnerFactory) -> None:
    client, browser, _ = owner(owner_stream)
    for path in (QUOTES, SEARCH):
        assert client.post(path).status_code in (404, 405)
    assert browser.get(QUOTES + "?instrumentIds=NSE:RELIANCE").status_code == 200


BAD_REQUESTS = [
    QUOTES,
    f"{QUOTES}?instrumentIds=reliance",
    f"{QUOTES}?instrumentIds=NSE:RELIANCE,NSE:RELIANCE",
    SEARCH,
    f"{SEARCH}?query=",
    f"{SEARCH}?query=a&limit=0",
]


@pytest.mark.parametrize("url", BAD_REQUESTS)
def test_a_tester_is_denied_before_parameters_are_checked(signed_in: Browser, url: str) -> None:
    response = signed_in.get(url)
    assert response.status_code == 403 and response.json()["code"] == "TESTER_ACCESS_DENIED"


@pytest.mark.parametrize("url", BAD_REQUESTS)
def test_a_disabled_feed_is_404_before_parameters_are_checked(
    make_app: Callable[..., TestClient], url: str
) -> None:
    signed_out = make_app()
    response = signed_out.get(url)
    assert response.status_code == 404 and response.json()["code"] == "NOT_FOUND"
    browser = Browser(make_app())
    browser.login_ready()
    response = browser.get(url)
    assert response.status_code == 404 and response.json()["code"] == "NOT_FOUND"


@pytest.mark.parametrize("url", BAD_REQUESTS)
def test_signed_out_is_401_before_parameters_are_checked(
    owner_stream: OwnerFactory, url: str
) -> None:
    client, _, _ = owner(owner_stream)
    client.cookies.clear()
    response = client.get(url)
    assert response.status_code == 401 and response.json()["code"] == "UNAUTHENTICATED"


@pytest.mark.parametrize("url", BAD_REQUESTS)
def test_a_non_owner_is_403_before_parameters_are_checked(
    owner_stream: OwnerFactory, url: str
) -> None:
    _, other, _ = owner(owner_stream, phone=OTHER_PHONE, owner_phone=PHONE)
    response = other.get(url)
    assert response.status_code == 403 and response.json()["code"] == "MARKET_OWNER_FORBIDDEN"
