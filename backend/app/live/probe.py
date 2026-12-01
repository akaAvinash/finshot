"""Latency probes: buy, hold, then sell one position and time every hop.

The probe runs on the server, so browser and tunnel time never enter the order
timings. The buy is a normal submission (every entry gate, the same dispatch
marker and unknown-outcome rules). The sell is authorized by the probe that
bought: it only reduces that position, so arming expiry, disarm, the kill
switch, the window end and the daily limit never block it. A sell is sent at
most once and never retried. Any failure that can leave a position open ends the
probe as `exit_failed`, engages the kill switch and alerts the owner, who then
exits by hand.

Marks T0 to T8 come from one monotonic clock (`perf_counter_ns`) and are stored
as microseconds after T0."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import structlog
from sqlalchemy import select, update

from app.core.errors import ApiError
from app.live.broker import TERMINAL_STATUSES, Quote
from app.live.models import PROBE_ACTIVE_STATES, LiveProbe, LiveSubmission
from app.live.schemas import LatencyProbeIn, LatencyProbeOut, LimitOrderIn, ProbeTimingsOut
from app.live.service import LiveOrderService

logger = structlog.get_logger(__name__)

# How long a buy or an unknown outcome may stay unresolved before the probe gives up.
BUY_RESOLVE_SECONDS = 60.0
# The sell must be complete this long after it is dispatched.
SELL_COMPLETE_SECONDS = 5.0
# After giving up on a buy, keep looking this long for a late fill, to alert the owner.
LATE_FILL_WATCH_SECONDS = 900.0
_POLL_SECONDS = 0.05
# IOC limit buffer in basis points around the quote the order is priced from. A bare
# limit at the quote only fills if the price is unchanged 100-200 ms later, which
# fast stocks rarely are. The exchange still fills at the best available price.
IOC_BUFFER_BPS = 50
_LATE_POLL_SECONDS = 5.0

Alert = Callable[[str, dict[str, object]], None]
Sleep = Callable[[float], Awaitable[None]]


def _default_alert(code: str, details: dict[str, object]) -> None:
    logger.error("live_probe_alert", code=code, **details)


@dataclass(frozen=True)
class ProbeStart:
    probe: LatencyProbeOut
    status_code: int


def _probe_hash(user_id: uuid.UUID, body: LatencyProbeIn) -> str:
    return hashlib.sha256(
        json.dumps(
            [
                str(user_id),
                body.instrument_id,
                body.quantity,
                body.product,
                body.max_buy_price_paise,
                body.hold_seconds,
            ],
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def _span(marks: dict[str, int], start: str, end: str) -> int | None:
    if start in marks and end in marks:
        return max(marks[end] - marks[start], 0)
    return None


def probe_out(row: LiveProbe) -> LatencyProbeOut:
    m = {"t0": 0, **row.marks}
    return LatencyProbeOut(
        probe_id=row.id,
        state=row.state,
        instrument_id=row.instrument_id,
        quantity=row.quantity,
        hold_seconds=row.hold_seconds,
        buy_client_order_id=row.buy_client_order_id,
        sell_client_order_id=row.sell_client_order_id,
        failure_code=row.failure_code,
        realized_pnl_paise=row.realized_pnl_paise,
        timings=ProbeTimingsOut(
            app_us=_span(m, "t0", "t2"),
            reservation_us=_span(m, "t0", "t1"),
            buy_ack_us=_span(m, "t2", "t3"),
            buy_open_us=_span(m, "t2", "t4"),
            buy_fill_us=_span(m, "t2", "t5"),
            buy_total_us=_span(m, "t0", "t5"),
            sell_ack_us=_span(m, "t6", "t7"),
            sell_fill_us=_span(m, "t6", "t8"),
            sell_total_us=_span(m, "t6", "t8"),
        ),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class LiveProbeService:
    def __init__(
        self,
        orders: LiveOrderService,
        *,
        alert: Alert | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._orders = orders
        self._sessions = orders._sessions
        self._clock = orders._clock
        self._broker = orders._broker
        self._alert = alert or _default_alert
        self._sleep = sleep
        self._tasks: set[asyncio.Task[None]] = set()
        self._starts: set[asyncio.Task[ProbeStart]] = set()
        self._running: set[uuid.UUID] = set()  # probes a start or worker here owns
        self._supervised: set[uuid.UUID] = set()  # probes with a worker task here
        self._recovery_pending = False

    # --- start and read ------------------------------------------------------------
    async def start(self, user_id: uuid.UUID, key: uuid.UUID, body: LatencyProbeIn) -> ProbeStart:
        t0 = time.perf_counter_ns()
        digest = _probe_hash(user_id, body)
        if self._recovery_pending:
            raise ApiError(
                403, "RISK_BLOCKED", "Earlier probes are still being ended; try again shortly."
            )
        async with self._sessions() as db:
            existing = await db.get(LiveProbe, key)
        if existing is not None:
            return ProbeStart(self._replay(existing, user_id, digest), 200)

        quote = await self._orders.fresh_quote(body.instrument_id)
        if quote.ask_paise > body.max_buy_price_paise:
            raise ApiError(403, "RISK_BLOCKED", "The best ask is above the maximum buy price.")
        # Claim the key before anything is reserved (no await since the check), so a
        # concurrent start cannot run a second worker and recovery leaves it alone.
        if key in self._running:
            raise ApiError(409, "IDEMPOTENCY_CONFLICT", "That Idempotency-Key is in use.")
        self._running.add(key)
        # The claimed start runs as its own task, shielded from the request: a client
        # disconnect after the buy may have gone out must not stop it before the exit
        # worker is supervised.
        task = asyncio.create_task(self._guarded_start(user_id, key, body, digest, quote, t0))
        self._starts.add(task)

        def _finished(done: asyncio.Task[ProbeStart]) -> None:
            self._starts.discard(done)
            if key not in self._supervised:
                self._running.discard(key)  # no worker took over the claim
            if not done.cancelled():
                done.exception()  # retrieved, so an abandoned failure is not "never retrieved"

        task.add_done_callback(_finished)
        return await asyncio.shield(task)

    async def _guarded_start(
        self,
        user_id: uuid.UUID,
        key: uuid.UUID,
        body: LatencyProbeIn,
        digest: str,
        quote: Quote,
        t0: int,
    ) -> ProbeStart:
        try:
            return await self._start_claimed(user_id, key, body, digest, quote, t0)
        except asyncio.CancelledError:
            # Only shutdown cancels this task (requests are shielded from it). The buy may
            # have been sent with no worker yet: one best-effort attempt to end the probe,
            # as `_run` does; if that fails, startup recovery ends it.
            if key not in self._supervised:
                with contextlib.suppress(Exception):
                    await asyncio.shield(
                        self._fail_if_active(user_id, key, wait_for_kill_switch=False)
                    )
            raise

    async def _start_claimed(
        self,
        user_id: uuid.UUID,
        key: uuid.UUID,
        body: LatencyProbeIn,
        digest: str,
        quote: Quote,
        t0: int,
    ) -> ProbeStart:
        # The first read happened before the quote wait: another start may have created
        # (and even finished) this probe since. Replay it rather than reserve again.
        async with self._sessions() as db:
            existing = await db.get(LiveProbe, key)
        if existing is not None:
            return ProbeStart(self._replay(existing, user_id, digest), 200)
        now = self._clock()
        buy_key = uuid.uuid5(key, "buy")
        probe = LiveProbe(
            id=key,
            user_id=user_id,
            intent_hash=digest,
            state="buying",
            instrument_id=body.instrument_id,
            quantity=body.quantity,
            product=body.product,
            max_buy_price_paise=body.max_buy_price_paise,
            hold_seconds=body.hold_seconds,
            buy_client_order_id=buy_key,
            marks={},
            created_at=now,
            updated_at=now,
        )
        order = LimitOrderIn(
            instrument_id=body.instrument_id,
            side="BUY",
            quantity=body.quantity,
            limit_price_paise=_buy_limit(
                quote.ask_paise,
                body.max_buy_price_paise,
                self._orders.tick_paise(body.instrument_id),
            ),
            product="MIS",
            validity="IOC",
        )
        try:
            result = await self._orders._submit(
                user_id, buy_key, order, probe=probe, t_start=t0, quote=quote
            )
        except ApiError as exc:
            # A dispatch-time refusal means this request reserved the probe and nothing
            # was sent. A conflict means another request owns the probe: leave it alone.
            if exc.code != "IDEMPOTENCY_CONFLICT":
                await self._refuse(key)
            raise
        except Exception:
            # A non-API failure (for example while recording the broker outcome) can
            # leave a committed buy that may have been sent. Supervise it rather than
            # leave an open position with no exit; never submit a second buy.
            try:
                async with self._sessions() as db:
                    buy_state = (
                        await db.execute(
                            select(LiveSubmission.state).where(
                                LiveSubmission.id == buy_key, LiveSubmission.probe_id == key
                            )
                        )
                    ).scalar_one_or_none()
            except Exception:
                # The database is still down, so the buy's state is unknown: end any
                # active probe through retried recovery, and refuse entries until then.
                logger.exception("live_probe_lookup_failed_after_reservation", probe_id=str(key))
                self.retry_recovery()
                raise
            if buy_state is None:
                raise
            logger.exception("live_probe_submit_failed_after_reservation", probe_id=str(key))
            self._supervise(user_id, key, t0, {}, order, buy_state)
            return ProbeStart(await self._read(key), 202)
        if result.marks is None:
            # A concurrent start with this key created the probe and owns its run.
            async with self._sessions() as db:
                existing = await db.get(LiveProbe, key)
            if existing is None:
                raise ApiError(409, "IDEMPOTENCY_CONFLICT", "That Idempotency-Key is in use.")
            return ProbeStart(self._replay(existing, user_id, digest), 200)
        marks: dict[str, int] = {}
        if result.marks is not None:
            marks = {
                "t1": _us(result.marks[1] - t0),
                "t2": _us(result.marks[2] - t0),
                "t3": _us(result.marks[3] - t0),
            }
            try:
                await self._save(key, marks=marks)
            except Exception:  # timings are optional; the exit must still be supervised
                logger.exception("live_probe_marks_save_failed", probe_id=str(key))
        self._supervise(user_id, key, t0, marks, order, result.submission.state)
        return ProbeStart(await self._read(key), 202)

    def _supervise(
        self,
        user_id: uuid.UUID,
        key: uuid.UUID,
        t0: int,
        marks: dict[str, int],
        order: LimitOrderIn,
        buy_state: str,
    ) -> None:
        if key in self._supervised:
            return  # one worker per probe
        task = asyncio.create_task(self._run(user_id, key, t0, marks, order, buy_state))
        self._tasks.add(task)
        self._running.add(key)
        self._supervised.add(key)

        def _done(finished: asyncio.Task[None]) -> None:
            self._tasks.discard(finished)
            self._running.discard(key)
            self._supervised.discard(key)

        task.add_done_callback(_done)

    async def _refuse(self, probe_id: uuid.UUID) -> None:
        """End a probe whose own buy was recorded as rejected at dispatch (never
        sent). Anything else, such as a lost idempotency race, leaves the probe alone."""
        async with self._sessions() as db, db.begin():
            code = (
                await db.execute(
                    select(LiveSubmission.rejection_code).where(
                        LiveSubmission.id == uuid.uuid5(probe_id, "buy"),
                        LiveSubmission.probe_id == probe_id,
                        LiveSubmission.state == "rejected",
                        LiveSubmission.rejection_code.in_(_DISPATCH_REFUSALS),
                    )
                )
            ).first()
            if code is None:
                return
            failure = "KILL_SWITCH_ENGAGED" if code[0] == "KILL_SWITCH_ENGAGED" else "RISK_BLOCKED"
            await db.execute(
                update(LiveProbe)
                .where(LiveProbe.id == probe_id, LiveProbe.state.in_(PROBE_ACTIVE_STATES))
                .values(state="refused", failure_code=failure, updated_at=self._clock())
            )

    async def shutdown(self) -> None:
        """Cancel every running probe task and wait for each to record its end,
        so the database stays open until they have."""
        tasks = [*self._starts, *self._tasks]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _replay(self, row: LiveProbe, user_id: uuid.UUID, digest: str) -> LatencyProbeOut:
        if row.user_id != user_id or row.intent_hash != digest:
            raise ApiError(
                409, "IDEMPOTENCY_CONFLICT", "That Idempotency-Key was used for a different probe."
            )
        return probe_out(row)

    async def get(self, user_id: uuid.UUID, probe_id: uuid.UUID) -> LatencyProbeOut:
        async with self._sessions() as db:
            row = await db.get(LiveProbe, probe_id)
        if row is None or row.user_id != user_id:
            raise ApiError(404, "NOT_FOUND", "No such probe.")
        return probe_out(row)

    async def _read(self, probe_id: uuid.UUID) -> LatencyProbeOut:
        async with self._sessions() as db:
            row = (await db.execute(select(LiveProbe).where(LiveProbe.id == probe_id))).scalar_one()
        return probe_out(row)

    async def _save(self, probe_id: uuid.UUID, **values: object) -> None:
        marks = values.pop("marks", None)
        async with self._sessions() as db, db.begin():
            row = (
                await db.execute(
                    select(LiveProbe).where(LiveProbe.id == probe_id).with_for_update()
                )
            ).scalar_one()
            patch: dict[str, object] = {"updated_at": self._clock(), **values}
            if marks is not None:
                patch["marks"] = {**row.marks, **marks}  # type: ignore[dict-item]
            await db.execute(update(LiveProbe).where(LiveProbe.id == probe_id).values(**patch))

    # --- the run ----------------------------------------------------------------------
    async def _run(
        self,
        user_id: uuid.UUID,
        probe_id: uuid.UUID,
        t0: int,
        marks: dict[str, int],
        order: LimitOrderIn,
        buy_state: str,
    ) -> None:
        try:
            await self._flow(user_id, probe_id, t0, marks, order, buy_state)
        except asyncio.CancelledError:
            # Shutting down: one best-effort attempt. If the kill switch cannot be engaged
            # the probe stays active and startup recovery ends it.
            with contextlib.suppress(Exception):
                await asyncio.shield(
                    self._fail_if_active(user_id, probe_id, wait_for_kill_switch=False)
                )
            raise
        except Exception:
            logger.exception("live_probe_failed", probe_id=str(probe_id))
            try:
                await self._fail_if_active(user_id, probe_id)
            except Exception:
                # The cleanup failed too (typically the database is down), so the worker
                # is about to end with the probe still active. Recover in the background
                # until the probe is ended; restart recovery alone would leave an open
                # position unmanaged until the next boot. Nothing is sent from here.
                logger.exception("live_probe_cleanup_failed", probe_id=str(probe_id))
                self.retry_recovery()

    async def _fail_if_active(
        self, user_id: uuid.UUID, probe_id: uuid.UUID, *, wait_for_kill_switch: bool = True
    ) -> None:
        """An unexpected error or cancellation: whatever step the probe was in may
        have left a position, so end it as exit_failed unless it already ended."""
        async with self._sessions() as db:
            state = (
                await db.execute(select(LiveProbe.state).where(LiveProbe.id == probe_id))
            ).scalar_one_or_none()
        if state in PROBE_ACTIVE_STATES:
            await self._fail(
                user_id,
                probe_id,
                _CANCEL_CODES.get(state),
                wait_for_kill_switch=wait_for_kill_switch,
            )

    async def _flow(
        self,
        user_id: uuid.UUID,
        probe_id: uuid.UUID,
        t0: int,
        marks: dict[str, int],
        order: LimitOrderIn,
        buy_state: str,
    ) -> str:
        buy_key = uuid.uuid5(probe_id, "buy")
        if buy_state == "rejected":
            await self._save(probe_id, state="not_filled", failure_code="BUY_NOT_FILLED")
            return "not_filled"
        if buy_state != "acknowledged":
            await self._save(probe_id, state="reconciling")
        buy = await self._await_terminal(buy_key, BUY_RESOLVE_SECONDS, t0, ("t4", "t5"), probe_id)
        if buy is None:
            await self._give_up_on_buy(user_id, probe_id, buy_key)
            return "exit_failed"
        filled = buy.filled_quantity
        if filled < 1:
            await self._save(probe_id, state="not_filled", failure_code="BUY_NOT_FILLED")
            return "not_filled"
        await self._save(probe_id, state="holding", held_quantity=filled)
        async with self._sessions() as db:
            hold_seconds = (
                await db.execute(select(LiveProbe.hold_seconds).where(LiveProbe.id == probe_id))
            ).scalar_one()
        await self._sleep(hold_seconds)
        return await self._exit(user_id, probe_id, t0, order, buy, filled)

    async def _exit(
        self,
        user_id: uuid.UUID,
        probe_id: uuid.UUID,
        t0: int,
        order: LimitOrderIn,
        buy: LiveSubmission,
        filled: int,
    ) -> str:
        orders = self._orders
        if not orders._settings.live_orders_enabled:
            await self._fail(user_id, probe_id, "EXIT_NOT_DISPATCHED")
            return "exit_failed"
        try:
            position = await self._broker.net_position(order.instrument_id, "MIS")
            quote = await self._broker.quote(order.instrument_id)
        except Exception:
            await self._fail(user_id, probe_id, "EXIT_NOT_DISPATCHED")
            return "exit_failed"
        sell_qty = min(filled, position)
        if sell_qty < 1:
            await self._fail(user_id, probe_id, "POSITION_MISMATCH")
            return "exit_failed"
        if quote.bid_paise < 1:
            await self._fail(user_id, probe_id, "EXIT_NOT_DISPATCHED")
            return "exit_failed"
        sell_key = uuid.uuid5(probe_id, "sell")
        sell = LimitOrderIn(
            instrument_id=order.instrument_id,
            side="SELL",
            quantity=sell_qty,
            # No price floor: an exit is never price-blocked. The limit sits a little
            # below the bid so an IOC still fills when the bid moves while it travels.
            limit_price_paise=_sell_limit(quote.bid_paise, orders.tick_paise(order.instrument_id)),
            product="MIS",
            validity="IOC",
        )
        await self._save(probe_id, state="selling", sell_client_order_id=sell_key)
        result = await orders._submit(user_id, sell_key, sell, exit_probe_id=probe_id)
        if result.marks is not None:
            await self._save(
                probe_id,
                marks={"t6": _us(result.marks[2] - t0), "t7": _us(result.marks[3] - t0)},
            )
        if result.submission.state == "rejected":
            await self._fail(user_id, probe_id, "SELL_NOT_FILLED")
            return "exit_failed"
        done = await self._await_terminal(
            sell_key, SELL_COMPLETE_SECONDS, t0, (None, "t8"), probe_id
        )
        if done is None:
            unknown = result.submission.state != "acknowledged"
            await self._fail(
                user_id, probe_id, "SELL_OUTCOME_UNKNOWN" if unknown else "SELL_NOT_FILLED"
            )
            return "exit_failed"
        if done.exchange_status != "complete" or done.filled_quantity != sell_qty:
            await self._fail(user_id, probe_id, "SELL_NOT_FILLED")
            return "exit_failed"
        try:
            after = await self._broker.net_position(order.instrument_id, "MIS")
        except Exception:
            after = None
        if after is None or after < 0 or after != position - sell_qty:
            await self._fail(user_id, probe_id, "POSITION_MISMATCH", quantity=sell_qty)
            return "exit_failed"
        if sell_qty < filled:
            # The position was smaller than the buy filled: the capped sell went out,
            # but something outside the probe changed the position.
            await self._fail(user_id, probe_id, "POSITION_MISMATCH", quantity=filled - sell_qty)
            return "exit_failed"
        buy_avg = buy.average_price_paise or 0
        sell_avg = done.average_price_paise or 0
        await self._save(
            probe_id, state="completed", realized_pnl_paise=sell_qty * (sell_avg - buy_avg)
        )
        return "completed"

    async def _await_terminal(
        self,
        key: uuid.UUID,
        seconds: float,
        t0: int,
        mark_names: tuple[str | None, str],
        probe_id: uuid.UUID,
    ) -> LiveSubmission | None:
        """Poll a submission until its exchange status is terminal. Marks the
        first and the terminal observation; returns None after `seconds`."""
        open_mark, done_mark = mark_names
        deadline = time.monotonic() + seconds
        seen_open = False
        while True:
            async with self._sessions() as db:
                row = await db.get(LiveSubmission, key)
            if row is not None:
                row = await self._orders._reconcile(row)
                if row.state == "acknowledged" and row.exchange_status is not None:
                    now_us = _us(time.perf_counter_ns() - t0)
                    if open_mark and not seen_open:
                        seen_open = True
                        await self._save(probe_id, marks={open_mark: now_us})
                    if row.exchange_status in TERMINAL_STATUSES:
                        await self._save(probe_id, marks={done_mark: now_us})
                        return row
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(_POLL_SECONDS)

    # --- failure -------------------------------------------------------------------------
    async def _give_up_on_buy(
        self, user_id: uuid.UUID, probe_id: uuid.UUID, buy_key: uuid.UUID
    ) -> None:
        await self._fail(user_id, probe_id, "BUY_OUTCOME_UNKNOWN")
        task = asyncio.create_task(self._watch_late_fill(user_id, probe_id, buy_key))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _watch_late_fill(
        self, user_id: uuid.UUID, probe_id: uuid.UUID, buy_key: uuid.UUID
    ) -> None:
        """Reconciliation continues after the probe gave up. A fill found later is
        alerted, never sold automatically: the owner owns that exit."""
        deadline = time.monotonic() + LATE_FILL_WATCH_SECONDS
        while time.monotonic() < deadline:
            await asyncio.sleep(_LATE_POLL_SECONDS)
            try:
                async with self._sessions() as db:
                    row = await db.get(LiveSubmission, buy_key)
                if row is None:
                    return
                row = await self._orders._reconcile(row)
                if row.state == "acknowledged" and row.exchange_status in TERMINAL_STATUSES:
                    if row.filled_quantity > 0:
                        self._alert(
                            "PROBE_LATE_BUY_FILL",
                            {
                                "probe_id": str(probe_id),
                                "quantity": row.filled_quantity,
                                "user_id": str(user_id),
                            },
                        )
                    return
            except Exception:
                logger.warning("live_probe_late_fill_check_failed", probe_id=str(probe_id))

    async def _fail(
        self,
        user_id: uuid.UUID,
        probe_id: uuid.UUID,
        code: str | None,
        *,
        quantity: int | None = None,
        wait_for_kill_switch: bool = True,
    ) -> None:
        """End the probe as exit_failed: engage the kill switch and alert the
        owner. Nothing is retried and nothing is sent."""
        code = code or "EXIT_NOT_DISPATCHED"
        if not await self._is_active(probe_id):
            return  # it ended while recovery was working: never overwrite or alert
        # Stop new orders before the state shows failed. If the kill switch cannot be
        # engaged the probe stays active (its reservation held) and engagement is retried.
        delay = 1.0
        while not await self._engage_kill_switch(user_id):
            if not wait_for_kill_switch:
                # Startup recovery must not block: the caller retries in the background.
                raise RuntimeError("kill switch could not be engaged")
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30.0)
        async with self._sessions() as db, db.begin():
            ended = await db.execute(
                update(LiveProbe)
                .where(LiveProbe.id == probe_id, LiveProbe.state.in_(PROBE_ACTIVE_STATES))
                .values(state="exit_failed", failure_code=code, updated_at=self._clock())
            )
        if not ended.rowcount:
            return
        details: dict[str, object] = {"probe_id": str(probe_id), "failure_code": code}
        if quantity is not None:
            details["quantity"] = quantity
        self._alert("PROBE_EXIT_FAILED", details)

    async def _is_active(self, probe_id: uuid.UUID) -> bool:
        async with self._sessions() as db:
            state = (
                await db.execute(select(LiveProbe.state).where(LiveProbe.id == probe_id))
            ).scalar_one_or_none()
        return state in PROBE_ACTIVE_STATES

    async def _engage_kill_switch(self, user_id: uuid.UUID) -> bool:
        orders = self._orders
        for _ in range(5):
            try:
                current = await orders.get_kill_switch(user_id)
                if current.engaged:
                    return True
                await orders.set_kill_switch(
                    user_id,
                    engaged=True,
                    revision=current.revision,
                    updated_by="system",
                    reason="PROBE_EXIT_FAILED",
                )
                return True
            except ApiError as exc:
                if exc.code != "REVISION_CONFLICT":
                    break
            except Exception:
                break
        logger.error("live_probe_kill_switch_failed", user_id=str(user_id))
        self._alert("KILL_SWITCH_ENGAGE_FAILED", {"user_id": str(user_id)})
        return False

    # --- startup ------------------------------------------------------------------------
    async def recover(self, *, skip_running: bool = False) -> int:
        """A restart ends every in-flight probe: its position may be open, so each
        ends as exit_failed with the kill switch engaged and the owner alerted.
        Background retries pass skip_running so they leave live supervised probes be."""
        async with self._sessions() as db:
            rows = (
                await db.execute(
                    select(LiveProbe.id, LiveProbe.user_id, LiveProbe.state).where(
                        LiveProbe.state.in_(PROBE_ACTIVE_STATES)
                    )
                )
            ).all()
        for probe_id, user_id, state in rows:
            if skip_running and probe_id in self._running:
                continue
            await self._fail(
                user_id, probe_id, _CANCEL_CODES.get(state), wait_for_kill_switch=False
            )
        return len(rows)

    def retry_recovery(self) -> None:
        """Keep recovering in the background, with bounded backoff, until it works.
        New probes are refused until it has, so recovery needs no time cutoff."""
        self._orders.entries_blocked = True
        if self._recovery_pending:
            return
        self._recovery_pending = True
        task = asyncio.create_task(self._recover_until_done())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _recover_until_done(self) -> None:
        delay = 1.0
        while True:
            await asyncio.sleep(delay)
            try:
                await self.recover(skip_running=True)
                self._recovery_pending = False
                self._orders.entries_blocked = False
                return
            except Exception:
                logger.exception("live_probe_recovery_retry_failed")
                delay = min(delay * 2, 30.0)


_DISPATCH_REFUSALS = ("KILL_SWITCH_ENGAGED", "RISK_BLOCKED", "DISPATCH_EXPIRED")

_CANCEL_CODES = {
    "buying": "BUY_OUTCOME_UNKNOWN",
    "reconciling": "BUY_OUTCOME_UNKNOWN",
    "holding": "EXIT_NOT_DISPATCHED",
    "selling": "SELL_OUTCOME_UNKNOWN",
}


def _buy_limit(ask_paise: int, max_buy_paise: int, tick_paise: int) -> int:
    """The buy limit: the ask plus a small buffer, rounded up to a tick, never above
    the caller's maximum buy price (the ask itself is already known to be within it)."""
    padded = -(-ask_paise * (10_000 + IOC_BUFFER_BPS) // 10_000)  # ceil
    padded = -(-padded // tick_paise) * tick_paise
    cap = max_buy_paise // tick_paise * tick_paise  # never above the maximum, on a tick
    return max(ask_paise, min(padded, cap))


def _sell_limit(bid_paise: int, tick_paise: int) -> int:
    """The exit limit: the bid less a small buffer, rounded down to a tick, at least one
    tick so it stays a valid price."""
    padded = bid_paise * (10_000 - IOC_BUFFER_BPS) // 10_000
    padded = padded // tick_paise * tick_paise
    return max(tick_paise, min(padded, bid_paise))


def _us(nanoseconds: int) -> int:
    return max(nanoseconds // 1000, 0)
