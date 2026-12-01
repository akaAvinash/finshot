"""Upstream tick sources: the protocol the hub drives, and the mock feed.

A source has one long-lived `run` loop that keeps an upstream connection
subscribed to the hub's wanted instruments and hands every tick to `emit`.
`run` returns or raises when the connection ends; the hub reconnects with
backoff. `history` returns recent candles for a snapshot."""

from __future__ import annotations

import asyncio
import math
import random
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
from typing import Protocol

from app.market.demo import _LISTINGS, _Listing
from app.market.options import OPTION_UNDERLYINGS, OptionContract
from app.market.schemas import MarketCandle, Timeframe
from app.market.stream.ticks import (
    INTERVAL_MINUTES,
    IST,
    SESSION_MINUTES,
    Tick,
    bucket_start,
    session_day,
    session_open,
)

Clock = Callable[[], datetime]

# How many sessions of history a snapshot carries, per timeframe. The same
# depth as the demo candles route.
HISTORY_SESSIONS: dict[Timeframe, int] = {
    "1m": 1,
    "5m": 1,
    "15m": 3,
    "30m": 5,
    "1h": 9,
    "1D": 38,
}


class SourceUnavailableError(Exception):
    """The upstream cannot serve data right now (auth, network, limits)."""


class BrokerAuthError(SourceUnavailableError):
    """The broker refused, or there is no, market data authorization (for
    Kite, the daily access token is missing, ended or revoked). It lasts
    until the owner reconnects the broker, unlike a passing outage."""


class Subscriptions:
    """The instruments the hub wants. A source watches `changed` to add or
    drop instruments on a live connection."""

    def __init__(self) -> None:
        self.ids: set[str] = set()
        self.changed = asyncio.Event()

    def set(self, ids: set[str]) -> None:
        if ids != self.ids:
            self.ids = set(ids)
            self.changed.set()


class TickSource(Protocol):
    always_open: bool
    """True for a feed that ticks around the clock (the mock), so the hub
    never reports the market `closed` for it."""

    def instrument_ids(self) -> frozenset[str]:
        """The catalog instruments this source can stream."""
        ...

    async def has_instrument(self, instrument_id: str) -> bool:
        """Whether this source can stream `instrument_id`. May load the
        broker's catalog; raises SourceUnavailableError when it cannot."""
        ...

    async def option_chain(self, names: frozenset[str]) -> list[OptionContract]:
        """The NFO index options of the named underlyings (for example
        NIFTY); their ids become subscribable. Raises SourceUnavailableError
        when the broker's list cannot be read."""
        ...

    async def history(self, instrument_id: str, timeframe: Timeframe) -> list[MarketCandle]:
        """Recent candles, oldest first, ending with the current bar."""
        ...

    async def run(
        self,
        wanted: Subscriptions,
        emit: Callable[[Tick], None],
        heartbeat: Callable[[], None],
    ) -> None:
        """Stream until the connection ends. Call `heartbeat` on every upstream
        message, so the hub can tell a quiet feed from a dead one."""
        ...


def _round_tick(price: float, tick_size: float = 0.05) -> float:
    return round(round(price / tick_size) * tick_size, 2)


class MockTickSource:
    """MOCK prices, not real ones. A random walk from the demo catalog's last
    closes, ticking for every subscribed instrument around the clock. It
    exists so the stream and the chart can be built and tested without
    broker credentials. Refused in production by the settings."""

    always_open = True

    def __init__(self, clock: Clock, tick_seconds: float = 1.0, seed: int | None = None) -> None:
        self._clock = clock
        self._tick_seconds = tick_seconds
        self._random = random.Random(seed)  # noqa: S311 - mock prices, not security
        self._listings: dict[str, _Listing] = {listing.id: listing for listing in _LISTINGS}
        self._state: dict[str, Tick] = {}
        self._options: dict[str, OptionContract] = {}

    def instrument_ids(self) -> frozenset[str]:
        return frozenset(self._listings)

    async def has_instrument(self, instrument_id: str) -> bool:
        return instrument_id in self._listings

    async def option_chain(self, names: frozenset[str]) -> list[OptionContract]:
        """MOCK contracts: three weekly Tuesday expiries and 40 strikes either
        side of each underlying's demo close."""
        today = session_day(self._clock())
        first = today + timedelta(days=(1 - today.weekday()) % 7)
        tuesdays = [first + timedelta(days=7 * week) for week in range(3)]
        chain: list[OptionContract] = []
        for underlying, name in OPTION_UNDERLYINGS.items():
            listing = self._listings.get(underlying)
            if name not in names or listing is None:
                continue
            step = _MOCK_STRIKE_STEPS.get(name, 50)
            centre = round(listing.close / step) * step
            for expiry in tuesdays:
                for offset in range(-40, 41):
                    strike = centre + offset * step
                    for kind in ("CE", "PE"):
                        contract = OptionContract(
                            instrument_id=f"NFO:{_mock_symbol(name, expiry, strike, kind)}",
                            token=0,
                            name=name,
                            expiry=expiry,
                            strike=float(strike),
                            option_type="CE" if kind == "CE" else "PE",
                        )
                        chain.append(contract)
                        self._options[contract.instrument_id] = contract
        return chain

    def _current(self, instrument_id: str) -> Tick:
        tick = self._state.get(instrument_id)
        if tick is None and instrument_id in self._options:
            tick = self._first_option_tick(self._options[instrument_id])
            self._state[instrument_id] = tick
        if tick is None:
            listing = self._listings[instrument_id]
            price = listing.close
            tick = Tick(
                instrument_id=instrument_id,
                price=price,
                open=listing.previous_close,
                high=max(price, listing.previous_close),
                low=min(price, listing.previous_close),
                previous_close=listing.previous_close,
                volume=listing.volume,
                exchange_time=self._clock(),
            )
            self._state[instrument_id] = tick
        return tick

    def _first_option_tick(self, contract: OptionContract) -> Tick:
        underlying = next(u for u, n in OPTION_UNDERLYINGS.items() if n == contract.name)
        spot = self._current(underlying).price
        distance = spot - contract.strike
        if contract.option_type == "PE":
            distance = -distance
        time_value = spot * 0.004 * math.exp(-((distance / (spot * 0.02)) ** 2)) + 1.0
        price = max(_round_tick(max(distance, 0.0) + time_value), 0.05)
        return Tick(
            instrument_id=contract.instrument_id,
            price=price,
            open=price,
            high=price,
            low=price,
            previous_close=price,
            volume=0,
            exchange_time=self._clock(),
            oi=self._random.randint(50, 2_000) * 75,
        )

    def _step(self, instrument_id: str) -> Tick:
        last = self._current(instrument_id)
        if instrument_id in self._options:
            return self._step_option(last)
        listing = self._listings[instrument_id]
        size = 0.01 if listing.is_index else 0.05
        price = max(_round_tick(last.price * (1 + self._random.gauss(0, 0.0004)), size), size)
        volume = None if last.volume is None else last.volume + self._random.randint(0, 2_000)
        # A one-tick book around the price for stocks; indices have no depth.
        bid = None if listing.is_index else max(_round_tick(price - size, size), size)
        tick = Tick(
            instrument_id=instrument_id,
            price=price,
            open=last.open,
            high=max(last.high, price),
            low=min(last.low, price),
            previous_close=last.previous_close,
            volume=volume,
            exchange_time=self._clock(),
            best_bid=bid,
            best_ask=None if listing.is_index else _round_tick(price + size, size),
        )
        self._state[instrument_id] = tick
        return tick

    def _step_option(self, last: Tick) -> Tick:
        price = max(_round_tick(last.price * (1 + self._random.gauss(0, 0.002))), 0.05)
        oi = max((last.oi or 0) + self._random.randint(-4, 6) * 75, 0)
        tick = Tick(
            instrument_id=last.instrument_id,
            price=price,
            open=last.open,
            high=max(last.high, price),
            low=min(last.low, price),
            previous_close=last.previous_close,
            volume=(last.volume or 0) + self._random.randint(0, 20) * 75,
            exchange_time=self._clock(),
            best_bid=max(_round_tick(price - 0.05), 0.05),
            best_ask=_round_tick(price + 0.05),
            oi=oi,
        )
        self._state[last.instrument_id] = tick
        return tick

    async def history(self, instrument_id: str, timeframe: Timeframe) -> list[MarketCandle]:
        """Synthetic bars that end at the current bar with the current price.
        Walks backwards from the latest price, so a chart joins its live
        updates without a jump."""
        if instrument_id not in self._listings:
            raise SourceUnavailableError("unknown instrument")
        latest = self._current(instrument_id)
        now = self._clock()
        rng = random.Random(f"{instrument_id}:{timeframe}")  # noqa: S311 - mock data
        starts = _bar_starts(now, timeframe)
        candles: list[MarketCandle] = []
        close = latest.price
        index_like = latest.volume is None
        for start in reversed(starts):
            move = rng.gauss(0, 0.0015 * math.sqrt(INTERVAL_MINUTES[timeframe]))
            opening = max(_round_tick(close / (1 + move)), 0.05)
            wick = abs(rng.gauss(0, 0.0006)) * close
            candles.append(
                MarketCandle(
                    time=start,
                    open=opening,
                    high=_round_tick(max(opening, close) + wick),
                    low=max(_round_tick(min(opening, close) - wick), 0.0),
                    close=close,
                    volume=None if index_like else rng.randint(1_000, 50_000),
                )
            )
            close = opening
        candles.reverse()
        return candles

    async def run(
        self,
        wanted: Subscriptions,
        emit: Callable[[Tick], None],
        heartbeat: Callable[[], None],
    ) -> None:
        while True:
            heartbeat()
            known = self._listings.keys() | self._options.keys()
            for instrument_id in sorted(wanted.ids & known):
                emit(self._step(instrument_id))
            await asyncio.sleep(self._tick_seconds)


_MOCK_STRIKE_STEPS = {"NIFTY": 50, "BANKNIFTY": 100, "FINNIFTY": 50}
_MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")


def _mock_symbol(name: str, expiry: date, strike: int, kind: str) -> str:
    return f"{name}{expiry:%y}{_MONTHS[expiry.month - 1]}{expiry:%d}{strike}{kind}"


def _bar_starts(now: datetime, timeframe: Timeframe) -> Sequence[datetime]:
    """Bar opening instants for the last HISTORY_SESSIONS weekday sessions,
    oldest first, ending with the bar that contains `now` (or the last bar
    of the latest session when `now` is outside it)."""
    current = bucket_start(now, timeframe)
    sessions: list[datetime] = []
    cursor = session_open(session_day(current))
    while len(sessions) < HISTORY_SESSIONS[timeframe]:
        if cursor.astimezone(IST).weekday() < 5:
            sessions.append(cursor)
        cursor -= timedelta(days=1)
    sessions.reverse()
    if timeframe == "1D":
        return sessions
    interval = INTERVAL_MINUTES[timeframe]
    starts: list[datetime] = []
    for opens in sessions:
        for minute in range(0, SESSION_MINUTES, interval):
            start = opens + timedelta(minutes=minute)
            if start > current:
                break
            starts.append(start)
    return starts
