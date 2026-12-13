"""Add submission_fee_buyback_revisions and submission_fee_buyback_executions tables.

Revision ID: f3b9a1c4d820
Revises: c4a9d82e1b57
Create Date: 2026-12-13 00:35:00.000000+00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "f3b9a1c4d820"
down_revision = "c4a9d82e1b57"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "submission_fee_buyback_revisions",
        sa.Column("revision", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("parent_revision", sa.Integer(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False, server_default="off"),
        sa.Column("buyback_burn_bps", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "burn_action", sa.Text(), nullable=False, server_default="burn_alpha"
        ),
        sa.Column(
            "include_readmissions",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "min_sweep_rao",
            sa.BigInteger(),
            nullable=False,
            server_default="100000000",
        ),
        sa.Column(
            "max_sweep_rao",
            sa.BigInteger(),
            nullable=False,
            server_default="10000000000",
        ),
        sa.Column(
            "max_slippage_bps", sa.Integer(), nullable=False, server_default="200"
        ),
        sa.Column(
            "sweep_cadence_hours", sa.Integer(), nullable=False, server_default="24"
        ),
        sa.Column("target_netuid", sa.Integer(), nullable=False, server_default="118"),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "parent_revision >= 0",
            name="submission_fee_buyback_rev_parent_check",
        ),
        sa.CheckConstraint(
            "mode IN ('off', 'shadow', 'enforce')",
            name="submission_fee_buyback_rev_mode_check",
        ),
        sa.CheckConstraint(
            "buyback_burn_bps BETWEEN 0 AND 10000",
            name="submission_fee_buyback_rev_bps_check",
        ),
        sa.CheckConstraint(
            "burn_action IN ('burn_alpha', 'recycle_alpha')",
            name="submission_fee_buyback_rev_burn_action_check",
        ),
        sa.CheckConstraint(
            "min_sweep_rao >= 1 AND max_sweep_rao >= min_sweep_rao",
            name="submission_fee_buyback_rev_sweep_bounds_check",
        ),
        sa.CheckConstraint(
            "max_slippage_bps BETWEEN 10 AND 1500",
            name="submission_fee_buyback_rev_slippage_check",
        ),
        sa.CheckConstraint(
            "sweep_cadence_hours BETWEEN 1 AND 720",
            name="submission_fee_buyback_rev_cadence_check",
        ),
        sa.CheckConstraint(
            "target_netuid >= 1",
            name="submission_fee_buyback_rev_netuid_check",
        ),
        sa.CheckConstraint(
            "length(trim(reason)) >= 8",
            name="submission_fee_buyback_rev_reason_check",
        ),
        sa.CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="submission_fee_buyback_rev_actor_check",
        ),
        sa.UniqueConstraint(
            "parent_revision",
            name="submission_fee_buyback_rev_parent_key",
        ),
    )

    op.create_table(
        "submission_fee_buyback_executions",
        sa.Column(
            "execution_id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("policy_revision", sa.Integer(), nullable=False),
        sa.Column("burn_action", sa.Text(), nullable=False),
        sa.Column("target_netuid", sa.Integer(), nullable=False),
        sa.Column("tao_spent_rao", sa.BigInteger(), nullable=False),
        sa.Column("alpha_burned_rao", sa.BigInteger(), nullable=False),
        sa.Column("block_number", sa.BigInteger(), nullable=False),
        sa.Column("block_hash", sa.Text(), nullable=False),
        sa.Column("extrinsic_index", sa.Integer(), nullable=False),
        sa.Column("extrinsic_hash", sa.Text(), nullable=False),
        sa.Column("executor_coldkey", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "policy_revision >= 0",
            name="submission_fee_buyback_exec_policy_rev_check",
        ),
        sa.CheckConstraint(
            "burn_action IN ('burn_alpha', 'recycle_alpha')",
            name="submission_fee_buyback_exec_burn_action_check",
        ),
        sa.CheckConstraint(
            "target_netuid >= 1",
            name="submission_fee_buyback_exec_netuid_check",
        ),
        sa.CheckConstraint(
            "tao_spent_rao >= 1",
            name="submission_fee_buyback_exec_tao_check",
        ),
        sa.CheckConstraint(
            "alpha_burned_rao >= 1",
            name="submission_fee_buyback_exec_alpha_check",
        ),
        sa.CheckConstraint(
            "block_number >= 1 AND extrinsic_index >= 0",
            name="submission_fee_buyback_exec_chain_pos_check",
        ),
        sa.CheckConstraint(
            "executor_coldkey ~ '^[1-9A-HJ-NP-Za-km-z]{32,64}$'",
            name="submission_fee_buyback_exec_coldkey_check",
        ),
        sa.CheckConstraint(
            "length(trim(note)) >= 4",
            name="submission_fee_buyback_exec_note_check",
        ),
        sa.CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="submission_fee_buyback_exec_actor_check",
        ),
        sa.UniqueConstraint(
            "block_hash",
            "extrinsic_index",
            name="submission_fee_buyback_exec_chain_proof_key",
        ),
    )
    op.create_index(
        "submission_fee_buyback_exec_created_idx",
        "submission_fee_buyback_executions",
        [sa.text("created_at DESC")],
    )
    op.execute(
        """CREATE FUNCTION submission_fee_buyback_execution_immutable()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'submission fee buyback executions are append-only';
        END $$"""
    )
    op.execute(
        "CREATE TRIGGER submission_fee_buyback_executions_immutable "
        "BEFORE UPDATE OR DELETE ON submission_fee_buyback_executions "
        "FOR EACH ROW EXECUTE FUNCTION "
        "submission_fee_buyback_execution_immutable()"
    )
    op.execute(
        "CREATE TRIGGER submission_fee_buyback_executions_no_truncate "
        "BEFORE TRUNCATE ON submission_fee_buyback_executions "
        "FOR EACH STATEMENT EXECUTE FUNCTION "
        "submission_fee_buyback_execution_immutable()"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM submission_fee_buyback_executions)")
    ).scalar():
        raise RuntimeError("refusing to drop recorded buyback burn receipts")
    op.drop_index(
        "submission_fee_buyback_exec_created_idx",
        table_name="submission_fee_buyback_executions",
    )
    op.drop_table("submission_fee_buyback_executions")
    op.drop_table("submission_fee_buyback_revisions")
    op.execute("DROP FUNCTION submission_fee_buyback_execution_immutable()")
