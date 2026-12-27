"""Record whether a receipt log entry's operator was verified.

Revision ID: b27e5d90f1c4
Revises: 8d3f1b6a47c2
Create Date: 2026-12-27

``popi_receipt_audit.operator_proof`` holds the result of checking Backroom's
signed operator proof for that write. Entries written before the check existed
stay ``NULL``: the table is append-only and they were never checked.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b27e5d90f1c4"
down_revision: str | Sequence[str] | None = "8d3f1b6a47c2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "popi_receipt_audit", sa.Column("operator_proof", sa.Text(), nullable=True)
    )
    op.create_check_constraint(
        "popi_receipt_audit_operator_proof_check",
        "popi_receipt_audit",
        "operator_proof IN ('verified', 'missing', 'invalid', 'unavailable')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "popi_receipt_audit_operator_proof_check", "popi_receipt_audit", type_="check"
    )
    op.drop_column("popi_receipt_audit", "operator_proof")
