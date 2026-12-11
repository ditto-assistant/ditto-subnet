"""Durable watermark for the generator payment replay.

Revision ID: d8f2b6c41e07
Revises: c5e1a9d3b742
Create Date: 2026-12-11

The generator source release sync derived ``first_paid_at`` by replaying
every paying ledger epoch pin on each season tick. The payments it finds are
already durable on ``generator_source_releases``; this one-row table records
how far the replay got (``processed_through``) and a fingerprint of the
history before it, so a tick replays only new pins. No backfill: the first
tick after deploy finds no watermark and runs the full replay once.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d8f2b6c41e07"
down_revision: str | Sequence[str] | None = "c5e1a9d3b742"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "generator_payment_replay_state"


def upgrade() -> None:
    ts = sa.TIMESTAMP(timezone=True)
    op.create_table(
        TABLE,
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("processed_through", ts),
        sa.Column("history_fingerprint", sa.Text()),
        sa.Column("paying_pins", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("full_replays", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_full_replay_at", ts),
        sa.Column("last_full_replay_reason", sa.Text()),
        sa.Column("last_full_replay_pins", sa.Integer()),
        sa.Column("last_full_replay_ms", sa.Integer()),
        sa.Column("last_advanced_at", ts),
        sa.Column("last_advance_pins", sa.Integer()),
        sa.Column("last_advance_ms", sa.Integer()),
        sa.Column("updated_at", ts, nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "id = 1", name=op.f("ck_generator_payment_replay_state_singleton")
        ),
        sa.CheckConstraint(
            "paying_pins >= 0 AND full_replays >= 0",
            name=op.f("ck_generator_payment_replay_state_counts"),
        ),
        sa.CheckConstraint(
            "last_full_replay_reason IS NULL OR last_full_replay_reason IN "
            "('initial', 'history_changed')",
            name=op.f("ck_generator_payment_replay_state_reason"),
        ),
    )


def downgrade() -> None:
    op.drop_table(TABLE)
