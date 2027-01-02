"""Add automated >48h SLA upload-credit policy settings and audit proof value.

1. Adds operator-controlled SLA auto-credit knobs to ``popi_settings``:
   - ``sla_auto_credit_enabled`` (default ``false``: inert until enabled)
   - ``sla_auto_credit_wait_hours`` (default ``48``, bounded ``1..720``)
   - ``sla_auto_credit_daily_cap`` (default ``25``, bounded ``1..500``)
2. Extends ``upload_credit_grants_operator_proof_check`` to allow
   ``'automated_sla_policy'`` alongside operator proof outcomes.
3. Adds covering indexes on ``upload_credit_grants`` for per-owner rate-limit
   and 24-hour global daily-cap queries.

Revision ID: e8f3c1a4b902
Revises: 4b8d2f1a9c03
Create Date: 2027-01-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e8f3c1a4b902"
down_revision: str | Sequence[str] | None = "4b8d2f1a9c03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PROOF_CHECK = "upload_credit_grants_operator_proof_check"
_OLD_PROOF_EXPR = "operator_proof IN ('verified', 'missing', 'invalid', 'unavailable')"
_NEW_PROOF_EXPR = (
    "operator_proof IN "
    "('verified', 'missing', 'invalid', 'unavailable', 'automated_sla_policy')"
)


def upgrade() -> None:
    op.add_column(
        "popi_settings",
        sa.Column(
            "sla_auto_credit_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "popi_settings",
        sa.Column(
            "sla_auto_credit_wait_hours",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("48"),
        ),
    )
    op.add_column(
        "popi_settings",
        sa.Column(
            "sla_auto_credit_daily_cap",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("25"),
        ),
    )
    op.create_check_constraint(
        "popi_settings_sla_auto_credit_wait_hours_check",
        "popi_settings",
        "sla_auto_credit_wait_hours BETWEEN 1 AND 720",
    )
    op.create_check_constraint(
        "popi_settings_sla_auto_credit_daily_cap_check",
        "popi_settings",
        "sla_auto_credit_daily_cap BETWEEN 1 AND 500",
    )

    op.drop_constraint(_PROOF_CHECK, "upload_credit_grants", type_="check")
    op.create_check_constraint(_PROOF_CHECK, "upload_credit_grants", _NEW_PROOF_EXPR)

    op.create_index(
        "upload_credit_grants_coldkey_granted_idx",
        "upload_credit_grants",
        ["miner_coldkey", "granted_at"],
    )
    op.create_index(
        "upload_credit_grants_granted_by_at_idx",
        "upload_credit_grants",
        ["granted_by", "granted_at"],
    )


def downgrade() -> None:
    # Refuse before altering any constraint if automated SLA grants exist.
    op.execute(
        """DO $$
        BEGIN
          LOCK TABLE upload_credit_grants IN SHARE ROW EXCLUSIVE MODE;
          IF EXISTS (
            SELECT 1 FROM upload_credit_grants
            WHERE operator_proof = 'automated_sla_policy'
          ) THEN
            RAISE EXCEPTION
              'automated SLA upload credits exist; nothing was changed';
          END IF;
        END $$"""
    )
    op.drop_index(
        "upload_credit_grants_granted_by_at_idx",
        table_name="upload_credit_grants",
    )
    op.drop_index(
        "upload_credit_grants_coldkey_granted_idx",
        table_name="upload_credit_grants",
    )
    op.drop_constraint(_PROOF_CHECK, "upload_credit_grants", type_="check")
    op.create_check_constraint(_PROOF_CHECK, "upload_credit_grants", _OLD_PROOF_EXPR)

    op.drop_constraint(
        "popi_settings_sla_auto_credit_daily_cap_check",
        "popi_settings",
        type_="check",
    )
    op.drop_constraint(
        "popi_settings_sla_auto_credit_wait_hours_check",
        "popi_settings",
        type_="check",
    )
    op.drop_column("popi_settings", "sla_auto_credit_daily_cap")
    op.drop_column("popi_settings", "sla_auto_credit_wait_hours")
    op.drop_column("popi_settings", "sla_auto_credit_enabled")
