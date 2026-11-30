"""The quotes stream pieces without a server: the hub's multi-instrument
subscriber, broker-auth status, Kite 403 detection, and the new frames
against the AsyncAPI contract (ownerQuotes, 0.2.0-draft)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from websockets.asyncio.server import serve
from websockets.http11 import Response

from app.api.routes.market_quotes_stream import owner_quote
from app.market.owner import current_session
from app.market.stream import kite as kite_module
from app.market.stream.hub import MarketStreamHub
from app.market.stream.messages import (
    MarketStatusFrame,
    QuotesSnapshotFrame,
    QuotesUpdateFrame,
    wire,
)
from app.market.stream.source import BrokerAuthError, SourceUnavailableError, Subscriptions
from tests.unit.test_market_stream_hub import (
    NOW,
    Clock,
    ScriptedSource,
    make_tick,
    started,
    stream_errors,
)
from tests.unit.test_market_stream_kite import INSTRUMENTS_CSV, Recorder, kite_source


async def test_quote_subscriber_watches_many_and_counts_once() -> None:
    source = ScriptedSource()
    hub = MarketStreamHub(source, clock=Clock())
    await started(hub, source)
    assert source.wanted is not None and source.emit is not None
    async with (
        hub.subscribe_quotes(["NSE:RELIANCE", "NSE:TCS", "NSE:NIFTY50"]) as quotes,
        hub.subscribe("NSE:RELIANCE") as chart,
    ):
        assert source.wanted.ids == {"NSE:RELIANCE", "NSE:TCS", "NSE:NIFTY50"}
        assert hub.connection_count == 2  # one per connection, not per instrument
        source.emit(make_tick(seconds=1, price=101))
        source.emit(make_tick(seconds=2, price=102))
        source.emit(make_tick("NSE:TCS", seconds=1))
        source.emit(make_tick("NSE:INFY", seconds=1))  # not watched
        assert quotes.ready.is_set() and chart.queue.qsize() == 2
        taken = quotes.take()
        # Coalesced: only the newest tick per instrument.
        assert {i: t.price for i, t in taken.items()} == {"NSE:RELIANCE": 102, "NSE:TCS": 100}
        assert not quotes.ready.is_set() and quotes.take() == {}
    assert source.wanted.ids == set() and hub.connection_count == 0
    await hub.stop()


async def test_quote_subscriber_leaving_keeps_other_subscribers() -> None:
    source = ScriptedSource()
    hub = MarketStreamHub(source, clock=Clock())
    await started(hub, source)
    assert source.wanted is not None
    async with hub.subscribe("NSE:RELIANCE"):
        async with hub.subscribe_quotes(["NSE:RELIANCE", "NSE:TCS"]):
            pass
        assert source.wanted.ids == {"NSE:RELIANCE"}
    await hub.stop()


class RefusingSource(ScriptedSource):
    def __init__(self) -> None:
        super().__init__()
        self.refuse = True

    async def run(self, wanted: Subscriptions, emit: Any, heartbeat: Any) -> None:
        if self.refuse:
            raise BrokerAuthError("token ended")
        await super().run(wanted, emit, heartbeat)


async def test_broker_auth_refusal_is_reported_until_the_feed_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    real_sleep = asyncio.sleep

    async def fast_sleep(delay: float) -> None:
        sleeps.append(delay)
        await real_sleep(0.01)

    monkeypatch.setattr("app.market.stream.hub.asyncio.sleep", fast_sleep)
    source = RefusingSource()
    hub = MarketStreamHub(source, clock=Clock())
    hub.start()
    for _ in range(100):
        if sleeps:
            break
        await real_sleep(0.005)
    assert hub.status() == ("unavailable", "brokerSessionEnded")
    source.refuse = False  # the owner reconnected in Brokers
    await started(hub, source)
    assert hub.status() == ("live", None)
    await hub.stop()


async def test_other_upstream_failures_carry_no_reason() -> None:
    source = ScriptedSource()
    source.fail_first = 100
    hub = MarketStreamHub(source, clock=Clock())
    hub.start()
    await asyncio.sleep(0.05)
    assert hub.status() == ("unavailable", None)
    hub.note_broker_auth_failed()  # a snapshot read was refused
    assert hub.status() == ("unavailable", "brokerSessionEnded")
    await hub.stop()


async def test_kite_rest_403_is_a_broker_auth_error(tmp_path: Path) -> None:
    source = kite_source(tmp_path, Recorder(status=403))
    with pytest.raises(BrokerAuthError):
        await source.owner_quotes(["NSE:RELIANCE"])
    await source.aclose()
    source = kite_source(tmp_path, Recorder(status=502))
    with pytest.raises(SourceUnavailableError) as raised:
        await source.history("NSE:RELIANCE", "5m")
    assert not isinstance(raised.value, BrokerAuthError)
    await source.aclose()


async def test_kite_empty_token_file_is_a_broker_auth_error(tmp_path: Path) -> None:
    source = kite_source(tmp_path, Recorder())
    (tmp_path / "kite-token").write_text("\n")
    with pytest.raises(BrokerAuthError):
        await source.history("NSE:RELIANCE", "5m")
    await source.aclose()


@pytest.mark.parametrize(("status", "auth"), [(403, True), (503, False)])
async def test_kite_ticker_handshake_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    status: int,
    auth: bool,
) -> None:
    def refuse(connection: Any, request: Any) -> Response:
        return connection.respond(status, "refused\n")

    async with serve(lambda ws: None, "127.0.0.1", 0, process_request=refuse) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(kite_module, "TICKER_URL", f"ws://127.0.0.1:{port}")
        token_file = tmp_path / "token"
        token_file.write_text("secret-token")
        source = kite_module.KiteTickSource(
            api_key=SecretStr("key"),
            access_token_file=str(token_file),
            clock=Clock(),
            http=httpx.AsyncClient(
                transport=httpx.MockTransport(lambda r: httpx.Response(200, text=INSTRUMENTS_CSV))
            ),
        )
        with pytest.raises(SourceUnavailableError) as raised:
            await source.run(Subscriptions(), lambda tick: None, lambda: None)
        await source.aclose()
    assert isinstance(raised.value, BrokerAuthError) is auth
    assert raised.value.__cause__ is None  # the handshake error holds the token URL
    out = capsys.readouterr()
    assert "secret-token" not in out.out + out.err


def test_quotes_frames_match_the_asyncapi_contract() -> None:
    session = current_session(NOW)
    quotes = [owner_quote(make_tick()), owner_quote(make_tick("NSE:NIFTY50", price=24000))]
    snapshot = QuotesSnapshotFrame(session=session, quotes=quotes, unknown=["NSE:ZZZZ"])
    assert stream_errors("QuotesSnapshot", wire(snapshot)) == []
    empty = QuotesSnapshotFrame(session=session, quotes=[], unknown=[])
    assert stream_errors("QuotesSnapshot", wire(empty)) == []
    update = QuotesUpdateFrame(session=session, quotes=quotes[:1])
    assert stream_errors("QuotesUpdate", wire(update)) == []
    with pytest.raises(ValidationError):
        QuotesUpdateFrame(session=session, quotes=[])


def test_status_reason_matches_the_contract_and_is_omitted_when_absent() -> None:
    ended = wire(MarketStatusFrame(state="unavailable", reason="brokerSessionEnded", sent_at=NOW))
    assert ended["reason"] == "brokerSessionEnded"
    assert stream_errors("MarketStatus", ended) == []
    plain = wire(MarketStatusFrame(state="live", sent_at=NOW))
    assert "reason" not in plain and stream_errors("MarketStatus", plain) == []
    with pytest.raises(ValidationError, match="unavailable only"):
        MarketStatusFrame(state="live", reason="brokerSessionEnded", sent_at=NOW)
