"""Add PoPI evaluation retry superseding and generator_semver tracking.

Revision ID: e61c3f9a8b52
Revises: d50b2e8f7a41
Create Date: 2026-12-23

1. Adds nullable ``superseded_at``, ``superseded_by``, and
   ``superseded_reason`` columns to ``popi_evaluations`` so operators can
   cleanly requeue stale/single-vote ``needs_human_review`` rows for
   ``popi_council_loop`` re-evaluation while preserving full audit history.
2. Adds nullable ``generator_semver`` (``^\\d+\\.\\d+\\.\\d+$``) to
   ``popi_receipts`` and ``popi_capabilities`` for Generator PoBI semantic
   release tracking (``PATCH`` -> T1, ``MINOR`` -> T2, ``MAJOR`` -> T3).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e61c3f9a8b52"
down_revision: str | Sequence[str] | None = "d50b2e8f7a41"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.TIMESTAMP(timezone=True)
_SEMVER = r"^[0-9]+\.[0-9]+\.[0-9]+$"


def upgrade() -> None:
    op.add_column(
        "popi_evaluations",
        sa.Column("superseded_at", _TS, nullable=True),
    )
    op.add_column(
        "popi_evaluations",
        sa.Column("superseded_by", sa.Text(), nullable=True),
    )
    op.add_column(
        "popi_evaluations",
        sa.Column("superseded_reason", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        "popi_evaluations_superseded_by_check",
        "popi_evaluations",
        "superseded_by IS NULL OR length(superseded_by) BETWEEN 1 AND 320",
    )
    op.create_check_constraint(
        "popi_evaluations_superseded_reason_check",
        "popi_evaluations",
        "superseded_reason IS NULL OR length(superseded_reason) >= 8",
    )

    op.add_column(
        "popi_receipts",
        sa.Column("generator_semver", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        "popi_receipts_generator_semver_check",
        "popi_receipts",
        f"generator_semver IS NULL OR generator_semver ~ '{_SEMVER}'",
    )

    op.add_column(
        "popi_capabilities",
        sa.Column("generator_semver", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        "popi_capabilities_generator_semver_check",
        "popi_capabilities",
        f"generator_semver IS NULL OR generator_semver ~ '{_SEMVER}'",
    )


def downgrade() -> None:
    op.drop_constraint(
        "popi_capabilities_generator_semver_check",
        "popi_capabilities",
        type_="check",
    )
    op.drop_column("popi_capabilities", "generator_semver")

    op.drop_constraint(
        "popi_receipts_generator_semver_check",
        "popi_receipts",
        type_="check",
    )
    op.drop_column("popi_receipts", "generator_semver")

    op.drop_constraint(
        "popi_evaluations_superseded_reason_check",
        "popi_evaluations",
        type_="check",
    )
    op.drop_constraint(
        "popi_evaluations_superseded_by_check",
        "popi_evaluations",
        type_="check",
    )
    op.drop_column("popi_evaluations", "superseded_reason")
    op.drop_column("popi_evaluations", "superseded_by")
    op.drop_column("popi_evaluations", "superseded_at")
