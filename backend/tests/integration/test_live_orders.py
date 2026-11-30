"""Live orders against the simulated broker: who may call, the gates and their
order, idempotency and the dispatch marker, unknown outcomes and reconciliation
by tag, cancel, arming and the live kill switch."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import Settings
from app.live.broker import BrokerOrder, BrokerRejected, ExchangeState
from app.live.models import LiveSubmission
from app.live.schemas import LimitOrderIn
from app.live.simulated import SimulatedBroker
from app.main import create_app
from tests.conftest import SettingsFactory
from tests.integration.conftest import DB_URL, REDIS_URL
from tests.integration.test_broker_connections import open_step_up
from tests.support import Browser, FakeClock, FixedOtpProvider, db_rows

pytestmark = pytest.mark.integration

SBIN = "NSE:SBIN"
ORDERS = "/api/v1/live/orders"
ARMING = "/api/v1/live/arming"
KILL = "/api/v1/live/kill-switch"
BID, ASK = 40_000, 40_050  # Rs 400.00 and Rs 400.50

LiveSetup = tuple[Browser, SimulatedBroker, TestClient]


@pytest.fixture
def live(
    make_app: Callable[..., TestClient],
    make_settings: SettingsFactory,
    provider: FixedOtpProvider,
    clock: FakeClock,
    db_url: str,
) -> Iterator[Callable[..., LiveSetup]]:
    clients: list[TestClient] = []

    def make(**overrides: Any) -> LiveSetup:
        signer = Browser(make_app())
        signer.login_ready()
        owner = db_rows(db_url, "SELECT id FROM users LIMIT 1")[0]["id"]
        factory = overrides.pop("broker_factory", None)
        overrides.setdefault("live_orders_enabled", True)
        overrides.setdefault("live_orders_owner_user_id", owner)
        overrides.setdefault("live_allowed_instruments", [SBIN])
        settings: Settings = make_settings(
            database_url=DB_URL,
            redis_url=REDIS_URL,
            otp_resend_cooldown_seconds=0,
            retention_worker_enabled=False,
            notify_worker_enabled=False,
            **overrides,
        )
        broker = factory(clock) if factory else SimulatedBroker(clock)
        if not factory:
            broker.set_quote(SBIN, BID, ASK)
        client = TestClient(
            create_app(settings, otp_provider=provider, clock=clock, live_broker=broker),
            base_url="https://testserver",
        )
        client.__enter__()
        clients.append(client)
        browser = Browser(client)
        browser.jar = signer.jar
        browser.activate()
        browser.get_csrf()
        open_step_up(clock)
        return browser, broker, client

    yield make
    for client in reversed(clients):
        client.__exit__(None, None, None)


def code(response: Any) -> str:
    return str(response.json()["code"])


def arm(browser: Browser, *, orders: int = 4, seconds: int = 600, instrument: str = SBIN) -> Any:
    return browser.send(
        "PUT",
        ARMING,
        headers=browser.headers(),
        json={"instrumentId": instrument, "durationSeconds": seconds, "maxOrders": orders},
    )


def order(**kw: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "instrumentId": SBIN,
        "side": "BUY",
        "quantity": 1,
        "limitPricePaise": ASK,
        "product": "MIS",
        "validity": "IOC",
    }
    body.update(kw)
    return body


def submit(browser: Browser, body: dict[str, Any] | None = None, key: str | None = None) -> Any:
    headers = browser.headers() | {"Idempotency-Key": key or str(uuid.uuid4())}
    return browser.send("POST", ORDERS, headers=headers, json=body or order())


def ready(live: Callable[..., LiveSetup], **kw: Any) -> LiveSetup:
    setup = live(**kw)
    assert arm(setup[0]).status_code == 200
    return setup


# ---------------------------------------------------------------------- access


def test_disabled_answers_unavailable_after_the_auth_checks(
    live: Callable[..., LiveSetup], make_app: Callable[..., TestClient]
) -> None:
    browser, _, _ = live(live_orders_enabled=False, live_allowed_instruments=[])
    response = submit(browser)
    assert (response.status_code, code(response)) == (503, "LIVE_ORDERS_UNAVAILABLE")
    anon = Browser(make_app())
    assert anon.get(ARMING).status_code == 401


def test_only_the_owner_may_use_live_orders(live: Callable[..., LiveSetup]) -> None:
    browser, _, _ = live(live_orders_owner_user_id=str(uuid.uuid4()))
    response = browser.get(ARMING)
    assert (response.status_code, code(response)) == (403, "LIVE_ORDERS_ACCESS_DENIED")
    assert code(submit(browser)) == "LIVE_ORDERS_ACCESS_DENIED"


def test_responses_are_private(live: Callable[..., LiveSetup]) -> None:
    browser, _, _ = live()
    assert browser.get(ARMING).headers["Cache-Control"] == "no-store"
    assert submit(browser).headers["Cache-Control"] == "no-store"


# ------------------------------------------------------------------------ gates


def test_an_unarmed_order_never_reaches_the_broker(live: Callable[..., LiveSetup]) -> None:
    browser, broker, _ = live()
    response = submit(browser)
    assert (response.status_code, code(response)) == (403, "LIVE_ORDERS_NOT_ARMED")
    assert broker.place_calls == 0


def test_writes_need_csrf_and_step_up(live: Callable[..., LiveSetup]) -> None:
    browser, broker, _ = live()
    bad = browser.send(
        "POST",
        ORDERS,
        headers={"Idempotency-Key": str(uuid.uuid4()), "Origin": "https://testserver"},
        json=order(),
    )
    assert code(bad) == "CSRF_FAILED"
    db_rows(DB_URL or "", "UPDATE sessions SET step_up_until = NULL")
    assert code(arm(browser)) == "STEP_UP_REQUIRED"
    assert code(submit(browser)) == "STEP_UP_REQUIRED"
    assert broker.place_calls == 0


def test_arming_reports_its_state_and_counts_down(
    live: Callable[..., LiveSetup], clock: FakeClock
) -> None:
    browser, _, _ = live()
    assert browser.get(ARMING).json() == {"armed": False}
    armed = arm(browser, orders=2, seconds=120).json()
    assert armed["armed"] and armed["instrumentId"] == SBIN and armed["ordersRemaining"] == 2
    assert submit(browser).status_code == 201
    assert browser.get(ARMING).json()["ordersRemaining"] == 1
    clock.advance(121)
    assert browser.get(ARMING).json() == {"armed": False}
    assert code(submit(browser)) == "LIVE_ORDERS_NOT_ARMED"


def test_arming_is_one_instrument_and_allowlisted(live: Callable[..., LiveSetup]) -> None:
    browser, _, _ = live()
    assert arm(browser, instrument="NSE:INFY").status_code == 404
    assert arm(browser).status_code == 200
    other = submit(browser, order(instrumentId="NSE:INFY"))
    assert (other.status_code, code(other)) == (403, "RISK_BLOCKED")


def test_a_wildcard_allowlist_accepts_any_nse_symbol_within_the_caps(
    live: Callable[..., LiveSetup],
) -> None:
    browser, broker, _ = live(live_allowed_instruments=["NSE:*"])
    broker.set_quote("NSE:INFY", BID, ASK)  # type: ignore[attr-defined]
    assert arm(browser, instrument="BSE:INFY").status_code in (400, 404)
    assert arm(browser, instrument="NSE:INFY").status_code == 200
    within = submit(browser, order(instrumentId="NSE:INFY"))
    assert within.status_code in (200, 201, 202), within.text
    assert broker.place_calls == 1
    over = submit(browser, order(instrumentId="NSE:INFY", quantity=2))
    assert (over.status_code, code(over)) == (403, "LIVE_LIMIT_EXCEEDED")
    assert broker.place_calls == 1  # the cap still applies to a wildcard-allowed symbol


def test_disarm_needs_no_step_up_and_is_idempotent(live: Callable[..., LiveSetup]) -> None:
    browser, _, _ = ready(live)
    db_rows(DB_URL or "", "UPDATE sessions SET step_up_until = NULL")
    for _ in range(2):
        response = browser.send("DELETE", ARMING, headers=browser.headers())
        assert (response.status_code, response.json()) == (200, {"armed": False})
    assert code(submit(browser)) == "STEP_UP_REQUIRED"


def test_limits_are_enforced_before_the_broker(live: Callable[..., LiveSetup]) -> None:
    browser, broker, _ = ready(live)
    too_many = submit(browser, order(quantity=2))
    assert (too_many.status_code, code(too_many)) == (403, "LIVE_LIMIT_EXCEEDED")
    too_dear = submit(browser, order(limitPricePaise=60_000))
    assert code(too_dear) == "LIVE_LIMIT_EXCEEDED"
    off_tick = submit(browser, order(limitPricePaise=ASK - 1))
    assert (off_tick.status_code, code(off_tick)) == (400, "INVALID_REQUEST")
    assert broker.place_calls == 0
    assert browser.get(ARMING).json()["ordersRemaining"] == 4  # refusals use no arming order


def test_the_daily_order_limit(live: Callable[..., LiveSetup]) -> None:
    browser, broker, _ = ready(live, live_max_orders_per_day=2)
    assert browser.get(ARMING).json()["ordersRemaining"] == 2
    assert submit(browser).status_code == 201
    assert submit(browser).status_code == 201
    assert code(submit(browser)) == "LIVE_ORDERS_NOT_ARMED"  # arming used up first
    again = arm(browser)
    assert (again.status_code, code(again)) == (403, "LIVE_LIMIT_EXCEEDED")
    assert broker.place_calls == 2


def test_outside_the_trading_window(live: Callable[..., LiveSetup]) -> None:
    # The fake clock starts at 11:30 IST, so an 11:00 close puts it after hours.
    browser, broker, _ = ready(live, live_window_end="11:00")
    response = submit(browser)
    assert (response.status_code, code(response)) == (403, "OUTSIDE_TRADING_WINDOW")
    assert broker.place_calls == 0


def test_a_stale_quote_fails_closed(live: Callable[..., LiveSetup]) -> None:
    browser, broker, _ = ready(live)
    broker.quote_age_seconds = 5
    response = submit(browser)
    assert (response.status_code, code(response)) == (403, "RISK_BLOCKED")
    assert broker.place_calls == 0
    assert browser.get(ARMING).json()["ordersRemaining"] == 4


# ------------------------------------------------------------------ happy path


def test_a_filled_ioc_buy_is_acknowledged_with_timing(live: Callable[..., LiveSetup]) -> None:
    browser, broker, _ = ready(live)
    key = str(uuid.uuid4())
    response = submit(browser, key=key)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["state"] == "acknowledged" and body["clientOrderId"] == key
    assert body["brokerOrderId"].startswith("SIM")
    assert set(body) <= {
        "clientOrderId",
        "state",
        "brokerOrderId",
        "filledQuantity",
        "createdAt",
        "updatedAt",
    }
    timing = response.headers["Server-Timing"]
    assert timing.startswith("app;dur=") and "broker;dur=" in timing
    assert broker.place_calls == 1
    placed = broker.orders()[0]
    assert placed.tag.startswith("FS") and len(placed.tag) == 20 and placed.tag.isalnum()
    # the lookup reports the exchange status and fill
    got = browser.get(f"{ORDERS}/{key}").json()
    assert got["exchangeStatus"] == "complete" and got["filledQuantity"] == 1
    assert got["averagePricePaise"] == ASK


def test_a_replay_returns_the_stored_result_without_a_second_order(
    live: Callable[..., LiveSetup],
) -> None:
    browser, broker, _ = ready(live)
    key = str(uuid.uuid4())
    first = submit(browser, key=key)
    again = submit(browser, key=key)
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["brokerOrderId"] == first.json()["brokerOrderId"]
    assert "Server-Timing" not in again.headers
    assert broker.place_calls == 1
    assert browser.get(ARMING).json()["ordersRemaining"] == 3


def test_the_same_key_for_a_different_order_conflicts(live: Callable[..., LiveSetup]) -> None:
    browser, broker, _ = ready(live)
    key = str(uuid.uuid4())
    assert submit(browser, key=key).status_code == 201
    other = submit(browser, order(side="SELL", limitPricePaise=BID), key=key)
    assert (other.status_code, code(other)) == (409, "IDEMPOTENCY_CONFLICT")
    assert broker.place_calls == 1


def test_the_idempotency_key_must_be_a_uuid(live: Callable[..., LiveSetup]) -> None:
    browser, broker, _ = ready(live)
    response = submit(browser, key="not-a-uuid")
    assert (response.status_code, code(response)) == (400, "INVALID_REQUEST")
    assert broker.place_calls == 0


def test_concurrent_requests_with_one_key_send_one_order(live: Callable[..., LiveSetup]) -> None:
    _browser, broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    owner = uuid.UUID(str(db_rows(DB_URL or "", "SELECT id FROM users")[0]["id"]))
    key = uuid.uuid4()
    body = LimitOrderIn(**order())

    async def both() -> list[Any]:
        return list(
            await asyncio.gather(service.submit(owner, key, body), service.submit(owner, key, body))
        )

    results = client.portal.call(both)  # type: ignore[union-attr]
    statuses = sorted(r.status_code for r in results)
    assert statuses[0] in (200, 202) and statuses[1] == 201  # replay may see it in flight
    assert broker.place_calls == 1
    rows = db_rows(DB_URL or "", "SELECT count(*) AS n FROM live_submissions")
    assert rows[0]["n"] == 1


# ---------------------------------------------------------------- broker outcomes


def test_a_definite_rejection_is_stored_and_replays_as_rejected(
    live: Callable[..., LiveSetup],
) -> None:
    browser, broker, _ = ready(live)
    broker.script_place("reject")
    key = str(uuid.uuid4())
    response = submit(browser, key=key)
    assert response.status_code == 422
    assert response.json()["state"] == "rejected"
    assert response.json()["rejectionCode"] == "BROKER_REJECTED"
    assert "brokerOrderId" not in response.json()
    again = submit(browser, key=key)
    assert (again.status_code, again.json()["state"]) == (200, "rejected")
    assert broker.place_calls == 1


def test_a_timeout_is_unknown_then_reconciled_by_tag_never_resent(
    live: Callable[..., LiveSetup],
) -> None:
    browser, broker, _ = ready(live)
    broker.script_place("timeout")  # the order reached the broker, the reply was lost
    key = str(uuid.uuid4())
    response = submit(browser, key=key)
    assert (response.status_code, response.json()["state"]) == (202, "unknown")
    again = submit(browser, key=key)  # a retry reconciles, it does not resend
    assert (again.status_code, again.json()["state"]) == (200, "acknowledged")
    assert again.json()["brokerOrderId"] == broker.orders()[0].broker_order_id
    assert broker.place_calls == 1


def test_a_malformed_reply_is_unknown_and_never_resent(live: Callable[..., LiveSetup]) -> None:
    browser, broker, _ = ready(live)
    broker.script_place("malformed")
    key = str(uuid.uuid4())
    assert submit(browser, key=key).json()["state"] == "unknown"
    got = browser.get(f"{ORDERS}/{key}").json()
    assert got["state"] == "acknowledged"  # the tag matches exactly one broker order
    assert broker.place_calls == 1


def test_a_lost_order_stays_unknown_for_review(live: Callable[..., LiveSetup]) -> None:
    browser, broker, _ = ready(live)
    broker.script_place("timeout_lost")
    key = str(uuid.uuid4())
    assert submit(browser, key=key).json()["state"] == "unknown"
    for _ in range(2):
        got = browser.get(f"{ORDERS}/{key}").json()
        assert got["state"] == "unknown" and "brokerOrderId" not in got
    assert broker.place_calls == 1 and broker.orders() == []


def test_the_dispatch_marker_is_recorded_before_the_broker_call(
    live: Callable[..., LiveSetup],
) -> None:
    browser, broker, _ = ready(live)
    seen: list[Any] = []
    original = broker.place

    async def spy(order_: Any) -> Any:
        seen.extend(
            await asyncio.to_thread(
                db_rows, DB_URL or "", "SELECT dispatch_started_at, state FROM live_submissions"
            )
        )
        return await original(order_)

    broker.place = spy  # type: ignore[method-assign,assignment]
    assert submit(browser).status_code == 201
    assert len(seen) == 1 and seen[0]["dispatch_started_at"] is not None
    assert seen[0]["state"] == "pending"


# ------------------------------------------------------------------------ lookup


def test_lookup_is_private_to_the_owner_and_validates_the_key(
    live: Callable[..., LiveSetup],
) -> None:
    browser, _, _ = ready(live)
    assert browser.get(f"{ORDERS}/{uuid.uuid4()}").status_code == 404
    assert browser.get(f"{ORDERS}/nope").status_code == 400


# ------------------------------------------------------------------------- cancel


def resting_order(browser: Browser, broker: SimulatedBroker) -> str:
    key = str(uuid.uuid4())
    response = submit(browser, order(validity="DAY", limitPricePaise=ASK - 100), key=key)
    assert response.status_code == 201, response.text
    assert browser.get(f"{ORDERS}/{key}").json()["exchangeStatus"] == "open"
    return key


def test_cancel_an_open_order(live: Callable[..., LiveSetup]) -> None:
    browser, broker, _ = ready(live)
    key = resting_order(browser, broker)
    response = browser.send("POST", f"{ORDERS}/{key}/cancel", headers=browser.headers())
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["exchangeStatus"] == "cancelled" and body["cancelState"] == "confirmed"
    assert broker.cancel_calls == 1
    again = browser.send("POST", f"{ORDERS}/{key}/cancel", headers=browser.headers())
    assert (again.status_code, code(again)) == (409, "ORDER_NOT_OPEN")
    assert broker.cancel_calls == 1


def test_a_filled_order_cannot_be_cancelled(live: Callable[..., LiveSetup]) -> None:
    browser, broker, _ = ready(live)
    key = str(uuid.uuid4())
    assert submit(browser, key=key).status_code == 201
    response = browser.send("POST", f"{ORDERS}/{key}/cancel", headers=browser.headers())
    assert (response.status_code, code(response)) == (409, "ORDER_NOT_OPEN")
    assert broker.cancel_calls == 0


def test_a_cancel_timeout_is_unknown_until_the_broker_says(
    live: Callable[..., LiveSetup],
) -> None:
    browser, broker, _ = ready(live)
    key = resting_order(browser, broker)
    broker.script_cancel("timeout")
    response = browser.send("POST", f"{ORDERS}/{key}/cancel", headers=browser.headers())
    assert (response.status_code, response.json()["cancelState"]) == (202, "unknown")
    assert response.json()["exchangeStatus"] == "open"
    retry = browser.send("POST", f"{ORDERS}/{key}/cancel", headers=browser.headers())
    assert (
        retry.json()["cancelState"] == "confirmed" and retry.json()["exchangeStatus"] == "cancelled"
    )


def test_cancel_and_lookup_work_while_disarmed_and_killed(live: Callable[..., LiveSetup]) -> None:
    browser, broker, _ = ready(live)
    key = resting_order(browser, broker)
    killed = browser.send(
        "PUT", KILL, headers=browser.headers(), json={"engaged": True, "revision": 0}
    )
    assert killed.status_code == 200
    assert browser.get(ARMING).json() == {"armed": False}
    cancel = browser.send("POST", f"{ORDERS}/{key}/cancel", headers=browser.headers())
    assert cancel.status_code == 202 and cancel.json()["exchangeStatus"] == "cancelled"
    assert browser.get(f"{ORDERS}/{key}").status_code == 200


# -------------------------------------------------------------------- kill switch


def test_the_kill_switch_blocks_new_orders_and_arming(live: Callable[..., LiveSetup]) -> None:
    browser, broker, _ = ready(live)
    assert browser.get(KILL).json()["engaged"] is False
    response = browser.send(
        "PUT", KILL, headers=browser.headers(), json={"engaged": True, "revision": 0}
    )
    assert response.status_code == 200
    state = response.json()
    assert state["engaged"] and state["revision"] == 1 and state["updatedBy"] == "owner"
    assert code(submit(browser)) in {"LIVE_KILL_SWITCH_ENGAGED", "LIVE_ORDERS_NOT_ARMED"}
    assert code(arm(browser)) == "LIVE_KILL_SWITCH_ENGAGED"
    assert broker.place_calls == 0


def test_engaging_needs_no_step_up_but_releasing_does(live: Callable[..., LiveSetup]) -> None:
    browser, _, _ = live()
    db_rows(DB_URL or "", "UPDATE sessions SET step_up_until = NULL")
    engaged = browser.send(
        "PUT", KILL, headers=browser.headers(), json={"engaged": True, "revision": 0}
    )
    assert engaged.status_code == 200
    release = browser.send(
        "PUT", KILL, headers=browser.headers(), json={"engaged": False, "revision": 1}
    )
    assert (release.status_code, code(release)) == (403, "STEP_UP_REQUIRED")


def test_kill_switch_revisions_guard_concurrent_changes(
    live: Callable[..., LiveSetup], clock: FakeClock
) -> None:
    browser, _, _ = live()
    assert (
        browser.send(
            "PUT", KILL, headers=browser.headers(), json={"engaged": True, "revision": 0}
        ).status_code
        == 200
    )
    stale = browser.send(
        "PUT", KILL, headers=browser.headers(), json={"engaged": False, "revision": 0}
    )
    assert (stale.status_code, code(stale)) == (409, "REVISION_CONFLICT")
    open_step_up(clock)
    ok = browser.send(
        "PUT", KILL, headers=browser.headers(), json={"engaged": False, "revision": 1}
    )
    assert ok.status_code == 200 and ok.json()["engaged"] is False and ok.json()["revision"] == 2
    assert arm(browser).status_code == 200  # releasing does not arm, but arming works again


def test_the_audit_trail_records_arming_orders_and_the_kill_switch(
    live: Callable[..., LiveSetup],
) -> None:
    browser, broker, _ = ready(live)
    assert submit(browser).status_code == 201
    browser.send("PUT", KILL, headers=browser.headers(), json={"engaged": True, "revision": 0})
    actions = {r["action"] for r in db_rows(DB_URL or "", "SELECT action FROM audit_events")}
    assert {"live.armed", "live.order.reserved", "live.kill_switch.engaged"} <= actions
    metadata = db_rows(
        DB_URL or "",
        "SELECT metadata_redacted FROM audit_events WHERE action = 'live.order.reserved'",
    )[0]["metadata_redacted"]
    assert "tag" not in metadata and "token" not in str(metadata).lower()
    assert broker.place_calls == 1
    _ = timedelta  # keep the import used by future clock-based cases


# ------------------------------------------------------- overlap and recovery


def _owner() -> uuid.UUID:
    return uuid.UUID(str(db_rows(DB_URL or "", "SELECT id FROM users")[0]["id"]))


def test_arm_and_kill_switch_wait_for_the_account_lock(live: Callable[..., LiveSetup]) -> None:
    """Hold the per-account lock in another transaction: both controls must wait
    for it, and whichever order they then run in, arming ends up off."""
    _browser, _broker, client = live()
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    owner = _owner()

    async def scenario() -> tuple[bool, bool, Any, Any]:
        async with service._sessions() as holder, holder.begin():
            await service._lock_account(holder, owner)
            arm_task = asyncio.create_task(
                service.arm(owner, instrument_id=SBIN, duration_seconds=600, max_orders=2)
            )
            kill_task = asyncio.create_task(
                service.set_kill_switch(owner, engaged=True, revision=0)
            )
            waiting = text(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
            )
            for _ in range(200):  # both sessions must be queued behind the held lock
                if (await holder.execute(waiting)).scalar_one() >= 2:
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("both controls never reached the account lock")
            blocked = (not arm_task.done(), not kill_task.done())
        arm_result = (await asyncio.gather(arm_task, return_exceptions=True))[0]
        await kill_task  # the kill switch must succeed whichever order they run in
        return blocked[0], blocked[1], arm_result, await service.get_arming(owner)

    arm_blocked, kill_blocked, arm_result, arming = client.portal.call(scenario)  # type: ignore[union-attr]
    assert arm_blocked and kill_blocked
    assert arm_result is not None
    assert arming.armed is False
    kill = client.portal.call(service.get_kill_switch, owner)  # type: ignore[union-attr]
    assert kill.engaged is True


def test_arming_and_engaging_the_kill_switch_overlap_safely(live: Callable[..., LiveSetup]) -> None:
    _browser, _broker, client = live()
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    owner = _owner()

    async def race() -> None:
        results = await asyncio.gather(
            service.arm(owner, instrument_id=SBIN, duration_seconds=600, max_orders=2),
            service.set_kill_switch(owner, engaged=True, revision=0),
            return_exceptions=True,
        )
        assert not isinstance(results[1], BaseException)

    client.portal.call(race)  # type: ignore[union-attr]
    arming = client.portal.call(service.get_arming, owner)  # type: ignore[union-attr]
    assert arming.armed is False  # an engaged switch never leaves live arming


def test_a_retry_with_the_last_allowance_replays_instead_of_failing(
    live: Callable[..., LiveSetup],
) -> None:
    browser, broker, client = live()
    assert arm(browser, orders=1).status_code == 200
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    owner, key, body = _owner(), uuid.uuid4(), LimitOrderIn(**order())

    async def both() -> list[Any]:
        return list(
            await asyncio.gather(service.submit(owner, key, body), service.submit(owner, key, body))
        )

    results = client.portal.call(both)  # type: ignore[union-attr]
    statuses = sorted(r.status_code for r in results)
    assert statuses[0] in (200, 202) and statuses[1] == 201  # replay may see it in flight
    assert broker.place_calls == 1


def test_arming_ending_during_the_quote_wait_blocks_dispatch(
    live: Callable[..., LiveSetup], clock: FakeClock
) -> None:
    browser, broker, _ = live()
    assert arm(browser, seconds=60).status_code == 200
    original = broker.quote

    async def slow_quote(instrument_id: str) -> Any:
        clock.advance(61)  # arming ends while the quote is being fetched
        return await original(instrument_id)

    broker.quote = slow_quote  # type: ignore[method-assign]
    response = submit(browser)
    assert (response.status_code, code(response)) == (403, "LIVE_ORDERS_NOT_ARMED")
    assert broker.place_calls == 0


def test_arming_ending_during_the_kill_switch_read_blocks_dispatch(
    live: Callable[..., LiveSetup], clock: FakeClock
) -> None:
    browser, broker, client = live()
    assert arm(browser, seconds=60).status_code == 200
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    original_check, original_sessions = service._check_dispatch, service._sessions
    armed = {"on": False}

    def sessions() -> Any:
        if armed["on"]:
            armed["on"] = False
            clock.advance(61)  # arming ends while the kill switch is being read
        return original_sessions()

    async def check(row: Any, reserved: Any) -> None:
        armed["on"] = True
        await original_check(row, reserved)

    service._sessions, service._check_dispatch = sessions, check
    response = submit(browser)
    assert (response.status_code, code(response)) == (403, "OUTSIDE_TRADING_WINDOW")
    assert broker.place_calls == 0


def test_an_engage_and_release_while_dispatch_reads_close_voids_the_reservation(
    live: Callable[..., LiveSetup],
) -> None:
    browser, broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    owner = _owner()
    original_check, original_sessions = service._check_dispatch, service._sessions
    state = {"watch": False}

    class Racing:
        def __init__(self) -> None:
            self.inner = original_sessions()

        async def __aenter__(self) -> Any:
            return await self.inner.__aenter__()

        async def __aexit__(self, *exc: Any) -> Any:
            result = await self.inner.__aexit__(*exc)
            if state["watch"]:  # the dispatch reads are done; both changes land now
                state["watch"] = False
                on = await service.set_kill_switch(owner, engaged=True, revision=0)
                await service.set_kill_switch(owner, engaged=False, revision=on.revision)
            return result

    def sessions() -> Any:
        return Racing()

    async def check(row: Any, reserved: Any) -> None:
        service._sessions = sessions
        state["watch"] = True
        try:
            await original_check(row, reserved)
        finally:
            service._sessions = original_sessions

    service._check_dispatch = check
    response = submit(browser)
    assert (response.status_code, code(response)) == (403, "LIVE_KILL_SWITCH_ENGAGED")
    assert broker.place_calls == 0


def test_an_engage_and_release_after_reservation_voids_the_reservation(
    live: Callable[..., LiveSetup],
) -> None:
    browser, broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    owner = _owner()
    original_check = service._check_dispatch

    async def check(row: Any, reserved: Any) -> None:
        engaged = await service.set_kill_switch(owner, engaged=True, revision=reserved[0])
        await service.set_kill_switch(owner, engaged=False, revision=engaged.revision)
        await original_check(row, reserved)

    service._check_dispatch = check
    response = submit(browser)
    assert (response.status_code, code(response)) == (403, "LIVE_ORDERS_NOT_ARMED")
    assert broker.place_calls == 0
    service._check_dispatch = original_check
    assert arm(browser, seconds=60).status_code == 200  # a fresh arming can submit again
    assert submit(browser).status_code == 201
    assert broker.place_calls == 1


def test_an_engage_in_progress_stops_a_dispatch_before_it_commits(
    live: Callable[..., LiveSetup],
) -> None:
    _browser, broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    owner, body = _owner(), LimitOrderIn(**order())
    original = service._set_kill_switch
    commit_held = asyncio.Event()

    async def slow_engage(*args: Any, **kwargs: Any) -> Any:
        await commit_held.wait()  # the engage has begun but has not committed
        return await original(*args, **kwargs)

    service._set_kill_switch = slow_engage

    async def scenario() -> int:
        engage = asyncio.create_task(service.set_kill_switch(owner, engaged=True, revision=0))
        await asyncio.sleep(0)  # let the engage start; the database still says released
        try:
            await service.submit(owner, uuid.uuid4(), body)
            status = 0
        except Exception as exc:
            status = getattr(exc, "status_code", -1)
        commit_held.set()
        await engage
        return status

    assert client.portal.call(scenario) == 403  # type: ignore[union-attr]
    assert broker.place_calls == 0


def test_a_failed_engage_does_not_clear_an_overlapping_engage(
    live: Callable[..., LiveSetup],
) -> None:
    _browser, broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    owner, body = _owner(), LimitOrderIn(**order())
    original = service._set_kill_switch
    release = asyncio.Event()
    calls = {"n": 0}

    async def engage(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("second engage fails")  # fails while the first is in progress
        await release.wait()
        return await original(*args, **kwargs)

    service._set_kill_switch = engage

    async def scenario() -> int:
        first = asyncio.create_task(service.set_kill_switch(owner, engaged=True, revision=0))
        await asyncio.sleep(0)  # the first engage is now in progress
        with pytest.raises(RuntimeError):
            await service.set_kill_switch(owner, engaged=True, revision=0)
        try:
            await service.submit(owner, uuid.uuid4(), body)
            status = 0
        except Exception as exc:
            status = getattr(exc, "status_code", -1)
        release.set()
        await first
        return status

    assert client.portal.call(scenario) == 403  # type: ignore[union-attr]
    assert broker.place_calls == 0


def test_a_cancelled_engage_caller_still_publishes_the_committed_change(
    live: Callable[..., LiveSetup],
) -> None:
    _browser, _broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    owner = _owner()
    original = service._set_kill_switch
    go = asyncio.Event()

    async def slow(*args: Any, **kwargs: Any) -> Any:
        await go.wait()
        return await original(*args, **kwargs)

    service._set_kill_switch = slow

    async def scenario() -> tuple[bool, bool]:
        caller = asyncio.create_task(service.set_kill_switch(owner, engaged=True, revision=0))
        await asyncio.sleep(0.05)
        caller.cancel()  # the request is cancelled while the engage is in flight
        with pytest.raises(asyncio.CancelledError):
            await caller
        go.set()
        for _ in range(200):
            await asyncio.sleep(0.01)
            if owner in service._engaged:
                break
        return owner in service._engaged, not service._engaging

    assert client.portal.call(scenario) == (True, True)  # type: ignore[union-attr]


def test_a_slow_release_cannot_undo_a_newer_engage(
    live: Callable[..., LiveSetup],
) -> None:
    _browser, _broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    owner = _owner()
    original = service._set_kill_switch
    hold = asyncio.Event()

    async def slow_release(*args: Any, **kwargs: Any) -> Any:
        out = await original(*args, **kwargs)  # the release commits first
        if not kwargs["engaged"]:
            await hold.wait()  # ...then stalls during its own cleanup
        return out

    service._set_kill_switch = slow_release

    async def scenario() -> bool:
        first = await service.set_kill_switch(owner, engaged=True, revision=0)
        release = asyncio.create_task(
            service.set_kill_switch(owner, engaged=False, revision=first.revision)
        )
        for _ in range(200):  # wait until the release has committed
            await asyncio.sleep(0.01)
            if (await service.get_kill_switch(owner)).revision > first.revision:
                break
        latest = (await service.get_kill_switch(owner)).revision
        await service.set_kill_switch(owner, engaged=True, revision=latest)
        hold.set()
        await release
        return owner in service._engaged

    assert client.portal.call(scenario) is True  # type: ignore[union-attr]


def test_a_late_definitive_rejection_settles_an_unknown_order(
    live: Callable[..., LiveSetup],
) -> None:
    browser, _broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    key = uuid.uuid4()
    assert submit(browser, key=str(key)).status_code == 201
    row = client.portal.call(service._record_outcome, key, "rejected", None)  # type: ignore[union-attr]
    assert row.state == "acknowledged"  # an acknowledgement is never overwritten


def test_a_late_definitive_rejection_resolves_a_row_marked_unknown(
    live: Callable[..., LiveSetup],
) -> None:
    browser, broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    broker.script_place("timeout_lost")
    key = uuid.uuid4()
    assert submit(browser, key=str(key)).json()["state"] == "unknown"
    row = client.portal.call(service._record_outcome, key, "rejected", None)  # type: ignore[union-attr]
    assert (row.state, row.rejection_code) == ("rejected", "BROKER_REJECTED")
    again = submit(browser, key=str(key))
    assert (again.status_code, again.json()["state"]) == (200, "rejected")


def test_a_rejection_arriving_while_a_lookup_marked_the_order_unknown(
    live: Callable[..., LiveSetup], clock: FakeClock
) -> None:
    _browser, broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    owner, key, body = _owner(), uuid.uuid4(), LimitOrderIn(**order())
    broker.script_place("reject")
    in_flight, release = asyncio.Event(), asyncio.Event()
    original_place = broker.place

    async def held_place(placed: Any) -> Any:
        in_flight.set()
        await release.wait()  # hold placement until the lookup has run
        return await original_place(placed)

    broker.place = held_place  # type: ignore[method-assign,assignment]

    async def scenario() -> tuple[Any, Any, Any]:
        first = asyncio.create_task(service.submit(owner, key, body))
        await asyncio.wait_for(in_flight.wait(), 10)  # placement is in flight
        clock.advance(31)  # past the pending grace period
        lookup = await service.get_submission(owner, key)
        release.set()
        result = await first
        replay = await service.submit(owner, key, body)
        return lookup, result, replay

    lookup, result, replay = client.portal.call(scenario)  # type: ignore[union-attr]
    assert lookup.state == "unknown"  # the lookup could not yet prove the order was not sent
    assert (result.status_code, result.submission.state) == (422, "rejected")
    assert (replay.status_code, replay.submission.state) == (200, "rejected")


def test_a_stale_exchange_snapshot_cannot_restore_a_cancelled_order(
    live: Callable[..., LiveSetup], clock: FakeClock
) -> None:
    browser, broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    key = resting_order(browser, broker)
    uid, owner = uuid.UUID(key), _owner()

    async def scenario() -> Any:
        async with service._sessions() as db:
            stale = await db.get(LiveSubmission, uid)  # a lookup read this while open
        assert stale is not None and stale.exchange_status == "open"
        open_state = ExchangeState(stale.broker_order_id or "", "open", 0, None, clock.now)
        await service.cancel(owner, uid)  # the cancellation lands meanwhile
        return await service._apply_state(
            stale,
            state="acknowledged",
            broker_order_id=stale.broker_order_id,
            exchange=open_state,
            now=clock.now,
            expect=("acknowledged",),
        )

    open_step_up(clock)
    result = client.portal.call(scenario)  # type: ignore[union-attr]
    assert result.exchange_status == "cancelled"  # the older reading did not win
    assert browser.get(f"{ORDERS}/{key}").json()["exchangeStatus"] == "cancelled"


def test_an_interrupted_cancel_does_not_block_a_later_attempt(
    live: Callable[..., LiveSetup], clock: FakeClock
) -> None:
    browser, broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    key = resting_order(browser, broker)
    owner = _owner()

    async def interrupted(broker_order_id: str) -> None:
        raise asyncio.CancelledError  # the request is cancelled after the claim committed

    original = broker.cancel
    broker.cancel = interrupted  # type: ignore[method-assign]

    async def first_attempt() -> str:
        try:
            await service.cancel(owner, uuid.UUID(key))
        except asyncio.CancelledError:
            return "interrupted"
        return "finished"

    assert client.portal.call(first_attempt) == "interrupted"  # type: ignore[union-attr]
    state = db_rows(DB_URL or "", "SELECT cancel_state FROM live_submissions")[0]["cancel_state"]
    assert state == "unknown"  # the claim was released, not left as requested
    broker.cancel = original  # type: ignore[method-assign]
    open_step_up(clock)
    retried = browser.send("POST", f"{ORDERS}/{key}/cancel", headers=browser.headers())
    assert retried.status_code == 202 and retried.json()["cancelState"] == "confirmed"


def test_a_stale_cancel_claim_does_not_block_a_retry(
    live: Callable[..., LiveSetup], clock: FakeClock
) -> None:
    browser, broker, _ = ready(live)
    key = resting_order(browser, broker)
    db_rows(
        DB_URL or "",
        "UPDATE live_submissions SET cancel_state = 'requested', cancel_requested_at = :now WHERE id = :k",
        k=uuid.UUID(key),
        now=clock.now,
    )
    fresh = browser.send("POST", f"{ORDERS}/{key}/cancel", headers=browser.headers())
    assert fresh.status_code == 202 and broker.cancel_calls == 0  # claim is recent
    clock.advance(31)
    open_step_up(clock)
    retried = browser.send("POST", f"{ORDERS}/{key}/cancel", headers=browser.headers())
    assert retried.status_code == 202 and broker.cancel_calls == 1


def test_lookup_stays_available_when_new_orders_are_disabled(
    live: Callable[..., LiveSetup],
) -> None:
    browser, _, _ = ready(live)
    key = str(uuid.uuid4())
    assert submit(browser, key=key).status_code == 201
    off, _, _ = live(live_orders_enabled=False)
    assert off.get(f"{ORDERS}/{key}").status_code == 200
    assert (submit(off).status_code, code(submit(off))) == (503, "LIVE_ORDERS_UNAVAILABLE")


def test_simulated_order_ids_do_not_repeat_across_brokers(clock: FakeClock) -> None:
    first, second = SimulatedBroker(clock), SimulatedBroker(clock)
    assert first._run_id != second._run_id

    async def scenario() -> None:
        def order(tag: str) -> BrokerOrder:
            return BrokerOrder(tag, "NSE:SBIN", "BUY", 1, 9000, "MIS", "DAY")

        for broker in (first, second):
            broker.set_quote("NSE:SBIN", 9900, 10000)  # a DAY bid below the market rests open
        old = (await first.place(order("FSOLD"))).broker_order_id
        new = (await second.place(order("FSNEW"))).broker_order_id
        assert old != new
        before = await second.order_state(new)
        assert before is not None and before.status == "open"
        assert await second.order_state(old) is None  # an old id never reads a new order
        with pytest.raises(BrokerRejected):
            await second.cancel(old)
        assert await second.order_state(new) == before  # cancelling it left the new order alone

    asyncio.run(scenario())


@pytest.mark.parametrize("newer_state", ["requested", "confirmed"])
def test_a_cancel_that_lost_its_claim_does_not_overwrite_the_newer_result(
    live: Callable[..., LiveSetup], clock: FakeClock, newer_state: str
) -> None:
    browser, broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    key = resting_order(browser, broker)
    claim = clock.now
    newer = claim + timedelta(seconds=40)
    db_rows(
        DB_URL or "",
        "UPDATE live_submissions SET cancel_state = :s, cancel_requested_at = :t WHERE id = :k",
        s=newer_state,
        t=newer,
        k=uuid.UUID(key),
    )
    client.portal.call(  # type: ignore[union-attr]
        lambda: service._set_cancel_state(uuid.UUID(key), "unknown", claim=claim)
    )
    row = db_rows(DB_URL or "", "SELECT cancel_state, cancel_requested_at FROM live_submissions")[0]
    assert (row["cancel_state"], row["cancel_requested_at"]) == (newer_state, newer)


def test_the_claim_holder_can_complete_its_cancel(
    live: Callable[..., LiveSetup], clock: FakeClock
) -> None:
    browser, broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    key = resting_order(browser, broker)
    claim = clock.now
    db_rows(
        DB_URL or "",
        "UPDATE live_submissions SET cancel_state = 'requested', cancel_requested_at = :t"
        " WHERE id = :k",
        t=claim,
        k=uuid.UUID(key),
    )
    client.portal.call(  # type: ignore[union-attr]
        lambda: service._set_cancel_state(uuid.UUID(key), "confirmed", claim=claim)
    )
    rows = db_rows(DB_URL or "", "SELECT cancel_state FROM live_submissions")
    assert rows[0]["cancel_state"] == "confirmed"


def test_a_kill_switch_engaged_after_reservation_stops_dispatch(
    live: Callable[..., LiveSetup],
) -> None:
    browser, broker, client = ready(live)
    service = client.app.state.live_orders  # type: ignore[attr-defined]
    owner = _owner()
    original = service._check_dispatch

    async def engage_then_check(row: Any, reserved: Any) -> None:
        await service.set_kill_switch(owner, engaged=True, revision=0)
        await original(row, reserved)

    service._check_dispatch = engage_then_check
    key = str(uuid.uuid4())
    response = submit(browser, key=key)
    assert (response.status_code, code(response)) == (403, "LIVE_KILL_SWITCH_ENGAGED")
    assert broker.place_calls == 0
    stored = browser.get(f"{ORDERS}/{key}").json()
    assert (stored["state"], stored["rejectionCode"]) == ("rejected", "KILL_SWITCH_ENGAGED")
