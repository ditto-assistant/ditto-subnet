"""add append-only signed first-seen commitment log and checkpoints (SN-521)

Revision ID: c4e9b2a17f08
Revises: 5e2a8f4c1d90
Create Date: 2026-12-02

Adds two DB-enforced append-only tables for commit-reveal upload ordering across
agent and generator submissions:

- ``first_seen_log_entries``: hash-chained, Ed25519-signed upload commitments
  carrying only hashes and an opaque keyed owner commitment (never source bytes
  or raw hotkeys/coldkeys).
- ``first_seen_checkpoints``: periodic signed RFC-6962 Merkle roots covering
  entries ``1..tree_size``, hash-chained across checkpoints.

Both tables carry ``BEFORE UPDATE OR DELETE`` and ``BEFORE TRUNCATE`` triggers
that reject any mutation or deletion at the database level.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c4e9b2a17f08"
down_revision: str | Sequence[str] | None = "5e2a8f4c1d90"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "first_seen_log_entries",
        sa.Column("seq", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("artifact_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("lane", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.Text(), nullable=False),
        sa.Column("tree_sha256", sa.Text(), nullable=True),
        sa.Column("owner_commitment", sa.Text(), nullable=False),
        sa.Column("uploaded_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("prev_entry_hash", sa.Text(), nullable=False),
        sa.Column("entry_hash", sa.Text(), nullable=False),
        sa.Column("leaf_hash", sa.Text(), nullable=False),
        sa.Column("signer_key_id", sa.Text(), nullable=False),
        sa.Column("entry_signature", sa.Text(), nullable=False),
        sa.Column(
            "backfilled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "recorded_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("seq >= 1", name="ck_first_seen_log_entries_seq"),
        sa.CheckConstraint(
            "schema_version >= 1", name="ck_first_seen_log_entries_schema_version"
        ),
        sa.CheckConstraint(
            "lane IN ('agent', 'generator')", name="ck_first_seen_log_entries_lane"
        ),
        sa.CheckConstraint(
            "source_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_first_seen_log_entries_source_sha256",
        ),
        sa.CheckConstraint(
            "tree_sha256 IS NULL OR tree_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_first_seen_log_entries_tree_sha256",
        ),
        sa.CheckConstraint(
            "owner_commitment ~ '^[0-9a-f]{64}$'",
            name="ck_first_seen_log_entries_owner_commitment",
        ),
        sa.CheckConstraint(
            "prev_entry_hash ~ '^[0-9a-f]{64}$'",
            name="ck_first_seen_log_entries_prev_entry_hash",
        ),
        sa.CheckConstraint(
            "entry_hash ~ '^[0-9a-f]{64}$'",
            name="ck_first_seen_log_entries_entry_hash",
        ),
        sa.CheckConstraint(
            "leaf_hash ~ '^[0-9a-f]{64}$'",
            name="ck_first_seen_log_entries_leaf_hash",
        ),
        sa.CheckConstraint(
            "signer_key_id ~ '^[0-9a-f]{64}$'",
            name="ck_first_seen_log_entries_signer_key_id",
        ),
        sa.CheckConstraint(
            "entry_signature ~ '^[0-9a-f]{128}$'",
            name="ck_first_seen_log_entries_entry_signature",
        ),
        sa.UniqueConstraint(
            "lane", "artifact_id", name="uq_first_seen_log_entries_lane_artifact"
        ),
        sa.UniqueConstraint("entry_hash", name="uq_first_seen_log_entries_entry_hash"),
        sa.UniqueConstraint("leaf_hash", name="uq_first_seen_log_entries_leaf_hash"),
    )
    op.create_index(
        "ix_first_seen_log_entries_source_sha256",
        "first_seen_log_entries",
        ["source_sha256", "seq"],
    )
    op.create_index(
        "ix_first_seen_log_entries_tree_sha256",
        "first_seen_log_entries",
        ["tree_sha256", "seq"],
    )
    op.create_index(
        "ix_first_seen_log_entries_artifact_id",
        "first_seen_log_entries",
        ["artifact_id"],
    )

    op.create_table(
        "first_seen_checkpoints",
        sa.Column(
            "checkpoint_id", sa.BigInteger(), primary_key=True, autoincrement=False
        ),
        sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("tree_size", sa.BigInteger(), nullable=False),
        sa.Column("first_seq", sa.BigInteger(), nullable=False, server_default="1"),
        sa.Column("last_seq", sa.BigInteger(), nullable=False),
        sa.Column("head_entry_hash", sa.Text(), nullable=False),
        sa.Column("merkle_root", sa.Text(), nullable=False),
        sa.Column("prev_checkpoint_hash", sa.Text(), nullable=False),
        sa.Column("checkpoint_hash", sa.Text(), nullable=False),
        sa.Column("published_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("signer_key_id", sa.Text(), nullable=False),
        sa.Column("signature", sa.Text(), nullable=False),
        sa.Column("chain_anchor_tx", sa.Text(), nullable=True),
        sa.CheckConstraint("checkpoint_id >= 1", name="ck_first_seen_checkpoints_id"),
        sa.CheckConstraint(
            "schema_version >= 1", name="ck_first_seen_checkpoints_schema_version"
        ),
        sa.CheckConstraint(
            "tree_size >= 1", name="ck_first_seen_checkpoints_tree_size"
        ),
        sa.CheckConstraint(
            "first_seq = 1 AND last_seq = tree_size",
            name="ck_first_seen_checkpoints_seq_range",
        ),
        sa.CheckConstraint(
            "head_entry_hash ~ '^[0-9a-f]{64}$'",
            name="ck_first_seen_checkpoints_head_entry_hash",
        ),
        sa.CheckConstraint(
            "merkle_root ~ '^[0-9a-f]{64}$'",
            name="ck_first_seen_checkpoints_merkle_root",
        ),
        sa.CheckConstraint(
            "prev_checkpoint_hash ~ '^[0-9a-f]{64}$'",
            name="ck_first_seen_checkpoints_prev_checkpoint_hash",
        ),
        sa.CheckConstraint(
            "checkpoint_hash ~ '^[0-9a-f]{64}$'",
            name="ck_first_seen_checkpoints_checkpoint_hash",
        ),
        sa.CheckConstraint(
            "signer_key_id ~ '^[0-9a-f]{64}$'",
            name="ck_first_seen_checkpoints_signer_key_id",
        ),
        sa.CheckConstraint(
            "signature ~ '^[0-9a-f]{128}$'",
            name="ck_first_seen_checkpoints_signature",
        ),
        sa.UniqueConstraint("tree_size", name="uq_first_seen_checkpoints_tree_size"),
        sa.UniqueConstraint(
            "checkpoint_hash", name="uq_first_seen_checkpoints_checkpoint_hash"
        ),
    )
    op.create_index(
        "ix_first_seen_checkpoints_published_at",
        "first_seen_checkpoints",
        ["published_at"],
    )

    op.execute(
        """CREATE FUNCTION guard_first_seen_log_append_only()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
        END $$"""
    )
    for table in ("first_seen_log_entries", "first_seen_checkpoints"):
        op.execute(
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION guard_first_seen_log_append_only()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION guard_first_seen_log_append_only()"
        )


def downgrade() -> None:
    for table in ("first_seen_checkpoints", "first_seen_log_entries"):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_no_truncate ON {table}")
        op.execute(f"DROP TRIGGER IF EXISTS {table}_immutable ON {table}")
    op.execute("DROP FUNCTION IF EXISTS guard_first_seen_log_append_only()")
    op.drop_index(
        "ix_first_seen_checkpoints_published_at",
        table_name="first_seen_checkpoints",
    )
    op.drop_table("first_seen_checkpoints")
    op.drop_index(
        "ix_first_seen_log_entries_artifact_id",
        table_name="first_seen_log_entries",
    )
    op.drop_index(
        "ix_first_seen_log_entries_tree_sha256",
        table_name="first_seen_log_entries",
    )
    op.drop_index(
        "ix_first_seen_log_entries_source_sha256",
        table_name="first_seen_log_entries",
    )
    op.drop_table("first_seen_log_entries")
