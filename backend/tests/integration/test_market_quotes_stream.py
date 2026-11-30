"""The owner quotes stream over real sessions (ownerQuotes channel in
contracts/live-market-stream.asyncapi.yaml): many instruments on one socket,
snapshot then coalesced quotes, the cap, and an ended broker token."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.market.stream.source import BrokerAuthError, MockTickSource, Subscriptions
from tests.integration.test_market_stream import (
    HEADERS,
    PATH,
    URL,
    SilentSource,
    denial,
    owner_stream,
    receive_until_close,
)
from tests.support import Browser, FakeClock, db_rows
from tests.unit.test_market_stream_hub import stream_errors

__all__ = ["owner_stream"]  # the shared fixture

IDS = ["NSE:NIFTY50", "NSE:BANKNIFTY", "NSE:RELIANCE", "NSE:TCS"]
QUOTES_URL = f"{PATH}?instrumentIds={','.join(IDS)}"

OwnerStream = Callable[..., tuple[TestClient, Browser]]


def frames_until(ws: Any, kind: str, seconds: float = 5) -> list[dict[str, Any]]:
    """Frames up to and including the first of type `kind`."""
    seen: list[dict[str, Any]] = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        seen.append(ws.receive_json())
        if seen[-1]["type"] == kind:
            return seen
    raise AssertionError(f"no {kind} frame")


def test_snapshot_for_every_instrument_then_live_quotes(owner_stream: OwnerStream) -> None:
    client, _ = owner_stream()
    with client.websocket_connect(f"{QUOTES_URL},NSE:ZZZZ", headers=HEADERS) as ws:
        snapshot = ws.receive_json()
        assert snapshot["type"] == "snapshot"
        assert stream_errors("QuotesSnapshot", snapshot) == []
        assert sorted(q["instrumentId"] for q in snapshot["quotes"]) == sorted(IDS)
        assert snapshot["unknown"] == ["NSE:ZZZZ"]  # well-formed, not in the catalog
        status = ws.receive_json()
        assert status["type"] == "status" and status["state"] == "live"
        assert "reason" not in status
        latest = {q["instrumentId"]: q["asOf"] for q in snapshot["quotes"]}
        seen: set[str] = set()
        deadline = time.monotonic() + 5
        while seen != set(IDS) and time.monotonic() < deadline:
            frame = ws.receive_json()
            if frame["type"] != "quotes":
                continue
            assert stream_errors("QuotesUpdate", frame) == []
            ids = [q["instrumentId"] for q in frame["quotes"]]
            assert len(ids) == len(set(ids))  # at most one per instrument
            for quote in frame["quotes"]:
                assert quote["asOf"] >= latest[quote["instrumentId"]]  # never older
                latest[quote["instrumentId"]] = quote["asOf"]
            seen.update(ids)
        assert seen == set(IDS)


@pytest.mark.parametrize(
    "query",
    [
        "instrumentIds=",
        "instrumentIds=NSE:TCS,NSE:TCS",
        "instrumentIds=NSE:TCS,tcs",
        "instrumentIds=NSE:TCS&instrumentIds=NSE:SBIN",
        "instrumentIds=NSE:TCS&timeframe=5m",
        "instrumentIds=NSE:TCS&instrumentId=NSE:TCS&timeframe=5m",
        "instrumentIds=NSE:TCS&extra=1",
        "instrumentIds=" + ",".join(f"NSE:S{i}" for i in range(101)),
    ],
)
def test_invalid_instrument_lists_are_400(owner_stream: OwnerStream, query: str) -> None:
    client, _ = owner_stream()
    denied = denial(client, f"{PATH}?{query}")
    assert denied.status_code == 400 and denied.json()["code"] == "INVALID_REQUEST"


def test_one_hundred_instruments_are_accepted(owner_stream: OwnerStream) -> None:
    client, _ = owner_stream()
    ids = ",".join(f"NSE:S{i}" for i in range(99)) + ",NSE:TCS"
    with client.websocket_connect(f"{PATH}?instrumentIds={ids}", headers=HEADERS) as ws:
        snapshot = ws.receive_json()
        assert [q["instrumentId"] for q in snapshot["quotes"]] == ["NSE:TCS"]
        assert len(snapshot["unknown"]) == 99


def test_access_rules_match_the_chart_stream(owner_stream: OwnerStream) -> None:
    client, _ = owner_stream()
    assert denial(client, QUOTES_URL, {"origin": "https://evil.example"}).status_code == 403
    client.cookies.clear()
    assert denial(client, QUOTES_URL).status_code == 401


def test_a_quotes_connection_takes_one_slot_of_the_shared_cap(owner_stream: OwnerStream) -> None:
    client, _ = owner_stream(market_stream_max_connections=2)
    with client.websocket_connect(QUOTES_URL, headers=HEADERS) as quotes:
        quotes.receive_json()
        with client.websocket_connect(URL, headers=HEADERS) as chart:
            chart.receive_json()
            denied = denial(client, QUOTES_URL)
            assert denied.status_code == 503
            assert denied.json()["code"] == "MARKET_STREAM_UNAVAILABLE"


def test_revoked_session_closes_4401(owner_stream: OwnerStream, db_url: str) -> None:
    client, _ = owner_stream(market_stream_session_recheck_seconds=1)
    with client.websocket_connect(QUOTES_URL, headers=HEADERS) as ws:
        ws.receive_json()
        db_rows(db_url, "UPDATE sessions SET revoked_at = now()")
        assert receive_until_close(ws) == 4401


def test_client_message_closes_1008(owner_stream: OwnerStream) -> None:
    client, _ = owner_stream()
    with client.websocket_connect(QUOTES_URL, headers=HEADERS) as ws:
        ws.receive_json()
        ws.send_text("subscribe NSE:SBIN")
        assert receive_until_close(ws) == 1008


class EndedTokenSource(MockTickSource):
    """A feed whose broker token has ended until `renewed` is set."""

    renewed = False

    async def run(self, wanted: Subscriptions, emit: Any, heartbeat: Any) -> None:
        if not self.renewed:
            raise BrokerAuthError("token ended")
        await super().run(wanted, emit, heartbeat)


def test_ended_broker_token_keeps_the_socket_open_and_recovers(
    owner_stream: OwnerStream, clock: FakeClock
) -> None:
    source = EndedTokenSource(clock, tick_seconds=0.05)
    client, _ = owner_stream(source=source, market_stream_snapshot_timeout_seconds=0.2)
    with client.websocket_connect(QUOTES_URL, headers=HEADERS) as ws:
        status = ws.receive_json()
        assert status == {
            "type": "status",
            "state": "unavailable",
            "reason": "brokerSessionEnded",
            "sentAt": status["sentAt"],
        }
        assert stream_errors("MarketStatus", status) == []
        source.renewed = True  # the owner pressed Brokers > Reconnect
        frames = frames_until(ws, "snapshot", seconds=10)
        assert all(frame["type"] == "status" for frame in frames[:-1])  # no quotes first
        assert sorted(q["instrumentId"] for q in frames[-1]["quotes"]) == sorted(IDS)
        follow = frames_until(ws, "quotes")
        # Unavailable throughout until the snapshot; live is reported after it.
        assert {f["state"] for f in frames[:-1] if f["type"] == "status"} <= {"unavailable"}
        assert "live" in [f["state"] for f in follow if f["type"] == "status"]


def test_no_snapshot_means_unavailable_even_when_the_ticker_is_live(
    owner_stream: OwnerStream, clock: FakeClock
) -> None:
    """The ticker connects (live) but no quote has arrived: this connection
    must not report live before it has sent a snapshot."""
    client, _ = owner_stream(source=SilentSource(clock), market_stream_snapshot_timeout_seconds=0.2)
    with client.websocket_connect(QUOTES_URL, headers=HEADERS) as ws:
        status = ws.receive_json()
        assert status["type"] == "status" and status["state"] == "unavailable"
        assert "reason" not in status


def test_a_refused_upgrade_registers_no_instruments(owner_stream: OwnerStream) -> None:
    client, _ = owner_stream(market_stream_max_connections=1)
    hub = client.app.state.market_stream  # type: ignore[attr-defined]
    with client.websocket_connect(URL, headers=HEADERS) as chart:
        chart.receive_json()
        wanted = set(hub._wanted.ids)
        assert denial(client, QUOTES_URL).status_code == 503
        assert hub._wanted.ids == wanted and hub.connection_count == 1
