"""Shortlist ranking (contract 0.17.0): score parts, caps, exclusions and order."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from app.market.options import OptionContract
from app.market.pipeline.shortlist import ContractState, RankConfig, rank, spread_bps
from app.market.stream.ticks import Tick

T0 = datetime(2026, 12, 1, 4, 30, tzinfo=UTC)  # 10:00 IST
WINDOW = timedelta(seconds=60)
CONFIG = RankConfig(
    shortlist_size=3,
    move_window_seconds=60,
    fast_move_percent=1.0,
    oi_step_percent=10.0,
    price_move_step_percent=2.0,
    max_spread_bps=200.0,
    freshness_limit_seconds=30,
)


def contract(symbol: str, strike: float = 24500) -> OptionContract:
    return OptionContract(f"NFO:{symbol}", 1, "NIFTY", date(2026, 12, 8), strike, "CE")


def tick(
    symbol: str,
    price: float,
    at: datetime,
    *,
    previous_close: float = 100.0,
    oi: int | None = 1000,
    bid: float | None = None,
    ask: float | None = None,
) -> Tick:
    return Tick(
        instrument_id=f"NFO:{symbol}",
        price=price,
        open=previous_close,
        high=price,
        low=price,
        previous_close=previous_close,
        volume=10,
        exchange_time=at,
        best_bid=bid,
        best_ask=ask,
        oi=oi,
    )


def state(symbol: str, *ticks: Tick) -> ContractState:
    held = ContractState(contract(symbol))
    for one in ticks:
        held.update(one, WINDOW)
    return held


def test_score_adds_three_capped_parts_with_reasons() -> None:
    held = state(
        "A",
        tick("A", 100.0, T0, previous_close=100.0, oi=1000),
        tick("A", 101.0, T0 + timedelta(seconds=30), previous_close=100.0, oi=1200),
    )
    [item] = rank([held], CONFIG, produced_at=T0 + timedelta(seconds=31))
    # move 1% / 1 = 1; OI +20% / 10 = 2; change 1% / 2 = 0.5
    assert item.score == pytest.approx(3.5)
    assert [r.code for r in item.reasons] == ["FAST_MOVE", "OI_CHANGE", "PRICE_MOVE"]
    assert item.oi_change_percent == pytest.approx(20.0)
    assert item.oi_base_at == T0 and item.data_age_ms == 1000
    assert item.rank == 1 and item.underlying == "NIFTY" and item.option_type == "CE"


def test_each_part_is_capped_at_three() -> None:
    held = state(
        "A",
        tick("A", 100.0, T0, previous_close=10.0, oi=100),
        tick("A", 200.0, T0 + timedelta(seconds=1), previous_close=10.0, oi=10_000),
    )
    [item] = rank([held], CONFIG, produced_at=T0 + timedelta(seconds=1))
    assert item.score == 9


def test_the_move_window_uses_exchange_time() -> None:
    held = state(
        "A",
        tick("A", 50.0, T0, previous_close=100.0),
        tick("A", 100.0, T0 + timedelta(seconds=90), previous_close=100.0),  # old sample drops
        tick("A", 101.0, T0 + timedelta(seconds=100), previous_close=100.0),
    )
    [item] = rank([held], CONFIG, produced_at=T0 + timedelta(seconds=100))
    assert item.move_percent == pytest.approx(1.0)


def test_spread_over_the_limit_is_left_out_before_ranking() -> None:
    at = T0 + timedelta(seconds=1)
    wide = state("WIDE", tick("WIDE", 110.0, at, bid=108.0, ask=112.0))  # ~364 bps
    edge_bid, edge_ask = 99.0, 101.0  # exactly 200 bps
    edge = state("EDGE", tick("EDGE", 101.0, at, bid=edge_bid, ask=edge_ask))
    bookless = state("NOBOOK", tick("NOBOOK", 102.0, at))
    items = rank([wide, edge, bookless], CONFIG, produced_at=at)
    assert [i.instrument_id for i in items] == ["NFO:NOBOOK", "NFO:EDGE"]
    assert spread_bps(edge_bid, edge_ask) == pytest.approx(200.0)
    assert items[1].spread_bps == pytest.approx(200.0) and items[0].spread_bps is None


def test_stale_unpriced_and_zero_score_contracts_are_left_out() -> None:
    now = T0 + timedelta(seconds=100)
    stale = state("STALE", tick("STALE", 110.0, T0))  # 100 s old
    flat = state("FLAT", tick("FLAT", 100.0, now, previous_close=100.0, oi=None))
    empty = ContractState(contract("EMPTY"))
    assert rank([stale, flat, empty], CONFIG, produced_at=now) == []


def test_ties_keep_instrument_id_order_and_size_is_limited() -> None:
    at = T0 + timedelta(seconds=1)
    states = [state(s, tick(s, 102.0, at)) for s in ("D", "B", "C", "A")]
    items = rank(states, CONFIG, produced_at=at)
    assert [i.instrument_id for i in items] == ["NFO:A", "NFO:B", "NFO:C"]
    assert [i.rank for i in items] == [1, 2, 3]


def test_a_new_session_resets_the_window_and_the_oi_base() -> None:
    held = state("A", tick("A", 100.0, T0, oi=1000))
    next_day = T0 + timedelta(days=1)
    held.update(tick("A", 100.0, next_day, oi=5000), WINDOW)
    assert held.oi_base == 5000 and held.oi_base_at == next_day and len(held.samples) == 1


def test_open_interest_base_waits_for_the_first_reported_value() -> None:
    held = state("A", tick("A", 100.0, T0, oi=None), tick("A", 100.0, T0 + WINDOW, oi=0))
    assert held.oi_base == 0
    [item] = rank(
        [state("B", tick("B", 103.0, T0, oi=0), tick("B", 103.0, T0 + WINDOW, oi=10))],
        CONFIG,
        produced_at=T0 + WINDOW,
    )
    assert item.oi_change_percent is None and item.oi_base_at is None  # base 0: unknown
