"""Add manual operator requeue status and audit table for Cathedral eval leases.

Revision ID: 4b8d2f1a9c03
Revises: 9e2b6f0c4a71
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "4b8d2f1a9c03"
down_revision: str | None = "9e2b6f0c4a71"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.TIMESTAMP(timezone=True)


def upgrade() -> None:
    op.drop_constraint(
        "cathedral_eval_leases_status_check",
        "cathedral_eval_leases",
        type_="check",
    )
    op.create_check_constraint(
        "cathedral_eval_leases_status_check",
        "cathedral_eval_leases",
        "status IN ('issued', 'running', 'submitted', 'verified', 'rejected', "
        "'infra_failed', 'expired', 'requeued')",
    )

    op.create_table(
        "cathedral_eval_lease_requeues",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "lease_id",
            sa.Text(),
            sa.ForeignKey("cathedral_eval_leases.lease_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("bench_version", sa.Integer(), nullable=False),
        sa.Column("previous_status", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint(
            "lease_id", name="cathedral_eval_lease_requeues_lease_id_key"
        ),
        sa.CheckConstraint(
            "previous_status IN ('infra_failed', 'expired')",
            name="cathedral_eval_lease_requeues_prev_status_check",
        ),
        sa.CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 320",
            name="cathedral_eval_lease_requeues_actor_check",
        ),
        sa.CheckConstraint(
            "length(trim(reason)) >= 8",
            name="cathedral_eval_lease_requeues_reason_check",
        ),
    )
    op.create_index(
        "cathedral_eval_lease_requeues_agent_idx",
        "cathedral_eval_lease_requeues",
        ["agent_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "cathedral_eval_lease_requeues_agent_idx",
        table_name="cathedral_eval_lease_requeues",
    )
    op.drop_table("cathedral_eval_lease_requeues")
    op.drop_constraint(
        "cathedral_eval_leases_status_check",
        "cathedral_eval_leases",
        type_="check",
    )
    op.create_check_constraint(
        "cathedral_eval_leases_status_check",
        "cathedral_eval_leases",
        "status IN ('issued', 'running', 'submitted', 'verified', 'rejected', "
        "'infra_failed', 'expired')",
    )
