"""index score_audit_log for per-validator latest retest lifecycle probes

Revision ID: e7b4c2a91f08
Revises: 6209002d979c
Create Date: 2026-12-12

``latest_retest_events_for_validator`` runs inside the global allocator lock on
every ``POST /api/v1/validator/job`` poll:

    SELECT DISTINCT ON (agent_id) ...
      FROM score_audit_log
     WHERE validator_hotkey = $1
       AND event IN (
           'score_retest_queued',
           'score_retest_requested',
           'score_invalidated',
           'score_retest_released'
       )
     ORDER BY agent_id, seq DESC

Without an index leading with ``validator_hotkey`` over ``SCORE_RETEST_EVENTS``,
PostgreSQL walks ``score_audit_log_event_agent_idx`` across every validator's
retest history and sorts by ``(agent_id, seq DESC)`` on every poll. A partial
B-tree index on ``(validator_hotkey, agent_id, seq DESC)`` restricted to the
four retest lifecycle events turns both ``latest_retest_events_for_validator``
and ``get_latest_score_retest_event`` into a narrow ordered index scan with no
sort step.

Built ``CONCURRENTLY`` inside an ``autocommit_block`` so it never holds a
``SHARE`` lock against the audit log's append path, and re-runnable from any
point: an ``INVALID`` leftover from an interrupted build is dropped first.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence

from sqlalchemy import exc, text

from alembic import op
from ditto.db.migration_lock import MAX_ATTEMPTS, backoff_delay, is_retryable, sqlstate

revision: str = "e7b4c2a91f08"
down_revision: str | Sequence[str] | None = "6209002d979c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

log = logging.getLogger("alembic.lock")

INDEX_NAME = "score_audit_log_validator_retest_latest_idx"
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
                "ON score_audit_log (validator_hotkey, agent_id, seq DESC) "
                "WHERE validator_hotkey IS NOT NULL "
                "AND event IN ("
                "'score_retest_queued', "
                "'score_retest_requested', "
                "'score_invalidated', "
                "'score_retest_released'"
                ")",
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
