"""Live order submissions, the arming window and the live kill switch.

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "live_submissions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("intent_hash", sa.String(length=64), nullable=False),
        sa.Column("instrument_id", sa.String(length=64), nullable=False),
        sa.Column("side", sa.String(length=4), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("limit_price_paise", sa.Integer(), nullable=False),
        sa.Column("product", sa.String(length=3), nullable=False),
        sa.Column("validity", sa.String(length=3), nullable=False),
        sa.Column("broker_tag", sa.String(length=20), nullable=False),
        sa.Column("state", sa.String(length=12), nullable=False),
        sa.Column("dispatch_deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dispatch_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("broker_order_id", sa.String(length=64), nullable=True),
        sa.Column("rejection_code", sa.String(length=32), nullable=True),
        sa.Column("exchange_status", sa.String(length=12), nullable=True),
        sa.Column("cancel_state", sa.String(length=12), nullable=True),
        sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("filled_quantity", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("average_price_paise", sa.Integer(), nullable=True),
        sa.Column("exchange_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("probe_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_live_submissions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_live_submissions")),
        sa.UniqueConstraint("user_id", "broker_tag", name=op.f("uq_live_submissions_broker_tag")),
        sa.CheckConstraint(
            "state IN ('pending', 'acknowledged', 'rejected', 'unknown')",
            name=op.f("ck_live_submissions_state_valid"),
        ),
        sa.CheckConstraint("side IN ('BUY', 'SELL')", name=op.f("ck_live_submissions_side_valid")),
        sa.CheckConstraint(
            "product IN ('CNC', 'MIS')", name=op.f("ck_live_submissions_product_valid")
        ),
        sa.CheckConstraint(
            "validity IN ('DAY', 'IOC')", name=op.f("ck_live_submissions_validity_valid")
        ),
        sa.CheckConstraint(
            "quantity >= 1 AND limit_price_paise >= 1",
            name=op.f("ck_live_submissions_amounts_positive"),
        ),
        sa.CheckConstraint(
            "exchange_status IS NULL OR exchange_status IN"
            " ('open', 'complete', 'cancelled', 'rejected')",
            name=op.f("ck_live_submissions_exchange_status_valid"),
        ),
        sa.CheckConstraint(
            "cancel_state IS NULL OR cancel_state IN ('requested', 'confirmed', 'unknown')",
            name=op.f("ck_live_submissions_cancel_state_valid"),
        ),
        sa.CheckConstraint(
            "(state = 'acknowledged') = (broker_order_id IS NOT NULL)",
            name=op.f("ck_live_submissions_ack_has_order_id"),
        ),
        sa.CheckConstraint(
            "(state = 'rejected') = (rejection_code IS NOT NULL)",
            name=op.f("ck_live_submissions_rejected_has_code"),
        ),
    )
    op.create_index(
        "ix_live_submissions_user_id_created_at", "live_submissions", ["user_id", "created_at"]
    )
    op.create_table(
        "live_arming",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("instrument_id", sa.String(length=64), nullable=False),
        sa.Column("armed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("orders_remaining", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_live_arming_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_live_arming")),
        sa.CheckConstraint(
            "orders_remaining >= 0", name=op.f("ck_live_arming_orders_remaining_non_negative")
        ),
    )
    op.create_table(
        "live_kill_switch",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("engaged", sa.Boolean(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(length=8), nullable=False),
        sa.Column("reason", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_live_kill_switch_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_live_kill_switch")),
    )


def downgrade() -> None:
    op.drop_table("live_kill_switch")
    op.drop_table("live_arming")
    op.drop_index("ix_live_submissions_user_id_created_at", table_name="live_submissions")
    op.drop_table("live_submissions")
