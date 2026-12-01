"""The agent pipeline service (contract 0.17.0): universe re-centring, cycle
publishing and skipping, controller status rules, kill switch and the
decision log, over a fake hub and scanner."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from app.market.options import OptionContract
from app.market.pipeline.service import OptionsPipeline, PipelineConfig
from app.market.pipeline.shortlist import RankConfig
from app.market.stream.ticks import Tick

T0 = datetime(2026, 12, 1, 4, 30, tzinfo=UTC)  # Tuesday 10:00 IST
EXPIRY = date(2026, 12, 8)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def chain() -> list[OptionContract]:
    return [
        OptionContract(
            f"NFO:NIFTY26DEC{strike}{kind}", strike, "NIFTY", EXPIRY, float(strike), kind
        )
        for strike in range(24000, 25050, 50)
        for kind in ("CE", "PE")
    ]


class FakeSource:
    always_open = False

    def __init__(self) -> None:
        self.calls = 0

    async def option_chain(self, names: frozenset[str]) -> list[OptionContract]:
        self.calls += 1
        assert names == frozenset({"NIFTY"})
        return chain()


class FakeHub:
    def __init__(self) -> None:
        self.source = FakeSource()


class FakeScanner:
    run_id = "0123456789abcdef"

    def __init__(self) -> None:
        self.feed = "live"

    def feed_status(self) -> Any:
        return self.feed


def make(clock: Clock, **overrides: Any) -> tuple[OptionsPipeline, FakeScanner]:
    scanner = FakeScanner()
    values: dict[str, Any] = dict(
        underlyings=("NSE:NIFTY50",),
        expiries=1,
        strikes_each_side=2,
        cycle_seconds=10,
        rank=RankConfig(
            shortlist_size=5,
            move_window_seconds=60,
            fast_move_percent=1.0,
            oi_step_percent=10.0,
            price_move_step_percent=2.0,
            max_spread_bps=200.0,
            freshness_limit_seconds=30,
        ),
        kill_switch=False,
        kill_switch_reason=None,
    )
    values.update(overrides)
    pipeline = OptionsPipeline(
        FakeHub(),  # type: ignore[arg-type]
        scanner,  # type: ignore[arg-type]
        PipelineConfig(**values),
        clock=clock,
    )
    return pipeline, scanner


def index_tick(price: float, at: datetime) -> Tick:
    return Tick("NSE:NIFTY50", price, price, price, price, price, None, at)


def option_tick(symbol: str, price: float, at: datetime) -> Tick:
    return Tick(f"NFO:{symbol}", price, 100, price, price, 100, 5, at, 99.9, 100.1, 1000)


async def ready(clock: Clock, **overrides: Any) -> tuple[OptionsPipeline, FakeScanner]:
    pipeline, scanner = make(clock, **overrides)
    await pipeline.refresh_chains()
    pipeline.on_tick(index_tick(24510.0, clock()))
    return pipeline, scanner


async def test_the_window_follows_the_underlying() -> None:
    clock = Clock()
    pipeline, _ = make(clock)
    await pipeline.refresh_chains()
    assert pipeline.wanted_ids() == ("NSE:NIFTY50",)  # no price yet: no options
    pipeline.on_tick(index_tick(24510.0, clock()))
    first = pipeline.wanted_ids()
    assert len(first) == 1 + 5 * 2 and "NFO:NIFTY26DEC24500CE" in first
    pipeline.on_tick(index_tick(24520.0, clock()))
    assert pipeline.wanted_ids() == first  # same nearest strike: no change
    pipeline.on_tick(index_tick(24640.0, clock()))
    assert "NFO:NIFTY26DEC24750PE" in pipeline.wanted_ids()
    await pipeline.refresh_chains()
    assert pipeline._hub.source.calls == 1  # type: ignore[attr-defined]  # once a day


async def test_a_cycle_publishes_a_ranked_handoff() -> None:
    clock = Clock()
    pipeline, _ = await ready(clock)
    pipeline.on_tick(option_tick("NIFTY26DEC24500CE", 103.0, clock()))
    pipeline.on_tick(option_tick("NIFTY26DEC24550CE", 101.0, clock()))
    clock.advance(1)
    pipeline.cycle()
    body = pipeline.shortlist()
    assert [i.instrument_id for i in body.items] == [
        "NFO:NIFTY26DEC24500CE",
        "NFO:NIFTY26DEC24550CE",
    ]
    handoff = body.handoff
    assert handoff.status == "ok" and handoff.id and handoff.produced_at == clock()
    assert handoff.data_as_of == T0 and handoff.data_age_ms == 1000
    assert handoff.feed_status == "live" and handoff.inputs == []
    assert body.universe.contract_count == 10 and body.universe.underlyings[0].atm_strike == 24500
    decisions = [d.decision for d in pipeline.pipeline().controller.decisions]
    assert decisions == ["statusChanged", "published"]  # newest first


async def test_before_the_first_cycle_the_handoff_is_empty_and_stale() -> None:
    clock = Clock()
    pipeline, _ = make(clock)
    body = pipeline.shortlist()
    assert body.items == [] and body.handoff.produced_at is None and body.handoff.id is None
    assert body.handoff.status == "stale"
    assert body.universe.contract_count == 0


async def test_controller_lists_unbuilt_agents_in_order() -> None:
    clock = Clock()
    pipeline, _ = make(clock)
    agents = pipeline.pipeline().agents
    assert [a.agent for a in agents] == [
        "market-scanner",
        "market-trend",
        "options-selector",
        "execution-signal",
    ]
    assert [a.status for a in agents[1:]] == ["notBuilt"] * 3
    assert all(a.id is None and a.feed_status == "live" for a in agents[1:])


async def test_a_degraded_feed_blocks_and_skips_once_per_reason() -> None:
    clock = Clock()
    pipeline, scanner = await ready(clock)
    scanner.feed = "stale"
    for _ in range(3):
        pipeline.cycle()
        clock.advance(10)
    log = pipeline.pipeline().controller.decisions
    assert [d.decision for d in log] == ["statusChanged", "skipped"]
    assert log[1].reason == "The Zerodha feed is stale."
    assert pipeline.pipeline().agents[0].status == "blocked"


async def test_old_data_and_missed_cycles_are_stale() -> None:
    clock = Clock()
    pipeline, _ = await ready(clock)
    pipeline.cycle()
    assert pipeline.pipeline().agents[0].status == "ok"
    clock.advance(31)  # data older than the 30 s limit
    agent = pipeline.pipeline().agents[0]
    assert agent.status == "stale" and "older than 30 s" in agent.reasons[0]


async def test_the_kill_switch_pauses_and_produces_nothing() -> None:
    clock = Clock()
    pipeline, _ = await ready(clock, kill_switch=True, kill_switch_reason="Owner stop")
    pipeline.cycle()
    body = pipeline.pipeline()
    assert body.agents[0].status == "paused" and body.agents[0].reasons == ["Owner stop"]
    assert [a.status for a in body.agents[1:]] == ["notBuilt"] * 3
    switch = body.controller.kill_switch
    assert switch.engaged and switch.reason == "Owner stop" and switch.since == T0
    assert pipeline.shortlist().handoff.produced_at is None
    kinds = [d.decision for d in reversed(body.controller.decisions)]
    assert kinds == ["killSwitchOn", "skipped", "statusChanged"]


async def test_outside_market_hours_nothing_is_published() -> None:
    clock = Clock()
    clock.now = datetime(2026, 12, 1, 11, 0, tzinfo=UTC)  # 16:30 IST
    pipeline, _ = await ready(clock)
    pipeline.cycle()
    assert pipeline.shortlist().handoff.produced_at is None
    assert "Outside market hours" in pipeline.pipeline().controller.decisions[-1].reason


@pytest.mark.parametrize("seconds", [-1, 6])
async def test_older_and_future_ticks_are_ignored(seconds: int) -> None:
    clock = Clock()
    pipeline, _ = await ready(clock)
    pipeline.on_tick(option_tick("NIFTY26DEC24500CE", 103.0, clock()))
    pipeline.on_tick(option_tick("NIFTY26DEC24500CE", 150.0, clock() + timedelta(seconds=seconds)))
    state = pipeline._states["NFO:NIFTY26DEC24500CE"]
    assert state.latest is not None and state.latest.price == 103.0
