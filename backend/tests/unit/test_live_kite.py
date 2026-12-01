"""The Kite order broker against a fake Kite API (no network)."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from app.live.broker import BrokerOrder, BrokerRejected, BrokerUnknown
from app.live.kite import KiteOrderBroker
from tests.conftest import SettingsFactory
from tests.fake_kite import FakeKite
from tests.support import FakeClock

SBIN = "NSE:SBIN"
TAG = "TRD0123456789ABCDEF"[:20]


def order(**kw: Any) -> BrokerOrder:
    values: dict[str, Any] = {
        "tag": TAG,
        "instrument_id": SBIN,
        "side": "BUY",
        "quantity": 1,
        "limit_price_paise": 40_050,
        "product": "MIS",
        "validity": "IOC",
    }
    values.update(kw)
    return BrokerOrder(**values)


@pytest.fixture
def kite(tmp_path: Path) -> tuple[KiteOrderBroker, FakeKite]:
    clock = FakeClock()
    fake = FakeKite(clock)
    fake.quotes[SBIN] = (400.00, 400.50)
    token = tmp_path / "token"
    token.write_text("secret-access-token\n")
    broker = KiteOrderBroker(
        api_key="KEY",
        token_file=str(token),
        clock=clock,
        transport=fake.transport(),
        read_interval_seconds=0,
        quote_interval_seconds=0,
    )
    return broker, fake


async def test_place_sends_one_regular_limit_ioc_order_and_returns_the_id(
    kite: tuple[KiteOrderBroker, FakeKite],
) -> None:
    broker, fake = kite
    placed = await broker.place(order())
    assert placed.broker_order_id in fake.orders
    row = fake.orders[placed.broker_order_id]
    assert (row["order_type"], row["validity"], row["product"], row["price"]) == (
        "LIMIT",
        "IOC",
        "MIS",
        400.5,
    )
    assert row["tag"] == TAG
    assert fake.requests == [("POST", "/orders/regular")]
    assert fake.auth_headers == ["token KEY:secret-access-token"]


@pytest.mark.parametrize("behaviour", ["reject", "429"])
async def test_a_definite_refusal_is_a_rejection(
    kite: tuple[KiteOrderBroker, FakeKite], behaviour: str
) -> None:
    broker, fake = kite
    fake.place_script.append(behaviour)
    with pytest.raises(BrokerRejected):
        await broker.place(order())


@pytest.mark.parametrize("behaviour", ["500", "timeout", "timeout_lost", "no_id"])
async def test_anything_unclear_is_an_unknown_outcome_never_a_resend(
    kite: tuple[KiteOrderBroker, FakeKite], behaviour: str
) -> None:
    broker, fake = kite
    fake.place_script.append(behaviour)
    with pytest.raises(BrokerUnknown):
        await broker.place(order())
    assert [r for r in fake.requests if r[0] == "POST"] == [("POST", "/orders/regular")]


async def test_a_timed_out_order_is_found_by_its_tag(
    kite: tuple[KiteOrderBroker, FakeKite],
) -> None:
    broker, fake = kite
    fake.place_script.append("timeout")
    with pytest.raises(BrokerUnknown):
        await broker.place(order())
    found = await broker.find_by_tag(TAG)
    assert len(found) == 1
    assert found[0].state.status == "complete"
    assert found[0].state.filled_quantity == 1
    assert found[0].state.average_price_paise == 40_050
    assert await broker.find_by_tag("OTHER") == []


async def test_a_missing_or_empty_token_sends_nothing_and_is_a_rejection(
    kite: tuple[KiteOrderBroker, FakeKite], tmp_path: Path
) -> None:
    broker, fake = kite
    (tmp_path / "token").write_text("")
    with pytest.raises(BrokerRejected):
        await broker.place(order())
    (tmp_path / "token").unlink()
    with pytest.raises(BrokerRejected):
        await broker.place(order())
    assert fake.requests == []


async def test_a_dead_token_on_a_lookup_is_never_read_as_no_such_order(
    kite: tuple[KiteOrderBroker, FakeKite],
) -> None:
    broker, fake = kite
    placed = await broker.place(order())
    assert await broker.order_state("999") is None  # Kite: 400 for an unknown id
    fake.error_status = 403  # the token expired
    with pytest.raises(BrokerUnknown):
        await broker.order_state(placed.broker_order_id)


async def test_order_state_maps_kite_statuses(kite: tuple[KiteOrderBroker, FakeKite]) -> None:
    broker, fake = kite
    placed = await broker.place(order())
    state = await broker.order_state(placed.broker_order_id)
    assert state is not None
    assert (state.status, state.filled_quantity, state.average_price_paise) == (
        "complete",
        1,
        40_050,
    )
    fake.place_script.append("no_fill")
    unfilled = await broker.place(order(tag="TRDX"))
    cancelled = await broker.order_state(unfilled.broker_order_id)
    assert cancelled is not None
    assert (cancelled.status, cancelled.filled_quantity, cancelled.average_price_paise) == (
        "cancelled",
        0,
        None,
    )


async def test_cancel_refusals_are_rejections(kite: tuple[KiteOrderBroker, FakeKite]) -> None:
    broker, _ = kite
    placed = await broker.place(order())
    with pytest.raises(BrokerRejected):  # already complete
        await broker.cancel(placed.broker_order_id)


async def test_quote_reads_the_top_of_the_book_in_paise(
    kite: tuple[KiteOrderBroker, FakeKite],
) -> None:
    broker, fake = kite
    quote = await broker.quote(SBIN)
    assert (quote.bid_paise, quote.ask_paise) == (40_000, 40_050)
    assert quote.as_of.utcoffset() is not None
    fake.quotes[SBIN] = (0.0, 400.5)  # no bids: unusable
    with pytest.raises(BrokerUnknown):
        await broker.quote(SBIN)
    with pytest.raises(BrokerUnknown):
        await broker.quote("NSE:NOPE")


async def test_net_position_sums_the_matching_product(
    kite: tuple[KiteOrderBroker, FakeKite],
) -> None:
    broker, fake = kite
    assert await broker.net_position(SBIN, "MIS") == 0
    await broker.place(order())
    assert await broker.net_position(SBIN, "MIS") == 1
    assert await broker.net_position(SBIN, "CNC") == 0
    fake.positions[("SBIN", "MIS")] = -2
    assert await broker.net_position(SBIN, "MIS") == -2


async def test_only_nse_symbols_are_accepted(kite: tuple[KiteOrderBroker, FakeKite]) -> None:
    broker, fake = kite
    for bad in ("BSE:SBIN", "NSE:", "SBIN", "NSE:SB IN", "NSE:SBIN;x"):
        with pytest.raises(BrokerRejected):
            await broker.place(order(instrument_id=bad))
    assert fake.requests == []


async def test_a_network_error_is_unknown(tmp_path: Path) -> None:
    token = tmp_path / "t"
    token.write_text("x")

    def boom(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    broker = KiteOrderBroker(
        api_key="K",
        token_file=str(token),
        clock=FakeClock(),
        transport=httpx.MockTransport(boom),
    )
    with pytest.raises(BrokerUnknown):
        await broker.place(order())


async def test_keep_warm_calls_a_cheap_endpoint_and_closes_cleanly(
    kite: tuple[KiteOrderBroker, FakeKite],
) -> None:
    import asyncio

    broker, fake = kite
    broker.start_keep_warm(0.01)
    await asyncio.sleep(0.1)
    await broker.aclose()
    assert ("GET", "/user/profile") in fake.requests
    assert all(method == "GET" for method, _ in fake.requests)  # warming never writes


# --- settings -----------------------------------------------------------------


def kite_settings(make_settings: SettingsFactory, **kw: Any) -> Any:
    values: dict[str, Any] = {
        "live_orders_enabled": True,
        "live_orders_owner_user_id": uuid.uuid4(),
        "live_allowed_instruments": [SBIN],
        "live_broker": "kite",
        "kite_api_key": "k",
        "kite_access_token_file": "/run/finshot/kite-token",
        "live_kite_orders_acknowledged": True,
        "live_kite_user_id": "AB1234",
    }
    values.update(kw)
    return make_settings(**values)


def test_kite_orders_need_the_separate_acknowledgement(make_settings: SettingsFactory) -> None:
    assert kite_settings(make_settings).live_broker == "kite"
    with pytest.raises(ValidationError, match="ACKNOWLEDGED"):
        kite_settings(make_settings, live_kite_orders_acknowledged=False)


def test_live_kite_orders_need_the_expected_kite_user_id(make_settings: SettingsFactory) -> None:
    with pytest.raises(ValidationError, match="LIVE_KITE_USER_ID"):
        kite_settings(make_settings, live_kite_user_id=None)


def test_kite_needs_credentials_even_with_orders_off(make_settings: SettingsFactory) -> None:
    with pytest.raises(ValidationError, match="KITE_API_KEY"):
        kite_settings(make_settings, live_orders_enabled=False, kite_api_key=None)


@pytest.mark.parametrize(
    "override",
    [
        {"live_max_quantity": 6},
        {"live_max_order_value_paise": 200_001},
        {"live_max_orders_per_day": 11},
        {"live_allowed_instruments": ["BSE:SBIN"]},
    ],
)
def test_kite_caps_have_hard_ceilings(
    make_settings: SettingsFactory, override: dict[str, Any]
) -> None:
    with pytest.raises(ValidationError):
        kite_settings(make_settings, **override)


def test_the_default_kite_caps_are_the_tight_test_caps(make_settings: SettingsFactory) -> None:
    settings = kite_settings(make_settings)
    assert (settings.live_max_quantity, settings.live_max_order_value_paise) == (1, 50_000)


async def test_the_read_only_check_never_writes(
    kite: tuple[KiteOrderBroker, FakeKite],
    make_settings: SettingsFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import app.live.kite_check as kite_check

    _, fake = kite
    real = kite_check.KiteOrderBroker
    monkeypatch.setattr(
        kite_check,
        "KiteOrderBroker",
        lambda **kw: real(
            **kw, transport=fake.transport(), read_interval_seconds=0, quote_interval_seconds=0
        ),
    )
    token = tmp_path / "token"
    token.write_text("secret-access-token")
    settings = make_settings(kite_api_key="K", kite_access_token_file=str(token))
    assert await kite_check.check(settings, SBIN, 3) == 0
    out = capsys.readouterr().out
    assert "passed" in out and "secret-access-token" not in out
    assert {method for method, _ in fake.requests} == {"GET"}
    assert not fake.orders


async def test_a_resting_order_can_be_cancelled(kite: tuple[KiteOrderBroker, FakeKite]) -> None:
    broker, fake = kite
    placed = await broker.place(order(limit_price_paise=30_000))  # IOC, then made to rest
    fake.orders[placed.broker_order_id]["status"] = "OPEN"
    state = await broker.order_state(placed.broker_order_id)
    assert state is not None and (state.status, state.filled_quantity) == ("open", 0)
    await broker.cancel(placed.broker_order_id)
    cancelled = await broker.order_state(placed.broker_order_id)
    assert cancelled is not None and cancelled.status == "cancelled"


@pytest.mark.parametrize(("product", "validity"), [("CNC", "IOC"), ("MIS", "DAY")])
async def test_only_mis_ioc_orders_are_sent(
    kite: tuple[KiteOrderBroker, FakeKite], product: str, validity: str
) -> None:
    broker, fake = kite
    with pytest.raises(BrokerRejected):
        await broker.place(order(product=product, validity=validity))
    assert not fake.orders


async def _verified_broker(
    tmp_path: Path, expected: str | None
) -> tuple[KiteOrderBroker, FakeKite]:
    clock = FakeClock()
    fake = FakeKite(clock)
    fake.quotes[SBIN] = (400.00, 400.50)
    token = tmp_path / "token"
    token.write_text("t")
    broker = KiteOrderBroker(
        api_key="K",
        token_file=str(token),
        clock=clock,
        transport=fake.transport(),
        read_interval_seconds=0,
        quote_interval_seconds=0,
        expected_user_id=expected,
    )
    return broker, fake


async def test_orders_need_a_fresh_check_that_the_token_is_the_expected_user(
    tmp_path: Path,
) -> None:
    broker, fake = await _verified_broker(tmp_path, "AB1234")
    with pytest.raises(BrokerRejected):  # never verified yet
        await broker.place(order())
    assert await broker.verify_account() == "AB1234"
    assert (await broker.place(order())).broker_order_id in fake.orders


async def test_a_different_kite_user_blocks_orders(tmp_path: Path) -> None:
    broker, fake = await _verified_broker(tmp_path, "ZZ9999")
    assert await broker.verify_account() == "AB1234"
    with pytest.raises(BrokerRejected):
        await broker.place(order())
    assert not fake.orders


async def test_a_token_swapped_after_the_check_is_not_used_for_orders(tmp_path: Path) -> None:
    broker, fake = await _verified_broker(tmp_path, "AB1234")
    await broker.verify_account()
    (tmp_path / "token").write_text("another-accounts-token")
    with pytest.raises(BrokerRejected):
        await broker.place(order())
    assert not fake.orders
    await broker.verify_account()  # the new token is checked before it can place orders
    assert (await broker.place(order())).broker_order_id in fake.orders


async def test_lookups_and_cancels_also_need_the_checked_token(tmp_path: Path) -> None:
    broker, fake = await _verified_broker(tmp_path, "AB1234")
    await broker.verify_account()
    placed = await broker.place(order())
    assert await broker.order_state(placed.broker_order_id) is not None
    (tmp_path / "token").write_text("another-accounts-token")
    before = len(fake.requests)
    with pytest.raises(BrokerUnknown):
        await broker.order_state(placed.broker_order_id)
    with pytest.raises(BrokerRejected):
        await broker.cancel(placed.broker_order_id)
    assert len(fake.requests) == before  # nothing reached Kite with the unchecked token


async def test_a_stale_account_check_blocks_orders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.live.kite as kite_module

    broker, fake = await _verified_broker(tmp_path, "AB1234")
    await broker.verify_account()
    real = kite_module.time.monotonic()
    monkeypatch.setattr(kite_module.time, "monotonic", lambda: real + 60)
    with pytest.raises(BrokerRejected):
        await broker.place(order())
    assert not fake.orders


async def test_a_row_without_filled_quantity_is_an_unknown_outcome(
    kite: tuple[KiteOrderBroker, FakeKite],
) -> None:
    broker, fake = kite
    placed = await broker.place(order())
    del fake.orders[placed.broker_order_id]["filled_quantity"]
    with pytest.raises(BrokerUnknown):
        await broker.order_state(placed.broker_order_id)
    fake.place_script.append("no_fill")
    unfilled = await broker.place(order(tag="TRDY"))  # an explicit 0 stays valid
    state = await broker.order_state(unfilled.broker_order_id)
    assert state is not None and state.filled_quantity == 0


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (400, "<html>bad gateway page</html>"),
        (403, "{not json"),
        (429, '{"status": "success", "data": {}}'),
    ],
)
async def test_a_4xx_without_a_kite_error_body_is_unknown_not_a_refusal(
    tmp_path: Path, status: int, body: str
) -> None:
    token = tmp_path / "t"
    token.write_text("x")
    broker = KiteOrderBroker(
        api_key="K",
        token_file=str(token),
        clock=FakeClock(),
        transport=httpx.MockTransport(lambda _r: httpx.Response(status, text=body)),
    )
    with pytest.raises(BrokerUnknown):
        await broker.place(order())


async def test_reads_are_spaced_and_a_429_pauses_them_but_orders_are_not_delayed(
    tmp_path: Path,
) -> None:
    import time

    token = tmp_path / "t"
    token.write_text("x")
    fake = FakeKite(FakeClock())
    fake.quotes[SBIN] = (400.00, 400.50)
    broker = KiteOrderBroker(
        api_key="K",
        token_file=str(token),
        clock=FakeClock(),
        transport=fake.transport(),
        read_interval_seconds=0.1,
        quote_interval_seconds=0.3,
    )
    started = time.monotonic()
    await broker.find_by_tag("A")
    await broker.find_by_tag("B")
    assert time.monotonic() - started >= 0.09  # the second read waited
    started = time.monotonic()
    await broker.quote(SBIN)
    await broker.quote(SBIN)
    assert time.monotonic() - started >= 0.29  # quotes are spaced wider
    broker._cooldown_until = time.monotonic() + 0.4  # as after a 429
    started = time.monotonic()
    await broker.place(order())  # an order never waits for the read cooldown
    assert time.monotonic() - started < 0.2
    started = time.monotonic()
    await broker.find_by_tag("C")
    assert time.monotonic() - started >= 0.3


def test_a_wildcard_allows_any_nse_instrument_but_nothing_else(
    make_settings: SettingsFactory,
) -> None:
    from app.live.service import LiveOrderService

    service = object.__new__(LiveOrderService)
    service._settings = kite_settings(make_settings, live_allowed_instruments=["NSE:*"])
    assert service._allowed("NSE:ETERNAL") and service._allowed(SBIN)
    assert not service._allowed("BSE:SBIN")
    service._settings = kite_settings(make_settings, live_allowed_instruments=[SBIN])
    assert service._allowed(SBIN) and not service._allowed("NSE:ETERNAL")


INSTRUMENTS_CSV = (
    "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,"
    "tick_size,lot_size,instrument_type,segment,exchange\n"
    "1,1,NHPC,NHPC LTD,0,,0,0.01,1,EQ,NSE,NSE\n"
    "2,2,SBIN,STATE BANK,0,,0,0.05,1,EQ,NSE,NSE\n"
    "3,3,BROKEN,NO TICK,0,,0,,1,EQ,NSE,NSE\n"
)


def _ticks_broker(tmp_path: Path, handler: Any) -> KiteOrderBroker:
    token = tmp_path / "t"
    token.write_text("x")
    return KiteOrderBroker(
        api_key="K",
        token_file=str(token),
        clock=FakeClock(),
        transport=httpx.MockTransport(handler),
        read_interval_seconds=0,
        quote_interval_seconds=0,
    )


async def test_each_instruments_own_tick_comes_from_the_instrument_dump(tmp_path: Path) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, text=INSTRUMENTS_CSV)

    broker = _ticks_broker(tmp_path, handler)
    assert broker.tick_paise("NSE:NHPC") is None  # nothing downloaded yet: a plain lookup
    await broker.refresh_ticks()
    assert broker.tick_paise("NSE:NHPC") == 1
    assert broker.tick_paise("NSE:SBIN") == 5
    assert broker.tick_paise("NSE:BROKEN") is None and broker.tick_paise("NSE:NOSUCH") is None
    await broker.refresh_ticks()
    assert calls == ["/instruments/NSE"]  # the table is reused until it is old


async def test_a_failed_download_keeps_the_old_table_and_waits_before_retrying(
    tmp_path: Path,
) -> None:
    broker = _ticks_broker(tmp_path, lambda _r: httpx.Response(200, text=INSTRUMENTS_CSV))
    await broker.refresh_ticks()
    import time

    broker._ticks_loaded_at = time.monotonic() - 7 * 3600  # as if the table were old
    broker._ticks_tried_at = None
    broker._http = httpx.AsyncClient(
        base_url="https://api.kite.trade",
        transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="down")),
    )
    with pytest.raises(BrokerUnknown):
        await broker.refresh_ticks()
    assert broker.tick_paise("NSE:NHPC") == 1  # the old table still answers
    await broker.refresh_ticks()  # inside the retry window: no second request, no error


async def test_a_429_that_arrives_while_a_read_waits_still_pauses_that_read(
    tmp_path: Path,
) -> None:
    import asyncio
    import time

    broker = _ticks_broker(tmp_path, lambda _r: httpx.Response(200, json={"status": "success"}))
    broker._read_interval = 0.1
    await broker._pace("/orders")  # opens a 0.1 s gap
    waiter = asyncio.create_task(broker._pace("/orders"))
    await asyncio.sleep(0)  # one turn: the waiter takes the lock and reaches its sleep
    assert broker._pace_lock.locked()
    broker._cooldown_until = time.monotonic() + 0.4  # the 429 lands while it waits
    started = time.monotonic()
    await waiter
    assert time.monotonic() - started >= 0.35


def test_the_service_prefers_the_brokers_tick_and_falls_back_to_the_setting(
    make_settings: SettingsFactory,
) -> None:
    from app.live.service import LiveOrderService

    class Knows:
        def tick_paise(self, instrument_id: str) -> int | None:
            return 1 if instrument_id == "NSE:NHPC" else None

    service = object.__new__(LiveOrderService)
    service._settings = kite_settings(make_settings, live_tick_size_paise=5)
    service._broker = Knows()  # type: ignore[assignment]
    assert service.tick_paise("NSE:NHPC") == 1  # the instrument's own tick
    assert service.tick_paise("NSE:SBIN") == 5  # not in the dump: the global setting
    service._broker = object()  # type: ignore[assignment]  # a broker with no tick table
    assert service.tick_paise("NSE:NHPC") == 5


async def test_an_instrument_download_429_pauses_other_reads(tmp_path: Path) -> None:
    import time

    broker = _ticks_broker(tmp_path, lambda _r: httpx.Response(429, text="slow down"))
    with pytest.raises(BrokerUnknown):
        await broker.refresh_ticks()
    assert broker._cooldown_until > time.monotonic()  # the shared read cooldown was set
