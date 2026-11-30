"""The owner quotes stream: live quotes for many instruments on one
WebSocket, as specified by the ownerQuotes channel in
contracts/live-market-stream.asyncapi.yaml. It shares /api/v1/market/stream
with the chart stream; a query with instrumentIds selects it, after the
404, Origin, 401 and 403 checks in market_stream.py.

Before the upgrade: 400 for an invalid instrumentIds query (1 to
MAX_QUOTE_IDS unique, well-formed ids and nothing else), 503 when the
connection cap is reached or the session cannot be checked. The session is
checked once more right before the upgrade, as on the chart stream.

The upstream feed state never refuses the upgrade. The server tries a
snapshot first; when the feed cannot serve one (the Zerodha token ended, an
outage), it accepts anyway, sends a status frame (unavailable, with reason
brokerSessionEnded when the broker refused the token), and retries the
snapshot every SNAPSHOT_RETRY_SECONDS or as soon as the feed reconnects.
Quotes frames follow only once the snapshot has gone out, each with the
newest quote per changed instrument. Session rechecks, slow-client and
close-code rules are the chart stream's."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import Sequence
from typing import Any

import structlog
from fastapi import WebSocket
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from app.api.routes.market_stream import (
    _UPGRADE_DENIALS,
    CLOSE_NORMAL,
    CLOSE_OVERLOADED,
    CLOSE_POLICY,
    _check_session,
    _Denied,
    _deny,
    _unavailable,
    status_frame,
)
from app.auth.service import AuthService
from app.core.config import Settings
from app.market.owner import MAX_QUOTE_IDS, OwnerMarketSource, current_session
from app.market.schemas import INSTRUMENT_ID_PATTERN, OwnerQuote
from app.market.stream.hub import MarketStreamHub, QuoteSubscriber, StatusReason
from app.market.stream.messages import QuotesSnapshotFrame, QuotesUpdateFrame, wire
from app.market.stream.source import BrokerAuthError, SourceUnavailableError
from app.market.stream.ticks import FeedState, Tick, quote_from_tick

logger = structlog.get_logger(__name__)

_INSTRUMENT = re.compile(INSTRUMENT_ID_PATTERN)
# While the feed cannot serve a snapshot, retry this often (and at once when
# the upstream reconnects). Kite's quote endpoint allows one call a second.
SNAPSHOT_RETRY_SECONDS = 10.0


def _quote_selection(websocket: WebSocket) -> list[str]:
    items = websocket.query_params.multi_items()
    invalid = _Denied(400, "INVALID_REQUEST", "The request parameters are invalid.")
    if [key for key, _ in items] != ["instrumentIds"]:
        raise invalid  # repeated, unknown or chart parameters mixed in
    ids = items[0][1].split(",")
    if not 1 <= len(ids) <= MAX_QUOTE_IDS or len(set(ids)) != len(ids):
        raise invalid
    if not all(_INSTRUMENT.fullmatch(value) for value in ids):
        raise invalid
    return ids


def owner_quote(tick: Tick) -> OwnerQuote:
    return OwnerQuote(**quote_from_tick(tick).model_dump(), as_of=tick.exchange_time)


async def _snapshot(
    hub: MarketStreamHub, settings: Settings, ids: Sequence[str]
) -> QuotesSnapshotFrame:
    """One upstream batch quote for a live source; for the mock feed, the
    first tick of each known instrument. Raises SourceUnavailableError (or
    TimeoutError) when the feed cannot serve it."""
    timeout = settings.market_stream_snapshot_timeout_seconds
    source = hub.source
    async with asyncio.timeout(timeout):
        if isinstance(source, OwnerMarketSource):
            result = await source.owner_quotes(ids)
            return QuotesSnapshotFrame(
                session=result.session, quotes=result.quotes, unknown=result.unknown
            )
        known = [i for i in ids if await source.has_instrument(i)]
        ticks = await asyncio.gather(*(hub.wait_for_tick(i, wait_seconds=timeout) for i in known))
    quotes = [owner_quote(tick) for tick in ticks if tick is not None]
    if known and not quotes:
        raise SourceUnavailableError("no first tick")
    return QuotesSnapshotFrame(
        session=current_session(hub.now()),
        quotes=quotes,
        unknown=[i for i in ids if i not in set(known)],
    )


async def _try_snapshot(
    hub: MarketStreamHub, settings: Settings, ids: Sequence[str]
) -> tuple[QuotesSnapshotFrame | None, bool]:
    """The snapshot (None when the feed cannot serve it) and whether the
    broker refused its authorization. The refusal stays on this connection:
    a quote read never changes the shared feed state the chart streams see."""
    try:
        return await _snapshot(hub, settings, ids), False
    except BrokerAuthError:
        logger.warning("market_quotes_snapshot_broker_auth_refused")
        return None, True
    except (SourceUnavailableError, TimeoutError, ValidationError) as exc:
        logger.warning("market_quotes_snapshot_failed", error_type=type(exc).__name__)
    return None, False


async def quotes_stream(
    websocket: WebSocket,
    settings: Settings,
    hub: MarketStreamHub,
    auth: AuthService,
    token: str,
) -> None:
    try:
        ids = _quote_selection(websocket)
    except _Denied as denied:
        await _deny(websocket, denied)
        return

    # The cap is checked before registering, so a refused request never adds
    # up to 100 instruments to the shared upstream subscription.
    if hub.connection_count >= settings.market_stream_max_connections:
        await _deny(websocket, _unavailable())
        return

    async with hub.subscribe_quotes(ids) as subscriber:
        try:
            snapshot, auth_refused = await _try_snapshot(hub, settings, ids)
            # The snapshot can take seconds: check the session again right
            # before any market data leaves. Every check from here renews.
            code = await _check_session(auth, settings, token)
            checked_at = time.monotonic()
            if code is not None:
                raise _UPGRADE_DENIALS[code]()
        except _Denied as denied:
            await _deny(websocket, denied)
            return
        await websocket.accept()
        logger.info("market_quotes_stream_opened", instruments=len(ids))
        code = CLOSE_NORMAL
        try:
            code = await _serve(
                websocket,
                hub,
                subscriber,
                settings,
                auth,
                token,
                ids,
                snapshot,
                auth_refused,
                checked_at,
            )
        except (WebSocketDisconnect, OSError):
            code = 1006
        finally:
            logger.info("market_quotes_stream_closed", code=code)


async def _serve(
    websocket: WebSocket,
    hub: MarketStreamHub,
    subscriber: QuoteSubscriber,
    settings: Settings,
    auth: AuthService,
    token: str,
    ids: Sequence[str],
    snapshot: QuotesSnapshotFrame | None,
    auth_refused: bool,
    checked_at: float,
) -> int:
    """Send frames until the client leaves or the server closes; returns the
    close code. Same writer design as the chart stream: a bounded outbox and
    a separate writer task with a send deadline, held while a due session
    check runs, so the control loop below never waits on a send."""
    deadline = settings.market_stream_send_timeout_seconds
    recheck = settings.market_stream_session_recheck_seconds
    outbox: asyncio.Queue[Any] = asyncio.Queue(maxsize=settings.market_stream_queue_size)
    due = [checked_at + recheck]
    passed = asyncio.Event()

    async def write() -> None:
        while True:
            frame = await outbox.get()
            while time.monotonic() >= due[0]:
                passed.clear()
                await passed.wait()
            async with asyncio.timeout(deadline):
                await websocket.send_json(wire(frame))

    writer = asyncio.create_task(write())
    receiver = asyncio.create_task(websocket.receive())
    ready: asyncio.Task[Any] | None = None
    retry: asyncio.Task[tuple[QuotesSnapshotFrame | None, bool]] | None = None
    # The last quote sent per instrument. A tick older than it, or the same
    # quote again, is not news. Exchange times have one-second resolution,
    # so a different price at the same time is still sent.
    sent: dict[str, OwnerQuote] = {}

    def is_news(quote: OwnerQuote) -> bool:
        last = sent.get(quote.instrument_id)
        return last is None or (quote.as_of >= last.as_of and quote != last)

    async def close(code: int) -> int:
        writer.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await writer
        with contextlib.suppress(TimeoutError, RuntimeError, OSError, WebSocketDisconnect):
            async with asyncio.timeout(deadline):
                await websocket.close(code=code)
        return code

    def enqueue(frame: Any) -> bool:
        try:
            outbox.put_nowait(frame)
        except asyncio.QueueFull:
            return False
        return True

    def send_snapshot(frame: QuotesSnapshotFrame) -> bool:
        for quote in frame.quotes:
            sent[quote.instrument_id] = quote
        return enqueue(frame)

    def view() -> tuple[FeedState, StatusReason | None]:
        """What this connection reports: until its snapshot has gone out the
        feed is unavailable to it, whatever the shared ticker says."""
        state, reason = hub.status()
        if snapshot is not None:
            return state, reason
        if auth_refused:
            return "unavailable", "brokerSessionEnded"
        return "unavailable", reason

    last_hub_state = hub.state()
    last_status = view()
    if snapshot is not None:
        send_snapshot(snapshot)
    enqueue(status_frame(hub, last_status))
    last_sent = time.monotonic()
    next_retry = time.monotonic() + SNAPSHOT_RETRY_SECONDS

    try:
        while True:
            if snapshot is not None and ready is None:
                ready = asyncio.create_task(subscriber.ready.wait())
            waiting = {receiver, writer} | {task for task in (ready, retry) if task is not None}
            done, _ = await asyncio.wait(waiting, timeout=1.0, return_when=asyncio.FIRST_COMPLETED)
            if receiver in done:
                message = receiver.result()
                if message["type"] == "websocket.disconnect":
                    return int(message.get("code", 1000))
                return await close(CLOSE_POLICY)  # the browser sends no messages
            if writer in done:
                error = writer.exception()
                if isinstance(error, TimeoutError):  # before OSError: it subclasses it
                    return await close(CLOSE_OVERLOADED)
                if isinstance(error, WebSocketDisconnect | OSError):
                    return 1006
                return await close(CLOSE_OVERLOADED)

            # Session first: nothing more is queued once a due check fails.
            if time.monotonic() >= due[0]:
                code = await _check_session(auth, settings, token)
                if code is not None:
                    return await close(code)
                due[0] = time.monotonic() + recheck
                passed.set()

            hub_state = hub.state()
            if snapshot is None:
                if retry is not None and retry in done:
                    snapshot, auth_refused = retry.result()
                    retry = None
                    next_retry = time.monotonic() + SNAPSHOT_RETRY_SECONDS
                    if snapshot is not None and not send_snapshot(snapshot):
                        return await close(CLOSE_OVERLOADED)
                recovered = last_hub_state == "unavailable" and hub_state != "unavailable"
                if (
                    snapshot is None
                    and retry is None
                    and (recovered or time.monotonic() >= next_retry)
                ):
                    retry = asyncio.create_task(_try_snapshot(hub, settings, ids))
            elif ready is not None and ready in done:
                ready = None
                quotes = [
                    quote
                    for quote in map(owner_quote, subscriber.take().values())
                    if is_news(quote)
                ]
                if quotes:
                    for quote in quotes:
                        sent[quote.instrument_id] = quote
                    frame = QuotesUpdateFrame(session=current_session(hub.now()), quotes=quotes)
                    if not enqueue(frame):
                        return await close(CLOSE_OVERLOADED)
                    last_sent = time.monotonic()

            last_hub_state = hub_state
            status = view()
            now = time.monotonic()
            if status != last_status or now - last_sent >= settings.market_stream_heartbeat_seconds:
                if not enqueue(status_frame(hub, status)):
                    return await close(CLOSE_OVERLOADED)
                last_status, last_sent = status, now
    finally:
        for task in (writer, receiver, ready, retry):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
