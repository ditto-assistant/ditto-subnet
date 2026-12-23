"""Archive dueling slice bytes to private object storage; sample the DB disk.

Revision ID: 08ba37f5ba93
Revises: c05a7d3e2f96
Create Date: 2026-12-23

``dueling_slice_preparations`` records where each archived slice is and what
was verified. Every new column is nullable or has a constant default, so no
row is rewritten. The ready check gains a third way for a ready slice to have
no ``slice_bytes``: a verified archive copy. Re-adding it scans only the small
main heap (null tests never read TOAST).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "08ba37f5ba93"
down_revision: str | Sequence[str] | None = "c05a7d3e2f96"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "dueling_slice_preparations"
_READY = "dueling_slice_preparations_ready_check"
_ARCHIVE = "dueling_slice_preparations_archive_check"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("archive_key", sa.Text()))
    op.add_column(_TABLE, sa.Column("archive_raw_bytes", sa.BigInteger()))
    op.add_column(_TABLE, sa.Column("archive_stored_bytes", sa.BigInteger()))
    op.add_column(_TABLE, sa.Column("archive_verified_at", sa.TIMESTAMP(timezone=True)))
    op.add_column(_TABLE, sa.Column("bytes_archived_at", sa.TIMESTAMP(timezone=True)))
    op.add_column(_TABLE, sa.Column("archive_restored_at", sa.TIMESTAMP(timezone=True)))
    op.add_column(
        _TABLE,
        sa.Column("archive_attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(_TABLE, sa.Column("archive_error", sa.Text()))
    op.add_column(_TABLE, sa.Column("archive_retry_at", sa.TIMESTAMP(timezone=True)))
    op.create_check_constraint(
        _ARCHIVE,
        _TABLE,
        "(archive_key IS NULL) = (archive_verified_at IS NULL) AND "
        "(archive_key IS NULL) = (archive_raw_bytes IS NULL) AND "
        "(archive_key IS NULL) = (archive_stored_bytes IS NULL) AND "
        "(bytes_archived_at IS NULL OR "
        "(archive_key IS NOT NULL AND slice_bytes IS NULL))",
    )
    op.drop_constraint(_READY, _TABLE, type_="check")
    op.create_check_constraint(
        _READY,
        _TABLE,
        "(status = 'ready') = (slice_sha256 IS NOT NULL) AND "
        "(status <> 'ready' OR slice_bytes IS NOT NULL "
        "OR bytes_pruned_at IS NOT NULL OR bytes_archived_at IS NOT NULL)",
    )
    op.create_table(
        "dueling_slice_archive_settings_revisions",
        sa.Column("revision", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("parent_revision", sa.Integer(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("max_slices_per_tick", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "mode IN ('off', 'dry_run', 'copy', 'archive')",
            name="dueling_slice_archive_settings_mode_check",
        ),
        sa.CheckConstraint(
            "max_slices_per_tick BETWEEN 1 AND 200",
            name="dueling_slice_archive_settings_batch_check",
        ),
        sa.CheckConstraint(
            "length(trim(reason)) >= 8",
            name="dueling_slice_archive_settings_reason_check",
        ),
        sa.CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="dueling_slice_archive_settings_actor_check",
        ),
        sa.UniqueConstraint(
            "parent_revision", name="dueling_slice_archive_settings_parent_key"
        ),
    )
    op.create_table(
        "dueling_slice_archive_state",
        sa.Column("id", sa.SmallInteger(), primary_key=True, autoincrement=False),
        sa.Column("last_tick_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("settings_revision", sa.Integer(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("selected", sa.Integer(), nullable=False),
        sa.Column("copied", sa.Integer(), nullable=False),
        sa.Column("cleared", sa.Integer(), nullable=False),
        sa.Column("skipped", sa.Integer(), nullable=False),
        sa.Column("failed", sa.Integer(), nullable=False),
        sa.Column("raw_bytes", sa.BigInteger(), nullable=False),
        sa.Column("stored_bytes", sa.BigInteger(), nullable=False),
        sa.Column("last_error", sa.Text()),
        sa.CheckConstraint("id = 1", name="dueling_slice_archive_state_singleton"),
    )
    op.create_table(
        "database_disk_samples",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "observed_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("database_bytes", sa.BigInteger(), nullable=False),
        sa.Column("filesystem_total_bytes", sa.BigInteger()),
        sa.Column("filesystem_available_bytes", sa.BigInteger()),
        sa.Column("wal_bytes", sa.BigInteger()),
        sa.Column("log_bytes", sa.BigInteger()),
        sa.CheckConstraint(
            "source IN ('host', 'platform')",
            name="database_disk_samples_source_check",
        ),
        sa.CheckConstraint(
            "source <> 'host' OR (filesystem_total_bytes > 0 AND "
            "filesystem_available_bytes BETWEEN 0 AND filesystem_total_bytes "
            "AND filesystem_total_bytes IS NOT NULL "
            "AND filesystem_available_bytes IS NOT NULL)",
            name="database_disk_samples_host_check",
        ),
    )
    op.create_index(
        "database_disk_samples_source_idx",
        "database_disk_samples",
        ["source", "observed_at"],
    )


def downgrade() -> None:
    # Refuse rather than lose the only pointer to archived bytes.
    op.execute(
        """
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM dueling_slice_preparations
                     WHERE slice_bytes IS NULL AND archive_key IS NOT NULL) THEN
            RAISE EXCEPTION
              'restore archived dueling slices before downgrading 08ba37f5ba93';
          END IF;
        END $$
        """
    )
    op.drop_table("database_disk_samples")
    op.drop_table("dueling_slice_archive_state")
    op.drop_table("dueling_slice_archive_settings_revisions")
    op.drop_constraint(_READY, _TABLE, type_="check")
    op.create_check_constraint(
        _READY,
        _TABLE,
        "(status = 'ready') = (slice_sha256 IS NOT NULL) AND "
        "(status <> 'ready' OR slice_bytes IS NOT NULL "
        "OR bytes_pruned_at IS NOT NULL)",
    )
    op.drop_constraint(_ARCHIVE, _TABLE, type_="check")
    for column in (
        "archive_retry_at",
        "archive_error",
        "archive_attempts",
        "archive_restored_at",
        "bytes_archived_at",
        "archive_verified_at",
        "archive_stored_bytes",
        "archive_raw_bytes",
        "archive_key",
    ):
        op.drop_column(_TABLE, column)
