"""Add PoPI council LLM usage/cost columns and SN118 fixed infra cost schedule tables.

Revision ID: c05a7d3e2f96
Revises: b94f6c2d1e85
Create Date: 2026-12-23

1. Adds metered usage & cost rollup columns to ``popi_evaluations`` and
   backfills pre-meter rows so existing votes are explicitly counted under
   ``council_unmetered_votes`` instead of appearing as $0 metered spend.
2. Adds CAS-versioned ``sn118_infra_cost_settings`` and append-only
   ``sn118_infra_cost_revisions`` tables for operator-maintained fixed monthly
   infrastructure cost schedules.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c05a7d3e2f96"
down_revision: str | Sequence[str] | None = "b94f6c2d1e85"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "popi_settings",
        sa.Column(
            "council_loop_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )

    op.add_column(
        "popi_evaluations",
        sa.Column(
            "council_prompt_tokens",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "popi_evaluations",
        sa.Column(
            "council_completion_tokens",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "popi_evaluations",
        sa.Column(
            "council_reasoning_tokens",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "popi_evaluations",
        sa.Column(
            "council_cost_microusd",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "popi_evaluations",
        sa.Column("council_billing_mode", sa.Text(), nullable=True),
    )
    op.add_column(
        "popi_evaluations",
        sa.Column(
            "council_metered_votes",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "popi_evaluations",
        sa.Column(
            "council_unmetered_votes",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )

    op.create_check_constraint(
        "popi_evaluations_council_tokens_nonneg_check",
        "popi_evaluations",
        "council_prompt_tokens >= 0 AND council_completion_tokens >= 0 "
        "AND council_reasoning_tokens >= 0 AND council_cost_microusd >= 0 "
        "AND council_metered_votes >= 0 AND council_unmetered_votes >= 0",
    )
    op.create_check_constraint(
        "popi_evaluations_council_billing_mode_check",
        "popi_evaluations",
        "council_billing_mode IS NULL OR council_billing_mode IN "
        "('hosted_openrouter', 'direct_provider_key', 'manual_local', 'mixed')",
    )
    op.create_index(
        "popi_evaluations_evaluated_at_idx",
        "popi_evaluations",
        ["evaluated_at"],
    )

    # Backfill existing pre-meter evaluations so legacy votes are flagged as
    # unmetered rather than silently counted as $0 metered spend.
    op.execute(
        sa.text(
            """
            UPDATE popi_evaluations
            SET council_unmetered_votes = jsonb_array_length(council_votes_json)
            WHERE jsonb_typeof(council_votes_json) = 'array'
              AND jsonb_array_length(council_votes_json) > 0
              AND council_metered_votes = 0
              AND council_unmetered_votes = 0
            """
        )
    )

    op.create_table(
        "sn118_infra_cost_settings",
        sa.Column(
            "id",
            sa.SmallInteger(),
            primary_key=True,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "revision",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "configured",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "items_json",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("updated_by", sa.Text(), nullable=True),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("id = 1", name="sn118_infra_cost_settings_singleton_check"),
        sa.CheckConstraint(
            "revision >= 0", name="sn118_infra_cost_settings_revision_check"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(items_json) = 'array'",
            name="sn118_infra_cost_settings_items_array_check",
        ),
    )

    op.create_table(
        "sn118_infra_cost_revisions",
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("parent_revision", sa.Integer(), nullable=False),
        sa.Column("configured", sa.Boolean(), nullable=False),
        sa.Column("items_json", postgresql.JSONB(), nullable=False),
        sa.Column("monthly_total_usd_micros", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "revision >= 1 AND parent_revision >= 0 AND parent_revision = revision - 1",
            name="sn118_infra_cost_revisions_chain_check",
        ),
        sa.CheckConstraint(
            "monthly_total_usd_micros >= 0",
            name="sn118_infra_cost_revisions_monthly_nonneg_check",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(items_json) = 'array'",
            name="sn118_infra_cost_revisions_items_array_check",
        ),
        sa.CheckConstraint(
            "length(reason) >= 8",
            name="sn118_infra_cost_revisions_reason_check",
        ),
        sa.CheckConstraint(
            "length(actor) BETWEEN 1 AND 320",
            name="sn118_infra_cost_revisions_actor_check",
        ),
    )
    op.create_index(
        "sn118_infra_cost_revisions_created_idx",
        "sn118_infra_cost_revisions",
        ["created_at"],
    )
    op.execute(
        """CREATE FUNCTION sn118_infra_cost_revisions_immutable()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'sn118_infra_cost_revisions is append-only';
        END $$"""
    )
    op.execute(
        "CREATE TRIGGER sn118_infra_cost_revisions_immutable "
        "BEFORE UPDATE OR DELETE ON sn118_infra_cost_revisions "
        "FOR EACH ROW EXECUTE FUNCTION sn118_infra_cost_revisions_immutable()"
    )
    op.execute(
        "CREATE TRIGGER sn118_infra_cost_revisions_no_truncate "
        "BEFORE TRUNCATE ON sn118_infra_cost_revisions "
        "FOR EACH STATEMENT EXECUTE FUNCTION sn118_infra_cost_revisions_immutable()"
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER sn118_infra_cost_revisions_no_truncate "
        "ON sn118_infra_cost_revisions"
    )
    op.execute(
        "DROP TRIGGER sn118_infra_cost_revisions_immutable "
        "ON sn118_infra_cost_revisions"
    )
    op.drop_index(
        "sn118_infra_cost_revisions_created_idx",
        table_name="sn118_infra_cost_revisions",
    )
    op.drop_table("sn118_infra_cost_revisions")
    op.execute("DROP FUNCTION sn118_infra_cost_revisions_immutable()")
    op.drop_table("sn118_infra_cost_settings")

    op.drop_index(
        "popi_evaluations_evaluated_at_idx",
        table_name="popi_evaluations",
    )
    op.drop_constraint(
        "popi_evaluations_council_billing_mode_check",
        "popi_evaluations",
        type_="check",
    )
    op.drop_constraint(
        "popi_evaluations_council_tokens_nonneg_check",
        "popi_evaluations",
        type_="check",
    )
    op.drop_column("popi_evaluations", "council_unmetered_votes")
    op.drop_column("popi_evaluations", "council_metered_votes")
    op.drop_column("popi_evaluations", "council_billing_mode")
    op.drop_column("popi_evaluations", "council_cost_microusd")
    op.drop_column("popi_evaluations", "council_reasoning_tokens")
    op.drop_column("popi_evaluations", "council_completion_tokens")
    op.drop_column("popi_evaluations", "council_prompt_tokens")
    op.drop_column("popi_settings", "council_loop_enabled")
