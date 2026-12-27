"""Record heartbeat sequence and job isolation; correct overstated Mac nodes.

Revision ID: 7c1e5a9d3f28
Revises: 4b9d2e7a6c15
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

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
    # No runner so far has attested where jobs run, so no stored Tier 2 label is
    # proven. Uptime for 24 hours can never exceed uptime for 7 days.
    op.execute(
        """
        UPDATE mac_compute_nodes
        SET security_tier = 'tier1',
            tier2_eligible = false,
            tier2_strict_mdm_eligible = false,
            blocking_reasons = blocking_reasons || '["job-isolation-not-attested"]',
            uptime_seconds_24h = LEAST(uptime_seconds_24h, uptime_seconds_7d),
            shadow_score = 0,
            shadow_weight_bps = 0
        """
    )


def downgrade() -> None:
    op.drop_column("mac_compute_nodes", "last_heartbeat_sequence")
    op.drop_column("mac_compute_nodes", "job_isolation")
