"""The scanner service (contract 0.16.0): staleness gate, feed signals,
status freshness and signal paging, over a fake hub."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.market.scanner.rules import RuleConfig
from app.market.scanner.service import (
    InvalidCursorError,
    MarketScanner,
    ScannerConfig,
    regular_session,
)
from app.market.stream.ticks import Tick

T0 = datetime(2026, 12, 1, 4, 30, tzinfo=UTC)  # Tuesday 10:00 IST


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


class FakeSource:
    always_open = False

    async def has_instrument(self, instrument_id: str) -> bool:
        return instrument_id != "NSE:NOSUCH"


class FakeHub:
    def __init__(self) -> None:
        self.source = FakeSource()
        self.state: Any = ("live", None)
        self.last_message_at: datetime | None = T0

    def status(self) -> Any:
        return self.state


def make(clock: Clock, ids: tuple[str, ...] = ("NSE:NHPC", "NSE:SBIN")) -> tuple[Any, FakeHub]:
    hub = FakeHub()
    config = ScannerConfig(
        instrument_ids=ids,
        stale_after_seconds=15,
        max_signals=10,
        rules=RuleConfig(fast_move_percent=50),
    )
    return MarketScanner(hub, config, clock=clock), hub  # type: ignore[arg-type]


def tick(price: float, at: datetime, instrument_id: str = "NSE:NHPC") -> Tick:
    return Tick(
        instrument_id=instrument_id,
        price=price,
        open=100,
        high=max(price, 100),
        low=min(price, 100),
        previous_close=100,
        volume=10,
        exchange_time=at,
        best_bid=price - 0.01,
        best_ask=price + 0.01,
    )


def test_regular_session_is_0915_to_1530_ist_weekdays() -> None:
    assert regular_session(datetime(2026, 12, 1, 3, 45, tzinfo=UTC))  # 09:15
    assert not regular_session(datetime(2026, 12, 1, 3, 44, tzinfo=UTC))  # pre-open
    assert not regular_session(datetime(2026, 12, 1, 10, 0, tzinfo=UTC))  # 15:30
    assert not regular_session(datetime(2026, 12, 5, 5, 0, tzinfo=UTC))  # Saturday


def test_rule_signal_carries_times_age_and_quote() -> None:
    clock = Clock()
    scanner, _ = make(clock)
    scanner.sample_feed()
    scanner.on_tick(tick(100.5, T0 - timedelta(seconds=1)))
    clock.now = T0 + timedelta(seconds=10)
    scanner.on_tick(tick(102.0, T0 + timedelta(seconds=9, milliseconds=750)))
    (signal,) = [s for s in scanner.signals(limit=10).items if s.rule_id == "PRICE_MOVE"]
    assert signal.kind == "rule"
    assert signal.observed_at == clock.now and signal.data_age_ms == 250
    assert signal.quote_timestamp == signal.quote.as_of  # type: ignore[union-attr]
    assert signal.quote.best_bid == 101.99  # type: ignore[union-attr]
    assert signal.feed_status == "live" and signal.id.startswith(f"{scanner.run_id}-")


def test_stale_offsession_and_degraded_data_is_never_evaluated() -> None:
    clock = Clock()
    scanner, hub = make(clock)
    scanner.on_tick(tick(100.0, T0))
    scanner.on_tick(tick(100.0, T0, "NSE:SBIN"))
    clock.now = T0 + timedelta(seconds=30)
    scanner.on_tick(tick(103.0, T0 + timedelta(seconds=14)))  # 16 s old
    hub.state = ("stale", None)
    scanner.on_tick(tick(103.0, clock.now))
    hub.state = ("live", None)
    late = datetime(2026, 12, 1, 10, 30, tzinfo=UTC)  # 16:00 IST
    clock.now = late
    scanner.on_tick(tick(103.0, late, "NSE:SBIN"))
    assert scanner.signals(limit=10).items == []
    # A later fresh in-session tick is evaluated (the level was never armed past 0).
    clock.now = T0 + timedelta(seconds=60)
    scanner.on_tick(tick(103.0, clock.now))
    assert "PRICE_MOVE" in [s.rule_id for s in scanner.signals(limit=10).items]


def test_feed_signals_on_degrade_and_restore_only_in_session() -> None:
    clock = Clock()
    scanner, hub = make(clock)
    scanner.sample_feed()  # first observation records nothing
    hub.state = ("unavailable", "brokerSessionEnded")
    scanner.sample_feed()
    hub.state = ("unavailable", None)
    scanner.sample_feed()  # still degraded: no second FEED_DEGRADED from live
    hub.state = ("live", None)
    scanner.sample_feed()
    items = scanner.signals(limit=10).items
    assert [(s.rule_id, s.feed_status) for s in reversed(items)] == [
        ("FEED_DEGRADED", "tokenExpired"),
        ("FEED_RESTORED", "live"),
    ]
    assert items[1].severity == "warning" and items[1].instrument_id is None
    hub.state = ("closed", None)
    scanner.sample_feed()
    hub.state = ("live", None)
    scanner.sample_feed()
    assert len(scanner.signals(limit=10).items) == 2  # to and from closed: nothing


def test_status_reports_freshness_feed_and_unknown_ids() -> None:
    clock = Clock()
    scanner, hub = make(clock, ("NSE:NHPC", "NSE:SBIN", "NSE:NOSUCH", "NSE:TCS"))
    import asyncio

    asyncio.run(scanner.resolve_catalog())
    scanner.sample_feed()
    scanner.on_tick(tick(100.0, T0 - timedelta(seconds=20), "NSE:SBIN"))
    scanner.on_tick(tick(100.0, T0 - timedelta(seconds=2)))
    status = scanner.status()
    states = {i.instrument_id: (i.quote_state, i.data_age_ms) for i in status.instruments}
    assert states == {
        "NSE:NHPC": ("fresh", 2000),
        "NSE:SBIN": ("stale", 20000),
        "NSE:NOSUCH": ("unknown", None),
        "NSE:TCS": ("noData", None),
    }
    assert status.feed.status == "live" and status.feed.since == T0 and status.evaluating
    hub.state = ("unavailable", None)
    status = scanner.status()
    assert status.feed.status == "disconnected" and status.feed.since is None
    assert not status.evaluating and len(status.rules) == 4


def test_paging_cursor_filters_and_errors() -> None:
    clock = Clock()
    scanner, _ = make(clock)
    for n in range(12):  # alternate instruments, each a new up level
        clock.now = T0 + timedelta(seconds=n)
        instrument = "NSE:NHPC" if n % 2 == 0 else "NSE:SBIN"
        scanner.on_tick(tick(100.0 + 2 * (n // 2 + 1) if n >= 2 else 100.0, clock.now, instrument))
    seqs = [s.seq for s in scanner.signals(limit=100).items]
    assert len(seqs) == 10 and seqs == sorted(seqs, reverse=True)  # kept newest 10
    first = scanner.signals(limit=3)
    assert [s.seq for s in first.items] == seqs[:3] and first.next_cursor
    second = scanner.signals(limit=3, cursor=first.next_cursor)
    assert [s.seq for s in second.items] == seqs[3:6]
    only = scanner.signals(limit=100, instrument_id="NSE:SBIN").items
    assert only and {s.instrument_id for s in only} == {"NSE:SBIN"}
    with pytest.raises(InvalidCursorError):
        scanner.signals(limit=3, cursor=first.next_cursor, instrument_id="NSE:SBIN")
    with pytest.raises(InvalidCursorError):
        scanner.signals(limit=3, cursor="not-a-cursor!!")
    other, _ = make(clock)
    with pytest.raises(InvalidCursorError, match="earlier run"):
        other.signals(limit=3, cursor=first.next_cursor)


def test_preopen_and_future_stamped_quotes_are_not_evaluated() -> None:
    clock = Clock()
    scanner, _ = make(clock, ("NSE:NHPC",))
    opens = datetime(2026, 12, 1, 3, 45, tzinfo=UTC)  # 09:15 IST
    clock.now = opens
    scanner.on_tick(tick(100.0, opens))  # arms
    clock.now = opens + timedelta(seconds=30)
    scanner.on_tick(tick(103.0, clock.now + timedelta(seconds=6)))  # 6 s in the future
    assert scanner.signals(limit=10).items == []
    assert scanner.status().instruments[0].quote_timestamp == opens  # not stored
    scanner.on_tick(tick(103.0, clock.now))  # a later valid tick still counts
    assert "PRICE_MOVE" in [s.rule_id for s in scanner.signals(limit=10).items]
    other, _ = make(clock, ("NSE:NHPC",))
    clock.now = opens + timedelta(seconds=1)
    other.on_tick(tick(100.0, opens - timedelta(seconds=2)))  # pre-open stamp
    other.on_tick(tick(103.0, opens - timedelta(seconds=1)))
    assert other.signals(limit=10).items == []  # never armed or fired from pre-open
    other.on_tick(tick(100.0, opens + timedelta(seconds=1)))  # in session: arms
    clock.now = opens + timedelta(seconds=3)
    other.on_tick(tick(103.0, clock.now))
    assert "PRICE_MOVE" in [s.rule_id for s in other.signals(limit=10).items]


def test_an_unlisted_instrument_is_checked_again() -> None:
    import asyncio

    clock = Clock()
    scanner, hub = make(clock, ("NSE:NOSUCH",))
    asyncio.run(scanner.resolve_catalog())
    assert scanner.status().instruments[0].quote_state == "unknown"

    async def listed(instrument_id: str) -> bool:
        return True

    hub.source.has_instrument = listed  # type: ignore[method-assign]
    asyncio.run(scanner.resolve_catalog())
    assert scanner.status().instruments[0].quote_state == "noData"


def test_a_stalled_catalog_does_not_delay_feed_sampling() -> None:
    import asyncio

    from app.market.scanner import service as module

    clock = Clock()
    scanner, hub = make(clock, ("NSE:NHPC",))
    stalled = asyncio.Event()

    async def hang(instrument_id: str) -> bool:
        stalled.set()
        await asyncio.sleep(3600)
        return True

    hub.source.has_instrument = hang  # type: ignore[method-assign]

    class Sub:
        ready = asyncio.Event()

        def take(self) -> dict[str, Tick]:
            return {}

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def subscribe(ids: Any) -> Any:
        yield Sub()

    hub.subscribe_quotes = subscribe  # type: ignore[attr-defined]

    async def run() -> None:
        original = module.SAMPLE_SECONDS
        module.SAMPLE_SECONDS = 0.01
        try:
            scanner.start()
            await stalled.wait()
            await asyncio.sleep(0.05)
            hub.state = ("unavailable", None)
            await asyncio.sleep(0.05)
            await scanner.stop()
        finally:
            module.SAMPLE_SECONDS = original

    asyncio.run(run())
    assert [s.rule_id for s in scanner.signals(limit=10).items] == ["FEED_DEGRADED"]
