"""Add operator-granted upload credits.

An operator can give the owner of an earlier upload one free upload.

1. ``upload_credit_grants`` is the append-only record of each grant. Its primary
   key is the original upload, so a second grant for it cannot be stored.
2. The credit itself is an ``evaluation_payments`` row with
   ``credit_origin = 'operator_grant'`` and ``amount_rao = 0``, because no TAO
   moved. Every other row must still have ``amount_rao > 0``.

Existing rows all pass the two replaced checks. ``NOT VALID`` keeps the scan of
the payment ledger out of the exclusive lock; ``VALIDATE`` then does not block
reads or writes.

Revision ID: 7c94e1b6d2a8
Revises: b27e5d90f1c4
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "7c94e1b6d2a8"
down_revision: str | Sequence[str] | None = "b27e5d90f1c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ORIGIN_CHECK = "ck_evaluation_payments_evaluation_payments_credit_origin_check"
_AMOUNT_CHECK = "evaluation_payments_amount_rao_check"


def _replace_checks(*, origin: str, amount: str) -> None:
    checks = ((_ORIGIN_CHECK, origin), (_AMOUNT_CHECK, amount))
    for name, condition in checks:
        op.execute(f"ALTER TABLE evaluation_payments DROP CONSTRAINT {name}")
        op.execute(
            f"ALTER TABLE evaluation_payments ADD CONSTRAINT {name} "
            f"CHECK ({condition}) NOT VALID"
        )
    with op.get_context().autocommit_block():
        for name, _condition in checks:
            op.execute(f"ALTER TABLE evaluation_payments VALIDATE CONSTRAINT {name}")


def upgrade() -> None:
    op.create_table(
        "upload_credit_grants",
        sa.Column("original_agent_id", sa.UUID(), nullable=False),
        sa.Column("block_hash", sa.Text(), nullable=False),
        sa.Column("extrinsic_index", sa.Integer(), nullable=False),
        sa.Column("miner_hotkey", sa.Text(), nullable=False),
        sa.Column("miner_coldkey", sa.Text(), nullable=False),
        sa.Column("original_amount_rao", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("granted_by", sa.Text(), nullable=False),
        sa.Column("operator_proof", sa.Text(), nullable=False),
        sa.Column("granted_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("original_agent_id", name="upload_credit_grants_pkey"),
        sa.UniqueConstraint(
            "block_hash", "extrinsic_index", name="upload_credit_grants_proof_key"
        ),
        sa.ForeignKeyConstraint(
            ["original_agent_id"],
            ["agents.agent_id"],
            ondelete="RESTRICT",
            name="upload_credit_grants_original_agent_id_fkey",
        ),
        sa.CheckConstraint(
            "length(trim(reason)) >= 8", name="upload_credit_grants_reason_check"
        ),
        sa.CheckConstraint(
            "length(trim(granted_by)) > 0",
            name="upload_credit_grants_granted_by_check",
        ),
        sa.CheckConstraint(
            "operator_proof IN ('verified', 'missing', 'invalid', 'unavailable')",
            name="upload_credit_grants_operator_proof_check",
        ),
        sa.CheckConstraint(
            "original_amount_rao >= 0",
            name="upload_credit_grants_original_amount_rao_check",
        ),
    )
    op.execute(
        """CREATE FUNCTION guard_upload_credit_grants_append_only()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'upload_credit_grants is append-only';
        END $$"""
    )
    op.execute(
        "CREATE TRIGGER upload_credit_grants_immutable BEFORE UPDATE OR DELETE "
        "ON upload_credit_grants FOR EACH ROW "
        "EXECUTE FUNCTION guard_upload_credit_grants_append_only()"
    )
    op.execute(
        "CREATE TRIGGER upload_credit_grants_no_truncate BEFORE TRUNCATE "
        "ON upload_credit_grants FOR EACH STATEMENT "
        "EXECUTE FUNCTION guard_upload_credit_grants_append_only()"
    )
    _replace_checks(
        origin=(
            "credit_origin IS NULL OR credit_origin IN "
            "('readmission', 'operator_grant')"
        ),
        amount=(
            "CASE WHEN credit_origin = 'operator_grant' THEN amount_rao = 0 "
            "ELSE amount_rao > 0 END"
        ),
    )


def downgrade() -> None:
    # Refuse before any change while a granted credit exists: dropping its record
    # would lose who granted it and why. The validation below runs in its own
    # transaction, so failing there would leave the old checks half restored.
    op.execute(
        """DO $$
        BEGIN
          LOCK TABLE upload_credit_grants, evaluation_payments
            IN SHARE ROW EXCLUSIVE MODE;
          IF EXISTS (SELECT 1 FROM upload_credit_grants) THEN
            RAISE EXCEPTION 'upload credits were granted; nothing was changed';
          END IF;
        END $$"""
    )
    _replace_checks(
        origin="credit_origin IS NULL OR credit_origin = 'readmission'",
        amount="amount_rao > 0",
    )
    op.drop_table("upload_credit_grants")
    op.execute("DROP FUNCTION guard_upload_credit_grants_append_only()")
