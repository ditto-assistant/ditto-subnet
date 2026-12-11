"""add the append-only watcher event log

One new table, ``watcher_events``: what an automated subnet watcher (a Ditto
workflow or Ditto Code job connected to the SN118 Backroom MCP) observed and
decided, and which external actions it took (a miner reply, a GitHub issue, a
coding job, a PR review request). Rows are self-reported telemetry recorded
through Backroom with the authorizing operator as ``actor``. They change no
subnet state. UPDATE and DELETE are rejected by trigger.

The table is new and not hot; nothing existing is altered.

Revision ID: 6209002d979c
Revises: a7c3d9e1f524
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "6209002d979c"
down_revision: str | Sequence[str] | None = "a7c3d9e1f524"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KINDS = (
    "observation",
    "decision",
    "miner_reply",
    "issue_filed",
    "job_dispatched",
    "review_requested",
    "skipped",
    "error",
)


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    kinds = ", ".join(f"'{kind}'" for kind in _KINDS)
    op.create_table(
        "watcher_events",
        sa.Column("seq", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("agent_id", sa.Uuid(), nullable=True),
        sa.Column("hotkey", sa.Text(), nullable=True),
        sa.Column("github_repo", sa.Text(), nullable=True),
        sa.Column("pr_number", sa.Integer(), nullable=True),
        sa.Column("issue_number", sa.Integer(), nullable=True),
        sa.Column("job_id", sa.Text(), nullable=True),
        sa.Column("external_url", sa.Text(), nullable=True),
        sa.Column("dedupe_key", sa.Text(), nullable=True),
        sa.Column("details", json_type, nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("client_name", sa.Text(), nullable=True),
        sa.Column("payload_sha256", sa.Text(), nullable=False),
        sa.Column("occurred_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "recorded_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(f"kind IN ({kinds})", name=op.f("ck_watcher_events_kind")),
        sa.CheckConstraint(
            "length(trim(run_id)) BETWEEN 1 AND 200",
            name=op.f("ck_watcher_events_run_id"),
        ),
        sa.CheckConstraint(
            "length(trim(summary)) >= 1", name=op.f("ck_watcher_events_summary")
        ),
        sa.CheckConstraint(
            "length(trim(actor)) >= 1", name=op.f("ck_watcher_events_actor")
        ),
        sa.CheckConstraint(
            "pr_number IS NULL OR pr_number > 0",
            name=op.f("ck_watcher_events_pr_number"),
        ),
        sa.CheckConstraint(
            "issue_number IS NULL OR issue_number > 0",
            name=op.f("ck_watcher_events_issue_number"),
        ),
        sa.CheckConstraint(
            "external_url IS NULL OR external_url LIKE 'https://%'",
            name=op.f("ck_watcher_events_external_url"),
        ),
        sa.CheckConstraint(
            "payload_sha256 ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_watcher_events_payload_sha256"),
        ),
        sa.PrimaryKeyConstraint("seq", name=op.f("pk_watcher_events")),
        sa.UniqueConstraint("event_id", name=op.f("uq_watcher_events_event_id")),
    )
    op.create_index("ix_watcher_events_run_id", "watcher_events", ["run_id", "seq"])
    op.create_index("ix_watcher_events_kind", "watcher_events", ["kind", "seq"])
    op.create_index(
        "ix_watcher_events_dedupe_key",
        "watcher_events",
        ["dedupe_key"],
        postgresql_where=sa.text("dedupe_key IS NOT NULL"),
    )
    op.create_index(
        "ix_watcher_events_agent_id",
        "watcher_events",
        ["agent_id"],
        postgresql_where=sa.text("agent_id IS NOT NULL"),
    )
    op.create_index(
        "ix_watcher_events_hotkey",
        "watcher_events",
        ["hotkey"],
        postgresql_where=sa.text("hotkey IS NOT NULL"),
    )
    op.execute(
        """
        CREATE FUNCTION guard_watcher_events_append_only() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only', TG_TABLE_NAME
                USING ERRCODE = 'check_violation';
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER watcher_events_append_only_guard
        BEFORE UPDATE OR DELETE ON watcher_events
        FOR EACH ROW EXECUTE FUNCTION guard_watcher_events_append_only()
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS watcher_events_append_only_guard ON watcher_events"
    )
    op.execute("DROP FUNCTION IF EXISTS guard_watcher_events_append_only()")
    op.drop_index("ix_watcher_events_hotkey", table_name="watcher_events")
    op.drop_index("ix_watcher_events_agent_id", table_name="watcher_events")
    op.drop_index("ix_watcher_events_dedupe_key", table_name="watcher_events")
    op.drop_index("ix_watcher_events_kind", table_name="watcher_events")
    op.drop_index("ix_watcher_events_run_id", table_name="watcher_events")
    op.drop_table("watcher_events")
