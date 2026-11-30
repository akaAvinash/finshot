"""Tables for live orders: the durable submission (the idempotency
reservation, the one-way dispatch marker and the broker outcome), the arming
window and the live kill switch."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

_UUID_DEFAULT = text("gen_random_uuid()")


class LiveSubmission(Base):
    """One order submission. `id` is the client's Idempotency-Key and the
    clientOrderId. Once `dispatch_started_at` is set it is never cleared: a
    crash after it leaves the outcome unknown, never a resend."""

    __tablename__ = "live_submissions"
    __table_args__ = (
        UniqueConstraint("user_id", "broker_tag", name="uq_live_submissions_broker_tag"),
        Index("ix_live_submissions_user_id_created_at", "user_id", "created_at"),
        CheckConstraint(
            "state IN ('pending', 'acknowledged', 'rejected', 'unknown')", name="state_valid"
        ),
        CheckConstraint("side IN ('BUY', 'SELL')", name="side_valid"),
        CheckConstraint("product IN ('CNC', 'MIS')", name="product_valid"),
        CheckConstraint("validity IN ('DAY', 'IOC')", name="validity_valid"),
        CheckConstraint("quantity >= 1 AND limit_price_paise >= 1", name="amounts_positive"),
        CheckConstraint(
            "exchange_status IS NULL OR exchange_status IN"
            " ('open', 'complete', 'cancelled', 'rejected')",
            name="exchange_status_valid",
        ),
        CheckConstraint(
            "cancel_state IS NULL OR cancel_state IN ('requested', 'confirmed', 'unknown')",
            name="cancel_state_valid",
        ),
        CheckConstraint(
            "(state = 'acknowledged') = (broker_order_id IS NOT NULL)", name="ack_has_order_id"
        ),
        CheckConstraint(
            "(state = 'rejected') = (rejection_code IS NOT NULL)", name="rejected_has_code"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    intent_hash: Mapped[str] = mapped_column(String(64))
    instrument_id: Mapped[str] = mapped_column(String(64))
    side: Mapped[str] = mapped_column(String(4))
    quantity: Mapped[int] = mapped_column(Integer)
    limit_price_paise: Mapped[int] = mapped_column(Integer)
    product: Mapped[str] = mapped_column(String(3))
    validity: Mapped[str] = mapped_column(String(3))
    broker_tag: Mapped[str] = mapped_column(String(20))
    state: Mapped[str] = mapped_column(String(12))
    dispatch_deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    dispatch_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    broker_order_id: Mapped[str | None] = mapped_column(String(64))
    rejection_code: Mapped[str | None] = mapped_column(String(32))
    exchange_status: Mapped[str | None] = mapped_column(String(12))
    cancel_state: Mapped[str | None] = mapped_column(String(12))
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    filled_quantity: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    average_price_paise: Mapped[int | None] = mapped_column(Integer)
    exchange_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    probe_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LiveArming(Base):
    """At most one row per user. Armed while `active` and before `expires_at`."""

    __tablename__ = "live_arming"
    __table_args__ = (
        CheckConstraint("orders_remaining >= 0", name="orders_remaining_non_negative"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    active: Mapped[bool] = mapped_column(Boolean)
    instrument_id: Mapped[str] = mapped_column(String(64))
    armed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    orders_remaining: Mapped[int] = mapped_column(Integer)


class LiveKillSwitch(Base):
    """The live kill switch. No row means released at revision 0."""

    __tablename__ = "live_kill_switch"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    engaged: Mapped[bool] = mapped_column(Boolean)
    revision: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[str] = mapped_column(String(8))
    reason: Mapped[str | None] = mapped_column(String(64))


PROBE_ACTIVE_STATES = ("buying", "reconciling", "holding", "selling")


class LiveProbe(Base):
    """One latency probe: a buy, a hold and a sell of one position, with every
    hop timed. `id` is the client's Idempotency-Key. `marks` holds the
    monotonic marks T1 to T8 in microseconds after T0."""

    __tablename__ = "live_probes"
    __table_args__ = (
        Index("ix_live_probes_user_id_state", "user_id", "state"),
        CheckConstraint(
            "state IN ('buying', 'reconciling', 'holding', 'selling', 'completed',"
            " 'not_filled', 'exit_failed', 'refused')",
            name="state_valid",
        ),
        CheckConstraint("quantity >= 1 AND hold_seconds >= 0", name="amounts_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    intent_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(12))
    instrument_id: Mapped[str] = mapped_column(String(64))
    quantity: Mapped[int] = mapped_column(Integer)
    product: Mapped[str] = mapped_column(String(3))
    max_buy_price_paise: Mapped[int] = mapped_column(Integer)
    hold_seconds: Mapped[int] = mapped_column(Integer)
    buy_client_order_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    sell_client_order_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    failure_code: Mapped[str | None] = mapped_column(String(24))
    held_quantity: Mapped[int | None] = mapped_column(Integer)
    realized_pnl_paise: Mapped[int | None] = mapped_column(Integer)
    marks: Mapped[dict[str, int]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
