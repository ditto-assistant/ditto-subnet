"""Single-pass generator scorer: oracle checks, second passes, final scores.

Revision ID: c17d9e4b6a20
Revises: 08ba37f5ba93
Create Date: 2026-12-23

Every column is nullable, so nothing is rewritten. A score recorded before this
migration has no ``single_pass_final_at``: it is checked like a new one before
it can be applied.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c17d9e4b6a20"
down_revision: str | Sequence[str] | None = "08ba37f5ba93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "generator_prescreens", sa.Column("oracle", postgresql.JSONB(), nullable=True)
    )
    op.add_column(
        "generator_prescreen_attempts", sa.Column("column_id", sa.Text(), nullable=True)
    )
    op.add_column(
        "generator_submissions",
        sa.Column("single_pass_first_index", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "generator_submissions",
        sa.Column("single_pass_final_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("generator_submissions", "single_pass_final_at")
    op.drop_column("generator_submissions", "single_pass_first_index")
    op.drop_column("generator_prescreen_attempts", "column_id")
    op.drop_column("generator_prescreens", "oracle")
