"""Add dynamic innovation-scaled emission burn capacity fields to popi_settings.

Adds four columns to the singleton ``popi_settings`` table:
- ``agent_target_active_credits`` (default 10.0)
- ``generator_target_active_credits`` (default 4.0)
- ``gate_target_active_submissions`` (default 5)
- ``min_burn_bps`` (default 0)

When active innovation load in a bucket is below its target capacity, the
unutilized fraction accrues to ``popi_burn_fraction`` (routed to the burn UID)
instead of overpaying capital.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f14c8d2a9b31"
down_revision: str | Sequence[str] | None = "e92a4b7d3f10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "popi_settings",
        sa.Column(
            "agent_target_active_credits",
            sa.Float(),
            nullable=False,
            server_default="10.0",
        ),
    )
    op.add_column(
        "popi_settings",
        sa.Column(
            "generator_target_active_credits",
            sa.Float(),
            nullable=False,
            server_default="4.0",
        ),
    )
    op.add_column(
        "popi_settings",
        sa.Column(
            "gate_target_active_submissions",
            sa.Integer(),
            nullable=False,
            server_default="5",
        ),
    )
    op.add_column(
        "popi_settings",
        sa.Column(
            "min_burn_bps",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.create_check_constraint(
        "popi_settings_agent_target_check",
        "popi_settings",
        "agent_target_active_credits > 0 AND agent_target_active_credits <= 100000",
    )
    op.create_check_constraint(
        "popi_settings_generator_target_check",
        "popi_settings",
        "generator_target_active_credits > 0 "
        "AND generator_target_active_credits <= 100000",
    )
    op.create_check_constraint(
        "popi_settings_gate_target_check",
        "popi_settings",
        "gate_target_active_submissions BETWEEN 1 AND 10000",
    )
    op.create_check_constraint(
        "popi_settings_min_burn_bps_check",
        "popi_settings",
        "min_burn_bps BETWEEN 0 AND 10000",
    )


def downgrade() -> None:
    op.drop_constraint(
        "popi_settings_min_burn_bps_check", "popi_settings", type_="check"
    )
    op.drop_constraint(
        "popi_settings_gate_target_check", "popi_settings", type_="check"
    )
    op.drop_constraint(
        "popi_settings_generator_target_check", "popi_settings", type_="check"
    )
    op.drop_constraint(
        "popi_settings_agent_target_check", "popi_settings", type_="check"
    )
    op.drop_column("popi_settings", "min_burn_bps")
    op.drop_column("popi_settings", "gate_target_active_submissions")
    op.drop_column("popi_settings", "generator_target_active_credits")
    op.drop_column("popi_settings", "agent_target_active_credits")
