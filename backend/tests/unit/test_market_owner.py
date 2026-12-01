from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.market.owner import (
    build_catalog,
    current_session,
    exchange_time,
    quote_from_row,
    search_catalog,
)
from app.market.stream.kite import _CANONICAL_IDS, KiteTickSource, RawTick
from app.market.stream.source import SourceUnavailableError

HEADER = (
    "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,"
    "tick_size,lot_size,instrument_type,segment,exchange"
)
ROWS = [
    "738561,2885,RELIANCE,RELIANCE INDUSTRIES,0,,0,0.05,1,EQ,NSE,NSE",
    "408065,1594,INFY,INFOSYS,0,,0,0.05,1,EQ,NSE,NSE",
    "341249,1333,HDFCBANK,HDFC BANK,0,,0,0.05,1,EQ,NSE,NSE",
    "2713345,10599,M&M,MAHINDRA & MAHINDRA,0,,0,0.05,1,EQ,NSE,NSE",
    "5633,22,BAJAJ-AUTO,BAJAJ AUTO,0,,0,0.05,1,EQ,NSE,NSE",
    "100,1,RELIANCE-BE,RELIANCE BE SERIES,0,,0,0.05,1,EQ,NSE,NSE",
    "256265,1001,NIFTY 50,NIFTY 50,0,,0,0,0,EQ,INDICES,NSE",
    "259849,1015,NIFTY IT,NIFTY IT,0,,0,0,0,EQ,INDICES,NSE",
    "260105,1016,NIFTY BANK,NIFTY BANK,0,,0,0,0,EQ,INDICES,NSE",
    "999,9,RELIANCE24DECFUT,RELIANCE,0,2026-12-31,0,0.05,500,FUT,NFO-FUT,NFO",
    "888,8,GOLDBEES,GOLD ETF,0,,0,0.01,1,EQ,BSE,BSE",
    "777,7,BAD SYMBOL#,BAD,0,,0,0.05,1,EQ,NSE,NSE",
]
CSV_TEXT = "\n".join([HEADER, *ROWS])
NOW = datetime(2026, 11, 27, 6, 0, tzinfo=UTC)  # 11:30 IST on a Friday


def quote_row(price: float = 1382.6, volume: int = 1000) -> dict[str, Any]:
    return {
        "last_price": price,
        "volume": volume,
        "timestamp": "2026-11-27 11:29:58",
        "ohlc": {"open": 1370.0, "high": 1390.0, "low": 1365.0, "close": 1375.0},
        "depth": {
            "buy": [{"price": 1382.55, "quantity": 10, "orders": 2}],
            "sell": [{"price": 1382.65, "quantity": 12, "orders": 3}],
        },
    }


def test_catalog_keeps_nse_equities_and_indices_with_stable_ids() -> None:
    catalog = build_catalog(CSV_TEXT, _CANONICAL_IDS)
    ids = [entry.instrument.id for entry in catalog]
    assert ids == sorted(
        ids, key=lambda i: next(e.instrument.symbol for e in catalog if e.instrument.id == i)
    )
    assert "NSE:RELIANCE" in ids and "NSE:M&M" in ids and "NSE:BAJAJ-AUTO" in ids
    # An index keeps the id the app already uses; futures, BSE rows and ids
    # outside the contract's pattern are dropped.
    assert "NSE:BANKNIFTY" in ids and "NSE:NIFTY50" in ids
    assert not any(i for i in ids if "FUT" in i or "GOLDBEES" in i or "BAD" in i)
    kinds = {e.instrument.id: e.instrument.kind for e in catalog}
    assert kinds["NSE:NIFTY50"] == "index" and kinds["NSE:INFY"] == "equity"


def test_search_ranks_like_the_public_search_and_caps_the_result() -> None:
    catalog = build_catalog(CSV_TEXT, _CANONICAL_IDS)
    found, truncated = search_catalog(catalog, "reliance", 10)
    assert [i.id for i in found] == ["NSE:RELIANCE", "NSE:RELIANCE-BE"] and not truncated
    found, truncated = search_catalog(catalog, "reliance", 1)
    assert [i.id for i in found] == ["NSE:RELIANCE"] and truncated
    assert [i.id for i in search_catalog(catalog, "nifty 50", 5)[0]][:1] == ["NSE:NIFTY50"]
    assert search_catalog(catalog, "!!", 5) == ([], False)
    assert search_catalog(catalog, "zzzzzz", 5) == ([], False)


def test_quote_maps_prices_exchange_time_and_trend() -> None:
    catalog = {e.instrument.id: e for e in build_catalog(CSV_TEXT, _CANONICAL_IDS)}
    quote = quote_from_row(catalog["NSE:RELIANCE"], quote_row())
    assert quote is not None
    assert (quote.price, quote.previous_close, quote.change, quote.trend) == (
        1382.6,
        1375.0,
        7.6,
        "up",
    )
    assert quote.volume == 1000
    assert quote.as_of == datetime(2026, 11, 27, 5, 59, 58, tzinfo=UTC)
    index = quote_from_row(catalog["NSE:NIFTY50"], quote_row())
    assert index is not None and index.volume is None


def test_quote_carries_the_best_bid_and_ask_from_the_depth_when_there_is_one() -> None:
    catalog = {e.instrument.id: e for e in build_catalog(CSV_TEXT, _CANONICAL_IDS)}
    quote = quote_from_row(catalog["NSE:RELIANCE"], quote_row())
    assert quote is not None and (quote.best_bid, quote.best_ask) == (1382.55, 1382.65)
    empty = quote_row() | {"depth": {"buy": [], "sell": [{"price": 0}]}}
    bare = quote_from_row(catalog["NSE:RELIANCE"], empty)
    assert bare is not None and (bare.best_bid, bare.best_ask) == (None, None)
    missing = {k: v for k, v in quote_row().items() if k != "depth"}
    absent = quote_from_row(catalog["NSE:RELIANCE"], missing)
    assert absent is not None and absent.best_bid is None


@pytest.mark.parametrize(
    "row",
    [
        {},
        {"last_price": 0, "ohlc": {"open": 0, "high": 0, "low": 0, "close": 100}},
        {"last_price": "x", "ohlc": {"open": 1, "high": 1, "low": 1, "close": 1}},
        {"last_price": 10, "ohlc": {"open": 1, "high": 1, "low": 1, "close": 0}},
    ],
)
def test_unusable_rows_give_no_quote(row: dict[str, Any]) -> None:
    catalog = {e.instrument.id: e for e in build_catalog(CSV_TEXT, _CANONICAL_IDS)}
    assert quote_from_row(catalog["NSE:RELIANCE"], row) is None


def test_exchange_time_is_none_when_missing_or_bad() -> None:
    assert exchange_time({"timestamp": "nope"}) is None
    assert exchange_time({}) is None
    assert exchange_time({"last_trade_time": "2026-11-27 09:15:00"}) == datetime(
        2026, 11, 27, 3, 45, tzinfo=UTC
    )


def test_valid_prices_without_an_exchange_timestamp_give_no_quote() -> None:
    catalog = {e.instrument.id: e for e in build_catalog(CSV_TEXT, _CANONICAL_IDS)}
    row = quote_row()
    del row["timestamp"]
    assert quote_from_row(catalog["NSE:RELIANCE"], row) is None


@pytest.mark.parametrize(
    ("moment", "status", "opens"),
    [
        (
            datetime(2026, 11, 27, 3, 35, tzinfo=UTC),
            "preopen",
            datetime(2026, 11, 27, 3, 45, tzinfo=UTC),
        ),
        (
            datetime(2026, 11, 27, 6, 0, tzinfo=UTC),
            "open",
            datetime(2026, 11, 27, 3, 45, tzinfo=UTC),
        ),
        (
            datetime(2026, 11, 27, 11, 0, tzinfo=UTC),
            "closed",
            datetime(2026, 11, 30, 3, 45, tzinfo=UTC),
        ),
        (
            datetime(2026, 11, 28, 6, 0, tzinfo=UTC),
            "closed",
            datetime(2026, 11, 30, 3, 45, tzinfo=UTC),
        ),
        (
            datetime(2026, 11, 30, 0, 0, tzinfo=UTC),
            "closed",
            datetime(2026, 11, 30, 3, 45, tzinfo=UTC),
        ),
    ],
)
def test_session_status_and_next_open(moment: datetime, status: str, opens: datetime) -> None:
    session = current_session(moment)
    assert session.status == status and session.opens_at == opens


def make_source(tmp_path: Path, seen: list[httpx.Request], quote_body: Any) -> KiteTickSource:
    token = tmp_path / "token"
    token.write_text("tok")

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/instruments/NSE":
            return httpx.Response(200, text=CSV_TEXT)
        if request.url.path == "/quote":
            return httpx.Response(200, json=quote_body)
        return httpx.Response(404)

    return KiteTickSource(
        api_key=SecretStr("key"),
        access_token_file=str(token),
        clock=lambda: NOW,
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


async def test_one_batched_request_serves_every_quote(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    body = {"data": {"NSE:RELIANCE": quote_row(), "NSE:NIFTY 50": quote_row(22000)}}
    source = make_source(tmp_path, seen, body)
    result = await source.owner_quotes(["NSE:RELIANCE", "NSE:NIFTY50", "NSE:NOSUCH"])
    quote_requests = [r for r in seen if r.url.path == "/quote"]
    assert len(quote_requests) == 1
    assert quote_requests[0].url.params.get_list("i") == ["NSE:RELIANCE", "NSE:NIFTY 50"]
    assert [q.instrument_id for q in result.quotes] == ["NSE:RELIANCE", "NSE:NIFTY50"]
    assert result.unknown == ["NSE:NOSUCH"] and result.source == "market"
    assert quote_requests[0].headers["Authorization"] == "token key:tok"
    assert quote_requests[0].method == "GET"


async def test_search_uses_the_daily_catalog_without_another_download(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    source = make_source(tmp_path, seen, {"data": {}})
    first, _ = await source.search_instruments("infy", 5)
    second, _ = await source.search_instruments("bank", 5)
    assert [i.id for i in first] == ["NSE:INFY"]
    assert "NSE:HDFCBANK" in [i.id for i in second]
    assert len([r for r in seen if r.url.path == "/instruments/NSE"]) == 1


@pytest.mark.parametrize("body", [{"data": {}}, {"data": []}, {"nodata": 1}])
async def test_an_empty_quote_response_is_unavailable(tmp_path: Path, body: Any) -> None:
    source = make_source(tmp_path, [], body)
    with pytest.raises(SourceUnavailableError):
        await source.owner_quotes(["NSE:RELIANCE"])


async def test_a_known_id_without_a_usable_quote_is_left_out(tmp_path: Path) -> None:
    body = {"data": {"NSE:RELIANCE": quote_row(), "NSE:INFY": {"last_price": 0, "ohlc": {}}}}
    source = make_source(tmp_path, [], body)
    result = await source.owner_quotes(["NSE:RELIANCE", "NSE:INFY"])
    assert [q.instrument_id for q in result.quotes] == ["NSE:RELIANCE"] and result.unknown == []


async def test_upstream_refusal_is_unavailable_and_logs_no_secret(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    token = tmp_path / "token"
    token.write_text("tok-secret")
    source = KiteTickSource(
        api_key=SecretStr("key-secret"),
        access_token_file=str(token),
        clock=lambda: NOW,
        http=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(403))),
    )
    with pytest.raises(SourceUnavailableError):
        await source.owner_quotes(["NSE:RELIANCE"])
    assert "tok-secret" not in caplog.text and "key-secret" not in caplog.text
    assert json.dumps(NOW.isoformat())


async def test_quote_without_a_timestamp_is_left_out_not_stamped_with_now(tmp_path: Path) -> None:
    stale = quote_row()
    del stale["timestamp"]
    body = {"data": {"NSE:RELIANCE": quote_row(), "NSE:INFY": stale}}
    source = make_source(tmp_path, [], body)
    result = await source.owner_quotes(["NSE:RELIANCE", "NSE:INFY"])
    assert [q.instrument_id for q in result.quotes] == ["NSE:RELIANCE"]


async def test_two_queued_quote_reads_keep_the_one_per_second_limit(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    stamps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/instruments/NSE":
            return httpx.Response(200, text=CSV_TEXT)
        stamps.append(time.monotonic())
        return httpx.Response(200, json={"data": {"NSE:RELIANCE": quote_row()}})

    token = tmp_path / "token"
    token.write_text("tok")
    source = KiteTickSource(
        api_key=SecretStr("key"),
        access_token_file=str(token),
        clock=lambda: NOW,
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    await asyncio.gather(
        source.owner_quotes(["NSE:RELIANCE"]), source.owner_quotes(["NSE:RELIANCE"])
    )
    assert len(stamps) == 2 and stamps[1] - stamps[0] >= 1.0


async def test_the_session_is_read_after_the_upstream_request(tmp_path: Path) -> None:
    clock = {"now": datetime(2026, 11, 27, 9, 59, 59, tzinfo=UTC)}  # 15:29:59 IST

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/instruments/NSE":
            return httpx.Response(200, text=CSV_TEXT)
        clock["now"] = datetime(2026, 11, 27, 10, 0, 1, tzinfo=UTC)  # 15:30:01 IST
        return httpx.Response(200, json={"data": {"NSE:RELIANCE": quote_row()}})

    token = tmp_path / "token"
    token.write_text("tok")
    source = KiteTickSource(
        api_key=SecretStr("key"),
        access_token_file=str(token),
        clock=lambda: clock["now"],
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    result = await source.owner_quotes(["NSE:RELIANCE"])
    assert result.session.status == "closed"
    assert result.session.opens_at == datetime(2026, 11, 30, 3, 45, tzinfo=UTC)


async def test_the_stream_accepts_any_catalog_instrument_not_only_the_built_in_ones(
    tmp_path: Path,
) -> None:
    source = make_source(tmp_path, [], {"data": {}})
    assert await source.has_instrument("NSE:RELIANCE")  # built in
    assert await source.has_instrument("NSE:BAJAJ-AUTO")  # only in the broker catalog
    assert await source.has_instrument("NSE:NIFTYBANK") is False  # the app's id is BANKNIFTY
    assert await source.has_instrument("NSE:NOSUCH") is False


async def test_history_of_a_catalog_instrument_uses_its_own_token(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    history = {"data": {"candles": [["2026-11-27T09:15:00+0530", 100, 110, 90, 105, 5000]]}}
    source = make_source(tmp_path, seen, history)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/instruments/NSE":
            return httpx.Response(200, text=CSV_TEXT)
        return httpx.Response(200, json=history)

    source._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    candles = await source.history("NSE:BAJAJ-AUTO", "1D")
    assert len(candles) == 1 and candles[0].close == 105
    assert any(r.url.path.startswith("/instruments/historical/5633/") for r in seen)
    # An index that is only in the broker catalog (not one of the built-in four)
    # is streamed under its normalised id and carries no volume.
    assert await source.has_instrument("NSE:NIFTYIT")
    index_candles = await source.history("NSE:NIFTYIT", "1D")
    assert index_candles[0].volume is None
    assert any(r.url.path.startswith("/instruments/historical/259849/") for r in seen)
    assert "NSE:NIFTYIT" not in {"NSE:NIFTY50", "NSE:BANKNIFTY", "NSE:FINNIFTY", "NSE:INDIAVIX"}


async def test_live_ticks_of_catalog_only_instruments_are_not_dropped(tmp_path: Path) -> None:
    source = make_source(tmp_path, [], {"data": {}})
    await source.has_instrument("NSE:RELIANCE")  # loads the daily catalog
    assert source._tokens["NSE:BAJAJ-AUTO"] == 5633  # what the ticker subscribes to

    def raw(token: int) -> RawTick:
        return RawTick(
            token=token,
            price=100.0,
            open=99.0,
            high=101.0,
            low=98.0,
            previous_close=99.5,
            volume=None,
            exchange_time=NOW,
        )

    equity = source._to_tick(raw(5633))
    index = source._to_tick(raw(259849))
    assert equity is not None and equity.instrument_id == "NSE:BAJAJ-AUTO"
    assert index is not None and index.instrument_id == "NSE:NIFTYIT"
    assert source._to_tick(raw(1)) is None  # a token outside the catalog
