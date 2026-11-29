"""Record whether a broker connection is DEMO or LIVE_READONLY.

Revision ID: 0020
Revises: 0019
Create Date: 2026-11-30

Existing rows keep DEMO. The API only shows the connections of the provider
mode it runs in, so demo rows stay hidden in live mode and the other way round.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(
        op.f("ck_broker_connections_environment_demo"), "broker_connections", type_="check"
    )
    op.alter_column(
        "broker_connections",
        "environment",
        type_=sa.String(length=16),
        existing_type=sa.String(length=8),
        existing_nullable=False,
        existing_server_default="DEMO",
    )
    op.create_check_constraint(
        op.f("ck_broker_connections_environment_valid"),
        "broker_connections",
        "environment IN ('DEMO', 'LIVE_READONLY')",
    )
    # History keeps the mode it happened in, even after a connection is deleted.
    op.add_column(
        "broker_events",
        sa.Column("environment", sa.String(length=16), server_default="DEMO", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_broker_events_environment_valid"),
        "broker_events",
        "environment IN ('DEMO', 'LIVE_READONLY')",
    )


def downgrade() -> None:
    bind = op.get_bind()
    live = bind.execute(
        sa.text(
            "SELECT (SELECT count(*) FROM broker_connections WHERE environment <> 'DEMO')"
            " + (SELECT count(*) FROM broker_events WHERE environment <> 'DEMO')"
        )
    ).scalar_one()
    if live:
        raise RuntimeError(
            "live broker connections or events exist; remove them before downgrading"
        )
    op.drop_constraint(op.f("ck_broker_events_environment_valid"), "broker_events", type_="check")
    op.drop_column("broker_events", "environment")
    op.drop_constraint(
        op.f("ck_broker_connections_environment_valid"), "broker_connections", type_="check"
    )
    op.alter_column(
        "broker_connections",
        "environment",
        type_=sa.String(length=8),
        existing_type=sa.String(length=16),
        existing_nullable=False,
        existing_server_default="DEMO",
    )
    op.create_check_constraint(
        op.f("ck_broker_connections_environment_demo"),
        "broker_connections",
        "environment = 'DEMO'",
    )
