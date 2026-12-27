"""Add asset-aware Ditto credits payout support to build bounties (SN-518 / #3672).

Revision ID: a7c3d9e1f524
Revises: 4f9e2b6a8c15
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "a7c3d9e1f524"
down_revision = "4f9e2b6a8c15"
branch_labels = None
depends_on = None

REASONS = (
    "hold_expired",
    "slot_lost",
    "identity_changed",
    "duplicate_payment",
    "cancelled",
    "system_fault",
    "accepted",
    "rejected",
    "expired",
    "withdrawn",
    "accepted_work",
)
TRANSFER_STATES = ("dispatched", "confirmed", "failed", "expired", "uncertain")


def _quoted(values: tuple[str, ...]) -> str:
    return ",".join(f"'{value}'" for value in values)


def _replace_check(table: str, name: str, condition: str) -> None:
    op.drop_constraint(op.f(name), table, type_="check")
    op.create_check_constraint(op.f(name), table, condition)


def upgrade() -> None:
    # 1. bounty_revisions: payout_asset ('alpha' default | 'ditto_credits')
    # and nullable reward_pool_credits.
    op.add_column(
        "bounty_revisions",
        sa.Column(
            "payout_asset",
            sa.Text(),
            nullable=False,
            server_default="alpha",
        ),
    )
    op.add_column(
        "bounty_revisions",
        sa.Column("reward_pool_credits", sa.BigInteger(), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_bounty_revisions_payout_asset"),
        "bounty_revisions",
        "payout_asset IN ('alpha','ditto_credits')"
        " AND ((payout_asset = 'alpha' AND reward_pool_credits IS NULL)"
        " OR (payout_asset = 'ditto_credits' AND reward_pool_credits IS NOT NULL"
        " AND reward_pool_credits > 0 AND reward_pool_alpha_rao = 0))",
    )

    # 2. bounty_payout_policies: optional single/dual approver thresholds for
    # Ditto credits (NULL blocks credit approvals fail-closed).
    op.add_column(
        "bounty_payout_policies",
        sa.Column("single_approver_max_credits", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "bounty_payout_policies",
        sa.Column("dual_approver_max_credits", sa.BigInteger(), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_bounty_payout_policies_policy_credits"),
        "bounty_payout_policies",
        "(single_approver_max_credits IS NULL) = (dual_approver_max_credits IS NULL)"
        " AND (single_approver_max_credits IS NULL"
        " OR (single_approver_max_credits >= 0"
        " AND dual_approver_max_credits >= single_approver_max_credits))",
    )

    # 3. bounty_obligations: asset ('alpha' default | 'ditto_credits') and
    # nullable amount_credits.
    op.add_column(
        "bounty_obligations",
        sa.Column(
            "asset",
            sa.Text(),
            nullable=False,
            server_default="alpha",
        ),
    )
    op.add_column(
        "bounty_obligations",
        sa.Column("amount_credits", sa.BigInteger(), nullable=True),
    )
    _replace_check(
        "bounty_obligations",
        "ck_bounty_obligations_obligation",
        "kind IN ('fee_refund','fee_retained','award')"
        " AND asset IN ('alpha','ditto_credits')"
        " AND ((asset = 'alpha' AND amount_alpha_rao > 0"
        " AND amount_credits IS NULL)"
        " OR (asset = 'ditto_credits' AND kind = 'award'"
        " AND amount_alpha_rao = 0 AND amount_credits IS NOT NULL"
        " AND amount_credits > 0))"
        f" AND reason IN ({_quoted(REASONS)})"
        " AND (kind = 'award') = (block_hash IS NULL)"
        " AND (block_hash IS NULL) = (extrinsic_index IS NULL)"
        " AND (kind = 'award') = (submission_id IS NOT NULL)"
        " AND (kind = 'award') = (actor IS NOT NULL)"
        " AND (kind = 'award') = (decision_reason IS NOT NULL)"
        " AND (kind = 'award' OR attribution IS NULL)",
    )

    # 4. bounty_obligation_approvals: asset and amount_credits.
    op.add_column(
        "bounty_obligation_approvals",
        sa.Column(
            "asset",
            sa.Text(),
            nullable=False,
            server_default="alpha",
        ),
    )
    op.add_column(
        "bounty_obligation_approvals",
        sa.Column("amount_credits", sa.BigInteger(), nullable=True),
    )
    _replace_check(
        "bounty_obligation_approvals",
        "ck_bounty_obligation_approvals_approval",
        "round > 0 AND asset IN ('alpha','ditto_credits')"
        " AND ((asset = 'alpha' AND amount_alpha_rao > 0"
        " AND amount_credits IS NULL)"
        " OR (asset = 'ditto_credits' AND amount_alpha_rao = 0"
        " AND amount_credits IS NOT NULL AND amount_credits > 0))",
    )

    # 5. bounty_transfers: asset, payee_ditto_user_id, idempotency_key,
    # external_receipt, error_detail, unique indexes, and outcome-only trigger.
    op.add_column(
        "bounty_transfers",
        sa.Column(
            "asset",
            sa.Text(),
            nullable=False,
            server_default="alpha",
        ),
    )
    op.add_column(
        "bounty_transfers",
        sa.Column("payee_ditto_user_id", sa.Text(), nullable=True),
    )
    op.add_column(
        "bounty_transfers",
        sa.Column("ditto_link_source", sa.Text(), nullable=True),
    )
    op.add_column(
        "bounty_transfers",
        sa.Column("idempotency_key", sa.Text(), nullable=True),
    )
    op.add_column(
        "bounty_transfers",
        sa.Column("external_receipt", sa.Text(), nullable=True),
    )
    op.add_column(
        "bounty_transfers",
        sa.Column("error_detail", sa.Text(), nullable=True),
    )
    _replace_check(
        "bounty_transfers",
        "ck_bounty_transfers_transfer",
        f"state IN ({_quoted(TRANSFER_STATES)}) AND round > 0"
        " AND asset IN ('alpha','ditto_credits')"
        " AND (state IN ('dispatched','uncertain')) = (settled_at IS NULL)"
        " AND ((asset = 'alpha'"
        " AND (state = 'confirmed') = (block_hash IS NOT NULL)"
        " AND (block_hash IS NULL) = (extrinsic_index IS NULL)"
        " AND (block_hash IS NULL) = (block_number IS NULL)"
        " AND payee_ditto_user_id IS NULL"
        " AND ditto_link_source IS NULL"
        " AND idempotency_key IS NULL"
        " AND external_receipt IS NULL)"
        " OR (asset = 'ditto_credits'"
        " AND block_hash IS NULL"
        " AND block_number IS NULL"
        " AND extrinsic_index IS NULL"
        " AND payee_ditto_user_id IS NOT NULL"
        " AND length(payee_ditto_user_id) BETWEEN 1 AND 128"
        " AND ditto_link_source IN ('coldkey','hotkey')"
        " AND idempotency_key IS NOT NULL"
        " AND length(idempotency_key) BETWEEN 8 AND 128"
        " AND (state = 'confirmed') = (external_receipt IS NOT NULL)))",
    )
    op.create_index(
        "bounty_transfers_live_external_receipt_idx",
        "bounty_transfers",
        ["external_receipt"],
        unique=True,
        postgresql_where=sa.text("external_receipt IS NOT NULL AND simulated = false"),
    )
    op.create_index(
        "bounty_transfers_idempotency_key_idx",
        "bounty_transfers",
        ["idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL AND simulated = false"),
    )
    op.execute("""
        CREATE OR REPLACE FUNCTION bounty_transfer_outcome_only()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'bounty transfers cannot be deleted';
          END IF;
          IF OLD.state NOT IN ('dispatched', 'uncertain') THEN
            RAISE EXCEPTION 'a settled bounty transfer cannot change';
          END IF;
          IF OLD.state = 'uncertain' AND NEW.state = 'dispatched' THEN
            RAISE EXCEPTION 'an uncertain bounty transfer cannot return to dispatched';
          END IF;
          IF OLD.abandon_scan_through_block IS NOT NULL
             AND (NEW.abandon_scan_through_block IS NULL
                  OR NEW.abandon_scan_through_block < OLD.abandon_scan_through_block)
          THEN
            RAISE EXCEPTION 'abandon_scan_through_block cannot move backwards';
          END IF;
          IF to_jsonb(NEW) - 'state' - 'block_hash' - 'block_number'
               - 'extrinsic_index' - 'settled_at' - 'abandon_scan_through_block'
               - 'external_receipt' - 'error_detail'
             IS DISTINCT FROM to_jsonb(OLD) - 'state' - 'block_hash'
               - 'block_number' - 'extrinsic_index' - 'settled_at'
               - 'abandon_scan_through_block' - 'external_receipt' - 'error_detail'
          THEN
            RAISE EXCEPTION 'only a bounty transfer outcome can change';
          END IF;
          RETURN NEW;
        END $$""")


def downgrade() -> None:
    bind = op.get_bind()
    for recorded in (
        "SELECT 1 FROM bounty_revisions WHERE payout_asset <> 'alpha'"
        " OR reward_pool_credits IS NOT NULL",
        "SELECT 1 FROM bounty_payout_policies"
        " WHERE single_approver_max_credits IS NOT NULL"
        " OR dual_approver_max_credits IS NOT NULL",
        "SELECT 1 FROM bounty_obligations WHERE asset <> 'alpha'"
        " OR amount_credits IS NOT NULL",
        "SELECT 1 FROM bounty_obligation_approvals WHERE asset <> 'alpha'"
        " OR amount_credits IS NOT NULL",
        "SELECT 1 FROM bounty_transfers WHERE asset <> 'alpha'"
        " OR payee_ditto_user_id IS NOT NULL"
        " OR ditto_link_source IS NOT NULL"
        " OR idempotency_key IS NOT NULL"
        " OR external_receipt IS NOT NULL"
        " OR error_detail IS NOT NULL",
    ):
        if bind.execute(sa.text(f"SELECT EXISTS ({recorded})")).scalar():
            raise RuntimeError(
                "refusing to drop recorded bounty ditto_credits payout data"
            )

    op.execute("""
        CREATE OR REPLACE FUNCTION bounty_transfer_outcome_only()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'bounty transfers cannot be deleted';
          END IF;
          IF OLD.state NOT IN ('dispatched', 'uncertain') THEN
            RAISE EXCEPTION 'a settled bounty transfer cannot change';
          END IF;
          IF OLD.state = 'uncertain' AND NEW.state = 'dispatched' THEN
            RAISE EXCEPTION 'an uncertain bounty transfer cannot return to dispatched';
          END IF;
          IF OLD.abandon_scan_through_block IS NOT NULL
             AND (NEW.abandon_scan_through_block IS NULL
                  OR NEW.abandon_scan_through_block < OLD.abandon_scan_through_block)
          THEN
            RAISE EXCEPTION 'abandon_scan_through_block cannot move backwards';
          END IF;
          IF to_jsonb(NEW) - 'state' - 'block_hash' - 'block_number'
               - 'extrinsic_index' - 'settled_at' - 'abandon_scan_through_block'
             IS DISTINCT FROM to_jsonb(OLD) - 'state' - 'block_hash'
               - 'block_number' - 'extrinsic_index' - 'settled_at'
               - 'abandon_scan_through_block'
          THEN
            RAISE EXCEPTION 'only a bounty transfer outcome can change';
          END IF;
          RETURN NEW;
        END $$""")
    op.drop_index("bounty_transfers_idempotency_key_idx", table_name="bounty_transfers")
    op.drop_index(
        "bounty_transfers_live_external_receipt_idx", table_name="bounty_transfers"
    )
    _replace_check(
        "bounty_transfers",
        "ck_bounty_transfers_transfer",
        f"state IN ({_quoted(TRANSFER_STATES)}) AND round > 0"
        " AND (state = 'confirmed') = (block_hash IS NOT NULL)"
        " AND (block_hash IS NULL) = (extrinsic_index IS NULL)"
        " AND (block_hash IS NULL) = (block_number IS NULL)"
        " AND (state IN ('dispatched','uncertain')) = (settled_at IS NULL)",
    )
    for col in (
        "error_detail",
        "external_receipt",
        "idempotency_key",
        "ditto_link_source",
        "payee_ditto_user_id",
        "asset",
    ):
        op.drop_column("bounty_transfers", col)

    _replace_check(
        "bounty_obligation_approvals",
        "ck_bounty_obligation_approvals_approval",
        "round > 0 AND amount_alpha_rao > 0",
    )
    op.drop_column("bounty_obligation_approvals", "amount_credits")
    op.drop_column("bounty_obligation_approvals", "asset")

    _replace_check(
        "bounty_obligations",
        "ck_bounty_obligations_obligation",
        "kind IN ('fee_refund','fee_retained','award') AND amount_alpha_rao > 0"
        f" AND reason IN ({_quoted(REASONS)})"
        " AND (kind = 'award') = (block_hash IS NULL)"
        " AND (block_hash IS NULL) = (extrinsic_index IS NULL)"
        " AND (kind = 'award') = (submission_id IS NOT NULL)"
        " AND (kind = 'award') = (actor IS NOT NULL)"
        " AND (kind = 'award') = (decision_reason IS NOT NULL)"
        " AND (kind = 'award' OR attribution IS NULL)",
    )
    op.drop_column("bounty_obligations", "amount_credits")
    op.drop_column("bounty_obligations", "asset")

    op.drop_constraint(
        op.f("ck_bounty_payout_policies_policy_credits"),
        "bounty_payout_policies",
        type_="check",
    )
    op.drop_column("bounty_payout_policies", "dual_approver_max_credits")
    op.drop_column("bounty_payout_policies", "single_approver_max_credits")

    op.drop_constraint(
        op.f("ck_bounty_revisions_payout_asset"),
        "bounty_revisions",
        type_="check",
    )
    op.drop_column("bounty_revisions", "reward_pool_credits")
    op.drop_column("bounty_revisions", "payout_asset")
