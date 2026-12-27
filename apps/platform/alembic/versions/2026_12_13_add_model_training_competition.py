"""Add the model_training (Data + Methodology + Verified Weights) competition.

Seven brand-new cold tables, touching zero hot tables. Empty settings table
resolves to ``mode=off``, so this migration changes no live behavior on deploy.
Contract: ``docs/research/cpm/model-training-competition-v1.md``.

Revision ID: c4a9d82e1b57
Revises: e7b4c2a91f08
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c4a9d82e1b57"
down_revision: str | Sequence[str] | None = "e7b4c2a91f08"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NOW = sa.func.now()


def _ts(name: str, *, nullable: bool = True, now: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.TIMESTAMP(timezone=True),
        nullable=nullable,
        server_default=_NOW if now else None,
    )


def upgrade() -> None:
    op.create_table(
        "model_training_settings_revisions",
        sa.Column("revision", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("parent_revision", sa.Integer(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("settings", postgresql.JSONB(), nullable=False),
        sa.Column("checksum", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        _ts("created_at", nullable=False, now=True),
        sa.CheckConstraint("scope = '*'", name="model_training_settings_scope_check"),
        sa.CheckConstraint(
            "length(checksum) = 64", name="model_training_settings_checksum_check"
        ),
        sa.CheckConstraint(
            "parent_revision >= 0",
            name="model_training_settings_parent_revision_check",
        ),
        sa.CheckConstraint(
            "length(trim(reason)) >= 8", name="model_training_settings_reason_check"
        ),
        sa.CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="model_training_settings_actor_check",
        ),
        sa.UniqueConstraint(
            "scope", "parent_revision", name="model_training_settings_scope_parent_key"
        ),
    )

    op.create_table(
        "model_training_submissions",
        sa.Column("submission_id", sa.UUID(), primary_key=True),
        sa.Column("hotkey", sa.Text(), nullable=False),
        sa.Column("ditto_user_id", sa.Text()),
        sa.Column("ditto_link_source", sa.Text()),
        sa.Column("hf_repo", sa.Text(), nullable=False),
        sa.Column("revision", sa.Text(), nullable=False),
        sa.Column("manifest", postgresql.JSONB(), nullable=False),
        sa.Column("manifest_sha256", sa.Text(), nullable=False),
        sa.Column("recipe", postgresql.JSONB()),
        sa.Column("canonical_recipe_sha256", sa.Text()),
        sa.Column("canonical_dataset_sha256", sa.Text()),
        sa.Column("canonical_bundle_sha256", sa.Text()),
        sa.Column("target_role", sa.Text(), nullable=False),
        sa.Column("base_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("commitment_block", sa.BigInteger(), nullable=False),
        sa.Column("total_bytes", sa.BigInteger(), nullable=False),
        sa.Column("dataset_bytes", sa.BigInteger(), nullable=False),
        sa.Column("example_count", sa.Integer()),
        sa.Column("stage_count", sa.Integer()),
        sa.Column("total_steps", sa.Integer()),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("reject_reason", sa.Text()),
        sa.Column(
            "release_status", sa.Text(), nullable=False, server_default="private"
        ),
        sa.Column("crowned_season", sa.Integer()),
        _ts("crowned_at"),
        _ts("release_at"),
        _ts("released_at"),
        sa.Column("screening_detail", postgresql.JSONB()),
        sa.Column(
            "screening_attempts", sa.Integer(), nullable=False, server_default="0"
        ),
        _ts("screening_lease_until"),
        _ts("created_at", nullable=False, now=True),
        _ts("updated_at", nullable=False, now=True),
        sa.CheckConstraint(
            "length(hotkey) BETWEEN 1 AND 64", name="model_training_submissions_hotkey"
        ),
        sa.CheckConstraint(
            "length(hf_repo) BETWEEN 3 AND 200",
            name="model_training_submissions_hf_repo",
        ),
        sa.CheckConstraint(
            "revision ~ '^[0-9a-f]{40}$'", name="model_training_submissions_revision"
        ),
        sa.CheckConstraint(
            "manifest_sha256 ~ '^[0-9a-f]{64}$'",
            name="model_training_submissions_manifest_sha",
        ),
        sa.CheckConstraint(
            "target_role IN ('executor', 'cpm', 'docpointer', 'tools_head')",
            name="model_training_submissions_role",
        ),
        sa.CheckConstraint(
            "kind IN ('recipe_data', 'recipe_data_weights')",
            name="model_training_submissions_kind",
        ),
        sa.CheckConstraint(
            "status IN ('screening', 'queued', 'scored', 'rejected', 'superseded')",
            name="model_training_submissions_status",
        ),
        sa.CheckConstraint(
            "release_status IN ('private', 'embargoed', 'released')",
            name="model_training_submissions_release_status",
        ),
        sa.CheckConstraint(
            "commitment_block >= 0 AND total_bytes > 0 "
            "AND dataset_bytes > 0 AND screening_attempts >= 0",
            name="model_training_submissions_counts",
        ),
        sa.CheckConstraint(
            "(status = 'rejected') = (reject_reason IS NOT NULL)",
            name="model_training_submissions_rejected",
        ),
        sa.CheckConstraint(
            "status IN ('screening', 'rejected') "
            "OR canonical_bundle_sha256 IS NOT NULL",
            name="model_training_submissions_screened",
        ),
        sa.CheckConstraint(
            "(release_status = 'released') = (released_at IS NOT NULL)",
            name="model_training_submissions_released_ts",
        ),
    )
    op.create_index(
        "model_training_submissions_hotkey_idx",
        "model_training_submissions",
        ["hotkey", sa.text("created_at DESC")],
    )
    op.create_index(
        "model_training_submissions_status_idx",
        "model_training_submissions",
        ["status", "created_at"],
    )
    op.create_index(
        "model_training_submissions_bundle_idx",
        "model_training_submissions",
        ["canonical_bundle_sha256"],
    )
    op.create_index(
        "model_training_submissions_manifest_idx",
        "model_training_submissions",
        ["manifest_sha256"],
    )
    op.create_index(
        "model_training_submissions_release_idx",
        "model_training_submissions",
        ["release_status", "release_at"],
    )

    op.create_table(
        "model_training_seasons",
        sa.Column("season", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("open_block", sa.BigInteger(), nullable=False),
        sa.Column("open_block_hash", sa.Text(), nullable=False),
        sa.Column("secret_commitment", sa.Text(), nullable=False),
        sa.Column("seeds", postgresql.JSONB(), nullable=False),
        sa.Column("bench_version", sa.Integer(), nullable=False),
        sa.Column("training_score_version", sa.Integer(), nullable=False),
        sa.Column(
            "king_submission_id",
            sa.UUID(),
            sa.ForeignKey(
                "model_training_submissions.submission_id", ondelete="SET NULL"
            ),
        ),
        sa.Column(
            "king_scores",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("gpu_sku", sa.Text()),
        sa.Column("settings_revision", sa.Integer(), nullable=False),
        _ts("opened_at", nullable=False, now=True),
        _ts("closes_at", nullable=False),
        _ts("closed_at"),
        sa.CheckConstraint("season >= 1", name="model_training_seasons_season"),
        sa.CheckConstraint(
            "open_block_hash ~ '^0x[0-9a-f]{64}$'",
            name="model_training_seasons_block_hash",
        ),
        sa.CheckConstraint(
            "secret_commitment ~ '^[0-9a-f]{64}$'",
            name="model_training_seasons_secret_commitment",
        ),
    )
    op.create_index(
        "model_training_seasons_open_key",
        "model_training_seasons",
        [sa.text("(closed_at IS NULL)")],
        unique=True,
        postgresql_where=sa.text("closed_at IS NULL"),
    )

    op.create_table(
        "model_training_runs",
        sa.Column("run_id", sa.UUID(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column(
            "submission_id",
            sa.UUID(),
            sa.ForeignKey(
                "model_training_submissions.submission_id", ondelete="CASCADE"
            ),
        ),
        sa.Column("base_id", sa.Text(), nullable=False),
        sa.Column(
            "season",
            sa.Integer(),
            sa.ForeignKey("model_training_seasons.season", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("training_score_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("score", sa.Double()),
        sa.Column("public_score", sa.Double()),
        sa.Column("holdout_score", sa.Double()),
        sa.Column("paired_z", sa.Double()),
        sa.Column("kl_tok", sa.Double()),
        sa.Column("recitation_share", sa.Double()),
        sa.Column("merged_weights_sha256", sa.Text()),
        sa.Column("components", postgresql.JSONB()),
        sa.Column("per_seed", postgresql.JSONB()),
        sa.Column("scorer_id", sa.Text()),
        sa.Column("scorer_version", sa.Text()),
        sa.Column("gpu_sku", sa.Text()),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_id", sa.UUID()),
        _ts("lease_expires_at"),
        _ts("created_at", nullable=False, now=True),
        _ts("started_at"),
        _ts("finished_at"),
        sa.Column("fault", sa.Text()),
        sa.CheckConstraint(
            "kind IN ('submission', 'reference')", name="model_training_runs_kind"
        ),
        sa.CheckConstraint(
            "(kind = 'submission') = (submission_id IS NOT NULL)",
            name="model_training_runs_kind_submission",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'leased', 'scored', 'failed', 'abandoned')",
            name="model_training_runs_status",
        ),
        sa.CheckConstraint(
            "(status = 'scored') = (score IS NOT NULL)",
            name="model_training_runs_scored",
        ),
        sa.CheckConstraint(
            "(status = 'leased') = (lease_id IS NOT NULL)",
            name="model_training_runs_leased",
        ),
        sa.CheckConstraint(
            "(lease_id IS NULL) = (lease_expires_at IS NULL)",
            name="model_training_runs_lease_expiry",
        ),
        sa.CheckConstraint(
            "(status IN ('scored', 'failed', 'abandoned')) = (finished_at IS NOT NULL)",
            name="model_training_runs_finished",
        ),
        sa.CheckConstraint("attempts >= 0", name="model_training_runs_attempts"),
    )
    op.create_index(
        "model_training_runs_open_submission_key",
        "model_training_runs",
        ["submission_id", "season"],
        unique=True,
        postgresql_where=sa.text(
            "submission_id IS NOT NULL AND status IN ('queued', 'leased')"
        ),
    )
    op.create_index(
        "model_training_runs_open_reference_key",
        "model_training_runs",
        ["season", "base_id"],
        unique=True,
        postgresql_where=sa.text(
            "kind = 'reference' AND status IN ('queued', 'leased')"
        ),
    )
    op.create_index(
        "model_training_runs_season_status_idx",
        "model_training_runs",
        ["season", "status", "created_at"],
    )

    op.create_table(
        "model_training_credit_charges",
        sa.Column("charge_id", sa.UUID(), primary_key=True),
        sa.Column(
            "submission_id",
            sa.UUID(),
            sa.ForeignKey(
                "model_training_submissions.submission_id", ondelete="CASCADE"
            ),
            nullable=False,
        ),
        sa.Column("hotkey", sa.Text(), nullable=False),
        sa.Column("ditto_user_id", sa.Text(), nullable=False),
        sa.Column("link_source", sa.Text(), nullable=False),
        sa.Column("amount_microusd", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("external_receipt", sa.Text()),
        sa.Column("error_detail", sa.Text()),
        _ts("created_at", nullable=False, now=True),
        _ts("updated_at", nullable=False, now=True),
        sa.UniqueConstraint(
            "idempotency_key", name="model_training_credit_charges_idem_key"
        ),
        sa.CheckConstraint(
            "amount_microusd >= 0", name="model_training_credit_charges_amount"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'charged', 'refund_pending', "
            "'refunded', 'failed', 'uncertain')",
            name="model_training_credit_charges_status",
        ),
    )
    op.create_index(
        "model_training_credit_charges_submission_idx",
        "model_training_credit_charges",
        ["submission_id", sa.text("created_at DESC")],
    )

    op.create_table(
        "model_training_scorer_heartbeats",
        sa.Column("scorer_id", sa.Text(), primary_key=True),
        sa.Column("scorer_version", sa.Text()),
        sa.Column("gpu_sku", sa.Text()),
        sa.Column("last_poll", sa.Text(), nullable=False),
        _ts("first_seen_at", nullable=False, now=True),
        _ts("last_seen_at", nullable=False, now=True),
    )

    op.create_table(
        "model_training_operator_actions",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "detail",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        _ts("created_at", nullable=False, now=True),
        sa.CheckConstraint(
            "action IN ('rotate_season', 'rescore', 'reject', 'crown')",
            name="model_training_operator_actions_action",
        ),
        sa.CheckConstraint(
            "length(trim(reason)) >= 8",
            name="model_training_operator_actions_reason",
        ),
        sa.CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name="model_training_operator_actions_actor",
        ),
    )
    op.create_index(
        "model_training_operator_actions_subject_idx",
        "model_training_operator_actions",
        ["subject", sa.text("created_at DESC")],
    )


def downgrade() -> None:
    op.drop_table("model_training_operator_actions")
    op.drop_table("model_training_scorer_heartbeats")
    op.drop_table("model_training_credit_charges")
    op.drop_table("model_training_runs")
    op.drop_table("model_training_seasons")
    op.drop_table("model_training_submissions")
    op.drop_table("model_training_settings_revisions")
