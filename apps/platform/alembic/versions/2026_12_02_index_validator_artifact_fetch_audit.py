"""index validator rows on artifact_fetch_audit for fleet-wide window summaries (SN-522)

Revision ID: 5e2a8f4c1d90
Revises: 9a4f2c8e7b13
Create Date: 2026-12-02

``GET /api/v1/admin/artifact-fetch-audit/validator-summary`` aggregates validator
artifact fetches over a bounded window (default 30 days, max 90 days) grouped by
endpoint, ``served_source``, ``served_screened_image``, and validator hotkey.
The existing indexes cover per-agent sweeps ``(agent_id, fetched_at)``,
per-requester sweeps ``(requester_kind, requester_id, fetched_at)``, and
all-kind time sweeps ``(fetched_at, seq)``. A partial index on
``(fetched_at) WHERE requester_kind = 'validator'`` lets the fleet-wide summary
walk only validator rows in the window without scanning screener, admin, public,
or miner audit traffic.

Built ``CONCURRENTLY`` inside an ``autocommit_block`` so it never takes a
``SHARE`` lock against artifact fetch inserts, and re-runnable from any point:
an ``INVALID`` leftover from an interrupted build is dropped before re-creating.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence

from sqlalchemy import exc, text

from alembic import op
from ditto.db.migration_lock import MAX_ATTEMPTS, backoff_delay, is_retryable, sqlstate

revision: str = "5e2a8f4c1d90"
down_revision: str | Sequence[str] | None = "9a4f2c8e7b13"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

log = logging.getLogger("alembic.lock")

INDEX_NAME = "artifact_fetch_audit_validator_fetched_idx"
_INDEX_STATE_SQL = """
SELECT i.indisvalid
  FROM pg_index i
  JOIN pg_class c ON c.oid = i.indexrelid
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = current_schema()
   AND c.relname = :name
"""


def _index_state(bind) -> bool | None:  # noqa: ANN001 -- alembic bind
    """``True`` valid, ``False`` invalid leftover, ``None`` absent."""
    row = bind.execute(text(_INDEX_STATE_SQL), {"name": INDEX_NAME}).first()
    return None if row is None else bool(row[0])


def _run_concurrently(bind, statement: str, what: str) -> None:  # noqa: ANN001
    """Run one ``CONCURRENTLY`` statement, retrying lock contention."""
    create_prefix = f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX_NAME} "
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            bind.exec_driver_sql(statement)
            return
        except exc.DBAPIError as error:
            if not is_retryable(error) or attempt == MAX_ATTEMPTS:
                raise
            if statement.startswith(create_prefix) and _index_state(bind) is False:
                log.warning(
                    "%s left an INVALID index after retryable error; "
                    "dropping before retry",
                    INDEX_NAME,
                )
                _run_concurrently(
                    bind,
                    f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX_NAME}",
                    f"drop invalid {INDEX_NAME}",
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


def upgrade() -> None:
    with op.get_context().autocommit_block():
        bind = op.get_bind()
        state = _index_state(bind)
        if state is False:
            log.warning(
                "%s is INVALID from an interrupted build; rebuilding", INDEX_NAME
            )
            _run_concurrently(
                bind,
                f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX_NAME}",
                f"drop invalid {INDEX_NAME}",
            )
            state = None
        if state is None:
            _run_concurrently(
                bind,
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX_NAME} "
                "ON artifact_fetch_audit (fetched_at) "
                "WHERE requester_kind = 'validator'",
                f"create {INDEX_NAME}",
            )
        if _index_state(bind) is not True:
            raise RuntimeError(
                f"{INDEX_NAME} did not come up valid; re-run the migration"
            )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        _run_concurrently(
            op.get_bind(),
            f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX_NAME}",
            f"drop {INDEX_NAME}",
        )
