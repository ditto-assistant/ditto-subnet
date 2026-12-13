"""Add model_training verification lanes (DITTO-3938).

Lane 1 (optimistic eval-first + audit + Proof-of-Learning spot-checks) and
Lane 2 (attested training sandboxes) state. Touches only the cold
``model_training_*`` tables: every new column is nullable or has a constant
default (metadata-only in Postgres 11+), and one new cold table holds
reproducibility-fraud cooldowns. Every new behavior is off until a Backroom
settings revision enables it, so this migration changes no live behavior.

Revision ID: 9e3d5b7a1c42
Revises: 4d8b2f6a1c37
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "9e3d5b7a1c42"
down_revision: str | Sequence[str] | None = "4d8b2f6a1c37"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SUBMISSIONS = "model_training_submissions"
_RUNS = "model_training_runs"
_SEASONS = "model_training_seasons"


def upgrade() -> None:
    op.add_column(_SUBMISSIONS, sa.Column("coldkey", sa.Text(), nullable=True))
    op.add_column(
        _SUBMISSIONS,
        sa.Column(
            "verification_lane",
            sa.Text(),
            nullable=False,
            server_default="retrain",
        ),
    )
    op.add_column(
        _SUBMISSIONS,
        sa.Column(
            "verification_status",
            sa.Text(),
            nullable=False,
            server_default="not_required",
        ),
    )
    op.add_column(
        _SUBMISSIONS, sa.Column("audit_selected", sa.Boolean(), nullable=True)
    )
    op.add_column(
        _SUBMISSIONS, sa.Column("attestation_run_id", sa.Text(), nullable=True)
    )
    op.create_check_constraint(
        "model_training_submissions_verification_lane",
        _SUBMISSIONS,
        "verification_lane IN ('retrain', 'optimistic', 'attested')",
    )
    op.create_check_constraint(
        "model_training_submissions_verification_status",
        _SUBMISSIONS,
        "verification_status IN "
        "('not_required', 'pending', 'verified', 'skipped', 'failed')",
    )
    # One attested sandbox run can back at most one submission (replay guard).
    op.create_index(
        "model_training_submissions_attestation_run_key",
        _SUBMISSIONS,
        ["attestation_run_id"],
        unique=True,
        postgresql_where=sa.text("attestation_run_id IS NOT NULL"),
    )

    op.add_column(_SEASONS, sa.Column("secret", sa.Text(), nullable=True))
    op.create_check_constraint(
        "model_training_seasons_secret",
        _SEASONS,
        "secret IS NULL OR secret ~ '^[0-9a-f]{64}$'",
    )

    op.add_column(
        _RUNS,
        sa.Column(
            "work_kind",
            sa.Text(),
            nullable=False,
            server_default="train_and_eval",
        ),
    )
    op.add_column(
        _RUNS,
        sa.Column(
            "verification", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
    )
    op.drop_constraint("model_training_runs_status", _RUNS, type_="check")
    op.create_check_constraint(
        "model_training_runs_status",
        _RUNS,
        "status IN ('queued', 'leased', 'scored', 'verified', 'failed', 'abandoned')",
    )
    op.drop_constraint("model_training_runs_finished", _RUNS, type_="check")
    op.create_check_constraint(
        "model_training_runs_finished",
        _RUNS,
        "(status IN ('scored', 'verified', 'failed', 'abandoned')) "
        "= (finished_at IS NOT NULL)",
    )
    op.create_check_constraint(
        "model_training_runs_work_kind",
        _RUNS,
        "work_kind IN ('train_and_eval', 'eval_only', 'verify_spot_check', "
        "'verify_full_retrain')",
    )
    op.create_check_constraint(
        "model_training_runs_verified_kind",
        _RUNS,
        "status <> 'verified' OR work_kind = 'verify_spot_check'",
    )

    op.create_table(
        "model_training_penalties",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("hotkey", sa.Text(), nullable=False),
        sa.Column("coldkey", sa.Text(), nullable=True),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("until", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "submission_id", name="model_training_penalties_submission"
        ),
    )
    op.create_index(
        "model_training_penalties_hotkey_idx",
        "model_training_penalties",
        ["hotkey", sa.text("until DESC")],
    )
    op.create_index(
        "model_training_penalties_coldkey_idx",
        "model_training_penalties",
        ["coldkey", sa.text("until DESC")],
    )


def downgrade() -> None:
    op.drop_index(
        "model_training_penalties_coldkey_idx", table_name="model_training_penalties"
    )
    op.drop_index(
        "model_training_penalties_hotkey_idx", table_name="model_training_penalties"
    )
    op.drop_table("model_training_penalties")

    op.drop_constraint("model_training_runs_verified_kind", _RUNS, type_="check")
    op.drop_constraint("model_training_runs_work_kind", _RUNS, type_="check")
    # Verification-only runs cannot satisfy the narrower v1 constraints.
    op.execute(
        "DELETE FROM model_training_runs "
        "WHERE status = 'verified' OR work_kind <> 'train_and_eval'"
    )
    op.drop_constraint("model_training_runs_finished", _RUNS, type_="check")
    op.create_check_constraint(
        "model_training_runs_finished",
        _RUNS,
        "(status IN ('scored', 'failed', 'abandoned')) = (finished_at IS NOT NULL)",
    )
    op.drop_constraint("model_training_runs_status", _RUNS, type_="check")
    op.create_check_constraint(
        "model_training_runs_status",
        _RUNS,
        "status IN ('queued', 'leased', 'scored', 'failed', 'abandoned')",
    )
    op.drop_column(_RUNS, "verification")
    op.drop_column(_RUNS, "work_kind")

    op.drop_constraint("model_training_seasons_secret", _SEASONS, type_="check")
    op.drop_column(_SEASONS, "secret")

    op.drop_index(
        "model_training_submissions_attestation_run_key", table_name=_SUBMISSIONS
    )
    op.drop_constraint(
        "model_training_submissions_verification_status", _SUBMISSIONS, type_="check"
    )
    op.drop_constraint(
        "model_training_submissions_verification_lane", _SUBMISSIONS, type_="check"
    )
    op.drop_column(_SUBMISSIONS, "attestation_run_id")
    op.drop_column(_SUBMISSIONS, "audit_selected")
    op.drop_column(_SUBMISSIONS, "verification_status")
    op.drop_column(_SUBMISSIONS, "verification_lane")
    op.drop_column(_SUBMISSIONS, "coldkey")
