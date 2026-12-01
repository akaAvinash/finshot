"""The scanner's quote rules: pure and deterministic, no I/O.

`RuleEngine.evaluate` takes one fresh, in-session tick and returns the rules
it fired. Every time it compares (windows, cooldowns, the 09:45 range-break
start, the session day) is the tick's exchange time, so a replay of the
same ticks fires the same signals. Advisory only: a hit describes what was
observed and never what to trade."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from app.market.stream.ticks import IST, Tick, quote_from_tick, session_day

RANGE_BREAK_FROM_IST = timedelta(hours=9, minutes=45)


@dataclass(frozen=True)
class RuleConfig:
    price_move_step_percent: float = 2.0
    fast_move_percent: float = 1.0
    fast_move_window_seconds: int = 60
    fast_move_cooldown_seconds: int = 300
    range_break_cooldown_seconds: int = 900
    spread_bps: float = 50.0
    spread_cooldown_seconds: int = 600


@dataclass(frozen=True)
class Hit:
    rule_id: str
    direction: str | None
    severity: str
    reason: str
    value: float
    threshold: float
    unit: str
    window_seconds: int | None = None


@dataclass
class _State:
    day: date
    up_level: int = 0
    down_level: int = 0
    last_high: float | None = None
    last_low: float | None = None
    window: deque[tuple[datetime, float]] = field(default_factory=deque)
    quiet_until: dict[tuple[str, str | None], datetime] = field(default_factory=dict)


def _symbol(instrument_id: str) -> str:
    return instrument_id.split(":", 1)[-1]


def _rs(value: float) -> str:
    return f"₹{value:,.2f}"


class RuleEngine:
    def __init__(self, config: RuleConfig) -> None:
        self.config = config
        self._states: dict[str, _State] = {}

    def evaluate(self, tick: Tick) -> list[Hit]:
        now = tick.exchange_time
        day = session_day(now)
        state = self._states.get(tick.instrument_id)
        first = state is None or state.day != day
        if state is None or first:
            state = _State(day=day)
            self._states[tick.instrument_id] = state
        hits: list[Hit] = []
        price_hit = self._price_move(tick, state, arm_only=first)
        if price_hit is not None:
            hits.append(price_hit)
        hits.extend(self._fast_move(tick, state))
        hits.extend(self._range_break(tick, state))
        spread = self._wide_spread(tick, state)
        if spread is not None:
            hits.append(spread)
        return hits

    # ------------------------------------------------------------------ rules

    def _price_move(self, tick: Tick, state: _State, *, arm_only: bool) -> Hit | None:
        step = self.config.price_move_step_percent
        quote = quote_from_tick(tick)
        percent = quote.change_percent
        level = math.floor(abs(percent) / step + 1e-9)
        if arm_only:
            if percent > 0:
                state.up_level = level
            elif percent < 0:
                state.down_level = level
            return None
        if percent > 0 and level > state.up_level:
            state.up_level = level
            direction, word = "up", "up"
        elif percent < 0 and level > state.down_level:
            state.down_level = level
            direction, word = "down", "down"
        else:
            return None
        threshold = round(level * step, 4)
        sign = "+" if direction == "up" else "-"
        return Hit(
            rule_id="PRICE_MOVE",
            direction=direction,
            severity="warning" if level >= 2 else "info",
            reason=(
                f"{_symbol(tick.instrument_id)} is {word} {abs(percent):.2f}% from the previous"
                f" close ({_rs(tick.previous_close)} to {_rs(tick.price)}), reaching the"
                f" {sign}{threshold:g}% level."
            ),
            value=percent,
            threshold=threshold,
            unit="percent",
        )

    def _quiet(self, state: _State, key: tuple[str, str | None], now: datetime) -> bool:
        until = state.quiet_until.get(key)
        return until is not None and now < until

    def _fast_move(self, tick: Tick, state: _State) -> list[Hit]:
        cfg = self.config
        now = tick.exchange_time
        horizon = now - timedelta(seconds=cfg.fast_move_window_seconds)
        while state.window and state.window[0][0] < horizon:
            state.window.popleft()
        hits: list[Hit] = []
        if state.window:
            low = min(price for _, price in state.window)
            high = max(price for _, price in state.window)
            rise = (tick.price - low) / low * 100 if low > 0 else 0.0
            fall = (high - tick.price) / high * 100 if high > 0 else 0.0
            for direction, move, base in (("up", rise, low), ("down", fall, high)):
                key = ("FAST_MOVE", direction)
                if move + 1e-9 < cfg.fast_move_percent or self._quiet(state, key, now):
                    continue
                state.quiet_until[key] = now + timedelta(seconds=cfg.fast_move_cooldown_seconds)
                signed = round(move if direction == "up" else -move, 2)
                hits.append(
                    Hit(
                        rule_id="FAST_MOVE",
                        direction=direction,
                        severity="info",
                        reason=(
                            f"{_symbol(tick.instrument_id)} moved {direction} {move:.2f}% within"
                            f" {cfg.fast_move_window_seconds} s ({_rs(base)} to"
                            f" {_rs(tick.price)})."
                        ),
                        value=signed,
                        threshold=cfg.fast_move_percent,
                        unit="percent",
                        window_seconds=cfg.fast_move_window_seconds,
                    )
                )
        state.window.append((now, tick.price))
        return hits

    def _range_break(self, tick: Tick, state: _State) -> list[Hit]:
        quote = quote_from_tick(tick)
        now = tick.exchange_time
        local = now.astimezone(IST)
        since_midnight = local - local.replace(hour=0, minute=0, second=0, microsecond=0)
        hits: list[Hit] = []
        if since_midnight >= RANGE_BREAK_FROM_IST:
            checks = (
                ("up", state.last_high, quote.high, "high", quote.high > (state.last_high or 0)),
                (
                    "down",
                    state.last_low,
                    quote.low,
                    "low",
                    state.last_low is not None and quote.low < state.last_low,
                ),
            )
            for direction, before, after, word, broke in checks:
                key = ("DAY_RANGE_BREAK", direction)
                if before is None or not broke or self._quiet(state, key, now):
                    continue
                state.quiet_until[key] = now + timedelta(
                    seconds=self.config.range_break_cooldown_seconds
                )
                hits.append(
                    Hit(
                        rule_id="DAY_RANGE_BREAK",
                        direction=direction,
                        severity="info",
                        reason=(
                            f"{_symbol(tick.instrument_id)} made a new session {word} at"
                            f" {_rs(after)} (previous {word} {_rs(before)})."
                        ),
                        value=0.0,
                        threshold=0.0,
                        unit="percent",
                    )
                )
        state.last_high = quote.high
        state.last_low = quote.low
        return hits

    def _wide_spread(self, tick: Tick, state: _State) -> Hit | None:
        bid, ask = tick.best_bid, tick.best_ask
        if bid is None or ask is None or bid <= 0 or ask <= bid:
            return None
        bps = (ask - bid) / ((ask + bid) / 2) * 10_000
        key = ("WIDE_SPREAD", None)
        now = tick.exchange_time
        if bps + 1e-9 < self.config.spread_bps or self._quiet(state, key, now):
            return None
        state.quiet_until[key] = now + timedelta(seconds=self.config.spread_cooldown_seconds)
        return Hit(
            rule_id="WIDE_SPREAD",
            direction=None,
            severity="info",
            reason=(
                f"{_symbol(tick.instrument_id)} bid/ask spread is {bps:.1f} bps"
                f" (bid {_rs(bid)}, ask {_rs(ask)})."
            ),
            value=round(bps, 1),
            threshold=self.config.spread_bps,
            unit="bps",
        )
