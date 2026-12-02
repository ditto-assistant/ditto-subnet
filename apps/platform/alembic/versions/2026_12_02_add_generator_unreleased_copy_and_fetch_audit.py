"""Add generator unreleased-copy tables/hold columns and generator_scorer fetch audit.

Revision ID: c4e8d2a19f05
Revises: c4e9b2a17f08
Create Date: 2026-12-02

SN-520:
1. Allow ``generator_scorer`` in ``artifact_fetch_audit.requester_kind`` and
   add an index on ``(artifact_sha256, fetched_at)`` so SHA lookups find both
   agent and generator fetches (admin reads, scorer leases, public downloads).
2. Add nullable copy-hold columns and partial index to ``generator_submissions``
   so unreleased-copy holds pause qualification without altering the closed
   ``status`` vocabulary or rejecting the submission.
3. Create ``generator_distinctive_items`` (with a GIN index on ``item_keys``)
   and ``generator_unreleased_copy_signals`` for the generator unreleased-copy
   signal (mirroring the agent lane).

Every step runs inside an ``autocommit_block`` in its own short, idempotent
transaction (``IF NOT EXISTS`` / ``IF EXISTS``) under ``run_with_retry``
(3s ``lock_timeout`` + backoff on lock contention) or ``CONCURRENTLY`` with
``pg_index.indisvalid`` recovery, so a timeout or interruption at any point
can be safely retried without stranding partial DDL or invalid indexes.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence

from sqlalchemy import exc, text

from alembic import op
from ditto.db.migration_lock import (
    LOCK_TIMEOUT,
    MAX_ATTEMPTS,
    backoff_delay,
    is_retryable,
    run_with_retry,
    sqlstate,
)

revision: str = "c4e8d2a19f05"
down_revision: str | Sequence[str] | None = "c4e9b2a17f08"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

log = logging.getLogger("alembic.lock")

_AUDIT_TABLE = "artifact_fetch_audit"
# Naming-convention-resolved PostgreSQL identifier for
# artifact_fetch_audit_requester_kind_check.
_AUDIT_KIND_CHECK_PG = "ck_artifact_fetch_audit_artifact_fetch_audit_requester__148f"
_AUDIT_SHA_INDEX = "artifact_fetch_audit_sha_idx"
_HELD_INDEX = "generator_submissions_copy_held_idx"

_INDEX_STATE_SQL = """
SELECT i.indisvalid
  FROM pg_index i
  JOIN pg_class c ON c.oid = i.indexrelid
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = current_schema()
   AND c.relname = :name
"""


def _index_state(bind, name: str) -> bool | None:  # noqa: ANN001 -- alembic bind
    """``True`` valid, ``False`` invalid leftover, ``None`` absent."""
    row = bind.execute(text(_INDEX_STATE_SQL), {"name": name}).first()
    return None if row is None else bool(row[0])


def _run_concurrently(
    bind,  # noqa: ANN001
    statement: str,
    what: str,
    *,
    create_index_name: str | None = None,
) -> None:
    """Run one ``CONCURRENTLY`` statement under ``lock_timeout`` with retry.

    When *create_index_name* is set and a retryable error leaves an ``INVALID``
    index behind, drop that leftover ``CONCURRENTLY`` before the next attempt so
    ``IF NOT EXISTS`` cannot silently keep an invalid index.
    """
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            bind.exec_driver_sql(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
            try:
                bind.exec_driver_sql(statement)
            finally:
                bind.exec_driver_sql("RESET lock_timeout")
            return
        except exc.DBAPIError as error:
            if not is_retryable(error) or attempt == MAX_ATTEMPTS:
                raise
            if (
                create_index_name is not None
                and _index_state(bind, create_index_name) is False
            ):
                log.warning(
                    "%s left an INVALID index after retryable error; "
                    "dropping before retry",
                    create_index_name,
                )
                _run_concurrently(
                    bind,
                    f"DROP INDEX CONCURRENTLY IF EXISTS {create_index_name}",
                    f"drop invalid {create_index_name}",
                )
            delay = backoff_delay(attempt)
            log.warning(
                "%s: %s on attempt %d/%d; retrying in %.1fs",
                what,
                sqlstate(error),
                attempt,
                MAX_ATTEMPTS,
                delay,
            )
            time.sleep(delay)


def _ensure_concurrent_index(bind, name: str, target: str) -> None:  # noqa: ANN001
    """Build one index ``CONCURRENTLY``, dropping any INVALID leftover first."""
    state = _index_state(bind, name)
    if state is False:
        log.warning("%s is INVALID from an interrupted build; rebuilding", name)
        _run_concurrently(
            bind,
            f"DROP INDEX CONCURRENTLY IF EXISTS {name}",
            f"drop invalid {name}",
        )
        state = None
    if state is None:
        _run_concurrently(
            bind,
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} {target}",
            f"create {name}",
            create_index_name=name,
        )
    if _index_state(bind, name) is not True:
        raise RuntimeError(f"{name} did not come up valid; re-run the migration")


def upgrade() -> None:
    bind = op.get_bind()
    with op.get_context().autocommit_block():
        # 1. Artifact fetch audit: widen requester_kind check as NOT VALID in
        # its own short transaction, then validate under SHARE UPDATE EXCLUSIVE.
        run_with_retry(
            bind,
            [
                f"ALTER TABLE {_AUDIT_TABLE} "
                f"DROP CONSTRAINT IF EXISTS {_AUDIT_KIND_CHECK_PG}, "
                f"ADD CONSTRAINT {_AUDIT_KIND_CHECK_PG} CHECK ("
                "requester_kind IN ("
                "'validator', 'screener', 'admin', 'public', 'miner', "
                "'generator_scorer'"
                ")) NOT VALID"
            ],
            "widen artifact_fetch_audit.requester_kind check",
        )
        run_with_retry(
            bind,
            [f"ALTER TABLE {_AUDIT_TABLE} VALIDATE CONSTRAINT {_AUDIT_KIND_CHECK_PG}"],
            "validate artifact_fetch_audit.requester_kind check",
        )

        # 2. Generator submission hold columns (all nullable: metadata-only on PG 11+).
        run_with_retry(
            bind,
            [
                "ALTER TABLE generator_submissions "
                "ADD COLUMN IF NOT EXISTS copy_held_at TIMESTAMP WITH TIME ZONE, "
                "ADD COLUMN IF NOT EXISTS copy_hold_reason TEXT, "
                "ADD COLUMN IF NOT EXISTS copy_hold_matched_submission_id UUID, "
                "ADD COLUMN IF NOT EXISTS copy_hold_cleared_at "
                "TIMESTAMP WITH TIME ZONE, "
                "ADD COLUMN IF NOT EXISTS copy_hold_cleared_by TEXT"
            ],
            "add generator_submissions copy-hold columns",
        )

        # 3. Generator distinctive items table + GIN index on item_keys.
        run_with_retry(
            bind,
            [
                """
                CREATE TABLE IF NOT EXISTS generator_distinctive_items (
                    submission_id UUID NOT NULL,
                    items_version TEXT NOT NULL,
                    item_keys BIGINT[] NOT NULL,
                    item_count INTEGER NOT NULL,
                    error TEXT,
                    indexed_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
                    PRIMARY KEY (submission_id),
                    FOREIGN KEY (submission_id)
                        REFERENCES generator_submissions (submission_id)
                        ON DELETE CASCADE
                )
                """,
                "CREATE INDEX IF NOT EXISTS generator_distinctive_items_keys_gin_idx "
                "ON generator_distinctive_items USING gin (item_keys)",
            ],
            "create generator_distinctive_items table",
        )

        # 4. Generator unreleased-copy signals table + flagged index.
        run_with_retry(
            bind,
            [
                """
                CREATE TABLE IF NOT EXISTS generator_unreleased_copy_signals (
                    submission_id UUID NOT NULL,
                    signal_version TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    threshold DOUBLE PRECISION NOT NULL,
                    flagged BOOLEAN NOT NULL,
                    top_score DOUBLE PRECISION NOT NULL,
                    top_matched_submission_id UUID,
                    compared_submission_count INTEGER NOT NULL,
                    candidate_item_count INTEGER NOT NULL,
                    evidence JSONB NOT NULL,
                    computed_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
                    PRIMARY KEY (submission_id, signal_version),
                    FOREIGN KEY (submission_id)
                        REFERENCES generator_submissions (submission_id)
                        ON DELETE CASCADE,
                    CONSTRAINT generator_unreleased_copy_signals_mode_check
                        CHECK (mode IN ('shadow', 'enforce'))
                )
                """,
                "CREATE INDEX IF NOT EXISTS "
                "generator_unreleased_copy_signals_flagged_idx "
                "ON generator_unreleased_copy_signals "
                "(signal_version, flagged, top_score)",
            ],
            "create generator_unreleased_copy_signals table",
        )

        # 5. Build indexes on existing tables CONCURRENTLY with invalid-index
        # recovery so live writes never stall and retries always converge.
        _ensure_concurrent_index(
            bind,
            _AUDIT_SHA_INDEX,
            f"ON {_AUDIT_TABLE} (artifact_sha256, fetched_at)",
        )
        _ensure_concurrent_index(
            bind,
            _HELD_INDEX,
            "ON generator_submissions (copy_held_at) "
            "WHERE status = 'active' AND copy_held_at IS NOT NULL",
        )


def downgrade() -> None:
    bind = op.get_bind()
    with op.get_context().autocommit_block():
        _run_concurrently(
            bind,
            f"DROP INDEX CONCURRENTLY IF EXISTS {_AUDIT_SHA_INDEX}",
            f"drop {_AUDIT_SHA_INDEX}",
        )
        _run_concurrently(
            bind,
            f"DROP INDEX CONCURRENTLY IF EXISTS {_HELD_INDEX}",
            f"drop {_HELD_INDEX}",
        )
        run_with_retry(
            bind,
            [
                "DROP TABLE IF EXISTS generator_unreleased_copy_signals",
                "DROP TABLE IF EXISTS generator_distinctive_items",
            ],
            "drop generator unreleased-copy tables",
        )
        run_with_retry(
            bind,
            [
                "ALTER TABLE generator_submissions "
                "DROP COLUMN IF EXISTS copy_hold_cleared_by, "
                "DROP COLUMN IF EXISTS copy_hold_cleared_at, "
                "DROP COLUMN IF EXISTS copy_hold_matched_submission_id, "
                "DROP COLUMN IF EXISTS copy_hold_reason, "
                "DROP COLUMN IF EXISTS copy_held_at"
            ],
            "drop generator_submissions copy-hold columns",
        )
        # Retain historical generator_scorer audit rows while restoring the old check.
        run_with_retry(
            bind,
            [
                f"ALTER TABLE {_AUDIT_TABLE} "
                f"DROP CONSTRAINT IF EXISTS {_AUDIT_KIND_CHECK_PG}, "
                f"ADD CONSTRAINT {_AUDIT_KIND_CHECK_PG} CHECK ("
                "requester_kind IN ("
                "'validator', 'screener', 'admin', 'public', 'miner'"
                ")) NOT VALID"
            ],
            "narrow artifact_fetch_audit.requester_kind check",
        )
