"""SN118 Proof of Product Improvement (PoPI) schema: settings, receipts, catalog, evals.

Adds five new tables (touching no existing tables):
- ``popi_settings``: singleton policy row (default ``mode = 'off'``, all cost-cut
  toggles ``false`` so deploy is a zero-behavior-change no-op until flipped via
  Backroom MCP).
- ``popi_settings_audit``: append-only operator audit trail for every settings
  mutation.
- ``popi_capabilities``: Public Shipped-Capabilities Catalog updated automatically
  when receipts ship.
- ``popi_receipts``: PoPI / PoBI Receipt Ledger (signed public proof + opaque
  private merge attestation hash, zero private backend source).
- ``popi_evaluations``: Stage-1 Researchability Gate records, Multi-Model Council
  blind votes, consensus status, and structured public rejection codes.

Operator ``reason`` and ``revocation_reason`` columns are bounded below only
(``test_operator_reason_fields_have_no_upper_bound``); every other text column
has an explicit upper bound.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "e92a4b7d3f10"
down_revision: str | Sequence[str] | None = "d81f3a6c2e95"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.TIMESTAMP(timezone=True)
_HEX64 = "^[0-9a-f]{64}$"
_SLUG = "^[a-z0-9][a-z0-9_-]{1,95}$"
_REJECTION_CODES = (
    "'BELOW_RESEARCHABILITY_GATE', 'ALREADY_SHIPPED_IN_PRODUCT', "
    "'OVERFIT_OR_BENCH_SPECIFIC', 'NO_MATERIAL_NOVELTY', "
    "'HARNESS_ONLY_OPTIMIZATION'"
)


def upgrade() -> None:
    op.create_table(
        "popi_settings",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("mode", sa.Text(), nullable=False, server_default="off"),
        sa.Column(
            "hybrid_popi_share_bps", sa.Integer(), nullable=False, server_default="5000"
        ),
        sa.Column(
            "agent_popi_share_bps", sa.Integer(), nullable=False, server_default="7200"
        ),
        sa.Column(
            "generator_pobi_share_bps",
            sa.Integer(),
            nullable=False,
            server_default="1600",
        ),
        sa.Column(
            "gate_slice_share_bps", sa.Integer(), nullable=False, server_default="1200"
        ),
        sa.Column("taper_curve", sa.Text(), nullable=False, server_default="power_law"),
        sa.Column("taper_tau_days", sa.Float(), nullable=False, server_default="30.0"),
        sa.Column("taper_power_p", sa.Float(), nullable=False, server_default="1.5"),
        sa.Column(
            "taper_half_life_days", sa.Float(), nullable=False, server_default="45.0"
        ),
        sa.Column(
            "tier_credits_json",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text('\'{"T1": 1.0, "T2": 3.0, "T3": 8.0}\'::jsonb'),
        ),
        sa.Column(
            "gate_window_days", sa.Integer(), nullable=False, server_default="14"
        ),
        sa.Column(
            "agent_gate_quality_floor",
            sa.Float(),
            nullable=False,
            server_default="0.7",
        ),
        sa.Column(
            "generator_gate_discrimination_floor",
            sa.Float(),
            nullable=False,
            server_default="0.15",
        ),
        sa.Column(
            "disable_continual_retests",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "disable_dueling_seasons",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "disable_top5_confirmations",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "single_pass_generator_gate",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_by", sa.Text(), nullable=True),
        sa.Column("updated_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("id = 1", name="popi_settings_singleton_check"),
        sa.CheckConstraint(
            "mode IN ('off', 'shadow', 'hybrid', 'enforce')",
            name="popi_settings_mode_check",
        ),
        sa.CheckConstraint(
            "hybrid_popi_share_bps BETWEEN 0 AND 10000",
            name="popi_settings_hybrid_bps_check",
        ),
        sa.CheckConstraint(
            "agent_popi_share_bps BETWEEN 0 AND 10000",
            name="popi_settings_agent_bps_check",
        ),
        sa.CheckConstraint(
            "generator_pobi_share_bps BETWEEN 0 AND 10000",
            name="popi_settings_generator_bps_check",
        ),
        sa.CheckConstraint(
            "gate_slice_share_bps BETWEEN 0 AND 10000",
            name="popi_settings_gate_bps_check",
        ),
        sa.CheckConstraint(
            "agent_popi_share_bps + generator_pobi_share_bps "
            "+ gate_slice_share_bps = 10000",
            name="popi_settings_bucket_sum_check",
        ),
        sa.CheckConstraint(
            "taper_curve IN ('power_law', 'exponential')",
            name="popi_settings_taper_curve_check",
        ),
        sa.CheckConstraint(
            "taper_tau_days > 0 AND taper_tau_days <= 3650",
            name="popi_settings_taper_tau_check",
        ),
        sa.CheckConstraint(
            "taper_power_p > 0 AND taper_power_p <= 10",
            name="popi_settings_taper_power_check",
        ),
        sa.CheckConstraint(
            "taper_half_life_days > 0 AND taper_half_life_days <= 3650",
            name="popi_settings_taper_half_life_check",
        ),
        sa.CheckConstraint(
            "gate_window_days BETWEEN 1 AND 365",
            name="popi_settings_gate_window_check",
        ),
        sa.CheckConstraint(
            "agent_gate_quality_floor >= 0 AND agent_gate_quality_floor <= 1.0",
            name="popi_settings_agent_floor_check",
        ),
        sa.CheckConstraint(
            "generator_gate_discrimination_floor >= 0 "
            "AND generator_gate_discrimination_floor <= 1.0",
            name="popi_settings_generator_floor_check",
        ),
        sa.CheckConstraint("version >= 0", name="popi_settings_version_check"),
        sa.CheckConstraint(
            "updated_by IS NULL OR length(updated_by) BETWEEN 1 AND 320",
            name="popi_settings_updated_by_check",
        ),
    )
    op.execute("INSERT INTO popi_settings (id) VALUES (1)")

    op.create_table(
        "popi_settings_audit",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("before", postgresql.JSONB(), nullable=False),
        sa.Column("after", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("version >= 1", name="popi_settings_audit_version_check"),
        sa.CheckConstraint(
            "length(actor) BETWEEN 1 AND 320", name="popi_settings_audit_actor_check"
        ),
        sa.CheckConstraint(
            "length(reason) >= 8", name="popi_settings_audit_reason_check"
        ),
    )

    op.create_table(
        "popi_capabilities",
        sa.Column("slug", sa.Text(), primary_key=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("blog_post_url", sa.Text(), nullable=False),
        sa.Column("track", sa.Text(), nullable=False),
        sa.Column("shipped_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("created_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(f"slug ~ '{_SLUG}'", name="popi_capabilities_slug_check"),
        sa.CheckConstraint(
            "length(title) BETWEEN 1 AND 200", name="popi_capabilities_title_check"
        ),
        sa.CheckConstraint(
            "length(summary) BETWEEN 1 AND 2000", name="popi_capabilities_summary_check"
        ),
        sa.CheckConstraint(
            "length(blog_post_url) BETWEEN 1 AND 512",
            name="popi_capabilities_url_check",
        ),
        sa.CheckConstraint(
            "track IN ('agent', 'generator')", name="popi_capabilities_track_check"
        ),
        sa.CheckConstraint(
            "length(created_by) BETWEEN 1 AND 320",
            name="popi_capabilities_created_by_check",
        ),
    )
    op.create_index(
        "popi_capabilities_track_shipped_idx",
        "popi_capabilities",
        ["track", "shipped_at"],
    )

    op.create_table(
        "popi_receipts",
        sa.Column("receipt_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("track", sa.Text(), nullable=False),
        sa.Column("miner_coldkey", sa.Text(), nullable=False),
        sa.Column("miner_hotkey", sa.Text(), nullable=False),
        sa.Column("submission_id", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.Text(), nullable=False),
        sa.Column("feature_slug", sa.Text(), nullable=False),
        sa.Column("feature_title", sa.Text(), nullable=False),
        sa.Column("feature_summary", sa.Text(), nullable=False),
        sa.Column("impact_tier", sa.Text(), nullable=False),
        sa.Column("blog_post_url", sa.Text(), nullable=False),
        sa.Column("private_merge_attestation_sha", sa.Text(), nullable=False),
        sa.Column("council_verdict_json", postgresql.JSONB(), nullable=False),
        sa.Column("shipped_at", _TS, nullable=False),
        sa.Column("revoked_at", _TS, nullable=True),
        sa.Column("revocation_reason", sa.Text(), nullable=True),
        sa.Column("minted_by", sa.Text(), nullable=False),
        sa.Column("created_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "track IN ('agent', 'generator')", name="popi_receipts_track_check"
        ),
        sa.CheckConstraint(
            "length(miner_coldkey) BETWEEN 1 AND 128",
            name="popi_receipts_coldkey_check",
        ),
        sa.CheckConstraint(
            "length(miner_hotkey) BETWEEN 1 AND 128",
            name="popi_receipts_hotkey_check",
        ),
        sa.CheckConstraint(
            "length(submission_id) BETWEEN 1 AND 128",
            name="popi_receipts_submission_check",
        ),
        sa.CheckConstraint(
            f"source_sha256 ~ '{_HEX64}'", name="popi_receipts_source_sha_check"
        ),
        sa.CheckConstraint(
            f"feature_slug ~ '{_SLUG}'", name="popi_receipts_slug_check"
        ),
        sa.CheckConstraint(
            "length(feature_title) BETWEEN 1 AND 200",
            name="popi_receipts_title_check",
        ),
        sa.CheckConstraint(
            "length(feature_summary) BETWEEN 1 AND 2000",
            name="popi_receipts_summary_check",
        ),
        sa.CheckConstraint(
            "impact_tier IN ('T1', 'T2', 'T3')", name="popi_receipts_tier_check"
        ),
        sa.CheckConstraint(
            "length(blog_post_url) BETWEEN 1 AND 512", name="popi_receipts_url_check"
        ),
        sa.CheckConstraint(
            f"private_merge_attestation_sha ~ '{_HEX64}'",
            name="popi_receipts_attestation_sha_check",
        ),
        sa.CheckConstraint(
            "revocation_reason IS NULL OR length(revocation_reason) >= 8",
            name="popi_receipts_revocation_reason_check",
        ),
        sa.CheckConstraint(
            "length(minted_by) BETWEEN 1 AND 320", name="popi_receipts_minted_by_check"
        ),
        sa.UniqueConstraint(
            "track",
            "submission_id",
            "feature_slug",
            name="popi_receipts_submission_feature_uq",
        ),
    )
    op.create_index(
        "popi_receipts_track_shipped_idx", "popi_receipts", ["track", "shipped_at"]
    )
    op.create_index(
        "popi_receipts_coldkey_shipped_idx",
        "popi_receipts",
        ["miner_coldkey", "shipped_at"],
    )
    op.create_index("popi_receipts_hotkey_idx", "popi_receipts", ["miner_hotkey"])

    op.create_table(
        "popi_evaluations",
        sa.Column("evaluation_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("track", sa.Text(), nullable=False),
        sa.Column("submission_id", sa.Text(), nullable=False),
        sa.Column("miner_coldkey", sa.Text(), nullable=False),
        sa.Column("miner_hotkey", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.Text(), nullable=False),
        sa.Column("stage1_gate_passed", sa.Boolean(), nullable=False),
        sa.Column("stage1_score", sa.Float(), nullable=True),
        sa.Column("council_status", sa.Text(), nullable=False),
        sa.Column("recommended_tier", sa.Text(), nullable=True),
        sa.Column(
            "council_votes_json",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("rejection_code", sa.Text(), nullable=True),
        sa.Column("public_rationale", sa.Text(), nullable=True),
        sa.Column("cited_blog_url", sa.Text(), nullable=True),
        sa.Column("cited_submission_id", sa.Text(), nullable=True),
        sa.Column(
            "gate_slice_eligible",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("recorded_by", sa.Text(), nullable=False),
        sa.Column("evaluated_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "track IN ('agent', 'generator')", name="popi_evaluations_track_check"
        ),
        sa.CheckConstraint(
            "length(submission_id) BETWEEN 1 AND 128",
            name="popi_evaluations_submission_check",
        ),
        sa.CheckConstraint(
            "length(miner_coldkey) BETWEEN 1 AND 128",
            name="popi_evaluations_coldkey_check",
        ),
        sa.CheckConstraint(
            "length(miner_hotkey) BETWEEN 1 AND 128",
            name="popi_evaluations_hotkey_check",
        ),
        sa.CheckConstraint(
            f"source_sha256 ~ '{_HEX64}'", name="popi_evaluations_source_sha_check"
        ),
        sa.CheckConstraint(
            "council_status IN ('accepted', 'rejected', 'needs_tiebreaker', "
            "'needs_human_review', 'gate_only')",
            name="popi_evaluations_status_check",
        ),
        sa.CheckConstraint(
            "recommended_tier IS NULL OR recommended_tier IN ('T1', 'T2', 'T3')",
            name="popi_evaluations_tier_check",
        ),
        sa.CheckConstraint(
            f"rejection_code IS NULL OR rejection_code IN ({_REJECTION_CODES})",
            name="popi_evaluations_rejection_code_check",
        ),
        sa.CheckConstraint(
            "public_rationale IS NULL OR length(public_rationale) BETWEEN 1 AND 2000",
            name="popi_evaluations_rationale_check",
        ),
        sa.CheckConstraint(
            "cited_blog_url IS NULL OR length(cited_blog_url) BETWEEN 1 AND 512",
            name="popi_evaluations_blog_url_check",
        ),
        sa.CheckConstraint(
            "cited_submission_id IS NULL OR "
            "length(cited_submission_id) BETWEEN 1 AND 128",
            name="popi_evaluations_cited_sub_check",
        ),
        sa.CheckConstraint(
            "length(recorded_by) BETWEEN 1 AND 320",
            name="popi_evaluations_recorded_by_check",
        ),
    )
    op.create_index(
        "popi_evaluations_track_eval_idx",
        "popi_evaluations",
        ["track", "evaluated_at"],
    )
    op.create_index(
        "popi_evaluations_submission_idx", "popi_evaluations", ["submission_id"]
    )
    op.create_index(
        "popi_evaluations_status_idx",
        "popi_evaluations",
        ["council_status", "evaluated_at"],
    )
    op.create_index(
        "popi_evaluations_gate_slice_idx",
        "popi_evaluations",
        ["gate_slice_eligible", "evaluated_at"],
    )


def downgrade() -> None:
    op.drop_table("popi_evaluations")
    op.drop_table("popi_receipts")
    op.drop_table("popi_capabilities")
    op.drop_table("popi_settings_audit")
    op.drop_table("popi_settings")
