"""Add generator unreleased-copy tables/hold columns and generator_scorer fetch audit.

Revision ID: c4e8d2a19f05
Revises: 9a4f2c8e7b13
Create Date: 2026-12-02

SN-520:
1. Allow ``generator_scorer`` in ``artifact_fetch_audit.requester_kind`` and
   add an index on ``(artifact_sha256, fetched_at)`` so SHA lookups find both
   agent and generator fetches (admin reads, scorer leases, public downloads).
2. Add nullable copy-hold columns and partial index to ``generator_submissions``
   so unreleased-copy holds pause qualification without altering the closed
   ``status`` vocabulary or rejecting the submission.
3. Create ``generator_distinctive_items`` and
   ``generator_unreleased_copy_signals`` for the generator unreleased-copy
   signal (mirroring the agent lane).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c4e8d2a19f05"
down_revision: str | Sequence[str] | None = "9a4f2c8e7b13"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_AUDIT_TABLE = "artifact_fetch_audit"
_AUDIT_KIND_CHECK = "artifact_fetch_audit_requester_kind_check"


def upgrade() -> None:
    # 1. Artifact fetch audit: add generator_scorer requester kind.
    op.drop_constraint(_AUDIT_KIND_CHECK, _AUDIT_TABLE, type_="check")
    op.create_check_constraint(
        _AUDIT_KIND_CHECK,
        _AUDIT_TABLE,
        "requester_kind IN ("
        "'validator', 'screener', 'admin', 'public', 'miner', 'generator_scorer'"
        ")",
    )

    # 2. Generator submission hold columns (all nullable: metadata-only on PG 11+).
    op.add_column(
        "generator_submissions",
        sa.Column("copy_held_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )
    op.add_column(
        "generator_submissions",
        sa.Column("copy_hold_reason", sa.Text(), nullable=True),
    )
    op.add_column(
        "generator_submissions",
        sa.Column(
            "copy_hold_matched_submission_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
    )
    op.add_column(
        "generator_submissions",
        sa.Column("copy_hold_cleared_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )
    op.add_column(
        "generator_submissions",
        sa.Column("copy_hold_cleared_by", sa.Text(), nullable=True),
    )

    # 3. Generator distinctive items table (empty table: GIN index is instant).
    op.create_table(
        "generator_distinctive_items",
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("items_version", sa.Text(), nullable=False),
        sa.Column(
            "item_keys",
            postgresql.ARRAY(sa.BigInteger()),
            nullable=False,
        ),
        sa.Column("item_count", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "indexed_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["submission_id"],
            ["generator_submissions.submission_id"],
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "generator_distinctive_items_keys_gin_idx",
        "generator_distinctive_items",
        ["item_keys"],
        postgresql_using="gin",
    )

    # 4. Generator unreleased-copy signals table.
    op.create_table(
        "generator_unreleased_copy_signals",
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("signal_version", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("flagged", sa.Boolean(), nullable=False),
        sa.Column("top_score", sa.Float(), nullable=False),
        sa.Column(
            "top_matched_submission_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
        sa.Column("compared_submission_count", sa.Integer(), nullable=False),
        sa.Column("candidate_item_count", sa.Integer(), nullable=False),
        sa.Column(
            "evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "computed_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("submission_id", "signal_version"),
        sa.ForeignKeyConstraint(
            ["submission_id"],
            ["generator_submissions.submission_id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "mode IN ('shadow', 'enforce')",
            name="generator_unreleased_copy_signals_mode_check",
        ),
    )
    op.create_index(
        "generator_unreleased_copy_signals_flagged_idx",
        "generator_unreleased_copy_signals",
        ["signal_version", "flagged", "top_score"],
    )

    # 5. Build indexes on existing tables CONCURRENTLY so live writes never stall.
    with op.get_context().autocommit_block():
        op.create_index(
            "artifact_fetch_audit_sha_idx",
            _AUDIT_TABLE,
            ["artifact_sha256", "fetched_at"],
            postgresql_concurrently=True,
            if_not_exists=True,
        )
        op.create_index(
            "generator_submissions_copy_held_idx",
            "generator_submissions",
            ["copy_held_at"],
            postgresql_where=sa.text("status = 'active' AND copy_held_at IS NOT NULL"),
            postgresql_concurrently=True,
            if_not_exists=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(
            "artifact_fetch_audit_sha_idx",
            table_name=_AUDIT_TABLE,
            postgresql_concurrently=True,
            if_exists=True,
        )
        op.drop_index(
            "generator_submissions_copy_held_idx",
            table_name="generator_submissions",
            postgresql_concurrently=True,
            if_exists=True,
        )
    op.drop_index(
        "generator_unreleased_copy_signals_flagged_idx",
        table_name="generator_unreleased_copy_signals",
    )
    op.drop_table("generator_unreleased_copy_signals")
    op.drop_index(
        "generator_distinctive_items_keys_gin_idx",
        table_name="generator_distinctive_items",
    )
    op.drop_table("generator_distinctive_items")
    op.drop_column("generator_submissions", "copy_hold_cleared_by")
    op.drop_column("generator_submissions", "copy_hold_cleared_at")
    op.drop_column("generator_submissions", "copy_hold_matched_submission_id")
    op.drop_column("generator_submissions", "copy_hold_reason")
    op.drop_column("generator_submissions", "copy_held_at")
    op.drop_constraint(_AUDIT_KIND_CHECK, _AUDIT_TABLE, type_="check")
    # Retain historical generator_scorer audit rows while restoring the old check.
    op.create_check_constraint(
        _AUDIT_KIND_CHECK,
        _AUDIT_TABLE,
        "requester_kind IN ('validator', 'screener', 'admin', 'public', 'miner')",
        postgresql_not_valid=True,
    )
