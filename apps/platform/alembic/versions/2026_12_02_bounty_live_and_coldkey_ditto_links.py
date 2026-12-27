"""Live bounty transfer receipt uniqueness, coldkey Ditto links, and OAuth spend scopes.

Revision ID: e8c4f1a2b930
Revises: c4e8d2a19f05
Create Date: 2026-12-02
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "e8c4f1a2b930"
down_revision = "c4e8d2a19f05"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. One finalized live on-chain transfer receipt can settle at most one
    # bounty transfer (rehearsal transfers use deterministic per-transfer hashes),
    # record the finalized block at live dispatch time, and store reconciliation
    # reasons for manual-abandon auditability.
    op.create_index(
        "bounty_transfers_live_receipt_idx",
        "bounty_transfers",
        ["block_hash", "extrinsic_index"],
        unique=True,
        postgresql_where=sa.text("block_hash IS NOT NULL AND simulated = false"),
    )
    op.add_column(
        "bounty_transfers",
        sa.Column("dispatched_block_number", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "bounty_transfers",
        sa.Column("abandon_scan_through_block", sa.BigInteger(), nullable=True),
    )
    op.create_check_constraint(
        "bounty_transfers_dispatched_block_positive",
        "bounty_transfers",
        "dispatched_block_number IS NULL OR dispatched_block_number > 0",
    )
    op.create_check_constraint(
        "bounty_transfers_abandon_scan_block_positive",
        "bounty_transfers",
        "abandon_scan_through_block IS NULL OR abandon_scan_through_block > 0",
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
    op.add_column(
        "bounty_transfer_reconciliations",
        sa.Column("reason", sa.Text(), nullable=True),
    )

    # 2. Track verified granted OAuth scopes and credits:spend consent on
    # hotkey-level Ditto links (safe NOT NULL defaults for existing rows).
    op.add_column(
        "miner_ditto_links",
        sa.Column(
            "granted_scopes",
            sa.Text(),
            nullable=False,
            server_default="openid email",
        ),
    )
    op.add_column(
        "miner_ditto_links",
        sa.Column(
            "credits_spend_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )

    # 3. Extend miner_ditto_link_attempts so the same two-sided OAuth + PKCE +
    # accept-page flow handles both hotkey-session links and direct coldkey-signed
    # links, plus explicit requested/granted scopes.
    op.alter_column(
        "miner_ditto_link_attempts",
        "miner_hotkey",
        existing_type=sa.Text(),
        nullable=True,
    )
    op.alter_column(
        "miner_ditto_link_attempts",
        "session_id",
        existing_type=sa.UUID(as_uuid=True),
        nullable=True,
    )
    op.add_column(
        "miner_ditto_link_attempts",
        sa.Column(
            "subject_kind",
            sa.Text(),
            nullable=False,
            server_default="hotkey",
        ),
    )
    op.add_column(
        "miner_ditto_link_attempts",
        sa.Column("miner_coldkey", sa.Text(), nullable=True),
    )
    op.add_column(
        "miner_ditto_link_attempts",
        sa.Column(
            "requested_scopes",
            sa.Text(),
            nullable=False,
            server_default="openid email",
        ),
    )
    op.add_column(
        "miner_ditto_link_attempts",
        sa.Column("granted_scopes", sa.Text(), nullable=True),
    )
    op.add_column(
        "miner_ditto_link_attempts",
        sa.Column(
            "credits_spend_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "miner_ditto_link_attempts",
        sa.Column("confirm_token_hash", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        "miner_ditto_link_attempts_subject_kind_check",
        "miner_ditto_link_attempts",
        "subject_kind IN ('hotkey', 'coldkey')",
    )
    op.create_check_constraint(
        "miner_ditto_link_attempts_subject_check",
        "miner_ditto_link_attempts",
        "(subject_kind = 'hotkey' AND miner_hotkey IS NOT NULL "
        "AND session_id IS NOT NULL) "
        "OR (subject_kind = 'coldkey' AND miner_coldkey IS NOT NULL)",
    )
    op.create_index(
        "miner_ditto_link_attempts_coldkey_idx",
        "miner_ditto_link_attempts",
        ["miner_coldkey", "created_at"],
        postgresql_where=sa.text("miner_coldkey IS NOT NULL"),
    )

    # 4. Direct coldkey <-> Ditto account links (aligned with Sign in with
    # Bittensor and Pay with TAO). One active Ditto account per coldkey; many
    # coldkeys may point to the same Ditto account.
    op.create_table(
        "coldkey_ditto_links",
        sa.Column("miner_coldkey", sa.Text(), primary_key=True),
        sa.Column("ditto_user_id", sa.Text(), nullable=False),
        sa.Column("ditto_email", sa.Text(), nullable=True),
        sa.Column(
            "granted_scopes",
            sa.Text(),
            nullable=False,
            server_default="openid email",
        ),
        sa.Column(
            "credits_spend_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("linked_via", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "length(ditto_user_id) BETWEEN 1 AND 128",
            name="coldkey_ditto_links_user_id_len",
        ),
        sa.CheckConstraint(
            "linked_via IN ('dashboard', 'cli')",
            name="coldkey_ditto_links_linked_via_check",
        ),
    )
    op.create_index(
        "coldkey_ditto_links_user_idx",
        "coldkey_ditto_links",
        ["ditto_user_id"],
    )

    # 5. Replay protection for coldkey-signed Ditto OAuth actions.
    op.create_table(
        "coldkey_ditto_link_nonces",
        sa.Column("nonce", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column("miner_coldkey", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column(
            "used_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "action IN ('start', 'confirm', 'unlink', 'status')",
            name="coldkey_ditto_link_nonces_action_check",
        ),
    )
    op.create_index(
        "coldkey_ditto_link_nonces_used_at_idx",
        "coldkey_ditto_link_nonces",
        ["used_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "coldkey_ditto_link_nonces_used_at_idx",
        table_name="coldkey_ditto_link_nonces",
    )
    op.drop_table("coldkey_ditto_link_nonces")
    op.drop_index("coldkey_ditto_links_user_idx", table_name="coldkey_ditto_links")
    op.drop_table("coldkey_ditto_links")

    op.drop_index(
        "miner_ditto_link_attempts_coldkey_idx",
        table_name="miner_ditto_link_attempts",
    )
    op.drop_constraint(
        "miner_ditto_link_attempts_subject_check",
        "miner_ditto_link_attempts",
        type_="check",
    )
    op.drop_constraint(
        "miner_ditto_link_attempts_subject_kind_check",
        "miner_ditto_link_attempts",
        type_="check",
    )
    op.execute(
        "DELETE FROM miner_ditto_link_attempts "
        "WHERE miner_hotkey IS NULL OR session_id IS NULL"
    )
    op.drop_column("miner_ditto_link_attempts", "confirm_token_hash")
    op.drop_column("miner_ditto_link_attempts", "credits_spend_enabled")
    op.drop_column("miner_ditto_link_attempts", "granted_scopes")
    op.drop_column("miner_ditto_link_attempts", "requested_scopes")
    op.drop_column("miner_ditto_link_attempts", "miner_coldkey")
    op.drop_column("miner_ditto_link_attempts", "subject_kind")
    op.alter_column(
        "miner_ditto_link_attempts",
        "session_id",
        existing_type=sa.UUID(as_uuid=True),
        nullable=False,
    )
    op.alter_column(
        "miner_ditto_link_attempts",
        "miner_hotkey",
        existing_type=sa.Text(),
        nullable=False,
    )

    op.drop_column("miner_ditto_links", "credits_spend_enabled")
    op.drop_column("miner_ditto_links", "granted_scopes")
    op.drop_column("bounty_transfer_reconciliations", "reason")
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
          IF to_jsonb(NEW) - 'state' - 'block_hash' - 'block_number'
               - 'extrinsic_index' - 'settled_at'
             IS DISTINCT FROM to_jsonb(OLD) - 'state' - 'block_hash'
               - 'block_number' - 'extrinsic_index' - 'settled_at'
          THEN
            RAISE EXCEPTION 'only a bounty transfer outcome can change';
          END IF;
          RETURN NEW;
        END $$""")
    op.drop_constraint(
        "bounty_transfers_abandon_scan_block_positive",
        "bounty_transfers",
        type_="check",
    )
    op.drop_constraint(
        "bounty_transfers_dispatched_block_positive",
        "bounty_transfers",
        type_="check",
    )
    op.drop_column("bounty_transfers", "abandon_scan_through_block")
    op.drop_column("bounty_transfers", "dispatched_block_number")
    op.drop_index("bounty_transfers_live_receipt_idx", table_name="bounty_transfers")
