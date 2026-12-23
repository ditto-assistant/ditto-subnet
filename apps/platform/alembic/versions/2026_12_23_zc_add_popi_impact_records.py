"""Add append-only PoPI impact records and the agent receipt impact gate.

Revision ID: b94f6c2d1e85
Revises: a83e5b1c0d74
Create Date: 2026-12-23

1. ``popi_impact_records`` stores one on/off measurement of one feature.
   Records are never updated or deleted. A correction or a new measurement is a
   new row that names the row it replaces and says why, so each
   ``(submission_id, feature_slug)`` has one unbroken chain.
2. ``popi_receipts`` gains the record an agent receipt was minted on, or the
   public reason it was minted without one. Existing receipts keep both columns
   ``NULL`` and are not rewritten.
3. ``popi_settings.impact_thresholds`` stores the audited thresholds. ``NULL``
   means the proposed application defaults.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b94f6c2d1e85"
down_revision: str | Sequence[str] | None = "a83e5b1c0d74"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "popi_impact_records",
        sa.Column("impact_record_id", sa.UUID(), primary_key=True),
        sa.Column("submission_id", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.Text(), nullable=False),
        sa.Column("feature_slug", sa.Text(), nullable=False),
        sa.Column(
            "evaluation_id",
            sa.UUID(),
            sa.ForeignKey(
                "popi_evaluations.evaluation_id",
                name="popi_impact_records_evaluation_fkey",
            ),
            nullable=True,
        ),
        sa.Column(
            "receipt_id",
            sa.UUID(),
            sa.ForeignKey(
                "popi_receipts.receipt_id", name="popi_impact_records_receipt_fkey"
            ),
            nullable=True,
        ),
        sa.Column("metric", sa.Text(), nullable=False),
        sa.Column("sample_size", sa.Integer(), nullable=False),
        sa.Column("off_value", sa.Float(), nullable=False),
        sa.Column("on_value", sa.Float(), nullable=False),
        sa.Column("interval_low", sa.Float(), nullable=False),
        sa.Column("interval_high", sa.Float(), nullable=False),
        sa.Column("confidence_level", sa.Float(), nullable=False),
        sa.Column("blind_on_preferred", sa.Integer(), nullable=True),
        sa.Column("blind_off_preferred", sa.Integer(), nullable=True),
        sa.Column("blind_ties", sa.Integer(), nullable=True),
        sa.Column("eval_set_commitment", sa.Text(), nullable=False),
        sa.Column("code_revision", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("blind_result", sa.Text(), nullable=False),
        sa.Column("thresholds_json", postgresql.JSONB(), nullable=False),
        sa.Column("settings_version", sa.Integer(), nullable=False),
        sa.Column(
            "supersedes_id",
            sa.UUID(),
            sa.ForeignKey(
                "popi_impact_records.impact_record_id",
                name="popi_impact_records_supersedes_fkey",
            ),
            nullable=True,
        ),
        sa.Column("correction_reason", sa.Text(), nullable=True),
        sa.Column("recorded_by", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("supersedes_id", name="popi_impact_records_supersedes_uq"),
        sa.CheckConstraint(
            "num_nonnulls(evaluation_id, receipt_id) = 1",
            name="popi_impact_records_subject_check",
        ),
        sa.CheckConstraint(
            "outcome IN ('gain', 'neutral', 'harm', 'not_measured')",
            name="popi_impact_records_outcome_check",
        ),
        sa.CheckConstraint(
            "blind_result IN ('preferred', 'no_clear_preference', 'not_run')",
            name="popi_impact_records_blind_result_check",
        ),
        sa.CheckConstraint(
            "num_nonnulls(blind_on_preferred, blind_off_preferred, blind_ties) "
            "IN (0, 3)",
            name="popi_impact_records_blind_counts_check",
        ),
        sa.CheckConstraint("sample_size >= 1", name="popi_impact_records_sample_check"),
        sa.CheckConstraint(
            "interval_low <= interval_high",
            name="popi_impact_records_interval_check",
        ),
        sa.CheckConstraint(
            "source_sha256 ~ '^[0-9a-f]{64}$'",
            name="popi_impact_records_source_sha_check",
        ),
        sa.CheckConstraint(
            "eval_set_commitment ~ '^[0-9a-f]{64}$'",
            name="popi_impact_records_commitment_check",
        ),
        sa.CheckConstraint(
            "(supersedes_id IS NULL AND correction_reason IS NULL) OR "
            "(supersedes_id IS NOT NULL AND length(correction_reason) >= 8)",
            name="popi_impact_records_correction_check",
        ),
    )
    # One chain per feature: only one record may have no predecessor, and the
    # unique supersedes_id above stops a chain from forking.
    op.create_index(
        "popi_impact_records_root_uq",
        "popi_impact_records",
        ["submission_id", "feature_slug"],
        unique=True,
        postgresql_where=sa.text("supersedes_id IS NULL"),
    )
    op.create_index(
        "popi_impact_records_feature_idx",
        "popi_impact_records",
        ["submission_id", "feature_slug", "created_at"],
    )
    op.execute(
        """CREATE FUNCTION guard_popi_impact_records_append_only()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'popi_impact_records is append-only';
        END $$"""
    )
    op.execute(
        "CREATE TRIGGER popi_impact_records_immutable BEFORE UPDATE OR DELETE "
        "ON popi_impact_records FOR EACH ROW "
        "EXECUTE FUNCTION guard_popi_impact_records_append_only()"
    )
    op.execute(
        "CREATE TRIGGER popi_impact_records_no_truncate BEFORE TRUNCATE "
        "ON popi_impact_records FOR EACH STATEMENT "
        "EXECUTE FUNCTION guard_popi_impact_records_append_only()"
    )

    op.add_column(
        "popi_receipts", sa.Column("impact_record_id", sa.UUID(), nullable=True)
    )
    op.create_foreign_key(
        "popi_receipts_impact_record_fkey",
        "popi_receipts",
        "popi_impact_records",
        ["impact_record_id"],
        ["impact_record_id"],
    )
    op.add_column(
        "popi_receipts", sa.Column("impact_override_reason", sa.Text(), nullable=True)
    )
    op.create_check_constraint(
        "popi_receipts_impact_override_reason_check",
        "popi_receipts",
        "impact_override_reason IS NULL OR length(impact_override_reason) >= 8",
    )

    op.add_column(
        "popi_settings",
        sa.Column("impact_thresholds", postgresql.JSONB(), nullable=True),
    )
    op.create_check_constraint(
        "popi_settings_impact_thresholds_check",
        "popi_settings",
        "impact_thresholds IS NULL OR jsonb_typeof(impact_thresholds) = 'object'",
    )


def downgrade() -> None:
    op.drop_constraint(
        "popi_settings_impact_thresholds_check", "popi_settings", type_="check"
    )
    op.drop_column("popi_settings", "impact_thresholds")

    op.drop_constraint(
        "popi_receipts_impact_override_reason_check", "popi_receipts", type_="check"
    )
    op.drop_column("popi_receipts", "impact_override_reason")
    op.drop_constraint(
        "popi_receipts_impact_record_fkey", "popi_receipts", type_="foreignkey"
    )
    op.drop_column("popi_receipts", "impact_record_id")

    op.drop_table("popi_impact_records")
    op.execute("DROP FUNCTION IF EXISTS guard_popi_impact_records_append_only()")
