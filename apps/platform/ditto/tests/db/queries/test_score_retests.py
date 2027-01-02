"""What a score submission is allowed to lock on its way out.

``activate_next_score_retest`` used to run at the tail of every ``submit_score``
transaction, long after that transaction had taken the agent row and its own
ticket row. It now belongs only to job issuance and explicit admin queue actions,
where its validator-wide serialization is the primary lock order. These query-
level tests retain the narrower guarantee that callers with no re-test lifecycle
also return before touching either lock.

That is a lock-order inversion, and it is not theoretical. Ticket issuance
guards a narrower key (``validator:slot``), so the two paths do not exclude each
other; a score submission holding ticket A and reaching for ticket B meets a job
request holding ticket B and reaching for agent A, and Postgres breaks the cycle
by aborting one of them. On this path the abort is an unhandled 500 that
discards a finished 90-minute benchmark run and, because ditto-subnet reports a
platform ``PlatformError`` as ``scoring_error``, bills the miner an attempt for
our own deadlock. Prod saw 40 of these in four days, one of which took a
legitimate competitor to ``retry_budget_exhausted`` one score short of quorum.

So the rule these tests encode is about the *absence* of locks, which is the
kind of property that silently regresses: a validator with no re-test lifecycle
must complete this call without touching either lock, because there is no branch
below it could reach. Every mutating branch needs a lifecycle entry -- ``issued``
needs REQUESTED, ``queued`` needs QUEUED -- so an empty history already returned
None down every path. Only the locking was load-bearing, and only in the wrong
direction.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.db.models import (
    Agent,
    BenchmarkRollout,
    BenchmarkRolloutMember,
    ConfirmationBundle,
    ConfirmationBundleSettingsRevision,
    ConfirmationBundleTicket,
    InferenceGrant,
    Score,
    ScoreAuditEntry,
    ValidatorTicket,
)
from ditto.db.queries.audit import (
    EVENT_SCORE,
    EVENT_SCORE_INVALIDATED,
    EVENT_SCORE_RETEST_QUEUED,
    EVENT_SCORE_RETEST_RELEASED,
    EVENT_SCORE_RETEST_REQUESTED,
    append_audit_entry,
    score_retest_event_filter,
)
from ditto.db.queries.score_retests import (
    DUELING_ROTATION_RETEST_BASIS,
    OUTAGE_VOID_RETEST_BASIS,
    REPLACEMENT_TICKET_TTL,
    V9_CONTRACT_RETEST_BASIS,
    activate_next_score_retest,
    adopt_stranded_score_retest,
    latest_retest_events_for_validator,
    score_retest_queue_positions,
    slot_can_adopt_retest,
)
from ditto.db.queries.tickets import expire_overdue_tickets, issue_confirmation_ticket

_NOW = datetime(2026, 7, 28, 18, 3, 1, tzinfo=UTC)
_HOTKEY = "5CFtzzb4"
_SLOT = "slot-0"

# Long enough that a real lock wait is unambiguous, short enough that a
# regression fails the suite in seconds instead of hanging CI until its own
# timeout. Nothing correct here waits at all.
_NO_WAIT = 5.0


async def _seed_issued_ticket(
    session: AsyncSession, *, agent_id: object | None = None
) -> ValidatorTicket:
    """One live lease for ``_HOTKEY`` and no re-test history whatsoever."""
    agent_id = agent_id or uuid4()
    async with session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=f"miner-{agent_id}",
                name="oracle-mind",
                sha256="ab" * 32,
                status=AgentStatus.EVALUATING,
                screening_policy_version=SCREENING_POLICY_VERSION,
                created_at=_NOW - timedelta(days=1),
            )
        )
        ticket = ValidatorTicket(
            agent_id=agent_id,
            validator_hotkey=_HOTKEY,
            bench_version=7,
            slot_id=_SLOT,
            status=TicketStatus.ISSUED,
            purpose=TicketPurpose.CANONICAL_QUORUM,
            purpose_revision=1,
            issued_at=_NOW,
            deadline=_NOW + timedelta(minutes=90),
            attempt_count=1,
            manual_retry_grants=0,
            infra_retry_grants=0,
            first_reported_at=_NOW + timedelta(minutes=1),
        )
        session.add(ticket)
    return ticket


async def _seed_contract_retest(
    session: AsyncSession,
    *,
    agent_id: UUID,
    run_id: str,
    event: str,
    request_id: str,
    name: str,
    basis: str = V9_CONTRACT_RETEST_BASIS,
) -> None:
    session.add(
        Agent(
            agent_id=agent_id,
            miner_hotkey=f"miner-{agent_id}",
            name=name,
            sha256=f"{agent_id.int:064x}"[-64:],
            status=AgentStatus.SCORED,
            screening_policy_version=SCREENING_POLICY_VERSION,
            created_at=_NOW - timedelta(days=1),
        )
    )
    session.add(
        ValidatorTicket(
            agent_id=agent_id,
            validator_hotkey=_HOTKEY,
            bench_version=9,
            status=(
                TicketStatus.EXPIRED
                if event == EVENT_SCORE_RETEST_REQUESTED
                else TicketStatus.SCORED
            ),
            purpose=TicketPurpose.CANONICAL_QUORUM,
            purpose_revision=1,
            issued_at=_NOW - timedelta(hours=2),
            deadline=_NOW - timedelta(minutes=30),
            attempt_count=1,
            retry_after=_NOW - timedelta(minutes=1),
        )
    )
    session.add(
        Score(
            agent_id=agent_id,
            bench_version=9,
            validator_hotkey=_HOTKEY,
            run_id=run_id,
            seed=1,
            composite=0.5,
            tool_mean=0.5,
            memory_mean=0.5,
            median_ms=100,
            n=351,
            details={"bench_version": 9},
            generated_at=_NOW - timedelta(hours=1),
        )
    )
    await session.flush()
    await append_audit_entry(
        session,
        agent_id=agent_id,
        validator_hotkey=_HOTKEY,
        event=event,
        payload={
            "request_id": request_id,
            "basis": basis,
            "bench_version": 9,
            "run_id": run_id,
            "replacement_deadline": (_NOW - timedelta(minutes=30)).isoformat(),
        },
        recorded_at=_NOW - timedelta(hours=1),
    )


class TestScoreRetestLockingAndPriority:
    async def test_rollout_cohort_contract_repair_precedes_older_queue_work(
        self, session: AsyncSession
    ) -> None:
        older_id = uuid4()
        cohort_id = uuid4()
        rollout_id = uuid4()
        async with session.begin():
            await _seed_contract_retest(
                session,
                agent_id=older_id,
                run_id="older-noncohort",
                event=EVENT_SCORE_RETEST_QUEUED,
                request_id=str(uuid4()),
                name="older noncohort",
            )
            await _seed_contract_retest(
                session,
                agent_id=cohort_id,
                run_id="newer-cohort",
                event=EVENT_SCORE_RETEST_QUEUED,
                request_id=str(uuid4()),
                name="newer cohort",
            )
            session.add(
                BenchmarkRollout(
                    rollout_id=rollout_id,
                    from_version=8,
                    desired_version=9,
                    status="collecting",
                    cohort_size=5,
                )
            )
            session.add(
                BenchmarkRolloutMember(
                    rollout_id=rollout_id,
                    agent_id=cohort_id,
                    position=1,
                    frozen_miner_hotkey="cohort-miner",
                    frozen_composite=0.9,
                )
            )
            await session.flush()

            positions = await score_retest_queue_positions(
                session, validator_hotkey=_HOTKEY
            )
            assert positions == {cohort_id: 1, older_id: 2}

            promoted = await activate_next_score_retest(
                session,
                validator_hotkey=_HOTKEY,
                now=_NOW,
                supports_version=lambda version: version == 9,
                required_basis=V9_CONTRACT_RETEST_BASIS,
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
            )
            assert promoted is not None
            assert promoted.agent_id == cohort_id

    async def test_promoted_replacement_takes_the_resolved_scoring_ttl(
        self, session: AsyncSession
    ) -> None:
        """#1156: the operator's scoring TTL, not a constant, sets the lease.

        Resuming the promoted replacement later with a different TTL must
        return the same live deadline: a revision affects NEW leases only.
        """
        agent_id = uuid4()
        async with session.begin():
            await _seed_contract_retest(
                session,
                agent_id=agent_id,
                run_id="queued-replacement",
                event=EVENT_SCORE_RETEST_QUEUED,
                request_id=str(uuid4()),
                name="queued replacement",
            )
            promoted = await activate_next_score_retest(
                session,
                validator_hotkey=_HOTKEY,
                now=_NOW,
                supports_version=lambda version: version == 9,
                required_basis=V9_CONTRACT_RETEST_BASIS,
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
                ttl=timedelta(minutes=75),
            )
            assert promoted is not None
            assert promoted.deadline == _NOW + timedelta(minutes=75)
            requested = await session.scalar(
                select(ScoreAuditEntry)
                .where(ScoreAuditEntry.agent_id == agent_id)
                .order_by(ScoreAuditEntry.seq.desc())
            )
            assert requested is not None
            assert requested.event == EVENT_SCORE_RETEST_REQUESTED
            assert requested.payload["replacement_deadline"] == (
                (_NOW + timedelta(minutes=75)).isoformat()
            )

        later = _NOW + timedelta(minutes=5)
        async with session.begin():
            resumed = await activate_next_score_retest(
                session,
                validator_hotkey=_HOTKEY,
                now=later,
                supports_version=lambda version: version == 9,
                required_basis=V9_CONTRACT_RETEST_BASIS,
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
                ttl=timedelta(minutes=200),
            )
            assert resumed is not None
            assert resumed.agent_id == agent_id
            assert resumed.deadline == _NOW + timedelta(minutes=75)

    async def test_promoted_replacement_defaults_to_the_paired_180_minutes(
        self, session: AsyncSession
    ) -> None:
        agent_id = uuid4()
        async with session.begin():
            await _seed_contract_retest(
                session,
                agent_id=agent_id,
                run_id="default-replacement",
                event=EVENT_SCORE_RETEST_QUEUED,
                request_id=str(uuid4()),
                name="default replacement",
            )
            promoted = await activate_next_score_retest(
                session,
                validator_hotkey=_HOTKEY,
                now=_NOW,
                supports_version=lambda version: version == 9,
                required_basis=V9_CONTRACT_RETEST_BASIS,
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
            )
            assert promoted is not None
            assert timedelta(minutes=180) == REPLACEMENT_TICKET_TTL
            assert promoted.deadline == _NOW + REPLACEMENT_TICKET_TTL

    async def test_parallel_ordinary_mode_is_contract_only(
        self, session: AsyncSession
    ) -> None:
        with pytest.raises(
            ValueError, match="parallel execution is reserved for v9 contract"
        ):
            await activate_next_score_retest(
                session,
                validator_hotkey=_HOTKEY,
                now=_NOW,
                supports_version=lambda _version: True,
                allow_parallel_contract_retests=True,
            )

    async def test_contract_retests_fill_distinct_free_slots_during_ordinary_work(
        self, session: AsyncSession
    ) -> None:
        """Typed repairs skip outliers and use each free execution slot once."""
        statistical_id = uuid4()
        contract_id = uuid4()
        second_contract_id = uuid4()
        busy_id = uuid4()
        async with session.begin():
            for agent_id, status, name in (
                (statistical_id, AgentStatus.SCORED, "statistical"),
                (contract_id, AgentStatus.EVALUATING, "contract"),
                (second_contract_id, AgentStatus.EVALUATING, "second contract"),
                (busy_id, AgentStatus.EVALUATING, "ordinary"),
            ):
                session.add(
                    Agent(
                        agent_id=agent_id,
                        miner_hotkey=f"miner-{agent_id}",
                        name=name,
                        sha256=f"{agent_id.int:064x}"[-64:],
                        status=status,
                        screening_policy_version=SCREENING_POLICY_VERSION,
                        created_at=_NOW - timedelta(days=1),
                    )
                )
            for agent_id, run_id in (
                (statistical_id, "statistical-run"),
                (contract_id, "contract-run"),
                (second_contract_id, "second-contract-run"),
            ):
                session.add(
                    ValidatorTicket(
                        agent_id=agent_id,
                        validator_hotkey=_HOTKEY,
                        bench_version=9,
                        status=TicketStatus.SCORED,
                        purpose=TicketPurpose.CANONICAL_QUORUM,
                        purpose_revision=1,
                        issued_at=_NOW - timedelta(hours=2),
                        deadline=_NOW - timedelta(minutes=30),
                        attempt_count=1,
                    )
                )
                session.add(
                    Score(
                        agent_id=agent_id,
                        bench_version=9,
                        validator_hotkey=_HOTKEY,
                        run_id=run_id,
                        seed=1,
                        composite=0.5,
                        tool_mean=0.5,
                        memory_mean=0.5,
                        median_ms=100,
                        n=1,
                        details={"bench_version": 9},
                        generated_at=_NOW - timedelta(hours=1),
                    )
                )
            session.add(
                ValidatorTicket(
                    agent_id=busy_id,
                    validator_hotkey=_HOTKEY,
                    bench_version=9,
                    slot_id="slot-0",
                    status=TicketStatus.ISSUED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    purpose_revision=1,
                    issued_at=_NOW,
                    deadline=_NOW + timedelta(minutes=90),
                    attempt_count=1,
                )
            )
            await session.flush()
            await append_audit_entry(
                session,
                agent_id=statistical_id,
                validator_hotkey=_HOTKEY,
                event=EVENT_SCORE_RETEST_QUEUED,
                payload={
                    "request_id": str(uuid4()),
                    "bench_version": 9,
                    "run_id": "statistical-run",
                },
                recorded_at=_NOW,
            )
            await append_audit_entry(
                session,
                agent_id=contract_id,
                validator_hotkey=_HOTKEY,
                event=EVENT_SCORE_RETEST_QUEUED,
                payload={
                    "request_id": str(uuid4()),
                    "basis": "v9_contract_mismatch",
                    "bench_version": 9,
                    "run_id": "contract-run",
                },
                recorded_at=_NOW,
            )
            await append_audit_entry(
                session,
                agent_id=second_contract_id,
                validator_hotkey=_HOTKEY,
                event=EVENT_SCORE_RETEST_QUEUED,
                payload={
                    "request_id": str(uuid4()),
                    "basis": "v9_contract_mismatch",
                    "bench_version": 9,
                    "run_id": "second-contract-run",
                },
                recorded_at=_NOW + timedelta(seconds=1),
            )

            occupied = await activate_next_score_retest(
                session,
                validator_hotkey=_HOTKEY,
                now=_NOW,
                supports_version=lambda version: version == 9,
                slot_id="slot-0",
                required_basis="v9_contract_mismatch",
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
            )
            assert occupied is None

            promoted = await activate_next_score_retest(
                session,
                validator_hotkey=_HOTKEY,
                now=_NOW,
                supports_version=lambda version: version == 9,
                slot_id="slot-1",
                required_basis="v9_contract_mismatch",
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
            )

            assert promoted is not None
            assert promoted.agent_id == contract_id
            assert promoted.slot_id == "slot-1"
            statistical = await session.get(
                ValidatorTicket, (statistical_id, 9, _HOTKEY)
            )
            busy = await session.get(ValidatorTicket, (busy_id, 9, _HOTKEY))
            assert statistical is not None
            assert statistical.status == TicketStatus.SCORED
            assert busy is not None
            assert busy.status == TicketStatus.ISSUED

            second = await activate_next_score_retest(
                session,
                validator_hotkey=_HOTKEY,
                now=_NOW,
                supports_version=lambda version: version == 9,
                slot_id="slot-2",
                required_basis="v9_contract_mismatch",
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
            )
            assert second is not None
            assert second.agent_id == second_contract_id
            assert second.slot_id == "slot-2"
            assert promoted.agent_id != second.agent_id

            resumed = await activate_next_score_retest(
                session,
                validator_hotkey=_HOTKEY,
                now=_NOW,
                supports_version=lambda version: version == 9,
                slot_id="slot-1",
                required_basis="v9_contract_mismatch",
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
            )
            assert resumed is promoted

    async def test_returns_none_without_waiting_on_the_advisory_lock(
        self,
        session: AsyncSession,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """The other half: ``lock_validator`` serializes the whole hotkey.

        Two score submissions for the same validator are ordinary parallel
        traffic -- that is what multi-slot capacity is for -- so one must never
        queue behind the other for a re-test queue neither of them has.
        """
        await _seed_issued_ticket(session)

        async with session_maker() as holder, holder.begin():
            await holder.execute(
                select(func.pg_advisory_xact_lock(func.hashtextextended(_HOTKEY, 0)))
            )

            async with session_maker() as scorer, scorer.begin():
                promoted = await asyncio.wait_for(
                    activate_next_score_retest(
                        scorer,
                        validator_hotkey=_HOTKEY,
                        now=_NOW,
                        supports_version=lambda _version: True,
                        slot_id=_SLOT,
                    ),
                    timeout=_NO_WAIT,
                )
            assert promoted is None

    async def test_a_queued_retest_never_waits_on_a_busy_queue_lock(
        self,
        session: AsyncSession,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A queued re-test stays queued when another transaction owns the lock.

        Waiting is unsafe here because job issuance may already own ordinary
        ticket rows the lock holder needs. Returning ``None`` is retry-safe: the
        append-only QUEUED lifecycle remains intact for the next poll.
        """
        ticket = await _seed_issued_ticket(session)
        async with session.begin():
            await append_audit_entry(
                session,
                agent_id=ticket.agent_id,
                validator_hotkey=_HOTKEY,
                event=EVENT_SCORE_RETEST_QUEUED,
                payload={"request_id": str(uuid4()), "bench_version": 7},
                recorded_at=_NOW,
            )

        async with session_maker() as holder, session_maker() as scorer:
            await holder.begin()
            await holder.execute(
                select(func.pg_advisory_xact_lock(func.hashtextextended(_HOTKEY, 0)))
            )
            async with scorer.begin():
                promoted = await asyncio.wait_for(
                    activate_next_score_retest(
                        scorer,
                        validator_hotkey=_HOTKEY,
                        now=_NOW,
                        supports_version=lambda _version: True,
                        slot_id=_SLOT,
                    ),
                    timeout=_NO_WAIT,
                )
            assert promoted is None


class TestLapsedOrdinaryReplacementCloses:
    """#2965: an ordinary replacement that lapses must not strand its lifecycle.

    A promoted replacement reuses the accepted score's ticket row. Every job
    request runs the fleet-wide ``expire_overdue_tickets`` sweep first, so the
    row usually reads ``expired`` before this validator's own re-test lane next
    sees it as ``issued`` past its deadline. Only the repair bases used to
    handle that row. For an ordinary basis the lifecycle stayed
    ``score_retest_requested`` forever, and that blocks every confirmation and
    continual lease for the (agent, validator) pair.
    """

    _BASIS = "statistical_outlier"

    async def _promote(self, session: AsyncSession) -> tuple[UUID, datetime]:
        agent_id = uuid4()
        async with session.begin():
            await _seed_contract_retest(
                session,
                agent_id=agent_id,
                run_id="accepted-run",
                event=EVENT_SCORE_RETEST_QUEUED,
                request_id=str(uuid4()),
                name="ordinary retest",
                basis=self._BASIS,
            )
            promoted = await activate_next_score_retest(
                session,
                validator_hotkey=_HOTKEY,
                now=_NOW,
                supports_version=lambda version: version == 9,
                slot_id=_SLOT,
            )
            assert promoted is not None
            assert promoted.status == TicketStatus.ISSUED
            deadline = promoted.deadline
        return agent_id, deadline

    async def _lifecycle(
        self, session: AsyncSession, agent_id: UUID
    ) -> list[ScoreAuditEntry]:
        return list(
            (
                await session.scalars(
                    select(ScoreAuditEntry)
                    .where(ScoreAuditEntry.agent_id == agent_id)
                    .order_by(ScoreAuditEntry.seq.asc())
                )
            ).all()
        )

    async def _assert_released_and_confirmable(
        self, session: AsyncSession, agent_id: UUID, *, reason: str, at: datetime
    ) -> None:
        async with session.begin():
            ticket = await session.get(ValidatorTicket, (agent_id, 9, _HOTKEY))
            assert ticket is not None
            assert ticket.status == TicketStatus.SCORED
            assert ticket.retry_after is None
            lifecycle = await self._lifecycle(session, agent_id)
            assert [entry.event for entry in lifecycle] == [
                EVENT_SCORE_RETEST_QUEUED,
                EVENT_SCORE_RETEST_REQUESTED,
                EVENT_SCORE_RETEST_RELEASED,
            ]
            released = lifecycle[-1].payload
            assert released["reason"] == reason
            assert released["automatic"] is True
            assert released["actor"] == "platform:score-retest-queue"
            assert released["preserved_run_id"] == "accepted-run"

        async with session.begin():
            confirmation = await issue_confirmation_ticket(
                session,
                agent_id=agent_id,
                validator_hotkey=_HOTKEY,
                now=at + timedelta(days=2),
                ttl=REPLACEMENT_TICKET_TTL,
                bench_version=9,
                slot_id=_SLOT,
            )
            assert confirmation is not None
            assert confirmation.purpose == TicketPurpose.CONTINUAL_RETEST

    async def test_own_lane_closes_an_issued_replacement_past_deadline(
        self, session: AsyncSession
    ) -> None:
        """The ordering that already worked: the lane sees ``issued`` first."""
        agent_id, deadline = await self._promote(session)
        later = deadline + timedelta(minutes=1)
        async with session.begin():
            assert (
                await activate_next_score_retest(
                    session,
                    validator_hotkey=_HOTKEY,
                    now=later,
                    supports_version=lambda version: version == 9,
                    slot_id=_SLOT,
                )
                is None
            )
        await self._assert_released_and_confirmable(
            session,
            agent_id,
            reason="replacement ticket expired before completion",
            at=later,
        )

    async def test_failed_replacement_closes_with_its_own_reason(
        self, session: AsyncSession
    ) -> None:
        """``fail_job`` also leaves the row ``expired``, before the deadline."""
        agent_id, deadline = await self._promote(session)
        failed_at = _NOW + timedelta(minutes=30)
        assert failed_at < deadline
        async with session.begin():
            ticket = await session.get(ValidatorTicket, (agent_id, 9, _HOTKEY))
            assert ticket is not None
            # The writes fail_job makes when it closes and parks this lease.
            ticket.status = TicketStatus.EXPIRED
            ticket.deadline = failed_at
            ticket.retry_after = failed_at + timedelta(minutes=10)
            ticket.failure_reason = "scoring_error"
        async with session.begin():
            assert (
                await activate_next_score_retest(
                    session,
                    validator_hotkey=_HOTKEY,
                    now=failed_at + timedelta(minutes=1),
                    supports_version=lambda version: version == 9,
                    slot_id=_SLOT,
                )
                is None
            )
        await self._assert_released_and_confirmable(
            session,
            agent_id,
            reason="replacement run ended before completion",
            at=failed_at,
        )

    async def test_cleanup_takes_issued_tickets_before_the_audit_chain(
        self,
        session: AsyncSession,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """The closure must keep ``submit_score``'s ticket-before-audit order.

        A scorer holds its own issued ticket and then appends its ``score``
        audit entry. If the closure took the audit-chain lock first and the
        validator's issued rows second, each side would wait on the other and
        Postgres would abort one of them: on the scorer's side, a 500 that
        discards a finished run. With the issued rows locked first, the
        closure simply queues behind the scorer and then settles the lapse.
        """
        agent_id, deadline = await self._promote(session)
        later = deadline + timedelta(minutes=1)
        async with session.begin():
            assert await expire_overdue_tickets(session, now=later) == 1
        scoring = await _seed_issued_ticket(session)

        async with session_maker() as scorer, scorer.begin():
            # submit_score: lock the scorer's own ticket row first.
            held = await scorer.get(
                ValidatorTicket,
                (scoring.agent_id, scoring.bench_version, _HOTKEY),
                with_for_update=True,
            )
            assert held is not None

            async def poll() -> ValidatorTicket | None:
                async with session_maker() as poller, poller.begin():
                    return await activate_next_score_retest(
                        poller,
                        validator_hotkey=_HOTKEY,
                        now=later,
                        supports_version=lambda version: version == 9,
                        slot_id="slot-1",
                    )

            cleanup = asyncio.create_task(poll())
            async with session_maker() as observer:
                for _ in range(200):
                    waiting = await observer.scalar(
                        text(
                            "SELECT count(*) FROM pg_stat_activity"
                            " WHERE datname = current_database()"
                            " AND wait_event_type = 'Lock'"
                        )
                    )
                    await observer.rollback()
                    if waiting:
                        break
                    await asyncio.sleep(0.025)
                else:
                    pytest.fail("the closure never queued behind the scorer's ticket")

            # submit_score: then append to the audit chain. Before the fix the
            # closure already held that lock, so this wait was a deadlock.
            await asyncio.wait_for(
                append_audit_entry(
                    scorer,
                    agent_id=scoring.agent_id,
                    validator_hotkey=_HOTKEY,
                    event=EVENT_SCORE,
                    payload={"bench_version": scoring.bench_version},
                    recorded_at=later,
                ),
                timeout=_NO_WAIT,
            )

        assert await asyncio.wait_for(cleanup, timeout=_NO_WAIT) is None
        await self._assert_released_and_confirmable(
            session,
            agent_id,
            reason="replacement ticket expired before completion",
            at=later,
        )


def _walk_plan_nodes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = [plan]
    for child in plan.get("Plans", ()):
        nodes.extend(_walk_plan_nodes(child))
    return nodes


class TestIdleRetestFastExitAndIndex:
    """Historical terminal retests must never acquire locks or re-scan."""

    async def test_terminal_history_returns_none_without_lock_or_ticket_query(
        self,
        session: AsyncSession,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Terminal ``score_invalidated`` / ``score_retest_released`` rows
        from past dueling rotations must take the unlocked fast-return without
        calling ``try_lock_validator``, querying ``validator_tickets``, or
        re-scanning ``score_audit_log``.
        """
        import ditto.db.queries.score_retests as sr

        completed_agent = uuid4()
        released_agent = uuid4()
        async with session.begin():
            await append_audit_entry(
                session,
                agent_id=completed_agent,
                validator_hotkey=_HOTKEY,
                event=EVENT_SCORE_RETEST_QUEUED,
                payload={
                    "request_id": str(uuid4()),
                    "basis": DUELING_ROTATION_RETEST_BASIS,
                    "bench_version": 16,
                },
                recorded_at=_NOW - timedelta(hours=3),
            )
            await append_audit_entry(
                session,
                agent_id=completed_agent,
                validator_hotkey=_HOTKEY,
                event=EVENT_SCORE_INVALIDATED,
                payload={
                    "request_id": str(uuid4()),
                    "basis": DUELING_ROTATION_RETEST_BASIS,
                    "bench_version": 16,
                },
                recorded_at=_NOW - timedelta(hours=2),
            )
            await append_audit_entry(
                session,
                agent_id=released_agent,
                validator_hotkey=_HOTKEY,
                event=EVENT_SCORE_RETEST_RELEASED,
                payload={
                    "request_id": str(uuid4()),
                    "basis": DUELING_ROTATION_RETEST_BASIS,
                    "bench_version": 16,
                },
                recorded_at=_NOW - timedelta(hours=1),
            )

        lock_spy = AsyncMock(wraps=sr.try_lock_validator)
        probe_spy = AsyncMock(wraps=sr.latest_retest_events_for_validator)
        monkeypatch.setattr(sr, "try_lock_validator", lock_spy)
        monkeypatch.setattr(sr, "latest_retest_events_for_validator", probe_spy)

        executed_sql: list[str] = []

        def _capture_sql(
            _conn: Any,
            _cursor: Any,
            statement: str,
            _parameters: Any,
            _context: Any,
            _executemany: bool,
        ) -> None:
            executed_sql.append(statement)

        sync_engine = session.get_bind()
        event.listen(sync_engine, "before_cursor_execute", _capture_sql)
        try:
            async with session.begin():
                result = await activate_next_score_retest(
                    session,
                    validator_hotkey=_HOTKEY,
                    now=_NOW,
                    supports_version=lambda _version: True,
                    slot_id=_SLOT,
                )
                assert result is None
                rot_result = await activate_next_score_retest(
                    session,
                    validator_hotkey=_HOTKEY,
                    now=_NOW,
                    supports_version=lambda _version: True,
                    slot_id=_SLOT,
                    required_basis=DUELING_ROTATION_RETEST_BASIS,
                    allow_parallel_ordinary=True,
                    allow_parallel_contract_retests=True,
                )
                assert rot_result is None
        finally:
            event.remove(sync_engine, "before_cursor_execute", _capture_sql)

        assert lock_spy.await_count == 0
        assert probe_spy.await_count == 2
        assert not any("validator_tickets" in sql for sql in executed_sql)
        assert not any("pg_try_advisory_xact_lock" in sql for sql in executed_sql)

        # With prefetched_latest supplied, zero DB queries are issued at all.
        async with session.begin():
            prefetched = await latest_retest_events_for_validator(
                session, validator_hotkey=_HOTKEY
            )
            assert set(prefetched) == {completed_agent, released_agent}
            probe_spy.reset_mock()
            executed_sql.clear()
            event.listen(sync_engine, "before_cursor_execute", _capture_sql)
            try:
                assert (
                    await activate_next_score_retest(
                        session,
                        validator_hotkey=_HOTKEY,
                        now=_NOW,
                        supports_version=lambda _version: True,
                        slot_id=_SLOT,
                        prefetched_latest=prefetched,
                    )
                    is None
                )
            finally:
                event.remove(sync_engine, "before_cursor_execute", _capture_sql)
            assert probe_spy.await_count == 0
            assert lock_spy.await_count == 0
            assert executed_sql == []

    async def test_active_queue_skips_third_scan_when_cleanups_make_no_writes(
        self,
        session: AsyncSession,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """When neither cleanup helper mutates, ``activate_next_score_retest``
        must skip its post-cleanup ``latest_retest_events_for_validator`` scan,
        while still running it when a lapsed replacement is settled.
        """
        import ditto.db.queries.score_retests as sr

        queued_agent = uuid4()
        async with session.begin():
            await _seed_contract_retest(
                session,
                agent_id=queued_agent,
                run_id="queued-run",
                event=EVENT_SCORE_RETEST_QUEUED,
                request_id=str(uuid4()),
                name="queued-agent",
            )

        probe_spy = AsyncMock(wraps=sr.latest_retest_events_for_validator)
        monkeypatch.setattr(sr, "latest_retest_events_for_validator", probe_spy)

        async with session.begin():
            promoted = await activate_next_score_retest(
                session,
                validator_hotkey=_HOTKEY,
                now=_NOW,
                supports_version=lambda version: version == 9,
                slot_id=_SLOT,
                required_basis=V9_CONTRACT_RETEST_BASIS,
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
            )
            assert promoted is not None
            assert promoted.agent_id == queued_agent
        # Unlocked probe + locked read only; no 3rd scan after cleanups.
        assert probe_spy.await_count == 2

        # Now expire that replacement ticket and verify a DIFFERENT basis lane
        # still detects the lapse, settles it, and re-reads ``latest`` (3 calls).
        async with session.begin():
            ticket = await session.get(ValidatorTicket, (queued_agent, 9, _HOTKEY))
            assert ticket is not None
            ticket.status = TicketStatus.EXPIRED
            ticket.deadline = _NOW + timedelta(minutes=5)
            ticket.retry_after = _NOW + timedelta(minutes=10)

        probe_spy.reset_mock()
        async with session.begin():
            other_lane = await activate_next_score_retest(
                session,
                validator_hotkey=_HOTKEY,
                now=_NOW + timedelta(minutes=6),
                supports_version=lambda version: version == 9,
                slot_id="slot-1",
                required_basis=OUTAGE_VOID_RETEST_BASIS,
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
            )
            assert other_lane is None
        # Unlocked probe + locked read + post-cleanup refresh because cleanup mutated.
        assert probe_spy.await_count == 3
        async with session.begin():
            restored = await session.get(ValidatorTicket, (queued_agent, 9, _HOTKEY))
            assert restored is not None
            assert restored.status == TicketStatus.SCORED
            latest = await latest_retest_events_for_validator(
                session, validator_hotkey=_HOTKEY
            )
            assert latest[queued_agent].event == EVENT_SCORE_RETEST_RELEASED

    async def test_latest_retest_events_uses_partial_index_without_sort(
        self, session: AsyncSession
    ) -> None:
        """PostgreSQL must satisfy ``latest_retest_events_for_validator`` via
        ``score_audit_log_validator_retest_latest_idx`` with no ``Sort`` node,
        including under ``force_generic_plan`` (asyncpg prepared statements).
        """
        async with session.begin():
            # Seed enough noise rows across multiple validators and non-retest
            # events so the planner has realistic table statistics.
            for idx in range(250):
                await append_audit_entry(
                    session,
                    agent_id=uuid4(),
                    validator_hotkey=f"5OtherVal{idx % 10}",
                    event=EVENT_SCORE,
                    payload={"bench_version": 16},
                    recorded_at=_NOW - timedelta(minutes=idx),
                )
            for idx in range(20):
                agent_id = uuid4()
                await append_audit_entry(
                    session,
                    agent_id=agent_id,
                    validator_hotkey=_HOTKEY,
                    event=EVENT_SCORE_RETEST_QUEUED,
                    payload={"bench_version": 16, "request_id": str(uuid4())},
                    recorded_at=_NOW - timedelta(minutes=idx + 1),
                )
                await append_audit_entry(
                    session,
                    agent_id=agent_id,
                    validator_hotkey=_HOTKEY,
                    event=EVENT_SCORE_INVALIDATED,
                    payload={"bench_version": 16, "request_id": str(uuid4())},
                    recorded_at=_NOW - timedelta(minutes=idx),
                )

        async with session.begin():
            await session.execute(text("ANALYZE score_audit_log"))
            stmt = (
                select(ScoreAuditEntry)
                .where(
                    ScoreAuditEntry.validator_hotkey == _HOTKEY,
                    score_retest_event_filter(),
                )
                .distinct(ScoreAuditEntry.agent_id)
                .order_by(ScoreAuditEntry.agent_id, ScoreAuditEntry.seq.desc())
            )
            compiled = stmt.compile(
                dialect=session.get_bind().dialect,
                compile_kwargs={"literal_binds": True},
            )
            # Check custom plan with ANALYZE: Postgres selects our partial index
            # (never a Seq Scan).
            plan_rows = (
                await session.execute(
                    text(f"EXPLAIN (ANALYZE, FORMAT JSON) {compiled}")
                )
            ).scalar_one()
            nodes = _walk_plan_nodes(plan_rows[0]["Plan"])
            index_names = {node.get("Index Name") for node in nodes}
            node_types = {node.get("Node Type") for node in nodes}
            assert "score_audit_log_validator_retest_latest_idx" in index_names, nodes
            assert "Seq Scan" not in node_types, nodes

            # On tiny test tables Postgres can prefer Bitmap Index Scan +
            # in-memory Sort or Seq Scan over Index Scan; disable those to prove
            # the index's (validator_hotkey, agent_id, seq DESC) key order
            # directly satisfies DISTINCT ON (agent_id) ORDER BY agent_id,
            # seq DESC with zero Sort node.
            await session.execute(text("SET LOCAL enable_seqscan = off"))
            await session.execute(text("SET LOCAL enable_bitmapscan = off"))
            ordered_plan = (
                await session.execute(
                    text(f"EXPLAIN (ANALYZE, FORMAT JSON) {compiled}")
                )
            ).scalar_one()
            ordered_nodes = _walk_plan_nodes(ordered_plan[0]["Plan"])
            ordered_indexes = {node.get("Index Name") for node in ordered_nodes}
            ordered_types = {node.get("Node Type") for node in ordered_nodes}
            assert "score_audit_log_validator_retest_latest_idx" in ordered_indexes, (
                ordered_nodes
            )
            assert "Index Scan" in ordered_types, ordered_nodes
            assert "Sort" not in ordered_types, ordered_nodes

            # Also verify asyncpg's generic prepared-statement plan uses the
            # same partial index without falling back to a Seq Scan or Sort.
            await session.execute(
                text("SET LOCAL plan_cache_mode = force_generic_plan")
            )
            await session.execute(
                text(
                    "PREPARE probe_latest_retest (text) AS "
                    "SELECT DISTINCT ON (agent_id) * "
                    "FROM score_audit_log "
                    "WHERE validator_hotkey = $1 "
                    "AND event IN ("
                    "'score_retest_queued', "
                    "'score_retest_requested', "
                    "'score_invalidated', "
                    "'score_retest_released'"
                    ") "
                    "ORDER BY agent_id, seq DESC"
                )
            )
            try:
                generic_plan = (
                    await session.execute(
                        text(
                            f"EXPLAIN (FORMAT JSON) "
                            f"EXECUTE probe_latest_retest('{_HOTKEY}')"
                        )
                    )
                ).scalar_one()
            finally:
                await session.execute(text("DEALLOCATE probe_latest_retest"))
            generic_nodes = _walk_plan_nodes(generic_plan[0]["Plan"])
            generic_indexes = {node.get("Index Name") for node in generic_nodes}
            generic_types = {node.get("Node Type") for node in generic_nodes}
            assert "score_audit_log_validator_retest_latest_idx" in generic_indexes, (
                generic_nodes
            )
            assert "Index Scan" in generic_types, generic_nodes
            assert "Sort" not in generic_types, generic_nodes


async def _seed_stranded_replacement(
    session: AsyncSession,
    *,
    slot_id: str,
    first_reported_at: datetime | None = None,
    bench_version: int = 16,
    with_grant: bool = False,
    basis: str | None = None,
) -> tuple[UUID, ValidatorTicket]:
    agent_id = uuid4()
    deadline = _NOW + timedelta(minutes=90)
    payload: dict[str, Any] = {
        "request_id": str(uuid4()),
        "actor": "operator",
        "reason": "infra replacement",
        "bench_version": bench_version,
        "run_id": "run-orig",
        "replacement_deadline": deadline.isoformat(),
    }
    if basis is not None:
        payload["basis"] = basis
    async with session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=f"miner-{agent_id}",
                name="logan-v44",
                sha256="cd" * 32,
                status=AgentStatus.SCORED,
                screening_policy_version=SCREENING_POLICY_VERSION,
                created_at=_NOW - timedelta(days=1),
            )
        )
        ticket = ValidatorTicket(
            agent_id=agent_id,
            validator_hotkey=_HOTKEY,
            bench_version=bench_version,
            slot_id=slot_id,
            status=TicketStatus.ISSUED,
            purpose=TicketPurpose.CANONICAL_QUORUM,
            purpose_revision=2,
            issued_at=_NOW - timedelta(minutes=30),
            deadline=deadline,
            attempt_count=2,
            manual_retry_grants=0,
            infra_retry_grants=0,
            first_reported_at=first_reported_at,
        )
        session.add(ticket)
        await append_audit_entry(
            session,
            agent_id=agent_id,
            validator_hotkey=_HOTKEY,
            event=EVENT_SCORE_RETEST_REQUESTED,
            payload=payload,
            recorded_at=_NOW - timedelta(minutes=30),
        )
        if with_grant:
            session.add(
                InferenceGrant(
                    grant_id=uuid4(),
                    agent_id=agent_id,
                    bench_version=bench_version,
                    validator_hotkey=_HOTKEY,
                    slot_id=slot_id,
                    ticket_deadline=deadline,
                    expires_at=deadline,
                    status="active",
                    generation=0,
                    allowed_models=["qwen/qwen3-32b"],
                    request_budget=100,
                    token_budget=100_000,
                    request_count=0,
                    prompt_tokens=0,
                    completion_tokens=0,
                    usage_accounting_version=1,
                    embedding_model="test-embed",
                    embedding_profile="test-embed-v1",
                    embedding_provider="test",
                    embedding_dimensions=768,
                    embedding_request_budget=1000,
                    embedding_token_budget=1_000_000,
                )
            )
    return agent_id, ticket


class TestStrandedScoreRetestAdoption:
    def test_slot_can_adopt_retest_rules(self) -> None:
        non_reserved = ("slot-0", "slot-1")
        funded = ("slot-0", "slot-1", "slot-2")
        # Ticket on reserved slot-2 can be adopted by non-reserved slot-0/slot-1.
        assert slot_can_adopt_retest(
            polling_slot_id="slot-0",
            ticket_slot_id="slot-2",
            eligible_non_reserved_slots=non_reserved,
            funded_slots=funded,
        )
        # Ticket already on eligible slot-0 cannot be stolen by sibling slot-1.
        assert not slot_can_adopt_retest(
            polling_slot_id="slot-1",
            ticket_slot_id="slot-0",
            eligible_non_reserved_slots=non_reserved,
            funded_slots=funded,
        )
        # Unusable slot-5 can be rescued by non-reserved slot-0 or funded slot-2.
        assert slot_can_adopt_retest(
            polling_slot_id="slot-0",
            ticket_slot_id="slot-5",
            eligible_non_reserved_slots=non_reserved,
            funded_slots=funded,
        )
        assert slot_can_adopt_retest(
            polling_slot_id="slot-2",
            ticket_slot_id="slot-5",
            eligible_non_reserved_slots=non_reserved,
            funded_slots=funded,
        )
        # Reserved slot-2 cannot adopt a ticket already sitting on slot-2.
        assert not slot_can_adopt_retest(
            polling_slot_id="slot-2",
            ticket_slot_id="slot-2",
            eligible_non_reserved_slots=non_reserved,
            funded_slots=funded,
        )

    async def test_adopts_from_reserved_slot_and_prevents_sibling_steal(
        self,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        async with session_maker() as session:
            agent_id, _ = await _seed_stranded_replacement(session, slot_id="slot-2")

            async with session.begin():
                adopted = await adopt_stranded_score_retest(
                    session,
                    validator_hotkey=_HOTKEY,
                    now=_NOW,
                    supports_version=lambda v: v == 16,
                    slot_id="slot-0",
                    eligible_non_reserved_slots=("slot-0", "slot-1"),
                    funded_slots=("slot-0", "slot-1", "slot-2"),
                )
            assert adopted is not None
            assert adopted.agent_id == agent_id
            assert adopted.slot_id == "slot-0"

            # Once rebound onto eligible slot-0, sibling slot-1 must never steal it.
            async with session.begin():
                stolen = await adopt_stranded_score_retest(
                    session,
                    validator_hotkey=_HOTKEY,
                    now=_NOW,
                    supports_version=lambda v: v == 16,
                    slot_id="slot-1",
                    eligible_non_reserved_slots=("slot-0", "slot-1"),
                    funded_slots=("slot-0", "slot-1", "slot-2"),
                )
            assert stolen is None

    async def test_never_adopts_started_granted_or_heartbeat_active_ticket(
        self,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        async with session_maker() as session:
            started_id, _ = await _seed_stranded_replacement(
                session,
                slot_id="slot-2",
                first_reported_at=_NOW - timedelta(minutes=5),
            )
            granted_id, _ = await _seed_stranded_replacement(
                session,
                slot_id="slot-5",
                with_grant=True,
            )
            active_id, _ = await _seed_stranded_replacement(
                session,
                slot_id="slot-6",
            )
            assert len({started_id, granted_id, active_id}) == 3

            async with session.begin():
                result = await adopt_stranded_score_retest(
                    session,
                    validator_hotkey=_HOTKEY,
                    now=_NOW,
                    supports_version=lambda v: v == 16,
                    slot_id="slot-0",
                    eligible_non_reserved_slots=("slot-0", "slot-1"),
                    funded_slots=("slot-0", "slot-1", "slot-2"),
                    active_slots=("slot-6",),
                )
            assert result is None

    async def test_never_adopts_into_slot_occupied_by_confirmation_bundle(
        self,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        async with session_maker() as session:
            await _seed_stranded_replacement(session, slot_id="slot-2")
            bundle_id = uuid4()
            async with session.begin():
                revision = ConfirmationBundleSettingsRevision(
                    parent_revision=0,
                    scope="*",
                    settings={},
                    checksum="a" * 64,
                    reason="test confirmation slot collision",
                    actor="pytest@example.com",
                )
                session.add(revision)
                await session.flush()
                session.add(
                    ConfirmationBundle(
                        bundle_id=bundle_id,
                        artifact_sha256="ef" * 32,
                        bench_version=16,
                        profile_revision="longmemeval-s-native-memory-tools-v2",
                        profile_checksum="b" * 64,
                        settings_revision=revision.revision,
                        settings_checksum=revision.checksum,
                        state="leased",
                    )
                )
                await session.flush()
                session.add(
                    ConfirmationBundleTicket(
                        ticket_id=uuid4(),
                        bundle_id=bundle_id,
                        validator_hotkey=_HOTKEY,
                        slot_id="slot-0",
                        status="issued",
                        attempt=1,
                        issued_at=_NOW - timedelta(minutes=5),
                        deadline=_NOW + timedelta(minutes=60),
                    )
                )

            async with session.begin():
                blocked = await adopt_stranded_score_retest(
                    session,
                    validator_hotkey=_HOTKEY,
                    now=_NOW,
                    supports_version=lambda v: v == 16,
                    slot_id="slot-0",
                    eligible_non_reserved_slots=("slot-0", "slot-1"),
                    funded_slots=("slot-0", "slot-1", "slot-2"),
                )
            assert blocked is None

            async with session.begin():
                adopted = await activate_next_score_retest(
                    session,
                    validator_hotkey=_HOTKEY,
                    now=_NOW,
                    supports_version=lambda v: v == 16,
                    slot_id="slot-1",
                    eligible_non_reserved_slots=("slot-0", "slot-1"),
                    funded_slots=("slot-0", "slot-1", "slot-2"),
                )
            assert adopted is not None
            assert adopted.slot_id == "slot-1"

    async def test_excluded_bases_blocks_stranded_rotation_adoption_and_skips_lock(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import ditto.db.queries.score_retests as sr

        lock_spy = AsyncMock(wraps=sr.try_lock_validator)
        monkeypatch.setattr(sr, "try_lock_validator", lock_spy)

        async with session_maker() as session:
            rotation_id, _ = await _seed_stranded_replacement(
                session,
                slot_id="slot-2",
                basis=DUELING_ROTATION_RETEST_BASIS,
            )

            async with session.begin():
                blocked = await adopt_stranded_score_retest(
                    session,
                    validator_hotkey=_HOTKEY,
                    now=_NOW,
                    supports_version=lambda v: v == 16,
                    slot_id="slot-0",
                    eligible_non_reserved_slots=("slot-0", "slot-1"),
                    funded_slots=("slot-0", "slot-1", "slot-2"),
                    excluded_bases=(DUELING_ROTATION_RETEST_BASIS,),
                )
            assert blocked is None
            assert lock_spy.await_count == 0

            # Operator retest is still adopted even while rotation is excluded.
            operator_id, _ = await _seed_stranded_replacement(
                session,
                slot_id="slot-5",
                basis="statistical_outlier",
            )
            async with session.begin():
                adopted = await adopt_stranded_score_retest(
                    session,
                    validator_hotkey=_HOTKEY,
                    now=_NOW,
                    supports_version=lambda v: v == 16,
                    slot_id="slot-0",
                    eligible_non_reserved_slots=("slot-0", "slot-1"),
                    funded_slots=("slot-0", "slot-1", "slot-2"),
                    excluded_bases=(DUELING_ROTATION_RETEST_BASIS,),
                )
            assert adopted is not None
            assert adopted.agent_id == operator_id
            assert adopted.agent_id != rotation_id

    async def test_excluded_bases_skips_queued_rotation_and_allows_operator(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import ditto.db.queries.score_retests as sr

        lock_spy = AsyncMock(wraps=sr.try_lock_validator)
        monkeypatch.setattr(sr, "try_lock_validator", lock_spy)

        async with session_maker() as session:
            rotation_agents = [uuid4(), uuid4(), uuid4()]
            async with session.begin():
                for idx, (aid, source) in enumerate(
                    zip(
                        rotation_agents,
                        ("board", "off_board", "stale_quorum"),
                        strict=True,
                    )
                ):
                    session.add(
                        Agent(
                            agent_id=aid,
                            miner_hotkey=f"miner-rot-{idx}",
                            name=f"rot-{source}",
                            sha256=f"{idx + 10:02x}" * 32,
                            status=AgentStatus.SCORED,
                            screening_policy_version=SCREENING_POLICY_VERSION,
                            created_at=_NOW - timedelta(days=1),
                        )
                    )
                    session.add(
                        ValidatorTicket(
                            agent_id=aid,
                            validator_hotkey=_HOTKEY,
                            bench_version=16,
                            slot_id="slot-0",
                            status=TicketStatus.SCORED,
                            purpose=TicketPurpose.CANONICAL_QUORUM,
                            purpose_revision=1,
                            issued_at=_NOW - timedelta(hours=3),
                            deadline=_NOW - timedelta(hours=2),
                            attempt_count=1,
                            manual_retry_grants=0,
                            infra_retry_grants=0,
                        )
                    )
                    session.add(
                        Score(
                            agent_id=aid,
                            validator_hotkey=_HOTKEY,
                            bench_version=16,
                            run_id=f"run-rot-{idx}",
                            composite=0.75,
                            memory_mean=0.75,
                            tool_mean=0.75,
                            median_ms=100,
                            n=100,
                            seed=100 + idx,
                            signature="0x" + "00" * 64,
                            generated_at=_NOW - timedelta(hours=2),
                        )
                    )
                    await append_audit_entry(
                        session,
                        agent_id=aid,
                        validator_hotkey=_HOTKEY,
                        event=EVENT_SCORE_RETEST_QUEUED,
                        payload={
                            "request_id": str(uuid4()),
                            "basis": DUELING_ROTATION_RETEST_BASIS,
                            "catch_up": True,
                            "catch_up_source": source,
                            "bench_version": 16,
                            "run_id": f"run-rot-{idx}",
                        },
                        recorded_at=_NOW - timedelta(minutes=10 - idx),
                    )

            async with session.begin():
                latest = await latest_retest_events_for_validator(
                    session, validator_hotkey=_HOTKEY
                )
                assert not sr.retest_probe_may_enter_lock(
                    latest,
                    required_basis=None,
                    excluded_bases=(DUELING_ROTATION_RETEST_BASIS,),
                )
                promoted = await activate_next_score_retest(
                    session,
                    validator_hotkey=_HOTKEY,
                    now=_NOW,
                    supports_version=lambda v: v == 16,
                    slot_id="slot-0",
                    excluded_bases=(DUELING_ROTATION_RETEST_BASIS,),
                    prefetched_latest=latest,
                )
            assert promoted is None
            assert lock_spy.await_count == 0

            # Add an operator retest: with rotation excluded, operator retest promotes
            # instead of being shadowed by priority-0 rotation entries.
            operator_agent = uuid4()
            async with session.begin():
                session.add(
                    Agent(
                        agent_id=operator_agent,
                        miner_hotkey="miner-op-1",
                        name="op-agent",
                        sha256="ee" * 32,
                        status=AgentStatus.SCORED,
                        screening_policy_version=SCREENING_POLICY_VERSION,
                        created_at=_NOW - timedelta(days=1),
                    )
                )
                session.add(
                    ValidatorTicket(
                        agent_id=operator_agent,
                        validator_hotkey=_HOTKEY,
                        bench_version=16,
                        slot_id="slot-0",
                        status=TicketStatus.SCORED,
                        purpose=TicketPurpose.CANONICAL_QUORUM,
                        purpose_revision=1,
                        issued_at=_NOW - timedelta(hours=3),
                        deadline=_NOW - timedelta(hours=2),
                        attempt_count=1,
                        manual_retry_grants=0,
                        infra_retry_grants=0,
                    )
                )
                session.add(
                    Score(
                        agent_id=operator_agent,
                        validator_hotkey=_HOTKEY,
                        bench_version=16,
                        run_id="run-op-1",
                        composite=0.72,
                        memory_mean=0.72,
                        tool_mean=0.72,
                        median_ms=100,
                        n=100,
                        seed=555,
                        signature="0x" + "00" * 64,
                        generated_at=_NOW - timedelta(hours=2),
                    )
                )
                await append_audit_entry(
                    session,
                    agent_id=operator_agent,
                    validator_hotkey=_HOTKEY,
                    event=EVENT_SCORE_RETEST_QUEUED,
                    payload={
                        "request_id": str(uuid4()),
                        "basis": "statistical_outlier",
                        "bench_version": 16,
                        "run_id": "run-op-1",
                    },
                    recorded_at=_NOW - timedelta(minutes=1),
                )

            async with session.begin():
                promoted = await activate_next_score_retest(
                    session,
                    validator_hotkey=_HOTKEY,
                    now=_NOW,
                    supports_version=lambda v: v == 16,
                    slot_id="slot-0",
                    excluded_bases=(DUELING_ROTATION_RETEST_BASIS,),
                )
            assert promoted is not None
            assert promoted.agent_id == operator_agent
            assert lock_spy.await_count == 1
