"""add append-only SN117 gamma-route settings and decisions

Two new tables, both append-only (UPDATE and DELETE are rejected by trigger):

* ``gamma_route_settings_revisions``: the controller policy. No row is seeded,
  so the controller stays ``off`` after deploy until an operator writes one.
* ``gamma_route_decisions``: one row per dry-run evaluation, with the unsigned
  signing request when the controller would change the share.

Neither table is hot, and nothing existing is altered.

Revision ID: 7d3b9e2f4a61
Revises: c8d4e1f92a63
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "7d3b9e2f4a61"
down_revision: str | Sequence[str] | None = "c8d4e1f92a63"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("gamma_route_settings_revisions", "gamma_route_decisions")


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    nullable_json = sa.JSON(none_as_null=True).with_variant(
        postgresql.JSONB(none_as_null=True), "postgresql"
    )
    op.create_table(
        "gamma_route_settings_revisions",
        sa.Column("revision", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("parent_revision", sa.Integer(), nullable=False),
        sa.Column("settings", json_type, nullable=False),
        sa.Column("checksum", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(checksum) = 64",
            name=op.f("ck_gamma_route_settings_revisions_checksum"),
        ),
        sa.CheckConstraint(
            "parent_revision >= 0",
            name=op.f("ck_gamma_route_settings_revisions_parent_revision"),
        ),
        sa.CheckConstraint(
            "length(trim(reason)) >= 8",
            name=op.f("ck_gamma_route_settings_revisions_reason"),
        ),
        sa.CheckConstraint(
            "length(trim(actor)) BETWEEN 1 AND 120",
            name=op.f("ck_gamma_route_settings_revisions_actor"),
        ),
        sa.PrimaryKeyConstraint(
            "revision", name=op.f("pk_gamma_route_settings_revisions")
        ),
        sa.UniqueConstraint(
            "parent_revision",
            name=op.f("uq_gamma_route_settings_revisions_parent_revision"),
        ),
    )
    op.create_table(
        "gamma_route_decisions",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("settings_revision", sa.Integer(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("block_number", sa.BigInteger(), nullable=True),
        sa.Column("block_hash", sa.Text(), nullable=True),
        sa.Column("spec_version", sa.Integer(), nullable=True),
        sa.Column("current_bps", sa.Integer(), nullable=True),
        sa.Column("target_bps", sa.Integer(), nullable=True),
        sa.Column("desired_bps", sa.Integer(), nullable=True),
        sa.Column("reasons", json_type, nullable=False),
        sa.Column("reserve_usd", sa.Float(), nullable=True),
        sa.Column("chain_reserve_usd", sa.Float(), nullable=True),
        sa.Column("everyframe_remaining_usd", sa.Float(), nullable=True),
        sa.Column("everyframe_used_usd", sa.Float(), nullable=True),
        sa.Column("spend_usd_per_hour", sa.Float(), nullable=True),
        sa.Column("accrual_usd_per_hour_per_bps", sa.Float(), nullable=True),
        sa.Column("forecast_usd", sa.Float(), nullable=True),
        sa.Column("earliest_change_block", sa.BigInteger(), nullable=True),
        sa.Column("signing_request", nullable_json, nullable=True),
        sa.Column("evidence", json_type, nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "mode IN ('off', 'dry_run')", name=op.f("ck_gamma_route_decisions_mode")
        ),
        sa.CheckConstraint(
            "action IN ('hold', 'would_set', 'error')",
            name=op.f("ck_gamma_route_decisions_action"),
        ),
        sa.CheckConstraint(
            "(action = 'would_set') = (signing_request IS NOT NULL)",
            name=op.f("ck_gamma_route_decisions_signing_request"),
        ),
        sa.CheckConstraint(
            "(action = 'error') = (error IS NOT NULL)",
            name=op.f("ck_gamma_route_decisions_error"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_gamma_route_decisions")),
    )
    op.create_index(
        "ix_gamma_route_decisions_created_at",
        "gamma_route_decisions",
        ["created_at"],
    )
    op.execute(
        """
        CREATE FUNCTION guard_gamma_route_append_only() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only', TG_TABLE_NAME
                USING ERRCODE = 'check_violation';
        END;
        $$
        """
    )
    for table in _TABLES:
        op.execute(
            f"""
            CREATE TRIGGER {table}_append_only_guard
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION guard_gamma_route_append_only()
            """
        )


def downgrade() -> None:
    for table in _TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only_guard ON {table}")
    op.execute("DROP FUNCTION IF EXISTS guard_gamma_route_append_only()")
    op.drop_index(
        "ix_gamma_route_decisions_created_at", table_name="gamma_route_decisions"
    )
    op.drop_table("gamma_route_decisions")
    op.drop_table("gamma_route_settings_revisions")
