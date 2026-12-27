"""Add Cathedral replicates_per_agent and PoPI agent_stage1_quorum settings.

Revision ID: f72d4a0b9c63
Revises: e61c3f9a8b52
Create Date: 2026-12-23

1. Adds ``replicates_per_agent`` (default 3, bounded 1..3) to
   ``cathedral_eval_settings`` so Cathedral cutover can run single-pass
   Stage-1 qualification under PoPI enforce mode while keeping 3 replicates
   for legacy KotH.
2. Adds ``agent_stage1_quorum`` (default 3, bounded 1..3) to ``popi_settings``
   so PoPI enforce mode can finalize Stage-1 agent evaluations and enter the
   Multi-Model Council after a single verified score without issuing 2nd/3rd
   redundant validator tickets.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f72d4a0b9c63"
down_revision: str | Sequence[str] | None = "e61c3f9a8b52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "cathedral_eval_settings",
        sa.Column(
            "replicates_per_agent",
            sa.Integer(),
            nullable=False,
            server_default="3",
        ),
    )
    op.create_check_constraint(
        "cathedral_eval_settings_replicates_check",
        "cathedral_eval_settings",
        "replicates_per_agent BETWEEN 1 AND 3",
    )

    op.add_column(
        "popi_settings",
        sa.Column(
            "agent_stage1_quorum",
            sa.Integer(),
            nullable=False,
            server_default="3",
        ),
    )
    op.create_check_constraint(
        "popi_settings_agent_stage1_quorum_check",
        "popi_settings",
        "agent_stage1_quorum BETWEEN 1 AND 3",
    )


def downgrade() -> None:
    op.drop_constraint(
        "popi_settings_agent_stage1_quorum_check",
        "popi_settings",
        type_="check",
    )
    op.drop_column("popi_settings", "agent_stage1_quorum")

    op.drop_constraint(
        "cathedral_eval_settings_replicates_check",
        "cathedral_eval_settings",
        type_="check",
    )
    op.drop_column("cathedral_eval_settings", "replicates_per_agent")
