"""Single-pass generator scorer: batch kind and per-generator pass state.

Revision ID: b94f6c2d1e85
Revises: a83e5b1c0d74
Create Date: 2026-12-23

A single pass is a ``generator_prescreens`` batch of kind ``single_pass``.
Each generator keeps its pass score and batch, how many batches failed to
measure it, and when it may join another. Every column is nullable or has a
constant default, so nothing is rewritten.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b94f6c2d1e85"
down_revision: str | Sequence[str] | None = "a83e5b1c0d74"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "generator_prescreens",
        sa.Column("kind", sa.Text(), nullable=False, server_default="prescreen"),
    )
    op.create_check_constraint(
        "generator_prescreens_kind_check",
        "generator_prescreens",
        "kind IN ('prescreen', 'single_pass')",
    )
    op.add_column(
        "generator_submissions",
        sa.Column("single_pass_score", sa.Float(), nullable=True),
    )
    op.add_column(
        "generator_submissions",
        sa.Column("single_pass_index", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "generator_submissions",
        sa.Column(
            "single_pass_attempts", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "generator_submissions",
        sa.Column("single_pass_retry_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("generator_submissions", "single_pass_retry_at")
    op.drop_column("generator_submissions", "single_pass_attempts")
    op.drop_column("generator_submissions", "single_pass_index")
    op.drop_column("generator_submissions", "single_pass_score")
    op.drop_constraint(
        "generator_prescreens_kind_check", "generator_prescreens", type_="check"
    )
    op.drop_column("generator_prescreens", "kind")
