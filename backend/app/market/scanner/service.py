"""The owner market scanner: reads the owner market stream, runs the quote
rules on fresh in-session ticks and keeps the newest signals in memory.

Advisory only. The scanner has no order, broker or settings dependency: it
can read ticks and record signals, nothing else. Signals live in memory only
(Kite terms restrict storing their market data); a restart clears them and
starts a new run id."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import structlog

from app.market.owner import current_session
from app.market.scanner.rules import Hit, RuleConfig, RuleEngine
from app.market.scanner.schemas import (
    FeedStatus,
    ScannerFeed,
    ScannerInstrument,
    ScannerRule,
    ScannerSignal,
    ScannerSignalPage,
    ScannerStatus,
)
from app.market.schemas import OwnerQuote
from app.market.stream.hub import MarketStreamHub
from app.market.stream.source import SourceUnavailableError
from app.market.stream.ticks import IST, SESSION_CLOSE_IST, SESSION_OPEN_IST, Tick, quote_from_tick

logger = structlog.get_logger(__name__)

Clock = Callable[[], datetime]
SAMPLE_SECONDS = 5.0
CATALOG_SECONDS = 60.0
# An exchange timestamp further ahead of the server clock than this is not
# trusted as fresh (clock skew is normally well under a second).
MAX_FUTURE_SKEW = timedelta(seconds=5)
_DEGRADED: frozenset[FeedStatus] = frozenset({"stale", "tokenExpired", "disconnected"})
_FEED_REASONS: dict[FeedStatus, str] = {
    "stale": "The Zerodha feed is stale: no upstream message has arrived lately.",
    "tokenExpired": (
        "The Zerodha session ended. Reconnect in Brokers; the scanner resumes by itself."
    ),
    "disconnected": "The Zerodha feed is disconnected; the server is reconnecting.",
    "live": "The Zerodha feed is live again.",
}


class InvalidCursorError(ValueError):
    pass


@dataclass(frozen=True)
class ScannerConfig:
    instrument_ids: tuple[str, ...]
    stale_after_seconds: int
    max_signals: int
    rules: RuleConfig


def regular_session(moment: datetime) -> bool:
    """09:15 to 15:30 IST on a weekday (exchange holidays are not known)."""
    local = moment.astimezone(IST)
    if local.weekday() >= 5:
        return False
    since_midnight = local - local.replace(hour=0, minute=0, second=0, microsecond=0)
    return SESSION_OPEN_IST <= since_midnight < SESSION_CLOSE_IST


def _age_ms(later: datetime, earlier: datetime) -> int:
    return max(int((later - earlier) / timedelta(milliseconds=1)), 0)


def _quote(tick: Tick) -> OwnerQuote:
    return OwnerQuote(
        **quote_from_tick(tick).model_dump(),
        as_of=tick.exchange_time,
        best_bid=tick.best_bid,
        best_ask=tick.best_ask,
    )


class MarketScanner:
    def __init__(self, hub: MarketStreamHub, config: ScannerConfig, *, clock: Clock) -> None:
        self._hub = hub
        self._config = config
        self._clock = clock
        self._engine = RuleEngine(config.rules)
        self.run_id = uuid.uuid4().hex[:16]
        self.started_at = clock()
        self._signals: deque[ScannerSignal] = deque(maxlen=config.max_signals)
        self._seq = 0
        self._latest: dict[str, Tick] = {}
        self._last_signal_at: dict[str, datetime] = {}
        self._known: dict[str, bool] = {}
        self._feed: FeedStatus | None = None
        self._feed_since: datetime | None = None
        self._degraded = False
        self._task: asyncio.Task[None] | None = None

    # -------------------------------------------------------------- lifecycle

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        catalog = asyncio.create_task(self._catalog_loop())
        try:
            async with self._hub.subscribe_quotes(self._config.instrument_ids) as subscriber:
                while True:
                    with contextlib.suppress(TimeoutError):
                        async with asyncio.timeout(SAMPLE_SECONDS):
                            await subscriber.ready.wait()
                    try:
                        self.sample_feed()
                        for tick in subscriber.take().values():
                            self.on_tick(tick)
                    except Exception as exc:  # keep scanning; never log tick contents
                        logger.warning("market_scanner_step_failed", error_type=type(exc).__name__)
        finally:
            catalog.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await catalog

    async def _catalog_loop(self) -> None:
        """Resolves which watched ids the catalog lists, on its own task so a
        slow catalog download never delays feed sampling. A listed id stays
        resolved; an unlisted one is checked again on later passes."""
        while True:
            try:
                await self.resolve_catalog()
            except Exception as exc:
                logger.warning("market_scanner_catalog_failed", error_type=type(exc).__name__)
            await asyncio.sleep(CATALOG_SECONDS)

    async def resolve_catalog(self) -> None:
        for instrument_id in self._config.instrument_ids:
            if self._known.get(instrument_id) is True:
                continue
            try:
                self._known[instrument_id] = await self._hub.source.has_instrument(instrument_id)
            except SourceUnavailableError:
                return  # try again on the next pass

    # ------------------------------------------------------------------ feed

    def feed_status(self) -> FeedStatus:
        state, reason = self._hub.status()
        if state == "unavailable":
            return "tokenExpired" if reason == "brokerSessionEnded" else "disconnected"
        return state

    def _in_session(self, now: datetime) -> bool:
        return self._hub.source.always_open or regular_session(now)

    def sample_feed(self) -> None:
        now = self._clock()
        status = self.feed_status()
        previous = self._feed
        if status == previous:
            return
        self._feed, self._feed_since = status, now
        if status == "closed":
            self._degraded = False
            return
        if previous is None or not self._in_session(now):
            return
        if previous == "live" and status in _DEGRADED:
            self._degraded = True
            self._record_feed("FEED_DEGRADED", status, now)
        elif status == "live" and self._degraded:
            self._degraded = False
            self._record_feed("FEED_RESTORED", status, now)

    def _record_feed(self, rule_id: str, status: FeedStatus, now: datetime) -> None:
        self._append(
            dict(
                kind="feed",
                rule_id=rule_id,
                instrument_id=None,
                direction=None,
                severity="warning" if rule_id == "FEED_DEGRADED" else "info",
                reason=_FEED_REASONS[status],
                value=None,
                threshold=None,
                unit=None,
                window_seconds=None,
                quote=None,
                quote_timestamp=None,
                observed_at=now,
                data_age_ms=None,
                feed_status=status,
            )
        )

    # ----------------------------------------------------------------- ticks

    def on_tick(self, tick: Tick) -> None:
        held = self._latest.get(tick.instrument_id)
        if held is not None and tick.exchange_time < held.exchange_time:
            return
        now = self._clock()
        if tick.exchange_time - now > MAX_FUTURE_SKEW:
            return  # a future timestamp must not become the ordering baseline
        self._latest[tick.instrument_id] = tick
        age = _age_ms(now, tick.exchange_time)
        if (
            self.feed_status() != "live"
            or not self._in_session(now)
            or not self._in_session(tick.exchange_time)  # no pre-open quotes after 09:15
            or age > self._config.stale_after_seconds * 1000
        ):
            return  # never evaluate stale, off-session or degraded-feed data
        hits = self._engine.evaluate(tick)
        if not hits:
            return
        quote = _quote(tick)
        for hit in hits:
            self._record_hit(tick, hit, quote, now, age)

    def _record_hit(self, tick: Tick, hit: Hit, quote: OwnerQuote, now: datetime, age: int) -> None:
        self._append(
            dict(
                kind="rule",
                rule_id=hit.rule_id,
                instrument_id=tick.instrument_id,
                direction=hit.direction,
                severity=hit.severity,
                reason=hit.reason[:300],
                value=hit.value,
                threshold=hit.threshold,
                unit=hit.unit,
                window_seconds=hit.window_seconds,
                quote=quote,
                quote_timestamp=tick.exchange_time,
                observed_at=now,
                data_age_ms=age,
                feed_status="live",
            )
        )
        self._last_signal_at[tick.instrument_id] = now

    def _append(self, fields: dict[str, object]) -> None:
        self._seq += 1
        signal = ScannerSignal.model_validate(
            {"id": f"{self.run_id}-{self._seq}", "seq": self._seq, **fields}
        )
        self._signals.append(signal)
        logger.info(
            "market_scanner_signal",
            rule_id=signal.rule_id,
            instrument_id=signal.instrument_id,
            seq=signal.seq,
        )

    # ------------------------------------------------------------------ reads

    def rules(self) -> list[ScannerRule]:
        cfg = self._config.rules
        return [
            ScannerRule(
                id="PRICE_MOVE",
                description=(
                    f"Change from the previous close reaches each multiple of"
                    f" {cfg.price_move_step_percent:g}%, once per level and direction a day."
                ),
                threshold=cfg.price_move_step_percent,
                unit="percent",
                window_seconds=None,
                cooldown_seconds=None,
            ),
            ScannerRule(
                id="FAST_MOVE",
                description=(
                    f"Price moves at least {cfg.fast_move_percent:g}% within"
                    f" {cfg.fast_move_window_seconds} s."
                ),
                threshold=cfg.fast_move_percent,
                unit="percent",
                window_seconds=cfg.fast_move_window_seconds,
                cooldown_seconds=cfg.fast_move_cooldown_seconds,
            ),
            ScannerRule(
                id="DAY_RANGE_BREAK",
                description="A new session high or low from 09:45 IST.",
                threshold=0,
                unit="percent",
                window_seconds=None,
                cooldown_seconds=cfg.range_break_cooldown_seconds,
            ),
            ScannerRule(
                id="WIDE_SPREAD",
                description=f"Bid/ask spread of at least {cfg.spread_bps:g} bps.",
                threshold=cfg.spread_bps,
                unit="bps",
                window_seconds=None,
                cooldown_seconds=cfg.spread_cooldown_seconds,
            ),
        ]

    def status(self) -> ScannerStatus:
        now = self._clock()
        feed = self.feed_status()
        stale_ms = self._config.stale_after_seconds * 1000
        instruments = []
        for instrument_id in self._config.instrument_ids:
            tick = self._latest.get(instrument_id)
            if self._known.get(instrument_id) is False:
                state, stamp, age = "unknown", None, None
            elif tick is None:
                state, stamp, age = "noData", None, None
            else:
                stamp = tick.exchange_time
                age = _age_ms(now, stamp)
                state = "fresh" if age <= stale_ms else "stale"
            instruments.append(
                ScannerInstrument(
                    instrument_id=instrument_id,
                    quote_state=state,
                    quote_timestamp=stamp,
                    data_age_ms=age,
                    last_signal_at=self._last_signal_at.get(instrument_id),
                )
            )
        last_message = self._hub.last_message_at
        return ScannerStatus(
            run_id=self.run_id,
            started_at=self.started_at,
            as_of=now,
            session=current_session(now),
            feed=ScannerFeed(
                status=feed,
                since=self._feed_since if feed == self._feed else None,
                last_message_at=last_message,
            ),
            evaluating=feed == "live" and self._in_session(now),
            stale_after_seconds=self._config.stale_after_seconds,
            rules=self.rules(),
            instruments=instruments,
        )

    def _encode(self, before: int, instrument_id: str | None) -> str:
        raw = json.dumps({"r": self.run_id, "s": before, "i": instrument_id or ""})
        return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")

    def _decode(self, cursor: str, instrument_id: str | None) -> int:
        try:
            padded = cursor + "=" * (-len(cursor) % 4)
            data = json.loads(base64.urlsafe_b64decode(padded.encode()))
            run, before, held = data["r"], data["s"], data["i"]
        except (binascii.Error, ValueError, TypeError, KeyError, UnicodeDecodeError):
            raise InvalidCursorError("cursor is malformed.") from None
        if not isinstance(before, int) or isinstance(before, bool) or before < 1:
            raise InvalidCursorError("cursor is malformed.")
        if run != self.run_id:
            raise InvalidCursorError("cursor is from an earlier run; read the first page again.")
        if held != (instrument_id or ""):
            raise InvalidCursorError("cursor was issued for a different instrumentId.")
        return before

    def signals(
        self, *, limit: int, cursor: str | None = None, instrument_id: str | None = None
    ) -> ScannerSignalPage:
        before = self._decode(cursor, instrument_id) if cursor is not None else None
        matching = [
            signal
            for signal in reversed(self._signals)
            if (before is None or signal.seq < before)
            and (instrument_id is None or signal.instrument_id == instrument_id)
        ]
        items = matching[:limit]
        more = len(matching) > limit
        return ScannerSignalPage(
            run_id=self.run_id,
            items=items,
            next_cursor=self._encode(items[-1].seq, instrument_id) if more else None,
        )
