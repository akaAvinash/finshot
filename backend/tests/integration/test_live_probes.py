"""Latency probes against the simulated broker: the buy gates, the hold, the exit
authorization, every exit failure and the timings."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable
from typing import Any

import pytest

from app.core.errors import ApiError
from app.live import probe as probe_module
from app.live.schemas import LatencyProbeIn
from tests.integration.conftest import DB_URL
from tests.integration.test_live_orders import (
    ASK,
    BID,
    KILL,
    SBIN,
    LiveSetup,
    _owner,
    arm,
    code,
    live,  # noqa: F401  (the fixture)
    order,
    submit,
)
from tests.support import Browser, FakeClock, db_rows

pytestmark = pytest.mark.integration

PROBES = "/api/v1/live/latency-probes"
ACTIVE = {"buying", "reconciling", "holding", "selling"}


def body(**kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "instrumentId": SBIN,
        "quantity": 1,
        "product": "MIS",
        "maxBuyPricePaise": ASK + 50,
        "holdSeconds": 0,
    }
    out.update(kw)
    return out


def start(browser: Browser, payload: dict[str, Any] | None = None, key: str | None = None) -> Any:
    headers = browser.headers() | {"Idempotency-Key": key or str(uuid.uuid4())}
    return browser.send("POST", PROBES, headers=headers, json=payload or body())


def start_with(browser: Browser, headers: dict[str, str]) -> Any:
    headers = headers | {"Idempotency-Key": str(uuid.uuid4())}
    return browser.send("POST", PROBES, headers=headers, json=body())


def finish(browser: Browser, probe_id: str, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        got = browser.get(f"{PROBES}/{probe_id}").json()
        if got["state"] not in ACTIVE:
            return got  # type: ignore[no-any-return]
        assert time.monotonic() < deadline, f"probe stuck in {got['state']}"
        time.sleep(0.05)


def run(browser: Browser, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    response = start(browser, payload)
    assert response.status_code == 202, response.text
    return finish(browser, response.json()["probeId"])


def kill_state(browser: Browser) -> dict[str, Any]:
    return browser.get(KILL).json()  # type: ignore[no-any-return]


class Alerts:
    def __init__(self) -> None:
        self.items: list[tuple[str, dict[str, object]]] = []

    def __call__(self, name: str, details: dict[str, object]) -> None:
        self.items.append((name, details))

    @property
    def names(self) -> list[str]:
        return [n for n, _ in self.items]


def hooked(client: Any) -> tuple[Any, Any, Alerts]:
    orders = client.app.state.live_orders
    probes = client.app.state.live_probes
    alerts = Alerts()
    probes._alert = alerts
    return orders, probes, alerts


def on_hold(client: Any, action: Callable[[], Any]) -> None:
    """Run `action` (a coroutine function) in the middle of the probe's hold."""
    probes = client.app.state.live_probes

    async def hold(_seconds: float) -> None:
        await action()

    probes._sleep = hold


def setup(live: Callable[..., LiveSetup], **kw: Any) -> LiveSetup:  # noqa: F811
    made = live(**kw)
    assert arm(made[0]).status_code == 200
    return made


# ------------------------------------------------------------------- happy path


def test_a_probe_buys_holds_sells_and_reports_every_timing(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    done = run(browser)
    assert done["state"] == "completed"
    assert done["realizedPnlPaise"] == BID - ASK  # buy at the ask, sell at the bid
    assert broker.place_calls == 2
    buy, sell = broker.orders()
    # IOC limits carry a small buffer so a moving quote does not cancel them; the
    # exchange still fills at the best price (the ask and the bid).
    assert ASK < buy.limit_price_paise <= ASK + 50
    assert 0 < sell.limit_price_paise < BID
    timings = done["timings"]
    for name in (
        "appUs",
        "reservationUs",
        "buyAckUs",
        "buyOpenUs",
        "buyFillUs",
        "buyTotalUs",
        "sellAckUs",
        "sellFillUs",
        "sellTotalUs",
    ):
        assert timings[name] >= 0, name
    assert timings["reservationUs"] <= timings["appUs"] <= timings["buyTotalUs"]
    assert timings["sellAckUs"] <= timings["sellFillUs"]
    assert done["buyClientOrderId"] != done["sellClientOrderId"]
    assert kill_state(browser)["engaged"] is False
    orders = client.app.state.live_orders  # type: ignore[attr-defined]
    arming = client.portal.call(orders.get_arming, _owner())  # type: ignore[union-attr]
    assert arming.orders_remaining == 2  # the probe reserved both of its orders


def test_the_same_key_returns_the_same_probe_and_never_a_second_buy(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, _ = setup(live)
    key = str(uuid.uuid4())
    first = start(browser, key=key)
    assert first.status_code == 202
    finish(browser, first.json()["probeId"])
    again = start(browser, key=key)
    assert (again.status_code, again.json()["probeId"]) == (200, first.json()["probeId"])
    other = start(browser, body(quantity=1, holdSeconds=1), key=key)
    assert (other.status_code, code(other)) == (409, "IDEMPOTENCY_CONFLICT")
    assert broker.place_calls == 2


# ------------------------------------------------------------------------ gates


def test_the_probe_start_passes_the_entry_gates(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, _ = live()
    refused = start(browser)
    assert (refused.status_code, code(refused)) == (403, "LIVE_ORDERS_NOT_ARMED")
    assert arm(browser, orders=1).status_code == 200
    one = start(browser)  # a probe needs two arming orders
    assert (one.status_code, code(one)) == (403, "LIVE_ORDERS_NOT_ARMED")
    assert arm(browser).status_code == 200
    pricey = start(browser, body(maxBuyPricePaise=ASK - 5))
    assert (pricey.status_code, code(pricey)) == (403, "RISK_BLOCKED")
    assert broker.place_calls == 0


def test_a_probe_without_window_room_for_its_hold_is_refused_before_the_buy(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, _ = live()
    assert arm(browser, seconds=60).status_code == 200
    refused = start(browser, body(holdSeconds=10))  # 60 s arming: no room for 10 s + 60 s margin
    assert (refused.status_code, code(refused)) == (403, "OUTSIDE_TRADING_WINDOW")
    assert broker.place_calls == 0


def test_an_engaged_kill_switch_stops_the_buy(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, _ = setup(live)
    assert (
        browser.send(
            "PUT", KILL, headers=browser.headers(), json={"engaged": True, "revision": 0}
        ).status_code
        == 200
    )
    refused = start(browser)
    assert (refused.status_code, code(refused)) == (403, "LIVE_KILL_SWITCH_ENGAGED")
    assert broker.place_calls == 0


# -------------------------------------------------------------------- buy results


def test_a_buy_that_does_not_fill_ends_not_filled_with_nothing_to_exit(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, _ = setup(live)
    broker.script_place("no_fill")
    done = run(browser)
    assert (done["state"], done["failureCode"]) == ("not_filled", "BUY_NOT_FILLED")
    assert broker.place_calls == 1
    assert kill_state(browser)["engaged"] is False


def test_a_rejected_buy_ends_not_filled(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, _ = setup(live)
    broker.script_place("reject")
    done = run(browser)
    assert (done["state"], done["failureCode"]) == ("not_filled", "BUY_NOT_FILLED")
    assert broker.place_calls == 1


def test_a_partly_filled_buy_holds_and_sells_exactly_the_filled_quantity(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, _ = setup(live, live_max_quantity=5, live_max_order_value_paise=500_000)
    broker.script_place("partial")
    done = run(browser, body(quantity=3))
    assert done["state"] == "completed"
    sells = [r for r in broker.orders() if r.side == "SELL"]
    assert [r.quantity for r in sells] == [2]
    assert broker.place_calls == 2


# --------------------------------------------------------------- exit authorization


def test_the_sell_is_sent_after_arming_the_kill_switch_and_the_window_end(
    live: Callable[..., LiveSetup],  # noqa: F811
    clock: FakeClock,
) -> None:
    browser, broker, client = setup(live, live_window_end="11:45")  # now is 11:30 IST
    orders, _, _ = hooked(client)
    owner = _owner()

    async def action() -> None:
        await orders.disarm(owner)
        await orders.set_kill_switch(owner, engaged=True, revision=0)
        clock.advance(16 * 60)  # past the arming expiry (10 min) and the window end (11:45)

    on_hold(client, action)
    done = run(browser)
    assert done["state"] == "completed"
    assert broker.place_calls == 2  # the sell still went out
    assert kill_state(browser)["engaged"] is True  # the owner's own engage stays


def test_an_ordinary_order_on_the_held_instrument_is_refused_during_the_hold(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    orders, _, _ = hooked(client)
    owner = _owner()
    seen: list[str] = []

    async def action() -> None:
        try:
            await orders.submit(owner, uuid.uuid4(), _limit())
        except ApiError as exc:
            seen.append(f"{exc.status_code} {exc.code}")

    on_hold(client, action)
    done = run(browser)
    assert done["state"] == "completed"
    assert seen == ["409 LIVE_POSITION_RESERVED"]
    assert broker.place_calls == 2
    assert submit(browser).status_code == 201  # released once the probe ended


def _limit() -> Any:
    from app.live.schemas import LimitOrderIn

    return LimitOrderIn(**order())


# ----------------------------------------------------------------- exit failures


def test_exit_failure_disabled_feature_sends_no_sell_engages_and_alerts(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    orders, _, alerts = hooked(client)

    async def action() -> None:
        orders._settings = orders._settings.model_copy(update={"live_orders_enabled": False})

    on_hold(client, action)
    done = run(browser)
    assert (done["state"], done["failureCode"]) == ("exit_failed", "EXIT_NOT_DISPATCHED")
    assert broker.place_calls == 1  # no sell
    switch = kill_state(browser)
    assert (switch["engaged"], switch["updatedBy"]) == (True, "system")
    assert alerts.names == ["PROBE_EXIT_FAILED"]


def test_exit_failure_unreadable_position(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    _, _, alerts = hooked(client)

    async def broken(*_args: Any) -> int:
        raise RuntimeError("positions unavailable")

    async def action() -> None:
        broker.net_position = broken  # type: ignore[method-assign,assignment]

    on_hold(client, action)
    done = run(browser)
    assert (done["state"], done["failureCode"]) == ("exit_failed", "EXIT_NOT_DISPATCHED")
    assert broker.place_calls == 1
    assert kill_state(browser)["engaged"] is True
    assert alerts.names == ["PROBE_EXIT_FAILED"]


def test_exit_failure_position_already_closed(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    hooked(client)

    async def action() -> None:
        broker.set_position(SBIN, "MIS", 0)  # closed outside FinShot

    on_hold(client, action)
    done = run(browser)
    assert (done["state"], done["failureCode"]) == ("exit_failed", "POSITION_MISMATCH")
    assert broker.place_calls == 1  # nothing was sold
    assert kill_state(browser)["engaged"] is True


def test_exit_failure_position_smaller_than_the_fill_sells_the_cap_then_fails(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live, live_max_quantity=5, live_max_order_value_paise=500_000)
    _, _, alerts = hooked(client)

    async def action() -> None:
        broker.set_position(SBIN, "MIS", 1)  # the buy filled 2

    on_hold(client, action)
    done = run(browser, body(quantity=2))
    assert (done["state"], done["failureCode"]) == ("exit_failed", "POSITION_MISMATCH")
    assert [r.quantity for r in broker.orders() if r.side == "SELL"] == [1]  # never above it
    assert alerts.items[0][1]["quantity"] == 1  # the owner is told what remains
    assert kill_state(browser)["engaged"] is True


def test_exit_failure_position_changes_while_the_sell_is_in_flight(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    _, _, alerts = hooked(client)
    reads = {"n": 0}
    original = broker.net_position

    async def racing(instrument: str, product: str) -> int:
        reads["n"] += 1
        value = await original(instrument, product)  # type: ignore[arg-type]
        return -1 if reads["n"] == 2 else value  # an outside sell closed it first

    broker.net_position = racing  # type: ignore[method-assign,assignment]
    done = run(browser)
    assert (done["state"], done["failureCode"]) == ("exit_failed", "POSITION_MISMATCH")
    assert broker.place_calls == 2
    assert kill_state(browser)["engaged"] is True
    assert alerts.items[0][1]["quantity"] == 1


def test_exit_failure_sell_not_filled_is_never_retried(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, _ = setup(live)
    broker.script_place("ok", "no_fill")
    done = run(browser)
    assert (done["state"], done["failureCode"]) == ("exit_failed", "SELL_NOT_FILLED")
    assert broker.place_calls == 2
    assert kill_state(browser)["engaged"] is True


def test_exit_failure_sell_rejected_is_never_retried(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, _ = setup(live)
    broker.script_place("ok", "reject")
    done = run(browser)
    assert (done["state"], done["failureCode"]) == ("exit_failed", "SELL_NOT_FILLED")
    assert broker.place_calls == 2


def test_exit_failure_sell_outcome_unknown(
    live: Callable[..., LiveSetup],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(probe_module, "SELL_COMPLETE_SECONDS", 0.3)
    browser, broker, _ = setup(live)
    broker.script_place("ok", "timeout_lost")  # the sell never reached the broker
    done = run(browser)
    assert (done["state"], done["failureCode"]) == ("exit_failed", "SELL_OUTCOME_UNKNOWN")
    assert broker.place_calls == 2
    assert kill_state(browser)["engaged"] is True


# ------------------------------------------------------------- unknown buy outcome


def test_an_unknown_buy_reconciles_and_never_sends_a_second_buy(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, _ = setup(live)
    broker.script_place("timeout")  # the buy reached the broker but the reply was lost
    done = run(browser)
    assert done["state"] == "completed"  # found by tag, then held and sold
    assert broker.place_calls == 2  # one buy, one sell
    assert sum(1 for r in broker.orders() if r.side == "BUY") == 1


def test_an_unresolved_buy_ends_exit_failed_and_alerts_the_owner(
    live: Callable[..., LiveSetup],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(probe_module, "BUY_RESOLVE_SECONDS", 0.3)
    monkeypatch.setattr(probe_module, "LATE_FILL_WATCH_SECONDS", 0.0)
    browser, broker, client = setup(live)
    _, _, alerts = hooked(client)
    broker.script_place("timeout_lost")
    done = run(browser)
    assert (done["state"], done["failureCode"]) == ("exit_failed", "BUY_OUTCOME_UNKNOWN")
    assert broker.place_calls == 1  # no second buy, no sell
    assert kill_state(browser)["engaged"] is True
    assert alerts.names == ["PROBE_EXIT_FAILED"]


# ------------------------------------------------------------------------ restart


def test_a_restart_ends_an_in_flight_probe_as_exit_failed(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    _, probes, alerts = hooked(client)
    import asyncio

    gate = asyncio.Event()

    async def hold(_seconds: float) -> None:
        await gate.wait()

    probes._sleep = hold
    response = start(browser)
    probe_id = response.json()["probeId"]
    for _ in range(100):
        if browser.get(f"{PROBES}/{probe_id}").json()["state"] == "holding":
            break
        time.sleep(0.05)
    assert client.portal.call(probes.recover) == 1  # type: ignore[union-attr]
    got = browser.get(f"{PROBES}/{probe_id}").json()
    assert (got["state"], got["failureCode"]) == ("exit_failed", "EXIT_NOT_DISPATCHED")
    assert kill_state(browser)["engaged"] is True
    assert alerts.names == ["PROBE_EXIT_FAILED"]
    assert broker.place_calls == 1  # the position is left for the owner to exit
    client.portal.call(lambda: gate.set())  # type: ignore[union-attr]


def test_a_buy_refused_at_dispatch_ends_the_probe_refused(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    orders, _, alerts = hooked(client)

    async def refuse(row: Any, reserved: Any, **kw: Any) -> None:
        await orders._record_outcome(row.id, "rejected", None, code="KILL_SWITCH_ENGAGED")
        raise ApiError(403, "LIVE_KILL_SWITCH_ENGAGED", "The live kill switch is engaged.")

    orders._check_dispatch = refuse
    response = start(browser)
    assert (response.status_code, code(response)) == (403, "LIVE_KILL_SWITCH_ENGAGED")
    assert broker.place_calls == 0
    rows = db_rows(DB_URL or "", "SELECT state, failure_code FROM live_probes")
    assert [(r["state"], r["failure_code"]) for r in rows] == [("refused", "KILL_SWITCH_ENGAGED")]
    assert alerts.names == []


def test_a_running_probe_counts_its_exit_against_the_daily_limit(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, _, client = setup(live, live_max_orders_per_day=3)
    gate = _gate(client)
    start(browser)  # buy sent; the sell has no row yet but is already spoken for
    again = arm(browser)  # 1 buy row + 1 outstanding exit used, so 1 of 3 remains
    assert again.status_code == 200
    assert again.json()["ordersRemaining"] == 1
    # Between storing the sell id and creating the sell row, the exit is still counted.
    db_rows(DB_URL or "", "UPDATE live_probes SET sell_client_order_id = gen_random_uuid()")
    mid = arm(browser)
    assert mid.status_code == 200 and mid.json()["ordersRemaining"] == 1
    client.portal.call(lambda: gate.set())  # type: ignore[union-attr]


def _gate(client: Any) -> Any:
    import asyncio

    probes = client.app.state.live_probes
    gate = asyncio.Event()

    async def hold(_seconds: float) -> None:
        await gate.wait()

    probes._sleep = hold
    return gate


def test_shutdown_ends_a_holding_probe_before_the_database_closes(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, _, client = setup(live)
    _, probes, alerts = hooked(client)
    _gate(client)
    probe_id = start(browser).json()["probeId"]
    for _ in range(100):
        if browser.get(f"{PROBES}/{probe_id}").json()["state"] == "holding":
            break
        time.sleep(0.05)
    client.portal.call(probes.shutdown)  # type: ignore[union-attr]
    got = browser.get(f"{PROBES}/{probe_id}").json()
    assert (got["state"], got["failureCode"]) == ("exit_failed", "EXIT_NOT_DISPATCHED")
    assert kill_state(browser)["engaged"] is True
    assert alerts.names == ["PROBE_EXIT_FAILED"]


# --------------------------------------------------------------------------- access


def test_probes_are_owner_only_and_need_step_up(
    live: Callable[..., LiveSetup],  # noqa: F811
    make_app: Callable[..., Any],
) -> None:
    browser, _, _ = setup(live)
    anon = Browser(make_app())
    assert anon.get(f"{PROBES}/{uuid.uuid4()}").status_code == 401
    assert browser.get(f"{PROBES}/{uuid.uuid4()}").status_code == 404
    assert browser.get(f"{PROBES}/not-a-uuid").status_code == 400


def test_probe_routes_reject_non_owners_missing_csrf_and_missing_step_up(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, _ = live(live_orders_owner_user_id=str(uuid.uuid4()))
    denied = start(browser)
    assert (denied.status_code, code(denied)) == (403, "LIVE_ORDERS_ACCESS_DENIED")
    assert browser.get(f"{PROBES}/{uuid.uuid4()}").status_code == 403
    assert broker.place_calls == 0

    browser, broker, _ = setup(live)
    no_csrf = browser.send(
        "POST",
        PROBES,
        headers={"Idempotency-Key": str(uuid.uuid4()), "Origin": "https://testserver"},
        json=body(),
    )
    assert code(no_csrf) == "CSRF_FAILED"
    wrong = start_with(browser, browser.headers(csrf="wrong"))
    assert (wrong.status_code, code(wrong)) == (403, "CSRF_FAILED")
    db_rows(DB_URL or "", "UPDATE sessions SET step_up_until = NULL")
    assert code(start(browser)) == "STEP_UP_REQUIRED"
    assert broker.place_calls == 0


def test_an_ordinary_order_is_position_reserved_even_with_the_arming_used_up(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, _, client = live()
    assert arm(browser, orders=2).status_code == 200  # the probe takes both
    _gate(client)
    assert start(browser).status_code == 202
    other = submit(browser, order(product="MIS"))
    assert (other.status_code, code(other)) == (409, "LIVE_POSITION_RESERVED")


def test_a_window_that_shrinks_while_the_buy_waits_refuses_the_buy(
    live: Callable[..., LiveSetup],  # noqa: F811
    clock: FakeClock,
) -> None:
    browser, broker, _ = live()
    assert arm(browser, seconds=200).status_code == 200
    original = broker.quote
    waited = {"once": False}

    async def slow_quote(instrument_id: str) -> Any:
        if not waited["once"]:
            waited["once"] = True
            clock.advance(150)  # 50 s of arming left, but the probe needs 10 s + 60 s
        return await original(instrument_id)

    broker.quote = slow_quote  # type: ignore[method-assign]
    refused = start(browser, body(holdSeconds=10))
    assert (refused.status_code, code(refused)) == (403, "OUTSIDE_TRADING_WINDOW")
    assert broker.place_calls == 0


def test_a_failed_startup_recovery_keeps_retrying_until_the_probe_ends(
    live: Callable[..., LiveSetup],  # noqa: F811
    clock: FakeClock,
) -> None:
    browser, broker, client = setup(live)
    _, probes, alerts = hooked(client)
    _gate(client)
    probe_id = start(browser).json()["probeId"]
    for _ in range(100):
        if browser.get(f"{PROBES}/{probe_id}").json()["state"] == "holding":
            break
        time.sleep(0.05)
    real = probes.recover
    calls: list[int] = []

    async def flaky(**kw: Any) -> int:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database unavailable")
        return await real(**kw)  # type: ignore[no-any-return]

    probes.recover = flaky
    probes._running.clear()  # as after a restart: nothing here supervises it any more
    client.portal.call(probes.retry_recovery)  # type: ignore[union-attr]
    blocked = start(browser)  # new probes wait for recovery to finish
    assert (blocked.status_code, code(blocked)) == (403, "RISK_BLOCKED")
    for _ in range(120):
        got = browser.get(f"{PROBES}/{probe_id}").json()
        if got["state"] == "exit_failed":
            break
        time.sleep(0.1)
    assert got["state"] == "exit_failed"
    assert len(calls) >= 2
    assert kill_state(browser)["engaged"] is True
    assert alerts.names == ["PROBE_EXIT_FAILED"]
    assert broker.place_calls == 1


def test_a_lost_same_key_race_never_refuses_the_winning_probe(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    _gate(client)
    key = str(uuid.uuid4())
    first = start(browser, body(), key=key)
    assert first.status_code == 202
    other = start(browser, body(quantity=2), key=key)  # same key, different probe
    assert (other.status_code, code(other)) == (409, "IDEMPOTENCY_CONFLICT")
    probe_id = first.json()["probeId"]
    assert browser.get(f"{PROBES}/{probe_id}").json()["state"] in ACTIVE
    assert broker.place_calls == 1


def test_a_broker_rejected_buy_is_never_refused_by_a_losing_request(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, _, client = setup(live)
    _, probes, _ = hooked(client)
    _gate(client)
    probe_id = start(browser).json()["probeId"]
    db_rows(
        DB_URL or "",
        "UPDATE live_submissions SET state = 'rejected', rejection_code = 'BROKER_REJECTED',"
        " broker_order_id = NULL",
    )
    db_rows(DB_URL or "", "UPDATE live_probes SET state = 'buying'")
    client.portal.call(probes._refuse, uuid.UUID(probe_id))  # type: ignore[union-attr]
    assert browser.get(f"{PROBES}/{probe_id}").json()["state"] == "buying"


def test_a_failed_kill_switch_engage_keeps_the_probe_active_until_it_works(
    live: Callable[..., LiveSetup],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(probe_module.asyncio, "sleep", _fast_sleep)
    browser, _, client = setup(live)
    _, probes, alerts = hooked(client)
    orders = client.app.state.live_orders
    real = orders.set_kill_switch
    calls: list[int] = []

    async def flaky(*args: Any, **kw: Any) -> Any:
        calls.append(1)
        if len(calls) <= 6:  # the first attempt (5 tries) fails, the next round works
            raise RuntimeError("database unavailable")
        return await real(*args, **kw)

    orders.set_kill_switch = flaky
    _gate(client)
    probe_id = start(browser).json()["probeId"]
    for _ in range(100):
        if browser.get(f"{PROBES}/{probe_id}").json()["state"] == "holding":
            break
        time.sleep(0.05)
    probes._running.clear()  # as after a restart: nothing here supervises it any more
    client.portal.call(_retry_recovery, probes)
    for _ in range(100):
        got = browser.get(f"{PROBES}/{probe_id}").json()
        if got["state"] == "exit_failed":
            break
        time.sleep(0.05)
    assert got["state"] == "exit_failed"
    assert kill_state(browser)["engaged"] is True
    assert "KILL_SWITCH_ENGAGE_FAILED" in alerts.names


async def _fast_sleep(_seconds: float) -> None:
    return None


async def _retry_recovery(probes: Any) -> None:
    probes.retry_recovery()


def test_an_outcome_write_failure_after_the_buy_still_supervises_the_exit(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    orders = client.app.state.live_orders
    real = orders._record_outcome
    failed: list[int] = []

    async def flaky(*args: Any, **kw: Any) -> Any:
        if not failed:
            failed.append(1)
            raise RuntimeError("database unavailable")
        return await real(*args, **kw)

    orders._record_outcome = flaky
    done = run(browser)
    assert failed
    assert done["state"] == "completed"
    assert broker.place_calls == 2  # one buy and one sell, never a second buy


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_an_order_reserved_before_recovery_began_is_not_sent(
    live: Callable[..., LiveSetup],  # noqa: F811
    side: str,
) -> None:
    _, broker, client = setup(live)
    orders, _, _ = hooked(client)
    owner = _owner()
    real = orders._reserve

    async def reserve_then_block(*args: Any, **kw: Any) -> Any:
        result = await real(*args, **kw)
        orders.entries_blocked = True  # recovery begins between reservation and dispatch
        return result

    orders._reserve = reserve_then_block

    async def attempt() -> str:
        try:
            await orders.submit(owner, uuid.uuid4(), _limit().model_copy(update={"side": side}))
        except ApiError as exc:
            return f"{exc.status_code} {exc.code}"
        return "accepted"

    assert client.portal.call(attempt) == "403 RISK_BLOCKED"
    assert broker.place_calls == 0


def test_a_failed_outcome_write_and_lookup_still_end_the_probe_through_retried_recovery(
    live: Callable[..., LiveSetup],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(probe_module.asyncio, "sleep", _fast_sleep)
    browser, broker, client = setup(live)
    orders, probes, _ = hooked(client)
    real_record = orders._record_outcome
    real_sessions = probes._sessions
    state = {"record_failed": False, "lookup_failed": False}

    async def flaky_record(*args: Any, **kw: Any) -> Any:
        if not state["record_failed"]:
            state["record_failed"] = True
            raise RuntimeError("database unavailable")
        return await real_record(*args, **kw)

    def flaky_sessions() -> Any:
        if state["record_failed"] and not state["lookup_failed"]:
            state["lookup_failed"] = True
            raise RuntimeError("database unavailable")
        return real_sessions()

    orders._record_outcome = flaky_record
    probes._sessions = flaky_sessions
    _gate(client)
    probe_id = str(uuid.uuid4())
    assert start(browser, key=probe_id).status_code == 500
    for _ in range(100):
        got = browser.get(f"{PROBES}/{probe_id}").json()
        if got["state"] == "exit_failed":
            break
        time.sleep(0.05)
    assert got["state"] == "exit_failed"
    assert broker.place_calls == 1  # never a second buy
    assert kill_state(browser)["engaged"] is True


def test_a_worker_whose_cleanup_also_fails_hands_the_probe_to_background_recovery(
    live: Callable[..., LiveSetup],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(probe_module.asyncio, "sleep", _fast_sleep)
    browser, broker, client = setup(live)
    _, probes, _ = hooked(client)
    real_cleanup = probes._fail_if_active
    cleanup_calls: list[int] = []

    async def broken_flow(*_args: Any, **_kw: Any) -> None:
        raise RuntimeError("database unavailable")

    async def flaky_cleanup(*args: Any, **kw: Any) -> Any:
        cleanup_calls.append(1)
        if len(cleanup_calls) == 1:
            raise RuntimeError("database unavailable")
        return await real_cleanup(*args, **kw)

    probes._flow = broken_flow
    probes._fail_if_active = flaky_cleanup
    _gate(client)
    probe_id = start(browser).json()["probeId"]
    for _ in range(100):
        got = browser.get(f"{PROBES}/{probe_id}").json()
        if got["state"] == "exit_failed":
            break
        time.sleep(0.05)
    assert got["state"] == "exit_failed"  # ended by recovery, not by the next restart
    assert kill_state(browser)["engaged"] is True
    assert broker.place_calls == 1  # recovery never sends anything


def test_ordinary_entries_are_blocked_while_probe_recovery_is_pending(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    _, _, client = setup(live)
    orders, probes, _ = hooked(client)
    owner = _owner()

    async def broken(*_args: Any, **_kw: Any) -> Any:
        raise RuntimeError("database unavailable")

    orders.set_kill_switch = broken

    async def attempt() -> str:
        probes.retry_recovery()
        try:
            await orders.submit(owner, uuid.uuid4(), _limit())
        except ApiError as exc:
            return f"{exc.status_code} {exc.code}"
        return "accepted"

    assert client.portal.call(attempt) == "403 RISK_BLOCKED"


def test_retried_recovery_leaves_a_probe_this_process_is_supervising_alone(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    _, probes, alerts = hooked(client)
    during: list[bool] = []

    async def action() -> None:
        probes.retry_recovery()
        for _ in range(100):
            if not probes._recovery_pending:
                break
            await asyncio.sleep(0.05)
        during.append(probes._recovery_pending)

    _gate(client)
    on_hold(client, action)
    done = run(browser)
    assert during == [False]  # recovery finished while the probe was holding
    assert done["state"] == "completed"
    assert broker.place_calls == 2
    assert "PROBE_EXIT_FAILED" not in alerts.names


def test_a_second_start_for_a_claimed_key_never_runs_a_second_worker(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    _, probes, alerts = hooked(client)
    key = uuid.uuid4()
    probes._running.add(key)  # another start owns this probe key
    got = start(browser, key=str(key))
    assert (got.status_code, code(got)) == (409, "IDEMPOTENCY_CONFLICT")
    assert broker.place_calls == 0
    assert not probes._supervised
    probes._running.discard(key)
    done = run(browser)
    assert done["state"] == "completed"
    assert "PROBE_EXIT_FAILED" not in alerts.names


def test_a_late_start_for_a_finished_probe_replays_it_and_runs_no_worker(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    orders, probes, alerts = hooked(client)
    done = run(browser)
    assert done["state"] == "completed"
    probe_id = uuid.UUID(done["probeId"])

    async def boom(*_args: Any, **_kw: Any) -> Any:
        raise RuntimeError("transient")

    orders._submit = boom  # a start that got here late must never reach it

    owner = _owner()

    async def late_start() -> Any:
        from app.live.schemas import LatencyProbeIn

        body_in = LatencyProbeIn(**body())
        quote = await orders.fresh_quote(body_in.instrument_id)
        digest = probe_module._probe_hash(owner, body_in)
        probes._running.add(probe_id)
        return await probes._start_claimed(owner, probe_id, body_in, digest, quote, 0)

    result = client.portal.call(late_start)
    assert result.status_code == 200
    assert not probes._supervised
    assert browser.get(f"{PROBES}/{probe_id}").json()["state"] == "completed"
    assert broker.place_calls == 2
    assert "PROBE_EXIT_FAILED" not in alerts.names


def test_recovery_never_ends_a_probe_whose_start_is_still_in_flight(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    orders, probes, alerts = hooked(client)
    real = orders._record_outcome
    ran: list[int] = []

    async def record_after_recovery(*args: Any, **kw: Any) -> Any:
        # Recovery runs after the buy was sent and before its outcome is recorded.
        await probes.recover(skip_running=True)
        ran.append(1)
        return await real(*args, **kw)

    orders._record_outcome = record_after_recovery
    done = run(browser)
    assert ran  # the claimed probe was left alone by that recovery run
    assert done["state"] == "completed"
    assert broker.place_calls == 2
    assert "PROBE_EXIT_FAILED" not in alerts.names


def test_recovery_never_overwrites_a_probe_that_already_ended(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, _, client = setup(live)
    _, probes, alerts = hooked(client)
    done = run(browser)
    assert done["state"] == "completed"
    client.portal.call(_fail_ended, probes, _owner(), done["probeId"])
    assert browser.get(f"{PROBES}/{done['probeId']}").json()["state"] == "completed"
    assert "PROBE_EXIT_FAILED" not in alerts.names
    assert kill_state(browser)["engaged"] is False


async def _fail_ended(probes: Any, owner: Any, probe_id: str) -> None:
    await probes._fail(owner, uuid.UUID(probe_id), "POSITION_MISMATCH")


def test_a_marks_write_failure_after_the_buy_still_supervises_the_exit(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, broker, client = setup(live)
    _, probes, _ = hooked(client)
    real = probes._save

    async def flaky(probe_id: Any, **values: Any) -> None:
        if "marks" in values and "t1" in values["marks"]:
            raise RuntimeError("write failed")
        await real(probe_id, **values)

    probes._save = flaky
    done = run(browser)
    assert done["state"] == "completed"
    assert broker.place_calls == 2


def test_a_buy_priced_from_a_stale_quote_is_not_sent(
    live: Callable[..., LiveSetup],  # noqa: F811
    clock: FakeClock,
) -> None:
    browser, broker, _ = setup(live)
    original = broker.quote
    calls = {"n": 0}

    async def quote(instrument_id: str) -> Any:
        result = await original(instrument_id)
        calls["n"] += 1
        if calls["n"] == 1:
            clock.advance(5)  # the quote ages past the freshness limit before dispatch
        return result

    broker.quote = quote  # type: ignore[method-assign]
    refused = start(browser)
    assert (refused.status_code, code(refused)) == (403, "RISK_BLOCKED")
    assert broker.place_calls == 0


def test_a_quote_that_goes_stale_during_the_reservation_is_not_sent(
    live: Callable[..., LiveSetup],  # noqa: F811
    clock: FakeClock,
) -> None:
    browser, broker, client = setup(live)
    orders, _, _ = hooked(client)
    waited = {"once": False}

    async def slow_lock(_db: Any, _user_id: Any) -> None:
        if not waited["once"]:
            waited["once"] = True
            clock.advance(5)  # the account lock took longer than the quote may live

    orders._lock_account = slow_lock
    refused = start(browser)
    assert (refused.status_code, code(refused)) == (403, "RISK_BLOCKED")
    assert broker.place_calls == 0
    rows = db_rows(DB_URL or "", "SELECT state, failure_code FROM live_probes")
    assert [(r["state"], r["failure_code"]) for r in rows] == [("refused", "RISK_BLOCKED")]


def test_startup_recovery_does_not_block_when_the_kill_switch_cannot_be_engaged(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    browser, _, client = setup(live)
    orders, probes, _ = hooked(client)
    _gate(client)
    probe_id = start(browser).json()["probeId"]
    for _ in range(100):
        if browser.get(f"{PROBES}/{probe_id}").json()["state"] == "holding":
            break
        time.sleep(0.05)

    async def broken(*_args: Any, **_kw: Any) -> Any:
        raise RuntimeError("database unavailable")

    orders.set_kill_switch = broken
    with pytest.raises(RuntimeError):  # raised, not looped: startup then retries in background
        client.portal.call(probes.recover)  # type: ignore[union-attr]
    assert browser.get(f"{PROBES}/{probe_id}").json()["state"] == "holding"


def test_a_cancelled_start_request_still_ends_with_a_supervised_probe(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    """A client that disconnects while the buy is being submitted cancels the request,
    but the probe must still be supervised through to its exit."""
    browser, broker, client = setup(live)
    _, probes, _ = hooked(client)
    real_submit = probes._orders._submit
    entered: list[asyncio.Event] = []
    release: list[asyncio.Event] = []

    async def slow(*args: Any, **kw: Any) -> Any:
        entered[0].set()
        await release[0].wait()
        return await real_submit(*args, **kw)

    probes._orders._submit = slow
    key = uuid.uuid4()
    owner = _owner()

    async def scenario() -> None:
        entered.append(asyncio.Event())
        release.append(asyncio.Event())
        request = asyncio.create_task(
            probes.start(
                owner,
                key,
                LatencyProbeIn(
                    instrument_id=SBIN,
                    quantity=1,
                    product="MIS",
                    max_buy_price_paise=ASK + 50,
                    hold_seconds=0,
                ),
            )
        )
        await entered[0].wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        release[0].set()

    client.portal.call(scenario)  # type: ignore[union-attr]
    for _ in range(200):  # the detached start reserves the probe after the cancel
        if browser.get(f"{PROBES}/{key}").status_code == 200:
            break
        time.sleep(0.05)
    done = finish(browser, str(key))
    assert done["state"] == "completed"
    assert broker.place_calls == 2  # one buy, one sell, nothing left open


def test_shutdown_while_a_start_is_in_flight_ends_the_probe(
    live: Callable[..., LiveSetup],  # noqa: F811
) -> None:
    """Shutdown cancels a start whose buy was reserved and dispatched but never answered:
    the probe ends as exit_failed with the kill switch engaged and nothing more is sent."""
    browser, broker, client = setup(live)
    _, probes, _ = hooked(client)
    entered: list[asyncio.Event] = []

    sent: list[int] = []

    async def stuck(*_args: Any, **_kw: Any) -> Any:
        sent.append(1)
        entered[0].set()  # the buy is dispatched; its answer never arrives
        await asyncio.Event().wait()

    broker.place = stuck  # type: ignore[method-assign]
    key = uuid.uuid4()
    owner = _owner()

    async def scenario() -> None:
        entered.append(asyncio.Event())
        request = asyncio.create_task(
            probes.start(
                owner,
                key,
                LatencyProbeIn(
                    instrument_id=SBIN,
                    quantity=1,
                    product="MIS",
                    max_buy_price_paise=ASK + 50,
                    hold_seconds=0,
                ),
            )
        )
        await entered[0].wait()
        await probes.shutdown()
        with pytest.raises(asyncio.CancelledError):
            await request

    client.portal.call(scenario)  # type: ignore[union-attr]
    rows = db_rows(DB_URL or "", "SELECT state FROM live_probes")
    assert [r["state"] for r in rows] == ["exit_failed"]
    assert kill_state(browser)["engaged"] is True
    assert sent == [1]  # the one buy; cleanup sent nothing more
