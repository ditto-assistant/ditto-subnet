"""Record heartbeat sequence and job isolation; correct overstated Mac nodes.

Revision ID: 7c1e5a9d3f28
Revises: 4b9d2e7a6c15
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "7c1e5a9d3f28"
down_revision: str | None = "4b9d2e7a6c15"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "mac_compute_nodes",
        sa.Column(
            "job_isolation", sa.Text(), nullable=False, server_default="unattested"
        ),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column(
            "last_heartbeat_sequence",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "mac_compute_nodes",
        sa.Column(
            "uptime_hours",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.create_check_constraint(
        "mac_compute_nodes_job_isolation_ck",
        "mac_compute_nodes",
        "job_isolation IN ('virtual-machine', 'os-sandbox', 'none', 'unattested')",
    )
    op.create_check_constraint(
        "mac_compute_nodes_heartbeat_seq_ck",
        "mac_compute_nodes",
        "last_heartbeat_sequence >= 0",
    )
    # No runner so far has attested where jobs run, so no stored Tier 2 label is
    # proven. Stored uptime came from unsigned heartbeats, so it starts again.
    op.execute(
        """
        UPDATE mac_compute_nodes
        SET security_tier = 'tier1',
            tier2_eligible = false,
            tier2_strict_mdm_eligible = false,
            blocking_reasons = CASE
                WHEN blocking_reasons ? 'job-isolation-not-attested'
                THEN blocking_reasons
                ELSE blocking_reasons || '["job-isolation-not-attested"]'::jsonb
            END,
            uptime_seconds_24h = 0,
            uptime_seconds_7d = 0,
            consecutive_uptime_seconds = 0,
            score_breakdown_json = '{}'::jsonb,
            shadow_score = 0,
            shadow_weight_bps = 0
        """
    )


def downgrade() -> None:
    op.drop_constraint(
        "mac_compute_nodes_heartbeat_seq_ck", "mac_compute_nodes", type_="check"
    )
    op.drop_constraint(
        "mac_compute_nodes_job_isolation_ck", "mac_compute_nodes", type_="check"
    )
    op.drop_column("mac_compute_nodes", "uptime_hours")
    op.drop_column("mac_compute_nodes", "last_heartbeat_sequence")
    op.drop_column("mac_compute_nodes", "job_isolation")
