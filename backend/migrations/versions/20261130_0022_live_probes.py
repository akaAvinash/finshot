"""Latency probes: a timed buy, hold and sell of one position.

Revision ID: 0022
Revises: 0021
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "live_probes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("intent_hash", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=12), nullable=False),
        sa.Column("instrument_id", sa.String(length=64), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("product", sa.String(length=3), nullable=False),
        sa.Column("max_buy_price_paise", sa.Integer(), nullable=False),
        sa.Column("hold_seconds", sa.Integer(), nullable=False),
        sa.Column("buy_client_order_id", sa.Uuid(), nullable=False),
        sa.Column("sell_client_order_id", sa.Uuid(), nullable=True),
        sa.Column("failure_code", sa.String(length=24), nullable=True),
        sa.Column("held_quantity", sa.Integer(), nullable=True),
        sa.Column("realized_pnl_paise", sa.Integer(), nullable=True),
        sa.Column(
            "marks",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_live_probes_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_live_probes")),
        sa.CheckConstraint(
            "state IN ('buying', 'reconciling', 'holding', 'selling', 'completed',"
            " 'not_filled', 'exit_failed', 'refused')",
            name=op.f("ck_live_probes_state_valid"),
        ),
        sa.CheckConstraint(
            "quantity >= 1 AND hold_seconds >= 0", name=op.f("ck_live_probes_amounts_valid")
        ),
    )
    op.create_index("ix_live_probes_user_id_state", "live_probes", ["user_id", "state"])


def downgrade() -> None:
    op.drop_index("ix_live_probes_user_id_state", table_name="live_probes")
    op.drop_table("live_probes")
