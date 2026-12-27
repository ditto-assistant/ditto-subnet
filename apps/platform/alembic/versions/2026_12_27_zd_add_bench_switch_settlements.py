"""Settle unfinished uploads after a bench switch.

``bench_switch_settlements`` gets one row when a rollout activates, in the same
transaction. Rollouts activated before this migration have no row, so they are
never settled. ``bench_switch_decisions`` keeps what happened to each upload that
was still waiting on the closed bench: carried over for free, closed with a
reason, or listed because the owner needs a credit.

Both tables are new, so nothing existing is locked or rewritten.

Revision ID: 3e8a5c17f9d4
Revises: 7c94e1b6d2a8
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "3e8a5c17f9d4"
down_revision: str | Sequence[str] | None = "7c94e1b6d2a8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.TIMESTAMP(timezone=True)


def upgrade() -> None:
    op.create_table(
        "bench_switch_settlements",
        sa.Column("rollout_id", sa.UUID(), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.Column("claimed_until", _TS, nullable=True),
        sa.Column("settled_at", _TS, nullable=True),
        sa.PrimaryKeyConstraint("rollout_id", name="bench_switch_settlements_pkey"),
        sa.ForeignKeyConstraint(
            ["rollout_id"],
            ["benchmark_rollouts.rollout_id"],
            ondelete="CASCADE",
            name="bench_switch_settlements_rollout_id_fkey",
        ),
    )
    op.create_table(
        "bench_switch_decisions",
        sa.Column("rollout_id", sa.UUID(), nullable=False),
        sa.Column("agent_id", sa.UUID(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("score_count", sa.Integer(), nullable=False),
        sa.Column("owner_key", sa.Text(), nullable=False),
        sa.Column("decided_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint(
            "rollout_id", "agent_id", name="bench_switch_decisions_pkey"
        ),
        sa.ForeignKeyConstraint(
            ["rollout_id"],
            ["bench_switch_settlements.rollout_id"],
            ondelete="CASCADE",
            name="bench_switch_decisions_rollout_id_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="bench_switch_decisions_agent_id_fkey",
        ),
        sa.CheckConstraint(
            "(outcome = 'carried' AND reason = 'no_fair_try') OR "
            "(outcome = 'closed' AND reason IN "
            "('agent_failure', 'replaced_by_newer_upload')) OR "
            "(outcome = 'needs_credit' AND reason IN "
            "('carryover_full', 'cannot_run_on_new_bench'))",
            name="bench_switch_decisions_outcome_check",
        ),
        sa.CheckConstraint(
            "score_count >= 0", name="bench_switch_decisions_score_count_check"
        ),
    )
    op.create_index(
        "bench_switch_decisions_agent_id_idx", "bench_switch_decisions", ["agent_id"]
    )


def downgrade() -> None:
    op.drop_table("bench_switch_decisions")
    op.drop_table("bench_switch_settlements")
