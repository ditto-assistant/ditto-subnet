"""Add PoPI security_target_repos allowlist and per-track instructions JSONB columns.

Revision ID: a83e5b1c0d74
Revises: f72d4a0b9c63
Create Date: 2026-12-23

Adds two nullable JSONB columns to ``popi_settings``:
- ``security_target_repos``: operator-controlled allowlist of ``owner/repo``
  repositories eligible for the ``mac_runner_security`` PoPI track (application
  defaults to ``["ditto-assistant/mac-runner"]`` when ``NULL``).
- ``track_instructions``: operator-controlled per-track structured instructions,
  focus areas, submission channels/URLs, and markdown guides for autonomous
  agents and human miners (application fills rich defaults per track when
  ``NULL``).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a83e5b1c0d74"
down_revision: str | Sequence[str] | None = "f72d4a0b9c63"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "popi_settings",
        sa.Column(
            "security_target_repos",
            postgresql.JSONB(),
            nullable=True,
        ),
    )
    op.create_check_constraint(
        "popi_settings_security_target_repos_check",
        "popi_settings",
        "security_target_repos IS NULL OR "
        "(jsonb_typeof(security_target_repos) = 'array' "
        "AND jsonb_array_length(security_target_repos) >= 1)",
    )

    op.add_column(
        "popi_settings",
        sa.Column(
            "track_instructions",
            postgresql.JSONB(),
            nullable=True,
        ),
    )
    op.create_check_constraint(
        "popi_settings_track_instructions_check",
        "popi_settings",
        "track_instructions IS NULL OR jsonb_typeof(track_instructions) = 'object'",
    )


def downgrade() -> None:
    op.drop_constraint(
        "popi_settings_track_instructions_check",
        "popi_settings",
        type_="check",
    )
    op.drop_column("popi_settings", "track_instructions")

    op.drop_constraint(
        "popi_settings_security_target_repos_check",
        "popi_settings",
        type_="check",
    )
    op.drop_column("popi_settings", "security_target_repos")
