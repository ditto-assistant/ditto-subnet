"""Add the merged-contribution PoPI bucket at a zero share, and its records.

Revision ID: 8d3f1b6a47c2
Revises: 9c4e17a0b6d3
Create Date: 2026-12-27

1. ``popi_settings`` gains ``contribution_popi_share_bps``, default 0, and the
   operator policy for the track. The five shares must sum to 10000, so the
   stored split keeps its exact values and nothing served changes.
2. ``popi_contribution_tasks`` holds the tasks Ditto publishes. Only closing a
   task may change its row.
3. ``popi_contributions`` names one pull request for one task.
   ``popi_contribution_checks`` records what GitHub, the identity link and the
   contributor agreement said each time Platform looked.
   ``popi_contribution_decisions`` records tier proposals, approvals and
   rejections. All three are append-only.
4. ``popi_receipts`` accepts the ``merged_contribution`` track, but only with a
   contribution, its task, the author's GitHub account id and a merge proof. A
   task has at most one active receipt. The new columns join the ones that can
   never change, because the account decides the per-person cap.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "8d3f1b6a47c2"
down_revision: str | Sequence[str] | None = "9c4e17a0b6d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BUCKET_SUM = "popi_settings_bucket_sum_check"
_RECEIPT_TRACK = "popi_receipts_track_check"
_APPEND_ONLY_TABLES = (
    "popi_contributions",
    "popi_contribution_checks",
    "popi_contribution_decisions",
)

# ``popi_receipts`` columns that decide who is paid and how much, as frozen by
# 9c4e17a0b6d3, and the ones this revision adds to them.
_FROZEN = (
    "receipt_id",
    "track",
    "miner_coldkey",
    "miner_hotkey",
    "submission_id",
    "source_sha256",
    "impact_tier",
    "impact_record_id",
    "taper_started_at",
    "created_at",
)
_CONTRIBUTION_COLUMNS = (
    "contribution_id",
    "contribution_task_id",
    "contributor_github_user_id",
)


def _freeze(columns: Sequence[str]) -> None:
    changed = " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)
    op.execute(
        f"""CREATE OR REPLACE FUNCTION guard_popi_receipt_payout_fields()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF {changed} THEN
            RAISE EXCEPTION 'popi_receipts payout fields cannot change';
          END IF;
          RETURN NEW;
        END $$"""
    )


def _timestamp(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.TIMESTAMP(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.add_column(
        "popi_settings",
        sa.Column(
            "contribution_popi_share_bps",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "popi_settings",
        sa.Column("contribution_policy", postgresql.JSONB(), nullable=True),
    )
    op.create_check_constraint(
        "popi_settings_contribution_bps_check",
        "popi_settings",
        "contribution_popi_share_bps BETWEEN 0 AND 10000",
    )
    op.create_check_constraint(
        "popi_settings_contribution_policy_check",
        "popi_settings",
        "contribution_policy IS NULL OR jsonb_typeof(contribution_policy) = 'object'",
    )
    op.drop_constraint(_BUCKET_SUM, "popi_settings", type_="check")
    op.create_check_constraint(
        _BUCKET_SUM,
        "popi_settings",
        "agent_popi_share_bps + generator_pobi_share_bps "
        "+ security_popi_share_bps + gate_slice_share_bps "
        "+ contribution_popi_share_bps = 10000",
    )

    op.create_table(
        "popi_contribution_tasks",
        sa.Column("task_id", sa.UUID(), primary_key=True),
        sa.Column("repo", sa.Text(), nullable=False),
        sa.Column("issue_number", sa.Integer(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("acceptance_evidence", sa.Text(), nullable=False),
        sa.Column("max_tier", sa.Text(), nullable=False),
        sa.Column("task_digest", sa.Text(), nullable=False),
        sa.Column("published_by", sa.Text(), nullable=False),
        sa.Column("publish_reason", sa.Text(), nullable=False),
        _timestamp("published_at"),
        _timestamp("closed_at", nullable=True),
        sa.Column("closed_by", sa.Text(), nullable=True),
        sa.Column("close_reason", sa.Text(), nullable=True),
        sa.UniqueConstraint("slug", name="popi_contribution_tasks_slug_uq"),
        sa.CheckConstraint(
            "repo = lower(repo) AND length(repo) BETWEEN 3 AND 200",
            name="popi_contribution_tasks_repo_check",
        ),
        sa.CheckConstraint(
            "issue_number > 0", name="popi_contribution_tasks_issue_check"
        ),
        sa.CheckConstraint(
            "slug ~ '^[a-z0-9][a-z0-9_-]{1,95}$'",
            name="popi_contribution_tasks_slug_check",
        ),
        sa.CheckConstraint(
            "length(title) BETWEEN 1 AND 200 AND length(scope) BETWEEN 1 AND 4000 "
            "AND length(acceptance_evidence) BETWEEN 1 AND 4000",
            name="popi_contribution_tasks_terms_check",
        ),
        sa.CheckConstraint(
            "max_tier IN ('T1', 'T2', 'T3')",
            name="popi_contribution_tasks_tier_check",
        ),
        sa.CheckConstraint(
            "task_digest ~ '^[0-9a-f]{64}$'",
            name="popi_contribution_tasks_digest_check",
        ),
        sa.CheckConstraint(
            "num_nonnulls(closed_at, closed_by, close_reason) IN (0, 3)",
            name="popi_contribution_tasks_closed_check",
        ),
    )
    op.create_index(
        "popi_contribution_tasks_open_issue_uq",
        "popi_contribution_tasks",
        ["repo", "issue_number"],
        unique=True,
        postgresql_where=sa.text("closed_at IS NULL"),
    )

    op.create_table(
        "popi_contributions",
        sa.Column("contribution_id", sa.UUID(), primary_key=True),
        sa.Column(
            "task_id",
            sa.UUID(),
            sa.ForeignKey(
                "popi_contribution_tasks.task_id",
                name="popi_contributions_task_fkey",
            ),
            nullable=False,
        ),
        sa.Column("repo", sa.Text(), nullable=False),
        sa.Column("pr_number", sa.Integer(), nullable=False),
        sa.Column("github_user_id", sa.BigInteger(), nullable=False),
        sa.Column("github_login", sa.Text(), nullable=False),
        _timestamp("pr_created_at"),
        sa.Column("registered_by", sa.Text(), nullable=False),
        _timestamp("registered_at"),
        sa.UniqueConstraint("repo", "pr_number", name="popi_contributions_pr_uq"),
        # The target of a receipt's reference to one contribution and its task.
        sa.UniqueConstraint(
            "contribution_id",
            "task_id",
            "github_user_id",
            name="popi_contributions_identity_uq",
        ),
        sa.CheckConstraint(
            "repo = lower(repo) AND pr_number > 0 AND github_user_id > 0",
            name="popi_contributions_pr_check",
        ),
    )
    op.create_index("popi_contributions_task_idx", "popi_contributions", ["task_id"])

    op.create_table(
        "popi_contribution_checks",
        sa.Column("check_id", sa.UUID(), primary_key=True),
        sa.Column(
            "contribution_id",
            sa.UUID(),
            sa.ForeignKey(
                "popi_contributions.contribution_id",
                name="popi_contribution_checks_contribution_fkey",
            ),
            nullable=False,
        ),
        _timestamp("checked_at"),
        _timestamp("merged_at", nullable=True),
        sa.Column("merge_commit_sha", sa.Text(), nullable=True),
        sa.Column("merged_head_sha", sa.Text(), nullable=True),
        sa.Column("ditto_approved", sa.Boolean(), nullable=False),
        sa.Column("reverted", sa.Boolean(), nullable=False),
        # Recorded from the author's verified link, never from a request.
        sa.Column("hotkey", sa.Text(), nullable=True),
        sa.Column("coldkey", sa.Text(), nullable=True),
        sa.Column(
            "github_link_id",
            sa.UUID(),
            sa.ForeignKey(
                "miner_github_links.link_id",
                name="popi_contribution_checks_link_fkey",
            ),
            nullable=True,
        ),
        sa.Column(
            "cla_signature_id",
            sa.UUID(),
            sa.ForeignKey(
                "cla_signatures.signature_id",
                name="popi_contribution_checks_cla_fkey",
            ),
            nullable=True,
        ),
        sa.Column("blockers", postgresql.JSONB(), nullable=False),
        sa.Column("flags", postgresql.JSONB(), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), nullable=False),
        sa.Column("evidence_sha256", sa.Text(), nullable=False),
        # The target of a decision's reference to the evidence it was made on.
        sa.UniqueConstraint(
            "check_id",
            "contribution_id",
            name="popi_contribution_checks_identity_uq",
        ),
        sa.CheckConstraint(
            "num_nonnulls(merged_at, merge_commit_sha, merged_head_sha) IN (0, 3)",
            name="popi_contribution_checks_merge_check",
        ),
        sa.CheckConstraint(
            "num_nonnulls(hotkey, coldkey, github_link_id) IN (0, 3)",
            name="popi_contribution_checks_payee_check",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(blockers) = 'array' AND jsonb_typeof(flags) = 'array' "
            "AND jsonb_typeof(evidence) = 'object'",
            name="popi_contribution_checks_json_check",
        ),
        sa.CheckConstraint(
            "evidence_sha256 ~ '^[0-9a-f]{64}$'",
            name="popi_contribution_checks_digest_check",
        ),
    )
    op.create_index(
        "popi_contribution_checks_latest_idx",
        "popi_contribution_checks",
        ["contribution_id", "checked_at"],
    )

    op.create_table(
        "popi_contribution_decisions",
        sa.Column("decision_id", sa.UUID(), primary_key=True),
        sa.Column("contribution_id", sa.UUID(), nullable=False),
        sa.Column("check_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("tier", sa.Text(), nullable=True),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("actor_github_user_id", sa.BigInteger(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("council_votes", postgresql.JSONB(), nullable=True),
        _timestamp("created_at"),
        sa.ForeignKeyConstraint(
            ["check_id", "contribution_id"],
            [
                "popi_contribution_checks.check_id",
                "popi_contribution_checks.contribution_id",
            ],
            name="popi_contribution_decisions_check_fkey",
        ),
        sa.CheckConstraint(
            "kind IN ('propose_tier', 'approve', 'reject') "
            "AND (kind = 'reject') = (tier IS NULL)",
            name="popi_contribution_decisions_kind_check",
        ),
        sa.CheckConstraint(
            "tier IS NULL OR tier IN ('T1', 'T2', 'T3')",
            name="popi_contribution_decisions_tier_check",
        ),
        # Only a person may approve or reject, and only as a known GitHub account.
        sa.CheckConstraint(
            "source IN ('operator', 'council') AND (kind = 'propose_tier' "
            "OR (source = 'operator' AND actor_github_user_id IS NOT NULL))",
            name="popi_contribution_decisions_source_check",
        ),
        # A council proposal carries the votes it came from; nothing else may.
        sa.CheckConstraint(
            "(source = 'council') = (council_votes IS NOT NULL) "
            "AND (council_votes IS NULL OR (jsonb_typeof(council_votes) = 'array' "
            "AND jsonb_array_length(council_votes) >= 2))",
            name="popi_contribution_decisions_votes_check",
        ),
        sa.CheckConstraint(
            "length(reason) >= 8",
            name="popi_contribution_decisions_reason_check",
        ),
    )
    op.create_index(
        "popi_contribution_decisions_contribution_idx",
        "popi_contribution_decisions",
        ["contribution_id", "created_at"],
    )

    op.execute(
        """CREATE FUNCTION guard_popi_contribution_append_only()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
        END $$"""
    )
    op.execute(
        """CREATE FUNCTION guard_popi_contribution_task_terms()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF OLD.closed_at IS NOT NULL OR NEW.closed_at IS NULL OR
             (to_jsonb(NEW) - ARRAY['closed_at', 'closed_by', 'close_reason'])
             IS DISTINCT FROM
             (to_jsonb(OLD) - ARRAY['closed_at', 'closed_by', 'close_reason'])
          THEN
            RAISE EXCEPTION 'a published contribution task can only be closed once';
          END IF;
          RETURN NEW;
        END $$"""
    )
    for table in _APPEND_ONLY_TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION guard_popi_contribution_append_only()"
        )
    op.execute(
        "CREATE TRIGGER popi_contribution_tasks_terms BEFORE UPDATE "
        "ON popi_contribution_tasks FOR EACH ROW "
        "EXECUTE FUNCTION guard_popi_contribution_task_terms()"
    )
    op.execute(
        "CREATE TRIGGER popi_contribution_tasks_no_delete BEFORE DELETE "
        "ON popi_contribution_tasks FOR EACH ROW "
        "EXECUTE FUNCTION guard_popi_contribution_append_only()"
    )
    for table in ("popi_contribution_tasks", *_APPEND_ONLY_TABLES):
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT "
            "EXECUTE FUNCTION guard_popi_contribution_append_only()"
        )

    op.add_column(
        "popi_receipts", sa.Column("contribution_id", sa.UUID(), nullable=True)
    )
    op.add_column(
        "popi_receipts", sa.Column("contribution_task_id", sa.UUID(), nullable=True)
    )
    op.add_column(
        "popi_receipts",
        sa.Column("contributor_github_user_id", sa.BigInteger(), nullable=True),
    )
    op.create_foreign_key(
        "popi_receipts_contribution_fkey",
        "popi_receipts",
        "popi_contributions",
        ["contribution_id", "contribution_task_id", "contributor_github_user_id"],
        ["contribution_id", "task_id", "github_user_id"],
    )
    op.drop_constraint(_RECEIPT_TRACK, "popi_receipts", type_="check")
    op.create_check_constraint(
        _RECEIPT_TRACK,
        "popi_receipts",
        "track IN ('agent', 'generator', 'mac_runner_security', 'merged_contribution')",
    )
    op.create_check_constraint(
        "popi_receipts_contribution_check",
        "popi_receipts",
        "num_nonnulls(contribution_id, contribution_task_id, "
        "contributor_github_user_id) = "
        "CASE WHEN track = 'merged_contribution' THEN 3 ELSE 0 END",
    )
    # The merge is what this track rewards, so its proof is never optional here.
    op.create_check_constraint(
        "popi_receipts_contribution_proof_check",
        "popi_receipts",
        "track <> 'merged_contribution' OR private_merge_attestation_sha IS NOT NULL",
    )
    _freeze((*_FROZEN, *_CONTRIBUTION_COLUMNS))
    op.create_index(
        "popi_receipts_active_contribution_task_uq",
        "popi_receipts",
        ["contribution_task_id"],
        unique=True,
        postgresql_where=sa.text(
            "contribution_task_id IS NOT NULL AND revoked_at IS NULL"
        ),
    )


def downgrade() -> None:
    _freeze(_FROZEN)
    op.drop_constraint(
        "popi_receipts_contribution_proof_check", "popi_receipts", type_="check"
    )
    op.drop_index(
        "popi_receipts_active_contribution_task_uq", table_name="popi_receipts"
    )
    op.drop_constraint(
        "popi_receipts_contribution_check", "popi_receipts", type_="check"
    )
    op.drop_constraint(_RECEIPT_TRACK, "popi_receipts", type_="check")
    # Fails while a contribution receipt exists: a receipt is never deleted.
    op.create_check_constraint(
        _RECEIPT_TRACK,
        "popi_receipts",
        "track IN ('agent', 'generator', 'mac_runner_security')",
    )
    op.drop_constraint(
        "popi_receipts_contribution_fkey", "popi_receipts", type_="foreignkey"
    )
    op.drop_column("popi_receipts", "contributor_github_user_id")
    op.drop_column("popi_receipts", "contribution_task_id")
    op.drop_column("popi_receipts", "contribution_id")

    for table in reversed(("popi_contribution_tasks", *_APPEND_ONLY_TABLES)):
        op.drop_table(table)
    op.execute("DROP FUNCTION guard_popi_contribution_task_terms()")
    op.execute("DROP FUNCTION guard_popi_contribution_append_only()")

    op.drop_constraint(_BUCKET_SUM, "popi_settings", type_="check")
    op.execute(
        "UPDATE popi_settings SET agent_popi_share_bps = "
        "agent_popi_share_bps + contribution_popi_share_bps"
    )
    op.create_check_constraint(
        _BUCKET_SUM,
        "popi_settings",
        "agent_popi_share_bps + generator_pobi_share_bps "
        "+ security_popi_share_bps + gate_slice_share_bps = 10000",
    )
    op.drop_constraint(
        "popi_settings_contribution_policy_check", "popi_settings", type_="check"
    )
    op.drop_constraint(
        "popi_settings_contribution_bps_check", "popi_settings", type_="check"
    )
    op.drop_column("popi_settings", "contribution_policy")
    op.drop_column("popi_settings", "contribution_popi_share_bps")
