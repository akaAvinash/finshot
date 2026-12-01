"""Ranking the Market Scanner's options shortlist (contract 0.17.0). Pure:
per-contract state in, ranked items out. All windows use exchange time."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from app.market.options import OptionContract
from app.market.pipeline.schemas import ShortlistItem, ShortlistReason
from app.market.stream.ticks import IST, Tick, session_day

PART_CAP = 3.0


@dataclass(frozen=True)
class RankConfig:
    shortlist_size: int
    move_window_seconds: int
    fast_move_percent: float
    oi_step_percent: float
    price_move_step_percent: float
    max_spread_bps: float
    freshness_limit_seconds: int


@dataclass
class ContractState:
    """What the scanner remembers about one option contract today."""

    contract: OptionContract
    day: date | None = None
    latest: Tick | None = None
    samples: deque[tuple[datetime, float]] = field(default_factory=deque)
    oi_base: int | None = None
    oi_base_at: datetime | None = None

    def update(self, tick: Tick, window: timedelta) -> None:
        day = session_day(tick.exchange_time)
        if self.day != day:
            # A new session: the move window and the open-interest base restart.
            self.day, self.samples = day, deque()
            self.oi_base = self.oi_base_at = None
        self.latest = tick
        self.samples.append((tick.exchange_time, tick.price))
        while self.samples and self.samples[0][0] < tick.exchange_time - window:
            self.samples.popleft()
        if self.oi_base is None and tick.oi is not None:
            self.oi_base, self.oi_base_at = tick.oi, tick.exchange_time


def spread_bps(bid: float | None, ask: float | None) -> float | None:
    if bid is None or ask is None or bid <= 0 or ask <= 0:
        return None
    return max((ask - bid) / ((ask + bid) / 2) * 10_000, 0.0)


def _move_percent(state: ContractState) -> float:
    first = state.samples[0][1] if state.samples else None
    if first is None or first <= 0 or state.latest is None:
        return 0.0
    return (state.latest.price - first) / first * 100


def _oi_change_percent(state: ContractState) -> float | None:
    tick = state.latest
    if tick is None or tick.oi is None or not state.oi_base:
        return None
    return (tick.oi - state.oi_base) / state.oi_base * 100


def _age_ms(later: datetime, earlier: datetime) -> int:
    return max(int((later - earlier) / timedelta(milliseconds=1)), 0)


def rank(
    states: list[ContractState], config: RankConfig, *, produced_at: datetime
) -> list[ShortlistItem]:
    """The top `shortlist_size` contracts by score, best first; ties keep
    instrument id order. Stale, unpriced, too-wide and zero-score contracts
    are left out before ranking."""
    scored: list[tuple[float, str, ContractState, list[ShortlistReason], dict[str, float | None]]]
    scored = []
    freshness = timedelta(seconds=config.freshness_limit_seconds)
    for state in states:
        tick = state.latest
        if tick is None or tick.price <= 0 or produced_at - tick.exchange_time > freshness:
            continue
        spread = spread_bps(tick.best_bid, tick.best_ask)
        if spread is not None and spread > config.max_spread_bps:
            continue
        move = _move_percent(state)
        oi_change = _oi_change_percent(state)
        change = (
            (tick.price - tick.previous_close) / tick.previous_close * 100
            if tick.previous_close > 0
            else 0.0
        )
        parts: list[tuple[float, ShortlistReason]] = []
        move_part = min(abs(move) / config.fast_move_percent, PART_CAP)
        if move_part > 0:
            parts.append(
                (
                    move_part,
                    ShortlistReason(
                        code="FAST_MOVE",
                        text=f"Moved {move:+.2f}% in the last {config.move_window_seconds} s.",
                    ),
                )
            )
        oi_part = min(abs(oi_change) / config.oi_step_percent, PART_CAP) if oi_change else 0.0
        if oi_part > 0 and oi_change is not None and state.oi_base_at is not None:
            since = state.oi_base_at.astimezone(IST).strftime("%H:%M")
            parts.append(
                (
                    oi_part,
                    ShortlistReason(
                        code="OI_CHANGE",
                        text=f"Open interest {oi_change:+.1f}% since {since} IST.",
                    ),
                )
            )
        price_part = min(abs(change) / config.price_move_step_percent, PART_CAP)
        if price_part > 0:
            parts.append(
                (
                    price_part,
                    ShortlistReason(
                        code="PRICE_MOVE", text=f"{change:+.2f}% from the previous close."
                    ),
                )
            )
        score = sum(part for part, _ in parts)
        if score <= 0:
            continue
        numbers = {"move": move, "oi": oi_change, "change": change, "spread": spread}
        scored.append((score, tick.instrument_id, state, [r for _, r in parts], numbers))
    scored.sort(key=lambda row: (-row[0], row[1]))
    items: list[ShortlistItem] = []
    for position, (score, _, state, reasons, numbers) in enumerate(
        scored[: config.shortlist_size], start=1
    ):
        tick = state.latest
        if tick is None:  # pragma: no cover - filtered above
            continue
        contract = state.contract
        items.append(
            ShortlistItem(
                rank=position,
                instrument_id=contract.instrument_id,
                underlying=contract.name,
                expiry=contract.expiry,
                strike=contract.strike,
                option_type=contract.option_type,
                score=min(score, 3 * PART_CAP),
                reasons=reasons,
                last_price=tick.price,
                best_bid=tick.best_bid,
                best_ask=tick.best_ask,
                spread_bps=None if numbers["spread"] is None else round(numbers["spread"], 2),
                volume=tick.volume,
                oi=tick.oi,
                oi_change_percent=None if numbers["oi"] is None else round(numbers["oi"], 4),
                oi_base_at=state.oi_base_at if numbers["oi"] is not None else None,
                change_percent=round(numbers["change"] or 0.0, 4),
                move_percent=round(numbers["move"] or 0.0, 4),
                quote_timestamp=tick.exchange_time,
                data_age_ms=_age_ms(produced_at, tick.exchange_time),
            )
        )
    return items
