"""Add Shadow-Mode Mac Compute Sub-IM tables and PoPI mac_runner_security track.

Adds four new tables for the Shadow-Mode Mac Compute Sub-IM (default
``mode = 'shadow'``, strictly 0% live on-chain emissions while
``mode IN ('off', 'shadow')``):
- ``mac_compute_im_settings``: singleton policy row (mode, shadow_emission_share_bps,
  expected_team_id, allowed_binary_sha256s, require_strict_mdm, min_tier, version).
- ``mac_compute_challenges``: single-use replay-protected 32-byte hex challenges.
- ``mac_compute_nodes``: registered Apple Silicon nodes (Ditto Desktop sidecar or
  standalone miner), Secure Enclave public keys, hardware posture, and shadow scores.
- ``mac_compute_probe_receipts``: synthetic liveness/attestation/benchmark challenge
  receipts for E2E shadow scoring verification.

Extends SN118 PoPI tables (``popi_capabilities``, ``popi_receipts``,
``popi_evaluations``) to add the ``mac_runner_security`` pentest & hardening track
and responsible-disclosure guard metadata (private evaluation until a fix merges).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a27e9b5c4d18"
down_revision: str | Sequence[str] | None = "f14c8d2a9b31"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.TIMESTAMP(timezone=True)
_HEX64 = "^[0-9a-f]{64}$"
_V126_BINARY_SHA256 = "04509447560686e51966dac12f2f5f6f5ba6177ae4a2852a2c871aea20937201"


def upgrade() -> None:
    op.create_table(
        "mac_compute_im_settings",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("mode", sa.Text(), nullable=False, server_default="shadow"),
        sa.Column(
            "shadow_emission_share_bps",
            sa.Integer(),
            nullable=False,
            server_default="1000",
        ),
        sa.Column(
            "expected_team_id",
            sa.Text(),
            nullable=False,
            server_default="HS4W876DT9",
        ),
        sa.Column(
            "allowed_binary_sha256s",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text(f"'[\"{_V126_BINARY_SHA256}\"]'::jsonb"),
        ),
        sa.Column(
            "require_strict_mdm",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("min_tier", sa.Text(), nullable=False, server_default="tier2"),
        sa.Column("updated_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_by", sa.Text(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint("id = 1", name="mac_compute_im_settings_singleton_check"),
        sa.CheckConstraint(
            "mode IN ('off', 'shadow', 'hybrid', 'enforce')",
            name="mac_compute_im_settings_mode_check",
        ),
        sa.CheckConstraint(
            "shadow_emission_share_bps BETWEEN 0 AND 10000",
            name="mac_compute_im_settings_shadow_bps_check",
        ),
        sa.CheckConstraint(
            "length(expected_team_id) BETWEEN 1 AND 64",
            name="mac_compute_im_settings_team_id_check",
        ),
        sa.CheckConstraint(
            "min_tier IN ('tier1', 'tier2', 'tier2-mdm')",
            name="mac_compute_im_settings_min_tier_check",
        ),
        sa.CheckConstraint(
            "updated_by IS NULL OR length(updated_by) BETWEEN 1 AND 320",
            name="mac_compute_im_settings_updated_by_check",
        ),
        sa.CheckConstraint(
            "version >= 0", name="mac_compute_im_settings_version_check"
        ),
    )
    op.execute("INSERT INTO mac_compute_im_settings (id) VALUES (1)")

    op.create_table(
        "mac_compute_challenges",
        sa.Column("challenge", sa.Text(), primary_key=True),
        sa.Column("miner_hotkey", sa.Text(), nullable=False),
        sa.Column("created_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", _TS, nullable=False),
        sa.Column("consumed_at", _TS, nullable=True),
        sa.CheckConstraint(
            f"challenge ~ '{_HEX64}'", name="mac_compute_challenges_hex_check"
        ),
        sa.CheckConstraint(
            "length(miner_hotkey) BETWEEN 1 AND 128",
            name="mac_compute_challenges_hotkey_check",
        ),
    )
    op.create_index(
        "mac_compute_challenges_hotkey_expires_idx",
        "mac_compute_challenges",
        ["miner_hotkey", "expires_at"],
    )

    op.create_table(
        "mac_compute_nodes",
        sa.Column("node_id", sa.Text(), primary_key=True),
        sa.Column("node_fingerprint", sa.Text(), nullable=False),
        sa.Column("owner_hotkey", sa.Text(), nullable=False),
        sa.Column(
            "source",
            sa.Text(),
            nullable=False,
            server_default="standalone_miner",
        ),
        sa.Column("public_key_pem", sa.Text(), nullable=False),
        sa.Column("public_key_base64", sa.Text(), nullable=True),
        sa.Column("key_backing", sa.Text(), nullable=False),
        sa.Column("chip_model", sa.Text(), nullable=False),
        sa.Column("hardware_model", sa.Text(), nullable=False),
        sa.Column(
            "unified_memory_bytes",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "total_physical_cores",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("metal_gflops", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("max_vm_slots", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "available_vm_slots", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("security_tier", sa.Text(), nullable=False, server_default="tier1"),
        sa.Column(
            "tier2_eligible",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "tier2_strict_mdm_eligible",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("runner_binary_sha256", sa.Text(), nullable=True),
        sa.Column("team_identifier", sa.Text(), nullable=True),
        sa.Column(
            "blocking_reasons",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("status", sa.Text(), nullable=False, server_default="active"),
        sa.Column("last_attestation_at", _TS, nullable=True),
        sa.Column("last_heartbeat_at", _TS, nullable=True),
        sa.Column(
            "uptime_seconds_24h", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column(
            "verified_probe_passes", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("shadow_score", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column(
            "shadow_weight_bps", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("created_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint(
            "node_fingerprint", name="mac_compute_nodes_fingerprint_uq"
        ),
        sa.CheckConstraint(
            "length(node_id) BETWEEN 1 AND 128",
            name="mac_compute_nodes_node_id_check",
        ),
        sa.CheckConstraint(
            "length(node_fingerprint) BETWEEN 1 AND 256",
            name="mac_compute_nodes_fingerprint_check",
        ),
        sa.CheckConstraint(
            "length(owner_hotkey) BETWEEN 1 AND 128",
            name="mac_compute_nodes_owner_hotkey_check",
        ),
        sa.CheckConstraint(
            "source IN ('ditto_desktop_sidecar', 'standalone_miner')",
            name="mac_compute_nodes_source_check",
        ),
        sa.CheckConstraint(
            "key_backing IN ('secure-enclave', 'software-fallback')",
            name="mac_compute_nodes_key_backing_check",
        ),
        sa.CheckConstraint(
            "length(chip_model) BETWEEN 1 AND 200",
            name="mac_compute_nodes_chip_model_check",
        ),
        sa.CheckConstraint(
            "length(hardware_model) BETWEEN 1 AND 128",
            name="mac_compute_nodes_hardware_model_check",
        ),
        sa.CheckConstraint(
            "unified_memory_bytes >= 0", name="mac_compute_nodes_memory_check"
        ),
        sa.CheckConstraint(
            "total_physical_cores >= 0", name="mac_compute_nodes_cores_check"
        ),
        sa.CheckConstraint(
            "metal_gflops >= 0", name="mac_compute_nodes_metal_gflops_check"
        ),
        sa.CheckConstraint(
            "max_vm_slots >= 0 AND available_vm_slots >= 0 "
            "AND available_vm_slots <= max_vm_slots",
            name="mac_compute_nodes_slots_check",
        ),
        sa.CheckConstraint(
            "security_tier IN ('tier1', 'tier2', 'tier2-mdm')",
            name="mac_compute_nodes_security_tier_check",
        ),
        sa.CheckConstraint(
            f"runner_binary_sha256 IS NULL OR runner_binary_sha256 ~ '{_HEX64}'",
            name="mac_compute_nodes_binary_sha_check",
        ),
        sa.CheckConstraint(
            "team_identifier IS NULL OR length(team_identifier) BETWEEN 1 AND 64",
            name="mac_compute_nodes_team_id_check",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'paused', 'drained', 'revoked')",
            name="mac_compute_nodes_status_check",
        ),
        sa.CheckConstraint(
            "uptime_seconds_24h BETWEEN 0 AND 86400",
            name="mac_compute_nodes_uptime_check",
        ),
        sa.CheckConstraint(
            "verified_probe_passes >= 0",
            name="mac_compute_nodes_probe_passes_check",
        ),
        sa.CheckConstraint(
            "shadow_score >= 0", name="mac_compute_nodes_shadow_score_check"
        ),
        sa.CheckConstraint(
            "shadow_weight_bps BETWEEN 0 AND 10000",
            name="mac_compute_nodes_shadow_weight_bps_check",
        ),
    )
    op.create_index(
        "mac_compute_nodes_owner_hotkey_idx",
        "mac_compute_nodes",
        ["owner_hotkey"],
    )
    op.create_index(
        "mac_compute_nodes_status_tier2_idx",
        "mac_compute_nodes",
        ["status", "tier2_eligible"],
    )
    op.create_index(
        "mac_compute_nodes_shadow_score_idx",
        "mac_compute_nodes",
        ["shadow_score"],
    )

    op.create_table(
        "mac_compute_probe_receipts",
        sa.Column("receipt_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("node_id", sa.Text(), nullable=False),
        sa.Column("probe_type", sa.Text(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("challenge", sa.Text(), nullable=True),
        sa.Column("metal_gflops", sa.Float(), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column(
            "details_json",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("recorded_by", sa.Text(), nullable=False),
        sa.Column("recorded_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["node_id"],
            ["mac_compute_nodes.node_id"],
            name="mac_compute_probe_receipts_node_fk",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "probe_type IN ('liveness', 'attestation', 'benchmark')",
            name="mac_compute_probe_receipts_type_check",
        ),
        sa.CheckConstraint(
            "metal_gflops IS NULL OR metal_gflops >= 0",
            name="mac_compute_probe_receipts_gflops_check",
        ),
        sa.CheckConstraint(
            "latency_ms IS NULL OR latency_ms >= 0",
            name="mac_compute_probe_receipts_latency_check",
        ),
        sa.CheckConstraint(
            "length(recorded_by) BETWEEN 1 AND 320",
            name="mac_compute_probe_receipts_recorded_by_check",
        ),
    )
    op.create_index(
        "mac_compute_probe_receipts_node_recorded_idx",
        "mac_compute_probe_receipts",
        ["node_id", "recorded_at"],
    )

    # Extend SN118 PoPI tracks with mac_runner_security + responsible disclosure fields
    op.drop_constraint(
        "popi_capabilities_track_check", "popi_capabilities", type_="check"
    )
    op.create_check_constraint(
        "popi_capabilities_track_check",
        "popi_capabilities",
        "track IN ('agent', 'generator', 'mac_runner_security')",
    )

    op.drop_constraint("popi_receipts_track_check", "popi_receipts", type_="check")
    op.create_check_constraint(
        "popi_receipts_track_check",
        "popi_receipts",
        "track IN ('agent', 'generator', 'mac_runner_security')",
    )
    op.add_column(
        "popi_receipts",
        sa.Column("disclosure_channel", sa.Text(), nullable=True),
    )
    op.add_column(
        "popi_receipts",
        sa.Column("target_repo", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        "popi_receipts_disclosure_channel_check",
        "popi_receipts",
        "disclosure_channel IS NULL OR disclosure_channel IN "
        "('public', 'private_advisory_or_encrypted_submission')",
    )
    op.create_check_constraint(
        "popi_receipts_target_repo_check",
        "popi_receipts",
        "target_repo IS NULL OR length(target_repo) BETWEEN 1 AND 200",
    )

    op.drop_constraint(
        "popi_evaluations_track_check", "popi_evaluations", type_="check"
    )
    op.create_check_constraint(
        "popi_evaluations_track_check",
        "popi_evaluations",
        "track IN ('agent', 'generator', 'mac_runner_security')",
    )
    op.add_column(
        "popi_evaluations",
        sa.Column("disclosure_channel", sa.Text(), nullable=True),
    )
    op.add_column(
        "popi_evaluations",
        sa.Column(
            "reproducible_poc_required",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "popi_evaluations",
        sa.Column("target_repo", sa.Text(), nullable=True),
    )
    op.add_column(
        "popi_evaluations",
        sa.Column(
            "fix_merged",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.create_check_constraint(
        "popi_evaluations_disclosure_channel_check",
        "popi_evaluations",
        "disclosure_channel IS NULL OR disclosure_channel IN "
        "('public', 'private_advisory_or_encrypted_submission')",
    )
    op.create_check_constraint(
        "popi_evaluations_target_repo_check",
        "popi_evaluations",
        "target_repo IS NULL OR length(target_repo) BETWEEN 1 AND 200",
    )


def downgrade() -> None:
    op.drop_constraint(
        "popi_evaluations_target_repo_check", "popi_evaluations", type_="check"
    )
    op.drop_constraint(
        "popi_evaluations_disclosure_channel_check", "popi_evaluations", type_="check"
    )
    op.drop_column("popi_evaluations", "fix_merged")
    op.drop_column("popi_evaluations", "target_repo")
    op.drop_column("popi_evaluations", "reproducible_poc_required")
    op.drop_column("popi_evaluations", "disclosure_channel")
    op.drop_constraint(
        "popi_evaluations_track_check", "popi_evaluations", type_="check"
    )
    op.create_check_constraint(
        "popi_evaluations_track_check",
        "popi_evaluations",
        "track IN ('agent', 'generator')",
    )

    op.drop_constraint(
        "popi_receipts_target_repo_check", "popi_receipts", type_="check"
    )
    op.drop_constraint(
        "popi_receipts_disclosure_channel_check", "popi_receipts", type_="check"
    )
    op.drop_column("popi_receipts", "target_repo")
    op.drop_column("popi_receipts", "disclosure_channel")
    op.drop_constraint("popi_receipts_track_check", "popi_receipts", type_="check")
    op.create_check_constraint(
        "popi_receipts_track_check",
        "popi_receipts",
        "track IN ('agent', 'generator')",
    )

    op.drop_constraint(
        "popi_capabilities_track_check", "popi_capabilities", type_="check"
    )
    op.create_check_constraint(
        "popi_capabilities_track_check",
        "popi_capabilities",
        "track IN ('agent', 'generator')",
    )

    op.drop_table("mac_compute_probe_receipts")
    op.drop_table("mac_compute_nodes")
    op.drop_table("mac_compute_challenges")
    op.drop_table("mac_compute_im_settings")
