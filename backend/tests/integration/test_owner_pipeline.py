# ruff: noqa: F811  (pytest fixtures imported from other test modules)
"""Owner agent pipeline routes over real sessions (contract 0.17.0): access
and the order of checks, and shapes against the contract over the mock feed."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]
from fastapi.testclient import TestClient

from app.market.pipeline.service import OptionsPipeline
from tests.integration.test_market_stream import owner_stream  # noqa: F401
from tests.integration.test_paper import CONTRACT_PATH, check
from tests.integration.test_tester_sign_in import client, signed_in  # noqa: F401
from tests.support import OTHER_PHONE, PHONE, Browser, FakeClock

pytestmark = pytest.mark.integration

PIPELINE = "/api/v1/market/owner/pipeline"
SHORTLIST = "/api/v1/market/owner/scanner/shortlist"
ENABLED: dict[str, Any] = {
    "market_scanner_enabled": True,
    "market_scanner_instruments": "NSE:RELIANCE",
    "market_scanner_options_enabled": True,
    "market_scanner_option_underlyings": "NSE:NIFTY50,NSE:BANKNIFTY",
}

OwnerFactory = Callable[..., tuple[TestClient, Browser]]


@pytest.fixture
def contract() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(CONTRACT_PATH.read_text())
    return loaded


def pipeline_of(client: TestClient) -> OptionsPipeline:
    pipeline: OptionsPipeline = client.app.state.market_pipeline  # type: ignore[attr-defined]
    return pipeline


def run_a_cycle(client: TestClient, clock: FakeClock) -> None:
    """Wait for the mock chain and option ticks, then run one cycle (the fake
    clock does not move by itself)."""
    pipeline = pipeline_of(client)

    async def wait() -> None:
        for _ in range(250):
            ticked = [s for s in pipeline._states.values() if s.latest is not None]
            if len(ticked) >= 20 and len(pipeline._underlying_ticks) == 2:
                return
            await asyncio.sleep(0.02)
        raise AssertionError("the mock feed never reached the pipeline")

    client.portal.call(wait)  # type: ignore[union-attr]
    clock.advance(1)
    client.portal.call(pipeline.cycle)  # type: ignore[union-attr]


def test_owner_reads_the_shortlist_matching_the_contract(
    owner_stream: OwnerFactory, contract: Any, clock: FakeClock
) -> None:
    client, browser = owner_stream(**ENABLED)
    run_a_cycle(client, clock)
    response = browser.get(SHORTLIST)
    assert response.status_code == 200, response.text
    body = response.json()
    check(contract, "OwnerScannerShortlist", body)
    assert body["source"] == "market" and body["role"] == "advisory"
    assert body["handoff"]["agent"] == "market-scanner" and body["handoff"]["status"] == "ok"
    universe = body["universe"]
    assert [u["instrumentId"] for u in universe["underlyings"]] == ["NSE:NIFTY50", "NSE:BANKNIFTY"]
    assert universe["contractCount"] == 2 * 2 * 21 * 2
    assert body["items"], "the mock walk should rank some contracts"
    assert all(i["instrumentId"].startswith("NFO:") for i in body["items"])
    assert response.headers["X-Request-ID"]


def test_owner_reads_the_pipeline_matching_the_contract(
    owner_stream: OwnerFactory, contract: Any, clock: FakeClock
) -> None:
    client, browser = owner_stream(**ENABLED)
    run_a_cycle(client, clock)
    body = browser.get(PIPELINE).json()
    check(contract, "OwnerAgentPipeline", body)
    assert [a["status"] for a in body["agents"]] == ["ok", "notBuilt", "notBuilt", "notBuilt"]
    assert body["controller"]["killSwitch"]["engaged"] is False
    assert body["runId"] == browser.get(SHORTLIST).json()["runId"]
    assert body["controller"]["decisions"][0]["decision"] in ("published", "statusChanged")


def test_the_kill_switch_shows_paused(
    owner_stream: OwnerFactory, contract: Any, clock: FakeClock
) -> None:
    client, browser = owner_stream(
        market_pipeline_kill_switch=True, market_pipeline_kill_switch_reason="Owner stop", **ENABLED
    )
    run_a_cycle(client, clock)
    body = browser.get(PIPELINE).json()
    check(contract, "OwnerAgentPipeline", body)
    assert body["agents"][0]["status"] == "paused"
    assert body["controller"]["killSwitch"] == {
        "engaged": True,
        "reason": "Owner stop",
        "since": body["controller"]["killSwitch"]["since"],
    }
    assert browser.get(SHORTLIST).json()["items"] == []


def test_options_off_is_404_before_401(
    owner_stream: OwnerFactory, make_app: Callable[..., TestClient]
) -> None:
    client, browser = owner_stream(
        market_scanner_enabled=True, market_scanner_instruments="NSE:RELIANCE"
    )  # scanner on, options off
    for url in (PIPELINE, SHORTLIST):
        assert browser.get(url).json()["code"] == "NOT_FOUND"
    client.cookies.clear()
    assert client.get(PIPELINE).status_code == 404
    assert make_app().get(SHORTLIST).status_code == 404  # stream off too


def test_signed_out_is_401(owner_stream: OwnerFactory) -> None:
    client, _ = owner_stream(**ENABLED)
    client.cookies.clear()
    for url in (PIPELINE, SHORTLIST):
        response = client.get(url)
        assert response.status_code == 401 and response.json()["code"] == "UNAUTHENTICATED"


def test_other_accounts_are_403(owner_stream: OwnerFactory) -> None:
    _, other = owner_stream(phone=OTHER_PHONE, owner_phone=PHONE, **ENABLED)
    response = other.get(PIPELINE)
    assert response.status_code == 403 and response.json()["code"] == "MARKET_OWNER_FORBIDDEN"


def test_a_session_pending_authenticator_setup_is_403(owner_stream: OwnerFactory) -> None:
    _, pending = owner_stream(ready=False, **ENABLED)
    assert pending.get(SHORTLIST).json()["code"] == "MARKET_OWNER_FORBIDDEN"


def test_tester_is_denied_first(signed_in: Browser) -> None:
    for url in (PIPELINE, SHORTLIST):
        response = signed_in.get(url)
        assert response.status_code == 403 and response.json()["code"] == "TESTER_ACCESS_DENIED"


def test_routes_are_get_only(owner_stream: OwnerFactory) -> None:
    _, browser = owner_stream(**ENABLED)
    for path in (PIPELINE, SHORTLIST):
        assert browser.post(path).status_code in (403, 404, 405)
