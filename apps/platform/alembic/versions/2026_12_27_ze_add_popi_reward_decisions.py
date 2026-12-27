"""Add the append-only log of PoPI reward declines.

Revision ID: 4b9d2e7a6c15
Revises: 3e8a5c17f9d4
Create Date: 2026-12-27

``popi_reward_decisions`` records that an operator decided not to reward an
accepted evaluation, or one feature of it, and any undo of that decision. The
newest row for a submission and feature is the current state. The evaluation row,
with the council's verdict and votes, is never touched.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "4b9d2e7a6c15"
down_revision: str | Sequence[str] | None = "3e8a5c17f9d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "popi_reward_decisions",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "evaluation_id",
            sa.UUID(),
            sa.ForeignKey(
                "popi_evaluations.evaluation_id",
                name="popi_reward_decisions_evaluation_fkey",
            ),
            nullable=False,
        ),
        sa.Column("track", sa.Text(), nullable=False),
        sa.Column("submission_id", sa.Text(), nullable=False),
        sa.Column("feature_slug", sa.Text(), nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("public_reason", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("operator", sa.Text(), nullable=False),
        sa.Column("operator_proof", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(action = 'decline' AND public_reason IS NOT NULL) "
            "OR (action = 'undo' AND public_reason IS NULL)",
            name="popi_reward_decisions_action_check",
        ),
        sa.CheckConstraint(
            "length(reason) >= 8", name="popi_reward_decisions_reason_check"
        ),
        sa.CheckConstraint(
            "operator_proof IN ('verified', 'missing', 'invalid', 'unavailable')",
            name="popi_reward_decisions_operator_proof_check",
        ),
    )
    op.create_index(
        "popi_reward_decisions_submission_idx",
        "popi_reward_decisions",
        ["track", "submission_id", "id"],
    )
    op.execute(
        """CREATE FUNCTION guard_popi_reward_decisions_append_only()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'popi_reward_decisions is append-only';
        END $$"""
    )
    op.execute(
        "CREATE TRIGGER popi_reward_decisions_immutable BEFORE UPDATE OR DELETE "
        "ON popi_reward_decisions FOR EACH ROW "
        "EXECUTE FUNCTION guard_popi_reward_decisions_append_only()"
    )
    op.execute(
        "CREATE TRIGGER popi_reward_decisions_no_truncate BEFORE TRUNCATE "
        "ON popi_reward_decisions FOR EACH STATEMENT "
        "EXECUTE FUNCTION guard_popi_reward_decisions_append_only()"
    )


def downgrade() -> None:
    recorded = (
        op.get_bind()
        .execute(sa.text("SELECT EXISTS (SELECT 1 FROM popi_reward_decisions)"))
        .scalar_one()
    )
    if recorded:
        # Without the log, a declined evaluation could be minted by mistake again.
        raise RuntimeError("refusing to drop recorded PoPI reward decisions")
    op.drop_table("popi_reward_decisions")
    op.execute("DROP FUNCTION guard_popi_reward_decisions_append_only()")
