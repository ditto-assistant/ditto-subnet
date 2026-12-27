"""Add SN118 Mac Compute Incentive Mechanism v2 schema.

Revision ID: c49a1d7e6f30
Revises: b38f0c6d5e29
Create Date: 2026-12-21

Extends the shadow-mode Mac Compute Sub-IM with:
- Configurable ``scoring_params`` JSONB column on ``mac_compute_im_settings``
  plus an append-only ``mac_compute_im_settings_revisions`` audit log.
- Multi-window uptime & continuity, verified network quality telemetry (EWMA/p95
  RTT, jitter, upload/download throughput), lease execution outcome counters,
  and persisted ``score_breakdown_json`` on ``mac_compute_nodes``.
- Network probe columns (``jitter_ms``, ``upload_mbps``, ``download_mbps``) and
  the ``network`` probe type on ``mac_compute_probe_receipts``.
- Idempotent ``mac_compute_lease_outcomes`` event table for Compute Router
  ``lease_completed`` / ``lease_failed_start`` / ``lease_node_lost`` /
  ``lease_graceful_drain`` callbacks and time-decaying fault recovery.

Live on-chain emissions remain strictly disabled in ``shadow`` mode (0% live
emissions).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c49a1d7e6f30"
down_revision: str | Sequence[str] | None = "b38f0c6d5e29"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.TIMESTAMP(timezone=True)
_PROBE_TYPE_CK_RENDERED = "ck_mac_compute_probe_receipts_mac_compute_probe_receipt_88cb"
_PROBE_TYPE_CK_BARE = "mac_compute_probe_receipts_type_check"


def upgrade() -> None:
    # 1. Configurable IM v2 weights + audit-logged revision history
    op.add_column(
        "mac_compute_im_settings",
        sa.Column(
            "scoring_params",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    op.create_table(
        "mac_compute_im_settings_revisions",
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("settings_json", postgresql.JSONB(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("created_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("version >= 0", name="mac_compute_im_settings_rev_ver_ck"),
        sa.CheckConstraint(
            "length(reason) >= 1", name="mac_compute_im_settings_rev_reason_ck"
        ),
        sa.CheckConstraint(
            "length(actor) BETWEEN 1 AND 320",
            name="mac_compute_im_settings_rev_actor_ck",
        ),
    )
    op.create_index(
        "mac_compute_im_settings_revisions_created_idx",
        "mac_compute_im_settings_revisions",
        ["created_at"],
    )

    # 2. Multi-window uptime, network telemetry, lease counters & breakdown on nodes
    op.add_column(
        "mac_compute_nodes",
        sa.Column(
            "uptime_seconds_7d", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column(
            "consecutive_uptime_seconds",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column(
            "unscheduled_restarts_7d",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column("network_latency_ewma_ms", sa.Float(), nullable=True),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column("network_latency_p95_ms", sa.Float(), nullable=True),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column("network_jitter_ms", sa.Float(), nullable=True),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column("network_upload_mbps", sa.Float(), nullable=True),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column("network_download_mbps", sa.Float(), nullable=True),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column("last_network_probe_at", _TS, nullable=True),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column(
            "lease_completed_count", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column(
            "lease_failed_start_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column(
            "lease_node_lost_count", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column(
            "lease_graceful_drain_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column("last_node_lost_at", _TS, nullable=True),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column(
            "score_breakdown_json",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    op.create_check_constraint(
        "mac_compute_nodes_uptime_7d_ck",
        "mac_compute_nodes",
        "uptime_seconds_7d BETWEEN 0 AND 604800",
    )
    op.create_check_constraint(
        "mac_compute_nodes_consec_uptime_ck",
        "mac_compute_nodes",
        "consecutive_uptime_seconds >= 0",
    )
    op.create_check_constraint(
        "mac_compute_nodes_restarts_7d_ck",
        "mac_compute_nodes",
        "unscheduled_restarts_7d >= 0",
    )
    op.create_check_constraint(
        "mac_compute_nodes_net_lat_ewma_ck",
        "mac_compute_nodes",
        "network_latency_ewma_ms IS NULL OR network_latency_ewma_ms >= 0",
    )
    op.create_check_constraint(
        "mac_compute_nodes_net_lat_p95_ck",
        "mac_compute_nodes",
        "network_latency_p95_ms IS NULL OR network_latency_p95_ms >= 0",
    )
    op.create_check_constraint(
        "mac_compute_nodes_net_jitter_ck",
        "mac_compute_nodes",
        "network_jitter_ms IS NULL OR network_jitter_ms >= 0",
    )
    op.create_check_constraint(
        "mac_compute_nodes_net_upload_ck",
        "mac_compute_nodes",
        "network_upload_mbps IS NULL OR network_upload_mbps >= 0",
    )
    op.create_check_constraint(
        "mac_compute_nodes_net_download_ck",
        "mac_compute_nodes",
        "network_download_mbps IS NULL OR network_download_mbps >= 0",
    )
    op.create_check_constraint(
        "mac_compute_nodes_lease_counts_ck",
        "mac_compute_nodes",
        "lease_completed_count >= 0 AND lease_failed_start_count >= 0 "
        "AND lease_node_lost_count >= 0 AND lease_graceful_drain_count >= 0",
    )

    # 3. Extend probe receipts with network quality fields & 'network' probe type
    op.add_column(
        "mac_compute_probe_receipts",
        sa.Column("jitter_ms", sa.Float(), nullable=True),
    )
    op.add_column(
        "mac_compute_probe_receipts",
        sa.Column("upload_mbps", sa.Float(), nullable=True),
    )
    op.add_column(
        "mac_compute_probe_receipts",
        sa.Column("download_mbps", sa.Float(), nullable=True),
    )
    op.create_check_constraint(
        "mac_compute_probe_receipts_jitter_ck",
        "mac_compute_probe_receipts",
        "jitter_ms IS NULL OR jitter_ms >= 0",
    )
    op.create_check_constraint(
        "mac_compute_probe_receipts_upload_ck",
        "mac_compute_probe_receipts",
        "upload_mbps IS NULL OR upload_mbps >= 0",
    )
    op.create_check_constraint(
        "mac_compute_probe_receipts_download_ck",
        "mac_compute_probe_receipts",
        "download_mbps IS NULL OR download_mbps >= 0",
    )
    op.execute(
        f"ALTER TABLE mac_compute_probe_receipts "
        f"DROP CONSTRAINT IF EXISTS {_PROBE_TYPE_CK_BARE}"
    )
    op.execute(
        f"ALTER TABLE mac_compute_probe_receipts "
        f"DROP CONSTRAINT IF EXISTS {_PROBE_TYPE_CK_RENDERED}"
    )
    op.create_check_constraint(
        op.f(_PROBE_TYPE_CK_RENDERED),
        "mac_compute_probe_receipts",
        "probe_type IN ('liveness', 'attestation', 'benchmark', 'network')",
    )

    # 4. Idempotent lease execution outcomes table
    op.create_table(
        "mac_compute_lease_outcomes",
        sa.Column("event_id", sa.Text(), primary_key=True),
        sa.Column("node_id", sa.Text(), nullable=False),
        sa.Column("lease_id", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column(
            "details_json",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("recorded_by", sa.Text(), nullable=False),
        sa.Column("occurred_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.Column("recorded_at", _TS, server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["node_id"],
            ["mac_compute_nodes.node_id"],
            name="mac_compute_lease_outcomes_node_fk",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "length(event_id) BETWEEN 1 AND 128",
            name="mac_compute_lease_outcomes_event_id_ck",
        ),
        sa.CheckConstraint(
            "length(lease_id) BETWEEN 1 AND 128",
            name="mac_compute_lease_outcomes_lease_id_ck",
        ),
        sa.CheckConstraint(
            "outcome IN ('lease_completed', 'lease_failed_start', "
            "'lease_node_lost', 'lease_graceful_drain')",
            name="mac_compute_lease_outcomes_outcome_ck",
        ),
        sa.CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds >= 0",
            name="mac_compute_lease_outcomes_duration_ck",
        ),
        sa.CheckConstraint(
            "length(recorded_by) BETWEEN 1 AND 320",
            name="mac_compute_lease_outcomes_actor_ck",
        ),
    )
    op.create_index(
        "mac_compute_lease_outcomes_node_occurred_idx",
        "mac_compute_lease_outcomes",
        ["node_id", "occurred_at"],
    )
    op.create_index(
        "mac_compute_lease_outcomes_node_outcome_idx",
        "mac_compute_lease_outcomes",
        ["node_id", "outcome", "occurred_at"],
    )


def downgrade() -> None:
    op.drop_table("mac_compute_lease_outcomes")

    op.execute(
        f"ALTER TABLE mac_compute_probe_receipts "
        f"DROP CONSTRAINT IF EXISTS {_PROBE_TYPE_CK_RENDERED}"
    )
    op.execute(
        f"ALTER TABLE mac_compute_probe_receipts "
        f"DROP CONSTRAINT IF EXISTS {_PROBE_TYPE_CK_BARE}"
    )
    op.create_check_constraint(
        op.f(_PROBE_TYPE_CK_RENDERED),
        "mac_compute_probe_receipts",
        "probe_type IN ('liveness', 'attestation', 'benchmark')",
    )
    op.drop_constraint(
        "mac_compute_probe_receipts_download_ck",
        "mac_compute_probe_receipts",
        type_="check",
    )
    op.drop_constraint(
        "mac_compute_probe_receipts_upload_ck",
        "mac_compute_probe_receipts",
        type_="check",
    )
    op.drop_constraint(
        "mac_compute_probe_receipts_jitter_ck",
        "mac_compute_probe_receipts",
        type_="check",
    )
    op.drop_column("mac_compute_probe_receipts", "download_mbps")
    op.drop_column("mac_compute_probe_receipts", "upload_mbps")
    op.drop_column("mac_compute_probe_receipts", "jitter_ms")

    for ck in (
        "mac_compute_nodes_lease_counts_ck",
        "mac_compute_nodes_net_download_ck",
        "mac_compute_nodes_net_upload_ck",
        "mac_compute_nodes_net_jitter_ck",
        "mac_compute_nodes_net_lat_p95_ck",
        "mac_compute_nodes_net_lat_ewma_ck",
        "mac_compute_nodes_restarts_7d_ck",
        "mac_compute_nodes_consec_uptime_ck",
        "mac_compute_nodes_uptime_7d_ck",
    ):
        op.drop_constraint(ck, "mac_compute_nodes", type_="check")

    for col in (
        "score_breakdown_json",
        "last_node_lost_at",
        "lease_graceful_drain_count",
        "lease_node_lost_count",
        "lease_failed_start_count",
        "lease_completed_count",
        "last_network_probe_at",
        "network_download_mbps",
        "network_upload_mbps",
        "network_jitter_ms",
        "network_latency_p95_ms",
        "network_latency_ewma_ms",
        "unscheduled_restarts_7d",
        "consecutive_uptime_seconds",
        "uptime_seconds_7d",
    ):
        op.drop_column("mac_compute_nodes", col)

    op.drop_table("mac_compute_im_settings_revisions")
    op.drop_column("mac_compute_im_settings", "scoring_params")
