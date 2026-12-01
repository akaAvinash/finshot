"""Live order submission, cancel, the arming window and the live kill switch.

The order path makes one database write before the broker is called: it
reserves the idempotency key, the account-scoped tag and the one-way dispatch
marker in a single transaction together with the gate checks. The marker is
never cleared, so a crash, timeout or malformed reply after it leaves the
outcome unknown and is reconciled against the broker order book by tag. It is
never resent.

Gates, in this order: kill switch, arming, instrument and trading window,
quantity, value, daily count, tick size, quote freshness. Cancel, lookup and
the kill switch skip the entry gates."""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import time as day_time
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import AuditEvent
from app.core.config import ALLOW_ANY_NSE, Settings
from app.core.errors import ApiError
from app.live.broker import (
    TERMINAL_STATUSES,
    BrokerOrder,
    BrokerRejected,
    BrokerUnknown,
    OrderBroker,
    Quote,
)
from app.live.models import (
    PROBE_ACTIVE_STATES,
    LiveArming,
    LiveKillSwitch,
    LiveProbe,
    LiveSubmission,
)
from app.live.schemas import ArmingOut, KillSwitchOut, LimitOrderIn, SubmissionOut

logger = structlog.get_logger(__name__)

IST = ZoneInfo("Asia/Kolkata")
# A pending submission younger than this may still be in flight in another
# request, so a lookup does not yet call it unknown.
PENDING_GRACE_SECONDS = 30
CANCEL_CLAIM_GRACE_SECONDS = 30
# A probe's exit order is dispatched at once; this only bounds a stuck reservation.
EXIT_DISPATCH_SECONDS = 60
# A probe needs this much trading window after its hold, before the buy.
PROBE_WINDOW_MARGIN_SECONDS = 60
# Margin after the window end within which a reservation can still dispatch.
_TAG_PREFIX = "FS"


@dataclass(frozen=True)
class SubmitResult:
    submission: SubmissionOut
    status_code: int
    # Milliseconds: request received to broker dispatch, and dispatch to the
    # broker's reply. None when no broker request was made.
    app_ms: float | None
    broker_ms: float | None
    # perf_counter_ns marks for probe timings: request start, reservation
    # committed, request sent, reply received. None when nothing was dispatched.
    marks: tuple[int, int, int, int] | None = None


def _uuid_hex_tag() -> str:
    return _TAG_PREFIX + secrets.token_hex(9).upper()  # 20 characters


def intent_hash(user_id: uuid.UUID, order: LimitOrderIn) -> str:
    normalized = json.dumps(
        [
            str(user_id),
            order.instrument_id,
            order.side,
            order.quantity,
            order.limit_price_paise,
            order.product,
            order.validity,
        ],
        separators=(",", ":"),
    )
    return hashlib.sha256(normalized.encode()).hexdigest()


def submission_out(row: LiveSubmission) -> SubmissionOut:
    acknowledged = row.state == "acknowledged"
    return SubmissionOut(
        client_order_id=row.id,
        state=row.state,
        broker_order_id=row.broker_order_id if acknowledged else None,
        rejection_code=row.rejection_code if row.state == "rejected" else None,
        exchange_status=row.exchange_status if acknowledged else None,
        cancel_state=row.cancel_state if acknowledged else None,
        filled_quantity=row.filled_quantity if acknowledged else None,
        average_price_paise=row.average_price_paise if acknowledged else None,
        exchange_updated_at=row.exchange_updated_at if acknowledged else None,
        probe_id=row.probe_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _status_for_existing(row: LiveSubmission) -> int:
    return 200 if row.state in ("acknowledged", "rejected") else 202


class _AlreadyReserved(Exception):
    """The idempotency key was stored by a concurrent request."""


def _error(status: int, code: str, message: str) -> ApiError:
    return ApiError(status, code, message)


class LiveOrderService:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        broker: OrderBroker,
        clock: Callable[[], datetime],
    ) -> None:
        self._settings = settings
        self._sessions = session_factory
        self._broker = broker
        self._clock = clock
        # Set while probe recovery is unfinished: no new entry orders, exits still go.
        self.entries_blocked = False
        # In-process view of the kill switch, read with no await before place(): owners
        # with an engage in progress (a count, so overlapping engages cannot clear each
        # other) and owners whose engage this process has committed.
        self._engaging: dict[uuid.UUID, int] = {}
        self._engaged: set[uuid.UUID] = set()
        self._kill_rev: dict[uuid.UUID, int] = {}  # newest revision applied to _engaged

    # --- helpers -------------------------------------------------------------
    def require_enabled(self) -> None:
        if not self._settings.live_orders_enabled:
            raise _error(503, "LIVE_ORDERS_UNAVAILABLE", "Live orders are not available.")

    @staticmethod
    async def _lock_account(db: AsyncSession, user_id: uuid.UUID) -> None:
        """Serialize arming, kill switch and reservations for one account."""
        await db.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(f"live:{user_id}", 0)))
        )

    def _window(self, now: datetime) -> tuple[datetime, datetime]:
        local = now.astimezone(IST)
        start = day_time.fromisoformat(self._settings.live_window_start)
        end = day_time.fromisoformat(self._settings.live_window_end)
        return (
            datetime.combine(local.date(), start, tzinfo=IST),
            datetime.combine(local.date(), end, tzinfo=IST),
        )

    def _ist_day_start(self, now: datetime) -> datetime:
        local = now.astimezone(IST)
        return datetime.combine(local.date(), day_time(0, 0), tzinfo=IST)

    async def _orders_today(self, db: AsyncSession, user_id: uuid.UUID, now: datetime) -> int:
        result = await db.execute(
            select(func.count())
            .select_from(LiveSubmission)
            .where(
                LiveSubmission.user_id == user_id,
                LiveSubmission.created_at >= self._ist_day_start(now),
            )
        )
        # A running probe's exit is counted until its sell submission row exists.
        exits = await db.execute(
            select(func.count())
            .select_from(LiveProbe)
            .where(
                LiveProbe.user_id == user_id,
                LiveProbe.state.in_(PROBE_ACTIVE_STATES),
                ~select(LiveSubmission.id)
                .where(LiveSubmission.id == LiveProbe.sell_client_order_id)
                .exists(),
            )
        )
        return int(result.scalar_one()) + int(exits.scalar_one())

    def _audit(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        action: str,
        resource: str | None,
        now: datetime,
        **metadata: object,
    ) -> None:
        db.add(
            AuditEvent(
                user_id=user_id,
                actor="owner",
                action=action,
                resource=resource,
                metadata_redacted=dict(metadata),
                created_at=now,
            )
        )

    def _allowed(self, instrument_id: str) -> bool:
        allowed = self._settings.live_allowed_instruments
        # "NSE:*" allows any NSE instrument; the order value and quantity caps and the
        # per-order price check still apply to every order.
        return instrument_id in allowed or (
            ALLOW_ANY_NSE in allowed and instrument_id.startswith("NSE:")
        )

    # --- kill switch -----------------------------------------------------------
    async def get_kill_switch(self, user_id: uuid.UUID) -> KillSwitchOut:
        async with self._sessions() as db:
            row = await db.get(LiveKillSwitch, user_id)
            return self._kill_out(row)

    def _kill_out(self, row: LiveKillSwitch | None) -> KillSwitchOut:
        if row is None:
            return KillSwitchOut(
                engaged=False, revision=0, updated_at=self._clock(), updated_by="owner"
            )
        return KillSwitchOut(
            engaged=row.engaged,
            revision=row.revision,
            updated_at=row.updated_at,
            updated_by=row.updated_by,
            reason=row.reason,
        )

    async def set_kill_switch(
        self,
        user_id: uuid.UUID,
        *,
        engaged: bool,
        revision: int,
        updated_by: str = "owner",
        reason: str | None = None,
    ) -> KillSwitchOut:
        if engaged:
            self._engaging[user_id] = self._engaging.get(user_id, 0) + 1  # before any await
        # Run to completion even if the caller is cancelled: once the transaction
        # commits, the in-process view must be published and the marker cleared.
        task = asyncio.ensure_future(
            self._apply_kill_switch(
                user_id, engaged=engaged, revision=revision, updated_by=updated_by, reason=reason
            )
        )
        return await asyncio.shield(task)

    async def _apply_kill_switch(
        self,
        user_id: uuid.UUID,
        *,
        engaged: bool,
        revision: int,
        updated_by: str,
        reason: str | None,
    ) -> KillSwitchOut:
        try:
            out = await self._set_kill_switch(
                user_id,
                engaged=engaged,
                revision=revision,
                updated_by=updated_by,
                reason=reason,
            )
            # Apply in database revision order: a slower earlier call must not undo a newer one.
            if out.revision >= self._kill_rev.get(user_id, -1):
                self._kill_rev[user_id] = out.revision
                if out.engaged:
                    self._engaged.add(user_id)
                else:
                    self._engaged.discard(user_id)
            return out
        finally:
            if engaged:
                left = self._engaging[user_id] - 1
                if left:
                    self._engaging[user_id] = left
                else:
                    del self._engaging[user_id]

    async def _set_kill_switch(
        self,
        user_id: uuid.UUID,
        *,
        engaged: bool,
        revision: int,
        updated_by: str,
        reason: str | None,
    ) -> KillSwitchOut:
        now = self._clock()
        async with self._sessions() as db, db.begin():
            await self._lock_account(db, user_id)
            row = (
                await db.execute(
                    select(LiveKillSwitch)
                    .where(LiveKillSwitch.user_id == user_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            current = row.revision if row else 0
            if revision != current:
                raise _error(409, "REVISION_CONFLICT", "The kill switch changed. Reload it.")
            if row is None:
                row = LiveKillSwitch(user_id=user_id, engaged=engaged, revision=1)
                db.add(row)
            else:
                row.engaged = engaged
                row.revision = current + 1
            row.updated_at = now
            row.updated_by = updated_by
            row.reason = reason
            if engaged:
                await db.execute(
                    update(LiveArming)
                    .where(LiveArming.user_id == user_id)
                    .values(active=False, orders_remaining=0)
                )
            self._audit(
                db,
                user_id,
                "live.kill_switch.engaged" if engaged else "live.kill_switch.released",
                None,
                now,
                revision=row.revision,
                updated_by=updated_by,
            )
            return self._kill_out(row)

    # --- arming ----------------------------------------------------------------
    def _arming_out(self, row: LiveArming | None, now: datetime) -> ArmingOut:
        if row is None or not row.active or row.expires_at <= now or row.orders_remaining < 1:
            return ArmingOut(armed=False)
        return ArmingOut(
            armed=True,
            instrument_id=row.instrument_id,
            expires_at=row.expires_at,
            orders_remaining=row.orders_remaining,
            armed_at=row.armed_at,
        )

    async def get_arming(self, user_id: uuid.UUID) -> ArmingOut:
        async with self._sessions() as db:
            return self._arming_out(await db.get(LiveArming, user_id), self._clock())

    async def arm(
        self, user_id: uuid.UUID, *, instrument_id: str, duration_seconds: int, max_orders: int
    ) -> ArmingOut:
        if not self._allowed(instrument_id):
            raise _error(404, "NOT_FOUND", "That instrument is not enabled for live orders.")
        now = self._clock()
        async with self._sessions() as db, db.begin():
            await self._lock_account(db, user_id)
            kill = await db.get(LiveKillSwitch, user_id)
            if kill is not None and kill.engaged:
                raise _error(403, "LIVE_KILL_SWITCH_ENGAGED", "The live kill switch is engaged.")
            used = await self._orders_today(db, user_id, now)
            remaining_today = self._settings.live_max_orders_per_day - used
            if remaining_today < 1:
                raise _error(403, "LIVE_LIMIT_EXCEEDED", "The daily live order limit is used up.")
            row = (
                await db.execute(
                    select(LiveArming).where(LiveArming.user_id == user_id).with_for_update()
                )
            ).scalar_one_or_none()
            if row is None:
                row = LiveArming(user_id=user_id)
                db.add(row)
            row.active = True
            row.instrument_id = instrument_id
            row.armed_at = now
            row.expires_at = now + timedelta(seconds=duration_seconds)
            row.orders_remaining = min(max_orders, remaining_today)
            self._audit(
                db,
                user_id,
                "live.armed",
                instrument_id,
                now,
                durationSeconds=duration_seconds,
                orders=row.orders_remaining,
            )
            return self._arming_out(row, now)

    async def disarm(self, user_id: uuid.UUID) -> ArmingOut:
        now = self._clock()
        async with self._sessions() as db, db.begin():
            await db.execute(
                update(LiveArming)
                .where(LiveArming.user_id == user_id)
                .values(active=False, orders_remaining=0)
            )
            self._audit(db, user_id, "live.disarmed", None, now)
        return ArmingOut(armed=False)

    # --- submit ----------------------------------------------------------------
    async def submit(self, user_id: uuid.UUID, key: uuid.UUID, order: LimitOrderIn) -> SubmitResult:
        return await self._submit(user_id, key, order)

    async def _submit(
        self,
        user_id: uuid.UUID,
        key: uuid.UUID,
        order: LimitOrderIn,
        *,
        probe: LiveProbe | None = None,
        exit_probe_id: uuid.UUID | None = None,
        t_start: int | None = None,
        quote: Quote | None = None,
    ) -> SubmitResult:
        """Submit one order. `probe` makes this the buy leg of a new probe (the
        probe row is stored in the same transaction as the reservation).
        `exit_probe_id` makes it the sell leg of a probe: authorized by the
        probe that bought, so no entry gate applies to it."""
        t_start = t_start if t_start is not None else time.perf_counter_ns()
        now = self._clock()
        digest = intent_hash(user_id, order)

        async with self._sessions() as db:
            existing = await db.get(LiveSubmission, key)
        if existing is not None:
            return await self._replay(existing, user_id, digest)

        # Freshness is checked before the reservation so a stale quote never
        # consumes an arming order. A probe's exit never waits on this gate.
        if exit_probe_id is None:
            if quote is None:
                await self._require_fresh_quote(order)
            elif (self._clock() - quote.as_of).total_seconds() > (
                self._settings.live_quote_max_age_seconds
            ):
                # The quote that priced this order went stale while it waited.
                raise _error(403, "RISK_BLOCKED", "The quote is stale, so the order was not sent.")

        row = LiveSubmission(
            id=key,
            user_id=user_id,
            intent_hash=digest,
            instrument_id=order.instrument_id,
            side=order.side,
            quantity=order.quantity,
            limit_price_paise=order.limit_price_paise,
            product=order.product,
            validity=order.validity,
            broker_tag=_uuid_hex_tag(),
            state="pending",
            dispatch_started_at=now,
            probe_id=probe.id if probe is not None else exit_probe_id,
            created_at=now,
            updated_at=now,
        )
        try:
            async with self._sessions() as db, db.begin():
                reserved = await self._reserve(
                    db, user_id, order, row, now, probe=probe, exit_leg=exit_probe_id is not None
                )
        except (IntegrityError, _AlreadyReserved):
            async with self._sessions() as db:
                existing = await db.get(LiveSubmission, key)
            if existing is None:
                raise
            return await self._replay(existing, user_id, digest)

        t_reserved = time.perf_counter_ns()
        if exit_probe_id is None:
            if probe is None:
                await self._check_dispatch(row, reserved)
            else:
                await self._check_dispatch(
                    row,
                    reserved,
                    min_room=probe.hold_seconds + PROBE_WINDOW_MARGIN_SECONDS,
                    quote_as_of=quote.as_of if quote is not None else None,
                )

        t_send = time.perf_counter_ns()
        outcome: str
        broker_order_id: str | None = None
        try:
            placed = await self._broker.place(
                BrokerOrder(
                    tag=row.broker_tag,
                    instrument_id=row.instrument_id,
                    side=order.side,
                    quantity=order.quantity,
                    limit_price_paise=order.limit_price_paise,
                    product=order.product,
                    validity=order.validity,
                )
            )
            outcome, broker_order_id = "acknowledged", placed.broker_order_id
        except BrokerRejected:
            outcome = "rejected"
        except BrokerUnknown:
            outcome = "unknown"
        except Exception:  # never resend after the marker
            logger.exception("live_order_dispatch_failed", client_order_id=str(key))
            outcome = "unknown"
        t_reply = time.perf_counter_ns()

        updated = await self._record_outcome(key, outcome, broker_order_id)
        status = (
            {"acknowledged": 201, "rejected": 422, "unknown": 202}[outcome]
            if updated.state == outcome
            else _status_for_existing(updated)
        )
        return SubmitResult(
            submission=submission_out(updated),
            status_code=status,
            app_ms=(t_send - t_start) / 1e6,
            broker_ms=(t_reply - t_send) / 1e6,
            marks=(t_start, t_reserved, t_send, t_reply),
        )

    async def _check_dispatch(
        self,
        row: LiveSubmission,
        reserved: tuple[int, datetime],
        min_room: float = 0,
        quote_as_of: datetime | None = None,
    ) -> None:
        """Recheck authorization immediately before the broker call.

        The reservation can have waited on a lock or the quote, and a kill switch
        can engage after it committed. Either way the order is stored as rejected
        (never sent); its arming allowance is not returned."""
        reserved_revision, reserved_armed_at = reserved
        async with self._sessions() as db:
            kill = await db.get(LiveKillSwitch, row.user_id)
            arming = await db.get(LiveArming, row.user_id)
        if kill is not None and kill.engaged:
            await self._record_outcome(row.id, "rejected", None, code="KILL_SWITCH_ENGAGED")
            raise _error(403, "LIVE_KILL_SWITCH_ENGAGED", "The live kill switch is engaged.")
        # The kill switch changed (engaged then released) or the arming that authorized
        # this reservation ended or was replaced: the reservation is void.
        if (kill.revision if kill is not None else 0) != reserved_revision or (
            arming is None or not arming.active or arming.armed_at != reserved_armed_at
        ):
            await self._record_outcome(row.id, "rejected", None, code="RISK_BLOCKED")
            raise _error(403, "LIVE_ORDERS_NOT_ARMED", "Arming ended before the order was sent.")
        # Last checks, after every await here, with no await before place() starts.
        # A committed release newer than the local publication supersedes a stale local engage.
        db_is_newer = (kill.revision if kill is not None else 0) > self._kill_rev.get(
            row.user_id, -1
        )
        # An engage and release that both finished while the reads above were closing.
        changed_since_reserved = (
            self._kill_rev.get(row.user_id, reserved_revision) > reserved_revision
        )
        if (
            changed_since_reserved
            or self._engaging.get(row.user_id)
            or (row.user_id in self._engaged and not db_is_newer)
        ):
            await self._record_outcome(row.id, "rejected", None, code="KILL_SWITCH_ENGAGED")
            raise _error(403, "LIVE_KILL_SWITCH_ENGAGED", "The live kill switch is engaged.")
        if quote_as_of is not None and (self._clock() - quote_as_of).total_seconds() > (
            self._settings.live_quote_max_age_seconds
        ):
            # The quote that priced this order went stale while it waited: never sent.
            await self._record_outcome(row.id, "rejected", None, code="RISK_BLOCKED")
            raise _error(403, "RISK_BLOCKED", "The quote is stale, so the order was not sent.")
        if self.entries_blocked:
            # Probe recovery began after this order was reserved. Probe exits never
            # come through here; every ordinary order waits.
            await self._record_outcome(row.id, "rejected", None, code="RISK_BLOCKED")
            raise _error(
                403, "RISK_BLOCKED", "Earlier probes are still being ended; try again shortly."
            )
        room = (row.dispatch_deadline - self._clock()).total_seconds()
        if room <= 0 or room < min_room:
            await self._record_outcome(row.id, "rejected", None, code="DISPATCH_EXPIRED")
            raise _error(
                403, "OUTSIDE_TRADING_WINDOW", "Arming or the trading window ended; not sent."
            )

    def tick_paise(self, instrument_id: str) -> int:
        """The instrument's own tick size when the broker knows it (Kite's instrument
        dump), else the global LIVE_TICK_SIZE_PAISE."""
        lookup = getattr(self._broker, "tick_paise", None)
        known = lookup(instrument_id) if callable(lookup) else None
        return (
            known if isinstance(known, int) and known > 0 else self._settings.live_tick_size_paise
        )

    async def fresh_quote(self, instrument_id: str) -> Quote:
        if not self._allowed(instrument_id):
            raise _error(403, "RISK_BLOCKED", "That instrument is not enabled for live orders.")
        try:
            quote = await self._broker.quote(instrument_id)
        except Exception:
            raise _error(
                403, "RISK_BLOCKED", "No current quote, so the order was not sent."
            ) from None
        age = (self._clock() - quote.as_of).total_seconds()
        if age > self._settings.live_quote_max_age_seconds:
            raise _error(403, "RISK_BLOCKED", "The quote is stale, so the order was not sent.")
        return quote

    async def _require_fresh_quote(self, order: LimitOrderIn) -> None:
        await self.fresh_quote(order.instrument_id)

    async def _reserve(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        order: LimitOrderIn,
        row: LiveSubmission,
        now: datetime,
        *,
        probe: LiveProbe | None = None,
        exit_leg: bool = False,
    ) -> tuple[int, datetime]:
        settings = self._settings
        await self._lock_account(db, user_id)
        now = self._clock()  # the lock may have waited: judge the window on a fresh clock
        if await db.get(LiveSubmission, row.id) is not None:
            raise _AlreadyReserved
        if exit_leg:
            # Authorized by the probe that bought: it only reduces that position,
            # so the kill switch, arming, window and daily limit do not apply.
            row.dispatch_deadline = now + timedelta(seconds=EXIT_DISPATCH_SECONDS)
            db.add(row)
            self._audit(
                db,
                user_id,
                "live.order.reserved",
                str(row.id),
                now,
                instrument=order.instrument_id,
                side=order.side,
                quantity=order.quantity,
                product=order.product,
                validity=order.validity,
                probe=str(row.probe_id),
            )
            await db.flush()
            return (0, now)
        if self.entries_blocked:
            raise _error(
                403, "RISK_BLOCKED", "Earlier probes are still being ended; try again shortly."
            )
        kill = await db.get(LiveKillSwitch, user_id)
        if kill is not None and kill.engaged:
            raise _error(403, "LIVE_KILL_SWITCH_ENGAGED", "The live kill switch is engaged.")
        arming = (
            await db.execute(
                select(LiveArming).where(LiveArming.user_id == user_id).with_for_update()
            )
        ).scalar_one_or_none()
        if (
            arming is None
            or not arming.active
            or arming.expires_at <= now
            or arming.instrument_id != order.instrument_id
        ):
            raise _error(403, "LIVE_ORDERS_NOT_ARMED", "Arm live orders for this instrument first.")
        reserved_by = (
            await db.execute(
                select(LiveProbe.id)
                .where(
                    LiveProbe.user_id == user_id,
                    LiveProbe.instrument_id == order.instrument_id,
                    LiveProbe.product == order.product,
                    LiveProbe.state.in_(PROBE_ACTIVE_STATES),
                )
                .limit(1)
            )
        ).first()
        if reserved_by is not None:
            raise _error(
                409,
                "LIVE_POSITION_RESERVED",
                "A latency probe holds this instrument; wait for it to finish.",
            )
        if arming.orders_remaining < (2 if probe is not None else 1):
            raise _error(403, "LIVE_ORDERS_NOT_ARMED", "Arm live orders for this instrument first.")
        start, end = self._window(now)
        if not start <= now < end:
            raise _error(
                403, "OUTSIDE_TRADING_WINDOW", "Live orders are outside the trading window."
            )
        if order.quantity > settings.live_max_quantity:
            raise _error(403, "LIVE_LIMIT_EXCEEDED", "The quantity is above the live limit.")
        if order.quantity * order.limit_price_paise > settings.live_max_order_value_paise:
            raise _error(403, "LIVE_LIMIT_EXCEEDED", "The order value is above the live limit.")
        needed = 2 if probe is not None else 1
        if await self._orders_today(db, user_id, now) + needed > settings.live_max_orders_per_day:
            raise _error(403, "LIVE_LIMIT_EXCEEDED", "The daily live order limit is used up.")
        if order.limit_price_paise % self.tick_paise(order.instrument_id) != 0:
            raise ApiError(400, "INVALID_REQUEST", "The price is not a multiple of the tick size.")
        row.dispatch_deadline = min(arming.expires_at, end)
        if probe is not None:
            room = (row.dispatch_deadline - now).total_seconds()
            if room < probe.hold_seconds + PROBE_WINDOW_MARGIN_SECONDS:
                raise _error(
                    403,
                    "OUTSIDE_TRADING_WINDOW",
                    "Not enough arming or trading window left for the probe and its hold.",
                )
            db.add(probe)  # stored with the reservation, under the account lock
        arming.orders_remaining -= needed  # a probe reserves both its orders
        db.add(row)
        self._audit(
            db,
            user_id,
            "live.order.reserved",
            str(row.id),
            now,
            instrument=order.instrument_id,
            side=order.side,
            quantity=order.quantity,
            product=order.product,
            validity=order.validity,
        )
        await db.flush()
        return (kill.revision if kill is not None else 0, arming.armed_at)

    async def _record_outcome(
        self,
        key: uuid.UUID,
        outcome: str,
        broker_order_id: str | None,
        *,
        code: str = "BROKER_REJECTED",
    ) -> LiveSubmission:
        now = self._clock()
        values: dict[str, object] = {"state": outcome, "updated_at": now}
        if outcome == "acknowledged":
            values["broker_order_id"] = broker_order_id
            values["filled_quantity"] = 0
        if outcome == "rejected":
            values["rejection_code"] = code
        # A definitive rejection may also settle a row a lookup already marked
        # unknown; it never overwrites an acknowledgement.
        expect = ("pending", "unknown") if outcome == "rejected" else ("pending",)
        async with self._sessions() as db, db.begin():
            await db.execute(
                update(LiveSubmission)
                .where(LiveSubmission.id == key, LiveSubmission.state.in_(expect))
                .values(**values)
            )
            return (
                await db.execute(select(LiveSubmission).where(LiveSubmission.id == key))
            ).scalar_one()

    async def _replay(self, row: LiveSubmission, user_id: uuid.UUID, digest: str) -> SubmitResult:
        if row.user_id != user_id or row.intent_hash != digest:
            raise _error(
                409, "IDEMPOTENCY_CONFLICT", "That Idempotency-Key was used for a different order."
            )
        row = await self._reconcile(row)
        return SubmitResult(
            submission=submission_out(row),
            status_code=_status_for_existing(row),
            app_ms=None,
            broker_ms=None,
        )

    # --- lookup and reconciliation ----------------------------------------------
    async def get_submission(self, user_id: uuid.UUID, key: uuid.UUID) -> SubmissionOut:
        async with self._sessions() as db:
            row = await db.get(LiveSubmission, key)
        if row is None or row.user_id != user_id:
            raise _error(404, "NOT_FOUND", "No such order.")
        return submission_out(await self._reconcile(row))

    async def _reconcile(self, row: LiveSubmission) -> LiveSubmission:
        """Bring the stored row up to date from the broker. Never submits."""
        now = self._clock()
        try:
            if row.state in ("pending", "unknown"):
                return await self._match_by_tag(row, now)
            if row.state == "acknowledged" and (
                row.exchange_status is None or row.exchange_status == "open"
            ):
                return await self._refresh_exchange(row, now)
        except Exception:
            logger.warning("live_order_reconcile_failed", client_order_id=str(row.id))
        return row

    async def _match_by_tag(self, row: LiveSubmission, now: datetime) -> LiveSubmission:
        records = await self._broker.find_by_tag(row.broker_tag)
        matches = [
            r
            for r in records
            if r.instrument_id == row.instrument_id
            and r.side == row.side
            and r.quantity == row.quantity
            and r.limit_price_paise == row.limit_price_paise
            and row.dispatch_started_at is not None
            and r.placed_at >= row.dispatch_started_at - timedelta(seconds=1)
        ]
        if len(matches) == 1:
            match = matches[0]
            return await self._apply_state(
                row,
                state="acknowledged",
                broker_order_id=match.broker_order_id,
                exchange=match.state,
                now=now,
                expect=("pending", "unknown"),
            )
        pending_age = (
            (now - row.dispatch_started_at).total_seconds() if row.dispatch_started_at else 0
        )
        if row.state == "pending" and pending_age > PENDING_GRACE_SECONDS:
            # Cannot prove the order was not sent: unknown, for operator review.
            return await self._apply_state(row, state="unknown", now=now, expect=("pending",))
        return row

    async def _refresh_exchange(self, row: LiveSubmission, now: datetime) -> LiveSubmission:
        if row.broker_order_id is None:
            return row
        state = await self._broker.order_state(row.broker_order_id)
        if state is None:
            return row
        return await self._apply_state(
            row,
            state="acknowledged",
            broker_order_id=row.broker_order_id,
            exchange=state,
            now=now,
            expect=("acknowledged",),
        )

    async def _apply_state(
        self,
        row: LiveSubmission,
        *,
        state: str,
        now: datetime,
        expect: tuple[str, ...],
        broker_order_id: str | None = None,
        exchange: object | None = None,
    ) -> LiveSubmission:
        values: dict[str, object] = {"state": state, "updated_at": now}
        conditions = [LiveSubmission.id == row.id, LiveSubmission.state.in_(expect)]
        if expect == ("acknowledged",):
            # Compare-and-swap on the snapshot this refresh started from, so an
            # older exchange reading cannot overwrite a newer one.
            conditions.append(
                LiveSubmission.exchange_status.is_(None)
                if row.exchange_status is None
                else LiveSubmission.exchange_status == row.exchange_status
            )
            conditions.append(LiveSubmission.filled_quantity == row.filled_quantity)
        if broker_order_id is not None:
            values["broker_order_id"] = broker_order_id
        if exchange is not None:
            values["exchange_status"] = exchange.status  # type: ignore[attr-defined]
            values["filled_quantity"] = exchange.filled_quantity  # type: ignore[attr-defined]
            values["average_price_paise"] = exchange.average_price_paise  # type: ignore[attr-defined]
            values["exchange_updated_at"] = exchange.updated_at  # type: ignore[attr-defined]
        async with self._sessions() as db, db.begin():
            await db.execute(update(LiveSubmission).where(*conditions).values(**values))
            return (
                await db.execute(select(LiveSubmission).where(LiveSubmission.id == row.id))
            ).scalar_one()

    # --- cancel ----------------------------------------------------------------
    async def cancel(self, user_id: uuid.UUID, key: uuid.UUID) -> SubmissionOut:
        async with self._sessions() as db:
            row = await db.get(LiveSubmission, key)
        if row is None or row.user_id != user_id:
            raise _error(404, "NOT_FOUND", "No such order.")
        row = await self._reconcile(row)
        if row.state != "acknowledged" or row.exchange_status in TERMINAL_STATUSES:
            raise _error(409, "ORDER_NOT_OPEN", "Only an open order can be cancelled.")
        now = self._clock()
        stale_before = now - timedelta(seconds=CANCEL_CLAIM_GRACE_SECONDS)
        if (
            row.cancel_state == "requested"
            and row.cancel_requested_at is not None
            and row.cancel_requested_at > stale_before
        ):
            return submission_out(row)
        if row.broker_order_id is None:
            raise _error(409, "ORDER_NOT_OPEN", "Only an open order can be cancelled.")

        async with self._sessions() as db, db.begin():
            claimed = await db.execute(
                update(LiveSubmission)
                .where(
                    LiveSubmission.id == key,
                    LiveSubmission.state == "acknowledged",
                    LiveSubmission.cancel_state.is_(None)
                    | (LiveSubmission.cancel_state == "unknown")
                    | (
                        (LiveSubmission.cancel_state == "requested")
                        & (LiveSubmission.cancel_requested_at <= stale_before)
                    ),
                )
                .values(cancel_state="requested", cancel_requested_at=now, updated_at=now)
                .returning(LiveSubmission.id)
            )
            if claimed.first() is None:  # another request already sent it
                current = (
                    await db.execute(select(LiveSubmission).where(LiveSubmission.id == key))
                ).scalar_one()
                return submission_out(current)
            self._audit(db, user_id, "live.order.cancel_requested", str(key), now)

        cancel_state = "confirmed"
        try:
            await self._broker.cancel(row.broker_order_id)
        except BrokerRejected:
            refreshed = await self._refresh_after_cancel(key)
            if refreshed.exchange_status in TERMINAL_STATUSES:
                await self._set_cancel_state(key, None, claim=now)
                raise _error(409, "ORDER_NOT_OPEN", "The order is no longer open.") from None
            cancel_state = "unknown"
        except BrokerUnknown:
            cancel_state = "unknown"
        except Exception:
            logger.exception("live_order_cancel_failed", client_order_id=str(key))
            cancel_state = "unknown"
        except BaseException:
            # Interrupted (for example the request was cancelled): free the
            # claim so a later cancel can retry, then let the interruption go on.
            await asyncio.shield(self._set_cancel_state(key, "unknown", claim=now))
            raise

        await self._set_cancel_state(key, cancel_state, claim=now)
        refreshed = await self._refresh_after_cancel(key)
        return submission_out(refreshed)

    async def _set_cancel_state(
        self, key: uuid.UUID, cancel_state: str | None, *, claim: datetime
    ) -> None:
        """Write a cancel result only while this request still owns its claim
        (the timestamp it recorded); a request that lost the claim to a later
        attempt leaves the newer result alone."""
        async with self._sessions() as db, db.begin():
            await db.execute(
                update(LiveSubmission)
                .where(
                    LiveSubmission.id == key,
                    LiveSubmission.cancel_state == "requested",
                    LiveSubmission.cancel_requested_at == claim,
                )
                .values(cancel_state=cancel_state, updated_at=self._clock())
            )

    async def _refresh_after_cancel(self, key: uuid.UUID) -> LiveSubmission:
        async with self._sessions() as db:
            row = (
                await db.execute(select(LiveSubmission).where(LiveSubmission.id == key))
            ).scalar_one()
        if row.state == "acknowledged":
            try:
                return await self._refresh_exchange(row, self._clock())
            except Exception:
                logger.warning("live_order_refresh_failed", client_order_id=str(key))
        return row
