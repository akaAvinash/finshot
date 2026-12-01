"""Index options for the agent pipeline (contract 0.17.0): the NFO chain parser
and the at-the-money window."""

from __future__ import annotations

from datetime import date

from app.market.options import (
    OptionContract,
    parse_nfo_options,
    select_window,
    universe_size,
)

HEADER = (
    "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,"
    "tick_size,lot_size,instrument_type,segment,exchange\n"
)


def row(token: int, symbol: str, name: str, expiry: str, strike: str, kind: str) -> str:
    segment = "NFO-OPT" if kind in ("CE", "PE") else "NFO-FUT"
    return f"{token},1,{symbol},{name},0,{expiry},{strike},0.05,75,{kind},{segment},NFO\n"


def test_parse_keeps_only_the_named_index_options() -> None:
    text = HEADER + "".join(
        [
            row(1, "NIFTY25DEC24500CE", "NIFTY", "2025-12-30", "24500", "CE"),
            row(2, "NIFTY25DEC24500PE", "NIFTY", "2025-12-30", "24500", "PE"),
            row(3, "NIFTY25DECFUT", "NIFTY", "2025-12-30", "0", "FUT"),
            row(4, "SBIN25DEC800CE", "SBIN", "2025-12-30", "800", "CE"),
            row(5, "NIFTY 25DEC", "NIFTY", "2025-12-30", "24500", "CE"),  # bad id
            row(6, "NIFTY25DEC0CE", "NIFTY", "2025-12-30", "0", "CE"),  # no strike
            row(7, "NIFTY25DEC24600CE", "NIFTY", "not-a-date", "24600", "CE"),
            row(1, "NIFTY25DEC24500CE", "NIFTY", "2025-12-30", "24500", "CE"),  # repeat
        ]
    )
    contracts = parse_nfo_options(text, {"NIFTY"})
    assert [c.instrument_id for c in contracts] == [
        "NFO:NIFTY25DEC24500CE",
        "NFO:NIFTY25DEC24500PE",
    ]
    assert contracts[0] == OptionContract(
        "NFO:NIFTY25DEC24500CE", 1, "NIFTY", date(2025, 12, 30), 24500.0, "CE"
    )


def chain(expiries: list[date], strikes: list[int]) -> list[OptionContract]:
    out: list[OptionContract] = []
    for expiry in expiries:
        for strike in strikes:
            for kind in ("CE", "PE"):
                out.append(
                    OptionContract(
                        f"NFO:NIFTY{expiry:%y%m%d}{strike}{kind}",
                        strike,
                        "NIFTY",
                        expiry,
                        float(strike),
                        "CE" if kind == "CE" else "PE",
                    )
                )
    return out


TODAY = date(2026, 12, 1)
EXPIRIES = [date(2026, 11, 24), date(2026, 12, 1), date(2026, 12, 8), date(2026, 12, 15)]
STRIKES = list(range(24000, 25050, 50))  # 24000 .. 25000


def test_window_takes_the_nearest_expiries_and_strikes_each_side() -> None:
    window = select_window(
        chain(EXPIRIES, STRIKES), 24512.0, today=TODAY, expiries=2, strikes_each_side=2
    )
    assert window.expiries == (date(2026, 12, 1), date(2026, 12, 8))  # past expiry dropped
    assert window.atm_strike == 24500
    strikes = sorted({c.strike for c in window.contracts})
    assert strikes == [24400, 24450, 24500, 24550, 24600]
    assert len(window.contracts) == 2 * 5 * 2


def test_window_ties_pick_the_lower_strike_and_clamp_at_the_edge() -> None:
    tie = select_window(
        chain(EXPIRIES, STRIKES), 24525.0, today=TODAY, expiries=1, strikes_each_side=1
    )
    assert tie.atm_strike == 24500
    edge = select_window(
        chain(EXPIRIES, STRIKES), 23000.0, today=TODAY, expiries=1, strikes_each_side=3
    )
    assert sorted({c.strike for c in edge.contracts}) == [24000, 24050, 24100, 24150]


def test_window_recentres_only_when_another_strike_is_nearest() -> None:
    contracts = chain(EXPIRIES, STRIKES)
    first = select_window(contracts, 24510.0, today=TODAY, expiries=2, strikes_each_side=2)
    same = select_window(contracts, 24520.0, today=TODAY, expiries=2, strikes_each_side=2)
    moved = select_window(contracts, 24530.0, today=TODAY, expiries=2, strikes_each_side=2)
    assert first.centres == same.centres
    assert moved.centres != first.centres and moved.atm_strike == 24550


def test_without_a_price_nothing_is_watched() -> None:
    window = select_window(
        chain(EXPIRIES, STRIKES), None, today=TODAY, expiries=2, strikes_each_side=2
    )
    assert window.contracts == () and window.atm_strike is None
    assert len(window.expiries) == 2


def test_universe_size_counts_calls_and_puts() -> None:
    assert universe_size(3, 2, 10) == 252
    assert universe_size(5, 4, 50) == 4040


def test_parse_drops_non_finite_strikes() -> None:
    text = HEADER + "".join(
        [
            row(1, "NIFTY25DECNANCE", "NIFTY", "2025-12-30", "nan", "CE"),
            row(2, "NIFTY25DECINFCE", "NIFTY", "2025-12-30", "inf", "CE"),
            row(3, "NIFTY25DEC24500CE", "NIFTY", "2025-12-30", "24500", "CE"),
        ]
    )
    assert [c.instrument_id for c in parse_nfo_options(text, {"NIFTY"})] == [
        "NFO:NIFTY25DEC24500CE"
    ]


def test_window_keeps_one_contract_per_strike_and_side() -> None:
    contracts = chain([date(2026, 12, 8)], [24450, 24500, 24550])
    twin = OptionContract("NFO:NIFTYX24500CE", 99, "NIFTY", date(2026, 12, 8), 24500.0, "CE")
    window = select_window(
        [*contracts, twin], 24500.0, today=TODAY, expiries=1, strikes_each_side=1
    )
    assert len(window.contracts) == 3 * 2
    calls = [c for c in window.contracts if c.strike == 24500 and c.option_type == "CE"]
    assert len(calls) == 1
