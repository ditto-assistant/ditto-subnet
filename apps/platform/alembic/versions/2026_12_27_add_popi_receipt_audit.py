"""Make PoPI shipping details optional, freeze the payout clock, add an audit log.

Revision ID: 9c4e17a0b6d3
Revises: 5b0e7c2d91fa
Create Date: 2026-12-27

1. ``popi_receipts.blog_post_url``, ``private_merge_attestation_sha`` and
   ``shipped_at`` may be ``NULL``. A receipt can be minted once an improvement is
   confirmed and gain its shipping details later.
2. ``popi_receipts.taper_started_at`` is the payout clock. Existing receipts keep
   the date they already taper from (``shipped_at``), so no payout changes. New
   receipts start when they are created. A trigger refuses to change the clock or
   any other column that decides who is paid and how much.
3. ``popi_receipt_audit`` is an append-only log. Each existing receipt gets one
   starting entry built from its current values and marked as backfilled.
4. ``popi_capabilities`` entries gain a state and the receipt they follow, so a
   rewarded feature can block copies without being listed as shipped.
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "9c4e17a0b6d3"
down_revision: str | Sequence[str] | None = "5b0e7c2d91fa"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OPTIONAL = ("blog_post_url", "private_merge_attestation_sha", "shipped_at")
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
_BACKFILL_FIELDS = (
    "track",
    "feature_slug",
    "impact_tier",
    "miner_hotkey",
    "taper_started_at",
    *_OPTIONAL,
    "revoked_at",
)
_BACKFILL_REASON = (
    "Starting entry built from the receipt when this log was added. "
    "Earlier changes were not recorded."
)


def _text(value: object) -> str:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    return str(value)


def upgrade() -> None:
    for column in _OPTIONAL:
        op.alter_column("popi_receipts", column, nullable=True)
    op.add_column(
        "popi_receipts",
        sa.Column(
            "taper_started_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.execute("UPDATE popi_receipts SET taper_started_at = shipped_at")
    op.add_column(
        "popi_receipts",
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
    )
    op.create_check_constraint(
        "popi_receipts_version_check", "popi_receipts", "version >= 1"
    )
    changed = " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in _FROZEN)
    op.execute(
        f"""CREATE FUNCTION guard_popi_receipt_payout_fields()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF {changed} THEN
            RAISE EXCEPTION 'popi_receipts payout fields cannot change';
          END IF;
          RETURN NEW;
        END $$"""
    )
    op.execute(
        "CREATE TRIGGER popi_receipts_payout_fields_frozen BEFORE UPDATE "
        "ON popi_receipts FOR EACH ROW "
        "EXECUTE FUNCTION guard_popi_receipt_payout_fields()"
    )

    audit = op.create_table(
        "popi_receipt_audit",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "receipt_id",
            sa.UUID(),
            sa.ForeignKey(
                "popi_receipts.receipt_id", name="popi_receipt_audit_receipt_fkey"
            ),
            nullable=False,
        ),
        sa.Column("receipt_version", sa.Integer(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("changes", postgresql.JSONB(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("operator", sa.Text(), nullable=False),
        sa.Column("operator_role", sa.Text(), nullable=False),
        sa.Column("backfilled", sa.Boolean(), server_default="false", nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "action IN ('mint', 'update', 'revoke')",
            name="popi_receipt_audit_action_check",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(changes) = 'array'", name="popi_receipt_audit_changes_check"
        ),
        sa.CheckConstraint(
            "length(reason) >= 8", name="popi_receipt_audit_reason_check"
        ),
    )
    op.create_index(
        "popi_receipt_audit_receipt_idx", "popi_receipt_audit", ["receipt_id", "id"]
    )
    conn = op.get_bind()
    receipts = conn.execute(
        sa.text(
            f"SELECT receipt_id, {', '.join(_BACKFILL_FIELDS)} FROM popi_receipts "
            "ORDER BY created_at, receipt_id"
        )
    ).mappings()
    entries = [
        {
            "receipt_id": row["receipt_id"],
            "receipt_version": 1,
            "action": "mint",
            "changes": [
                {"field": f, "old": None, "new": _text(row[f])}
                for f in _BACKFILL_FIELDS
                if row[f] is not None
            ],
            "reason": _BACKFILL_REASON,
            "operator": "system:migration",
            "operator_role": "system",
            "backfilled": True,
        }
        for row in receipts
    ]
    if entries:
        conn.execute(sa.insert(audit), entries)
    op.execute(
        """CREATE FUNCTION guard_popi_receipt_audit_append_only()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'popi_receipt_audit is append-only';
        END $$"""
    )
    op.execute(
        "CREATE TRIGGER popi_receipt_audit_immutable BEFORE UPDATE OR DELETE "
        "ON popi_receipt_audit FOR EACH ROW "
        "EXECUTE FUNCTION guard_popi_receipt_audit_append_only()"
    )
    op.execute(
        "CREATE TRIGGER popi_receipt_audit_no_truncate BEFORE TRUNCATE "
        "ON popi_receipt_audit FOR EACH STATEMENT "
        "EXECUTE FUNCTION guard_popi_receipt_audit_append_only()"
    )

    op.alter_column("popi_capabilities", "blog_post_url", nullable=True)
    op.alter_column(
        "popi_capabilities", "shipped_at", nullable=True, server_default=None
    )
    op.add_column(
        "popi_capabilities",
        sa.Column("state", sa.Text(), server_default="live", nullable=False),
    )
    op.create_check_constraint(
        "popi_capabilities_state_check",
        "popi_capabilities",
        "state IN ('confirmed', 'merged', 'live') "
        "AND (state = 'live') = (shipped_at IS NOT NULL)",
    )
    op.add_column(
        "popi_capabilities", sa.Column("receipt_id", sa.UUID(), nullable=True)
    )
    op.create_foreign_key(
        "popi_capabilities_receipt_fkey",
        "popi_capabilities",
        "popi_receipts",
        ["receipt_id"],
        ["receipt_id"],
    )
    # Mint has always overwritten the entry, so the newest receipt owns it.
    op.execute(
        """
        UPDATE popi_capabilities AS c
        SET receipt_id = r.receipt_id
        FROM (
            SELECT DISTINCT ON (feature_slug) feature_slug, receipt_id
            FROM popi_receipts
            WHERE revoked_at IS NULL
            ORDER BY feature_slug, created_at DESC, receipt_id DESC
        ) AS r
        WHERE r.feature_slug = c.slug
        """
    )


def downgrade() -> None:
    conn = op.get_bind()
    recorded = conn.execute(
        sa.text(
            """
            SELECT EXISTS (SELECT 1 FROM popi_receipt_audit WHERE NOT backfilled)
                OR EXISTS (
                    SELECT 1 FROM popi_receipts
                    WHERE blog_post_url IS NULL
                       OR private_merge_attestation_sha IS NULL
                       OR shipped_at IS NULL
                       OR taper_started_at <> shipped_at
                )
                OR EXISTS (
                    SELECT 1 FROM popi_capabilities
                    WHERE blog_post_url IS NULL OR shipped_at IS NULL
                )
            """
        )
    ).scalar_one()
    if recorded:
        # Dropping the clock would change payouts, and the log is the only record.
        raise RuntimeError("refusing to drop recorded PoPI receipt history")

    op.drop_constraint(
        "popi_capabilities_receipt_fkey", "popi_capabilities", type_="foreignkey"
    )
    op.drop_column("popi_capabilities", "receipt_id")
    op.drop_constraint(
        "popi_capabilities_state_check", "popi_capabilities", type_="check"
    )
    op.drop_column("popi_capabilities", "state")
    op.alter_column(
        "popi_capabilities",
        "shipped_at",
        nullable=False,
        server_default=sa.func.now(),
    )
    op.alter_column("popi_capabilities", "blog_post_url", nullable=False)

    op.drop_table("popi_receipt_audit")
    op.execute("DROP FUNCTION guard_popi_receipt_audit_append_only()")

    op.execute("DROP TRIGGER popi_receipts_payout_fields_frozen ON popi_receipts")
    op.execute("DROP FUNCTION guard_popi_receipt_payout_fields()")
    op.drop_constraint("popi_receipts_version_check", "popi_receipts", type_="check")
    op.drop_column("popi_receipts", "version")
    op.drop_column("popi_receipts", "taper_started_at")
    for column in _OPTIONAL:
        op.alter_column("popi_receipts", column, nullable=False)
