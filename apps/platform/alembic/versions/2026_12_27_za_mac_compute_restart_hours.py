"""Keep Mac Compute restarts by hour so they expire after 7 days.

Revision ID: 9e2b6f0c4a71
Revises: 7c1e5a9d3f28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "9e2b6f0c4a71"
down_revision: str | None = "7c1e5a9d3f28"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "mac_compute_nodes",
        sa.Column(
            "restart_hours",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("mac_compute_nodes", "restart_hours")
