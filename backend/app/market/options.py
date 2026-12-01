"""Index options for the owner's advisory agent pipeline (contract 0.17.0,
"Agent pipeline"): the NFO option chain and the at-the-money window the
Market Scanner watches.

Pure functions over the broker's instrument list; nothing here touches the
network, an order or stored data. The chain lives in memory only."""

from __future__ import annotations

import csv
import io
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

OptionType = Literal["CE", "PE"]
OPTION_ID_PATTERN = r"^NFO:[A-Z0-9]+$"
_OPTION_ID = re.compile(OPTION_ID_PATTERN)

# Underlying index id -> the NFO option `name` Zerodha lists it under.
OPTION_UNDERLYINGS: dict[str, str] = {
    "NSE:NIFTY50": "NIFTY",
    "NSE:BANKNIFTY": "BANKNIFTY",
    "NSE:FINNIFTY": "FINNIFTY",
}
KITE_CONNECTION_LIMIT = 3000


@dataclass(frozen=True, slots=True)
class OptionContract:
    instrument_id: str  # NFO:<tradingsymbol>
    token: int
    name: str  # the underlying's option name, for example NIFTY
    expiry: date
    strike: float
    option_type: OptionType


@dataclass(frozen=True, slots=True)
class UnderlyingWindow:
    """The contracts watched for one underlying: per expiry, the strikes from
    `strikes_each_side` below to the same number above the strike nearest
    the underlying's price, calls and puts."""

    atm_strike: float | None
    expiries: tuple[date, ...]
    contracts: tuple[OptionContract, ...]
    # Per expiry, the index of the nearest strike; a change means re-centre.
    centres: tuple[int, ...]


def universe_size(underlyings: int, expiries: int, strikes_each_side: int) -> int:
    """The largest configured universe, as the contract counts it."""
    return underlyings * expiries * (2 * strikes_each_side + 1) * 2


def parse_nfo_options(csv_text: str, names: Iterable[str]) -> list[OptionContract]:
    """Index options from the broker's NFO instrument CSV for the given
    underlying names. Rows that are malformed, or whose id would not match
    the contract's pattern, are dropped."""
    wanted = set(names)
    contracts: dict[str, OptionContract] = {}
    for row in csv.DictReader(io.StringIO(csv_text)):
        if row.get("exchange") != "NFO" or row.get("segment") != "NFO-OPT":
            continue
        name = (row.get("name") or "").strip()
        kind = row.get("instrument_type")
        if name not in wanted or kind not in ("CE", "PE"):
            continue
        instrument_id = f"NFO:{(row.get('tradingsymbol') or '').strip()}"
        if not _OPTION_ID.match(instrument_id) or instrument_id in contracts:
            continue
        try:
            strike = float(row["strike"])
            contract = OptionContract(
                instrument_id=instrument_id,
                token=int(row["instrument_token"]),
                name=name,
                expiry=date.fromisoformat(row["expiry"]),
                strike=strike,
                option_type="CE" if kind == "CE" else "PE",
            )
        except (KeyError, ValueError):
            continue
        if not math.isfinite(strike) or strike <= 0:
            continue
        contracts[instrument_id] = contract
    return sorted(contracts.values(), key=lambda c: c.instrument_id)


def _nearest(strikes: Sequence[float], price: float) -> int:
    """Index of the strike nearest `price`; the lower one on a tie."""
    best = 0
    for index, strike in enumerate(strikes):
        if abs(strike - price) < abs(strikes[best] - price):
            best = index
    return best


def select_window(
    chain: Sequence[OptionContract],
    price: float | None,
    *,
    today: date,
    expiries: int,
    strikes_each_side: int,
) -> UnderlyingWindow:
    """The watched window for one underlying's chain. Without a price yet,
    nothing is watched (the at-the-money strike is unknown)."""
    upcoming = sorted({c.expiry for c in chain if c.expiry >= today})[:expiries]
    if price is None or price <= 0 or not upcoming:
        return UnderlyingWindow(None, tuple(upcoming), (), ())
    by_expiry: Mapping[date, list[OptionContract]] = {
        expiry: [c for c in chain if c.expiry == expiry] for expiry in upcoming
    }
    chosen: list[OptionContract] = []
    centres: list[int] = []
    atm: float | None = None
    for expiry in upcoming:
        strikes = sorted({c.strike for c in by_expiry[expiry]})
        centre = _nearest(strikes, price)
        centres.append(centre)
        if atm is None:
            atm = strikes[centre]
        low = max(centre - strikes_each_side, 0)
        keep = set(strikes[low : centre + strikes_each_side + 1])
        # One contract per strike and side, so the universe never exceeds
        # the size the startup budget counted (the first id wins).
        seen: set[tuple[float, str]] = set()
        for c in sorted(by_expiry[expiry], key=lambda c: c.instrument_id):
            if c.strike in keep and (c.strike, c.option_type) not in seen:
                seen.add((c.strike, c.option_type))
                chosen.append(c)
    chosen.sort(key=lambda c: c.instrument_id)
    return UnderlyingWindow(atm, tuple(upcoming), tuple(chosen), tuple(centres))
