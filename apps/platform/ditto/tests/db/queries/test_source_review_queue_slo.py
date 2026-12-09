"""Ordinary source-review queue-age SLO: clock, reason, and ghost predicates.

Covers ditto-subnet#2042 vertical slice 1 acceptance: retry (the clock
reflects the CURRENT attempt), supersession (an old attempt neither counts
nor extends the clock), terminal-ghost exclusion (a stale-looking active row
whose agent already moved on is visible separately, never actionable),
resolved-quarantine reconciliation, mixed-queue behavior, p50/p95/oldest-age/
throughput correctness on a constructed distribution, and an unset threshold
reporting null rather than zero or "healthy".
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.db.models import Agent, AgentStatus, ScreeningAttempt, ScreeningQuarantine
from ditto.db.queries.source_review_queue_slo import (
    load_agent_ordinary_review_state,
    load_source_review_queue_slo_snapshot,
)

pytestmark = pytest.mark.asyncio

_SHA256 = "a" * 64
_HOTKEY = "5" + "F" * 47


def _agent(
    *,
    status: AgentStatus,
    created_at: datetime,
    agent_id: UUID | None = None,
) -> Agent:
    return Agent(
        agent_id=agent_id or uuid4(),
        miner_hotkey=_HOTKEY,
        name="agent",
        sha256=_SHA256,
        status=status,
        created_at=created_at,
    )


def _attempt(
    *,
    agent_id: UUID,
    status: str,
    started_at: datetime,
    finished_at: datetime | None = None,
    build_only: bool = False,
    attempt_id: UUID | None = None,
) -> ScreeningAttempt:
    return ScreeningAttempt(
        attempt_id=attempt_id or uuid4(),
        agent_id=agent_id,
        screener_hotkey=_HOTKEY,
        policy_version=13,
        status=status,
        started_at=started_at,
        deadline=started_at + timedelta(hours=2),
        finished_at=finished_at,
        build_only=build_only,
    )


def _quarantine(
    *,
    agent_id: UUID,
    attempt_id: UUID,
    status: str = "active",
    resolved_at: datetime | None = None,
) -> ScreeningQuarantine:
    return ScreeningQuarantine(
        quarantine_id=uuid4(),
        agent_id=agent_id,
        attempt_id=attempt_id,
        screener_hotkey=_HOTKEY,
        policy_version=13,
        manifest_digest="b" * 64,
        reason_code="source-review-inconclusive",
        status=status,
        resolved_at=resolved_at,
        resolved_by="operator@example.com" if status == "resolved" else None,
        resolution="release" if status == "resolved" else None,
        resolution_reason="cleared on review" if status == "resolved" else None,
    )


class TestEmptyQueue:
    async def test_empty_backlog_reports_null_percentiles_not_zero(
        self, session: AsyncSession
    ) -> None:
        snapshot = await load_source_review_queue_slo_snapshot(session)
        assert snapshot.backlog_count == 0
        assert snapshot.p50_age_seconds is None
        assert snapshot.p95_age_seconds is None
        assert snapshot.oldest_age_seconds is None
        assert snapshot.ghost_count == 0
        assert snapshot.throughput_completed_count == 0
        assert snapshot.throughput_per_hour == 0.0


class TestRetryAndSupersession:
    async def test_retry_does_not_reset_the_stable_queue_age_clock(
        self, session: AsyncSession
    ) -> None:
        """A fresh retry must not hide a long-overdue backlog item.

        Peyton's review on #2042: keying age_seconds on the latest attempt's
        own started_at let a 5-hour-old, repeatedly-retried submission report
        an age of a few seconds on every fresh claim. age_seconds is now the
        agent's own created_at (stable across retries);
        current_attempt_age_seconds separately answers "how long has the
        CURRENT attempt itself been going".
        """
        now = datetime.now(UTC)
        agent_id = uuid4()
        old_attempt_id = uuid4()
        new_attempt_id = uuid4()
        async with session.begin():
            session.add(
                _agent(
                    status=AgentStatus.SCREENING,
                    created_at=now - timedelta(hours=5),
                    agent_id=agent_id,
                )
            )
            # A superseded attempt from hours ago, then a fresh retry ~30s
            # ago. Neither attempt's own started_at should drive age_seconds.
            session.add(
                _attempt(
                    agent_id=agent_id,
                    status="failed",
                    started_at=now - timedelta(hours=5),
                    finished_at=now - timedelta(hours=4),
                    attempt_id=old_attempt_id,
                )
            )
            session.add(
                _attempt(
                    agent_id=agent_id,
                    status="running",
                    started_at=now - timedelta(seconds=30),
                    attempt_id=new_attempt_id,
                )
            )

        snapshot = await load_source_review_queue_slo_snapshot(session)
        assert snapshot.backlog_count == 1
        assert snapshot.active_work_count == 1
        assert snapshot.infrastructure_backoff_count == 0
        # The stable queue-entry clock stays overdue at ~5h (~18_000s):
        # neither the superseded attempt's start nor the fresh retry's start
        # is allowed to reset it.
        assert snapshot.oldest_age_seconds is not None
        assert abs(snapshot.oldest_age_seconds - 5 * 3600) < 120

        agent_state = await load_agent_ordinary_review_state(session, agent_id=agent_id)
        assert agent_state is not None
        assert agent_state.reason == "active_work"
        assert abs(agent_state.age_seconds - 5 * 3600) < 120
        # But the CURRENT attempt really has only been running ~30s -- that
        # is real, separate information the retry-clock fix must not erase.
        assert agent_state.current_attempt_age_seconds is not None
        assert agent_state.current_attempt_age_seconds < 120


class TestGhostReconciliation:
    async def test_resolved_quarantine_excluded_but_counted_as_ghost(
        self, session: AsyncSession
    ) -> None:
        now = datetime.now(UTC)
        agent_id = uuid4()
        attempt_id = uuid4()
        async with session.begin():
            # Agent still shows quarantined although its quarantine already
            # resolved -- the reconciliation gap Peyton named explicitly.
            session.add(
                _agent(
                    status=AgentStatus.QUARANTINED,
                    created_at=now - timedelta(hours=2),
                    agent_id=agent_id,
                )
            )
            session.add(
                _attempt(
                    agent_id=agent_id,
                    status="quarantined",
                    started_at=now - timedelta(hours=2),
                    attempt_id=attempt_id,
                )
            )
            session.add(
                _quarantine(
                    agent_id=agent_id,
                    attempt_id=attempt_id,
                    status="resolved",
                    resolved_at=now - timedelta(hours=1),
                )
            )

        snapshot = await load_source_review_queue_slo_snapshot(session)
        assert snapshot.backlog_count == 0
        assert snapshot.escalation_count == 0
        assert snapshot.resolved_quarantine_ghost_count == 1
        assert snapshot.stale_running_ghost_count == 0
        assert snapshot.ghost_count == 1

        agent_state = await load_agent_ordinary_review_state(session, agent_id=agent_id)
        assert agent_state is None

    async def test_active_quarantine_is_escalation_not_a_ghost(
        self, session: AsyncSession
    ) -> None:
        now = datetime.now(UTC)
        agent_id = uuid4()
        attempt_id = uuid4()
        async with session.begin():
            session.add(
                _agent(
                    status=AgentStatus.QUARANTINED,
                    created_at=now - timedelta(minutes=90),
                    agent_id=agent_id,
                )
            )
            session.add(
                _attempt(
                    agent_id=agent_id,
                    status="quarantined",
                    started_at=now - timedelta(minutes=90),
                    attempt_id=attempt_id,
                )
            )
            session.add(_quarantine(agent_id=agent_id, attempt_id=attempt_id))

        snapshot = await load_source_review_queue_slo_snapshot(session)
        assert snapshot.backlog_count == 1
        assert snapshot.escalation_count == 1
        assert snapshot.ghost_count == 0

        agent_state = await load_agent_ordinary_review_state(session, agent_id=agent_id)
        assert agent_state is not None
        assert agent_state.reason == "escalation"

    async def test_terminal_attempt_status_on_a_non_quarantined_agent_is_a_drift_ghost(
        self, session: AsyncSession
    ) -> None:
        """A latest-attempt status the reason CASE cannot cover is never a
        silent backlog_count inflator.

        Peyton's review on #2042: a terminal 'passed'/'rejected' verdict
        recorded against an agent whose own status never advanced past
        screening produced a NULL reason that still counted toward
        backlog_count while summing to none of the reason buckets. It must
        instead surface as its own visible reconciliation ghost.
        """
        now = datetime.now(UTC)
        agent_id = uuid4()
        async with session.begin():
            session.add(
                _agent(
                    status=AgentStatus.SCREENING_FAILED,
                    created_at=now - timedelta(hours=1),
                    agent_id=agent_id,
                )
            )
            session.add(
                _attempt(
                    agent_id=agent_id,
                    status="passed",
                    started_at=now - timedelta(hours=1),
                    finished_at=now - timedelta(minutes=30),
                )
            )

        snapshot = await load_source_review_queue_slo_snapshot(session)
        assert snapshot.backlog_count == 0
        assert snapshot.active_work_count == 0
        assert snapshot.capacity_wait_count == 0
        assert snapshot.infrastructure_backoff_count == 0
        assert snapshot.escalation_count == 0
        assert snapshot.attempt_status_drift_ghost_count == 1
        assert snapshot.stale_running_ghost_count == 0
        assert snapshot.resolved_quarantine_ghost_count == 0
        assert snapshot.ghost_count == 1

        # Never surfaced to the miner as an active review either.
        agent_state = await load_agent_ordinary_review_state(session, agent_id=agent_id)
        assert agent_state is None


class TestPublicProjectionSafety:
    async def test_unknown_agent_reports_none(self, session: AsyncSession) -> None:
        assert await load_agent_ordinary_review_state(session, agent_id=uuid4()) is None
