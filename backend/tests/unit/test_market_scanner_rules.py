"""The scanner's quote rules (contract 0.16.0, "Market scanner"): pure and
deterministic over exchange time."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.market.scanner.rules import RuleConfig, RuleEngine
from app.market.stream.ticks import Tick

# Tuesday 1 Dec 2026, 10:00 IST
T0 = datetime(2026, 12, 1, 4, 30, tzinfo=UTC)
ID = "NSE:NHPC"


def tick(
    price: float,
    seconds: float = 0,
    *,
    previous_close: float = 100.0,
    high: float | None = None,
    low: float | None = None,
    bid: float | None = None,
    ask: float | None = None,
    at: datetime = T0,
) -> Tick:
    return Tick(
        instrument_id=ID,
        price=price,
        open=previous_close,
        high=high if high is not None else max(price, previous_close),
        low=low if low is not None else min(price, previous_close),
        previous_close=previous_close,
        volume=1000,
        exchange_time=at + timedelta(seconds=seconds),
        best_bid=bid,
        best_ask=ask,
    )


def rules(engine: RuleEngine, t: Tick) -> list[str]:
    return [f"{h.rule_id}:{h.direction}" for h in engine.evaluate(t)]


def only(engine: RuleEngine, t: Tick, rule: str) -> list[str]:
    return [r for r in rules(engine, t) if r.startswith(rule)]


def test_price_move_fires_once_per_level_and_direction() -> None:
    engine = RuleEngine(RuleConfig(fast_move_percent=50))
    assert rules(engine, tick(100.5)) == []
    hits = engine.evaluate(tick(102.1, 10, high=102.1))
    move = [h for h in hits if h.rule_id == "PRICE_MOVE"]
    assert len(move) == 1 and move[0].direction == "up" and move[0].threshold == 2.0
    assert move[0].severity == "info" and move[0].value == 2.1 and move[0].unit == "percent"
    assert "NHPC is up 2.10%" in move[0].reason
    assert only(engine, tick(102.5, 20), "PRICE_MOVE") == []  # same level
    assert only(engine, tick(101.0, 30), "PRICE_MOVE") == []
    assert only(engine, tick(102.2, 40), "PRICE_MOVE") == []  # level already signalled
    (level2,) = [h for h in engine.evaluate(tick(104.0, 50)) if h.rule_id == "PRICE_MOVE"]
    assert level2.threshold == 4.0 and level2.severity == "warning"
    assert only(engine, tick(97.9, 60), "PRICE_MOVE") == ["PRICE_MOVE:down"]


def test_first_quote_arms_levels_already_passed() -> None:
    engine = RuleEngine(RuleConfig(fast_move_percent=50))
    assert only(engine, tick(103.0), "PRICE_MOVE") == []  # move made before start
    assert only(engine, tick(103.9, 10), "PRICE_MOVE") == []
    assert only(engine, tick(104.0, 20), "PRICE_MOVE") == ["PRICE_MOVE:up"]


def test_a_new_session_day_rearms() -> None:
    engine = RuleEngine(RuleConfig(fast_move_percent=50))
    rules(engine, tick(100.0))
    assert only(engine, tick(102.0, 10), "PRICE_MOVE") == ["PRICE_MOVE:up"]
    next_day = T0 + timedelta(days=1)
    assert only(engine, tick(102.0, at=next_day), "PRICE_MOVE") == []  # arms only
    assert only(engine, tick(104.0, 5, at=next_day), "PRICE_MOVE") == ["PRICE_MOVE:up"]


def test_fast_move_uses_the_window_and_cooldown() -> None:
    engine = RuleEngine(RuleConfig(price_move_step_percent=50))
    rules(engine, tick(100.0))
    assert only(engine, tick(100.9, 30), "FAST") == []
    hits = [h for h in engine.evaluate(tick(101.0, 59)) if h.rule_id == "FAST_MOVE"]
    assert len(hits) == 1 and hits[0].value == 1.0 and hits[0].window_seconds == 60
    assert only(engine, tick(102.5, 70), "FAST") == []  # cooling down
    assert only(engine, tick(100.0, 100), "FAST") == ["FAST_MOVE:down"]  # other direction
    # After the cooldown, a move measured only inside the window fires again.
    assert only(engine, tick(101.0, 400), "FAST") == []  # window holds nothing older
    assert only(engine, tick(102.1, 430), "FAST") == ["FAST_MOVE:up"]


def test_fast_move_ignores_moves_older_than_the_window() -> None:
    engine = RuleEngine(RuleConfig(price_move_step_percent=50))
    rules(engine, tick(100.0))
    assert only(engine, tick(101.5, 61), "FAST") == []


def test_range_break_starts_at_0945_and_cools_down() -> None:
    engine = RuleEngine(RuleConfig(price_move_step_percent=50, fast_move_percent=50))
    early = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)  # 09:30 IST
    rules(engine, tick(100.0, high=101, low=99, at=early))
    assert only(engine, tick(101.5, 10, high=101.5, low=99, at=early), "DAY") == []
    rules(engine, tick(101.0, high=101.5, low=99))  # 10:00 IST
    hits = [h for h in engine.evaluate(tick(101.6, 5, high=101.6, low=99)) if h.direction]
    (up,) = [h for h in hits if h.rule_id == "DAY_RANGE_BREAK"]
    assert up.direction == "up" and up.value == 0 and "new session high at ₹101.60" in up.reason
    assert only(engine, tick(101.7, 10, high=101.7, low=99), "DAY") == []  # cooldown
    assert only(engine, tick(98.0, 20, high=101.7, low=98), "DAY") == ["DAY_RANGE_BREAK:down"]
    assert only(engine, tick(102.0, 920, high=102, low=98), "DAY") == ["DAY_RANGE_BREAK:up"]


def test_wide_spread_in_bps_with_cooldown() -> None:
    engine = RuleEngine(RuleConfig(price_move_step_percent=50, fast_move_percent=50))
    assert only(engine, tick(100.0, bid=99.8, ask=100.2), "WIDE") == []  # 40 bps
    (hit,) = [
        h
        for h in engine.evaluate(tick(100.0, 1, bid=99.5, ask=100.5))
        if h.rule_id == "WIDE_SPREAD"
    ]
    assert hit.value == 100.0 and hit.unit == "bps" and hit.direction is None
    assert only(engine, tick(100.0, 2, bid=99.5, ask=100.5), "WIDE") == []  # cooldown
    assert only(engine, tick(100.0, 700, bid=99.5, ask=100.5), "WIDE") == ["WIDE_SPREAD:None"]
    assert only(engine, tick(100.0, 1400, bid=None, ask=100.5), "WIDE") == []  # no depth
    assert only(engine, tick(100.0, 1401, bid=100.6, ask=100.5), "WIDE") == []  # crossed
