"""add miner-billed seeding settings and grant billing columns (SN-508)

Revision ID: 4f9e2b6a8c15
Revises: 7d3b9e2f4a61
Create Date: 2026-12-05

Enables miner-billed ``POST /seed`` inference drawing from a miner's linked
Ditto credit balance (``seed_lane.billing_mode = 'miner_ditto_balance'``):

* New table ``miner_seed_billing_settings`` keyed by ``ditto_user_id`` stores
  miner-chosen spend controls shared across all hotkeys/coldkeys linked to the
  same Ditto account:
  - ``per_run_cap_microusd`` (0 pauses paid seeding cleanly; clamped by the
    platform ceiling at grant mint)
  - ``daily_cap_microusd`` (optional rolling 24h cap across initial quorum,
    continual retests, and generator/dueling rounds)
* Three additive columns on ``inference_grants`` (hot-table safe):
  - ``seed_billing_mode`` (``'platform'`` default | ``'miner_ditto_balance'``)
  - ``seed_billing_ditto_user_id`` (stamped at mint for miner-billed grants;
    never changed mid-lease)
  - ``seed_balance_exhausted_at`` (stamped by ``model-relay`` when Ditto Router
    returns HTTP 402 so subsequent calls short-circuit locally with 402 without
    spamming Ditto Router or touching live QA)
* Partial concurrent index on ``(seed_billing_ditto_user_id, created_at DESC)``
  for fast rolling 24h cap checks and miner cost history queries.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from ditto.db.migration_lock import run_with_retry

revision: str = "4f9e2b6a8c15"
down_revision: str | Sequence[str] | None = "7d3b9e2f4a61"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BILLING_CHECK = "ck_inference_grants_inference_grants_seed_billing"
_BILLING_INDEX = "ix_inference_grants_seed_billing_user_created"

_GRANT_COLUMNS = (
    ("seed_billing_mode", "TEXT NOT NULL DEFAULT 'platform'"),
    ("seed_billing_ditto_user_id", "TEXT"),
    ("seed_balance_exhausted_at", "TIMESTAMPTZ"),
)

_BILLING_CHECK_SQL = (
    "seed_billing_mode IN ('platform', 'miner_ditto_balance') "
    "AND (seed_billing_mode != 'miner_ditto_balance' "
    "OR seed_model IS NULL "
    "OR (seed_billing_ditto_user_id IS NOT NULL "
    "AND length(seed_billing_ditto_user_id) BETWEEN 1 AND 128))"
)


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("miner_seed_billing_settings"):
        op.create_table(
            "miner_seed_billing_settings",
            sa.Column("ditto_user_id", sa.Text(), nullable=False),
            sa.Column(
                "per_run_cap_microusd",
                sa.BigInteger(),
                nullable=False,
                server_default=sa.text("500000"),
            ),
            sa.Column("daily_cap_microusd", sa.BigInteger(), nullable=True),
            sa.Column(
                "updated_at",
                sa.TIMESTAMP(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column("updated_by_hotkey", sa.Text(), nullable=True),
            sa.PrimaryKeyConstraint(
                "ditto_user_id", name=op.f("pk_miner_seed_billing_settings")
            ),
            sa.CheckConstraint(
                "length(ditto_user_id) BETWEEN 1 AND 128",
                name=op.f("ck_miner_seed_billing_settings_user_id_len"),
            ),
            sa.CheckConstraint(
                "per_run_cap_microusd >= 0 AND per_run_cap_microusd <= 10000000",
                name=op.f("ck_miner_seed_billing_settings_per_run_cap"),
            ),
            sa.CheckConstraint(
                "daily_cap_microusd IS NULL OR "
                "(daily_cap_microusd >= 0 AND daily_cap_microusd <= 1000000000)",
                name=op.f("ck_miner_seed_billing_settings_daily_cap"),
            ),
        )

    adds = ", ".join(
        f"ADD COLUMN IF NOT EXISTS {name} {sql}" for name, sql in _GRANT_COLUMNS
    )
    with op.get_context().autocommit_block():
        run_with_retry(
            bind,
            [
                f"ALTER TABLE inference_grants {adds}, "
                f"DROP CONSTRAINT IF EXISTS {_BILLING_CHECK}, "
                f"ADD CONSTRAINT {_BILLING_CHECK} "
                f"CHECK ({_BILLING_CHECK_SQL}) NOT VALID"
            ],
            "add inference_grants seed billing columns",
        )
        run_with_retry(
            bind,
            [f"ALTER TABLE inference_grants VALIDATE CONSTRAINT {_BILLING_CHECK}"],
            "validate inference_grants seed billing check",
        )
        bind.exec_driver_sql("SET lock_timeout = '30s'")
        try:
            index_state_sql = sa.text(
                "SELECT i.indisvalid FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = current_schema() AND c.relname = :name"
            )
            state = bind.execute(
                index_state_sql, {"name": _BILLING_INDEX}
            ).scalar_one_or_none()
            if state is False:
                bind.exec_driver_sql(
                    f"DROP INDEX CONCURRENTLY IF EXISTS {_BILLING_INDEX}"
                )
                state = None
            if state is None:
                bind.exec_driver_sql(
                    f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_BILLING_INDEX} "
                    "ON inference_grants (seed_billing_ditto_user_id, created_at DESC) "
                    "WHERE seed_billing_ditto_user_id IS NOT NULL"
                )
            state = bind.execute(
                index_state_sql, {"name": _BILLING_INDEX}
            ).scalar_one_or_none()
            if state is not True:
                raise RuntimeError(
                    f"{_BILLING_INDEX} did not come up valid; re-run the migration"
                )
        finally:
            bind.exec_driver_sql("RESET lock_timeout")


def downgrade() -> None:
    bind = op.get_bind()
    drops = ", ".join(
        f"DROP COLUMN IF EXISTS {name}" for name, _sql in reversed(_GRANT_COLUMNS)
    )
    with op.get_context().autocommit_block():
        bind.exec_driver_sql("SET lock_timeout = '30s'")
        try:
            bind.exec_driver_sql(f"DROP INDEX CONCURRENTLY IF EXISTS {_BILLING_INDEX}")
        finally:
            bind.exec_driver_sql("RESET lock_timeout")
        run_with_retry(
            bind,
            [
                "ALTER TABLE inference_grants "
                f"DROP CONSTRAINT IF EXISTS {_BILLING_CHECK}, "
                f"{drops}"
            ],
            "drop inference_grants seed billing columns",
        )
    op.drop_table("miner_seed_billing_settings")
