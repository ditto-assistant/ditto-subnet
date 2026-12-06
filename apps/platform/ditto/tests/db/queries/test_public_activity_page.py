"""Large-fixture/query-budget coverage for bounded public activity reads."""

from __future__ import annotations

import logging

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from ditto.db.models import (
    Agent,
)
from ditto.db.queries.agents import query_public_activity_page

logger = logging.getLogger(__name__)


async def _seed_large_activity(session: AsyncSession, *, count: int) -> None:
    await session.execute(
        text(
            """
            INSERT INTO agents (
                agent_id, miner_hotkey, name, version, sha256, size_bytes,
                status, screening_policy_version, created_at
            )
            SELECT
                ('00000000-0000-4000-8000-' || lpad(gs::text, 12, '0'))::uuid,
                '5LargeFixture' || gs::text,
                'activity-' || gs::text,
                1,
                md5(gs::text) || md5(gs::text),
                1,
                CASE WHEN gs <= 100 THEN 'uploaded' ELSE 'scored' END::agentstatus,
                9,
                now() - make_interval(secs => gs)
            FROM generate_series(1, :count) AS gs
            """
        ),
        {"count": count},
    )


async def test_operations_query_filters_in_sql_and_bounds_terminal_history(
    engine: AsyncEngine,
    session: AsyncSession,
) -> None:
    await _seed_large_activity(session, count=10_000)
    await session.commit()
    statements: list[str] = []

    def count_statement(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", count_statement)
    try:
        result = await query_public_activity_page(
            session,
            bench_version=7,
            page=1,
            limit=1,
            requested_statuses=set(),
            downloadable_only=False,
            downloadable_agent_ids=set(),
            query=None,
            ath_only=False,
            active_validation_agent_ids=set(),
            active_assignment_agent_ids=set(),
            score_continuation_floor=None,
            operations_terminal_history_limit=50,
        )
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", count_statement)

    assert len(statements) == 5
    assert len(result.rows) == 150
    assert [row.public_status for row in result.rows].count("waiting_screening") == 100
    assert [row.public_status for row in result.rows].count("scored") == 50
    assert result.total == 10_000
    assert (
        sum(isinstance(value, Agent) for value in session.identity_map.values()) == 150
    )


async def test_search_and_status_are_applied_before_pagination(
    session: AsyncSession,
) -> None:
    await _seed_large_activity(session, count=1_000)
    await session.commit()

    result = await query_public_activity_page(
        session,
        bench_version=7,
        page=1,
        limit=25,
        requested_statuses={"waiting_screening"},
        downloadable_only=False,
        downloadable_agent_ids=set(),
        query="activity-42",
        ath_only=False,
        active_validation_agent_ids=set(),
        active_assignment_agent_ids=set(),
        score_continuation_floor=None,
    )

    assert result.total == 1
    # Totals intentionally describe the search population before the requested
    # status filter, matching the public facet-count contract.
    assert result.status_counts == {"scored": 10, "waiting_screening": 1}
    assert [row.agent.name for row in result.rows] == ["activity-42"]
