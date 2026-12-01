"""Owner-only live market reads: batched quotes and instrument search
(contract 0.15.0, getOwnerMarketQuotes and searchOwnerInstruments).

Read-only. The instrument catalog comes from the broker's daily instrument
list and lives in memory only (never stored). Quotes are never stored either.
Every function here is pure, so it can be tested without a network."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from pydantic import ValidationError

from app.market.schemas import (
    INSTRUMENT_ID_PATTERN,
    Instrument,
    MarketSession,
    OwnerQuote,
    OwnerQuotes,
)
from app.market.search import search_instruments
from app.market.stream.ticks import (
    IST,
    PREOPEN_IST,
    SESSION_CLOSE_IST,
    SESSION_OPEN_IST,
    Tick,
    quote_from_tick,
)

_ID = re.compile(INSTRUMENT_ID_PATTERN)
_ID_STRIP = re.compile(r"[^A-Z0-9_.&-]")

MAX_QUOTE_IDS = 100
MAX_SEARCH_RESULTS = 50


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    instrument: Instrument
    kite_symbol: str
    token: int


@runtime_checkable
class OwnerMarketSource(Protocol):
    """What the owner routes need from the market source."""

    async def search_instruments(self, query: str, limit: int) -> tuple[list[Instrument], bool]: ...

    async def owner_quotes(self, instrument_ids: Sequence[str]) -> OwnerQuotes: ...


def build_catalog(
    csv_text: str, canonical_ids: Mapping[str, str] | None = None
) -> list[CatalogEntry]:
    """NSE equities and indices from the broker's instrument CSV, sorted by
    symbol. `canonical_ids` maps a trading symbol to the id the app already
    uses for it (for example "NIFTY BANK" to NSE:BANKNIFTY). Other ids are
    `NSE:` plus the symbol; rows whose id would not match the contract's
    pattern, or that repeat an id, are dropped."""
    canonical = canonical_ids or {}
    entries: dict[str, CatalogEntry] = {}
    for row in csv.DictReader(io.StringIO(csv_text)):
        if row.get("exchange") != "NSE":
            continue
        symbol = (row.get("tradingsymbol") or "").strip()
        segment = row.get("segment")
        if not symbol:
            continue
        if segment == "INDICES":
            kind = "index"
        elif segment == "NSE" and row.get("instrument_type") == "EQ":
            kind = "equity"
        else:
            continue
        # Index names hold spaces ("NIFTY 50"), so their id drops them. An
        # equity's id is its trading symbol exactly, or the row is skipped.
        instrument_id = canonical.get(symbol) or (
            f"NSE:{_ID_STRIP.sub('', symbol.upper())}" if kind == "index" else f"NSE:{symbol}"
        )
        if not _ID.match(instrument_id) or instrument_id in entries:
            continue
        try:
            token = int(row["instrument_token"])
            instrument = Instrument(
                id=instrument_id,
                symbol=symbol,
                name=(row.get("name") or "").strip() or symbol,
                kind=kind,
            )
        except (KeyError, ValueError, ValidationError):
            continue
        entries[instrument_id] = CatalogEntry(instrument, symbol, token)
    return sorted(entries.values(), key=lambda entry: entry.instrument.symbol)


def search_catalog(
    catalog: Sequence[CatalogEntry], query: str, limit: int
) -> tuple[list[Instrument], bool]:
    """Ranked matches (same rules as the public search) capped at `limit`.
    The second value is true when more matched than were returned."""
    limit = max(1, min(limit, MAX_SEARCH_RESULTS))
    matches = search_instruments([entry.instrument for entry in catalog], query)
    return matches[:limit], len(matches) > limit


def exchange_time(row: Mapping[str, Any]) -> datetime | None:
    """The quote's exchange timestamp in UTC (the broker sends IST), or None
    when the row has no usable one. Server time never stands in for it."""
    for key in ("timestamp", "last_trade_time"):
        value = row.get(key)
        if not isinstance(value, str):
            continue
        try:
            return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST).astimezone(UTC)
        except ValueError:
            continue
    return None


def _best_depth_price(row: Mapping[str, Any], side: str) -> float | None:
    """The top-of-book price on one side of the broker's depth, or None when the row
    carries none or it is not a usable positive number."""
    try:
        price = float(row["depth"][side][0]["price"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    return price if price > 0 and price == price and price != float("inf") else None


def quote_from_row(entry: CatalogEntry, row: Mapping[str, Any]) -> OwnerQuote | None:
    """One broker quote to the contract's OwnerQuote. A row without a usable
    price (no trade yet) or exchange timestamp, or one that fails the quote
    invariants, gives None."""
    try:
        ohlc = row["ohlc"]
        price = float(row["last_price"])
        previous_close = float(ohlc["close"])
        if price <= 0 or previous_close <= 0:
            return None
        is_index = entry.instrument.kind == "index"
        stamp = exchange_time(row)
        if stamp is None:
            return None
        tick = Tick(
            instrument_id=entry.instrument.id,
            price=price,
            open=float(ohlc["open"]),
            high=float(ohlc["high"]),
            low=float(ohlc["low"]),
            previous_close=previous_close,
            volume=None if is_index else int(row.get("volume") or 0),
            exchange_time=stamp,
        )
        quote = quote_from_tick(tick)
        return OwnerQuote(
            **quote.model_dump(),
            as_of=stamp,
            best_bid=_best_depth_price(row, "buy"),
            best_ask=_best_depth_price(row, "sell"),
        )
    except (KeyError, TypeError, ValueError, ValidationError):
        return None


def current_session(now: datetime) -> MarketSession:
    """The NSE session around `now`: today's while it is a weekday before the
    close, otherwise the next weekday's. Exchange holidays are not known."""
    local = now.astimezone(IST)
    day: date = local.date()
    since_midnight = local - local.replace(hour=0, minute=0, second=0, microsecond=0)
    weekday = local.weekday() < 5
    if weekday and PREOPEN_IST <= since_midnight < SESSION_OPEN_IST:
        status = "preopen"
    elif weekday and SESSION_OPEN_IST <= since_midnight < SESSION_CLOSE_IST:
        status = "open"
    else:
        status = "closed"
    if not weekday or since_midnight >= SESSION_CLOSE_IST:
        day += timedelta(days=1)
        while day.weekday() >= 5:
            day += timedelta(days=1)
    midnight = datetime(day.year, day.month, day.day, tzinfo=IST)
    return MarketSession(
        status=status,
        opens_at=(midnight + SESSION_OPEN_IST).astimezone(UTC),
        closes_at=(midnight + SESSION_CLOSE_IST).astimezone(UTC),
    )
