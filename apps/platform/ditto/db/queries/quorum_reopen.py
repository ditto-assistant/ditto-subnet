"""Return agents finalized below the current score quorum to the validator queue.

PoPI ``enforce`` may lower the Stage-1 quorum to one score, so an agent can
move ``evaluating -> scored`` at 1/3. Every other mode needs the full quorum,
and the allocator only leases ``evaluating`` work. After ``enforce -> hybrid``
such an agent is therefore below the leaderboard and council quorum, and no
validator can ever be handed its missing tickets.

:func:`reopen_below_quorum_agents` moves exactly those rows back to
``evaluating``. Their scores and tickets stay, so only the missing validators
are leased, and the normal finalization path runs again at the full quorum:
the copy gate, the median, the ``agent_finalized`` audit entry.

**Selection is by finalization evidence, not by a bare score count.** A
``scored`` agent below the active-version quorum is often healthy or somebody
else's to fix: a rollout member finalized in an earlier era, a score an
operator voided, a Cathedral replicate set that shares one score row. Only an
``agent_finalized`` audit entry for the *active* version that recorded a lower
quorum, with no later full-quorum one, proves this module's case.

Idempotent and safe to run from several replicas: candidates are re-read under
the audit-chain lock and locked with ``SKIP LOCKED``.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.db.models import Agent, Score, ScoreAuditEntry
from ditto.db.queries.audit import (
    EVENT_FINALIZED,
    EVENT_QUORUM_REOPENED,
    append_audit_entry,
    lock_audit_chain,
)
from ditto.db.queries.benchmark_admission import (
    admission_rollout_for_active_version,
    benchmark_admission_predicate,
    validator_queue_admission_predicate,
)
from ditto.db.queries.benchmark_rollout import active_bench_version
from ditto.db.queries.retirement import retirement_admission_predicate

logger = logging.getLogger(__name__)

REOPEN_BATCH_LIMIT = 200
"""Agents reopened per call; the periodic sweep picks up any remainder."""


def _finalized_at_version(
    bench_version: int, condition: ColumnElement[bool]
) -> ColumnElement[bool]:
    return (
        select(ScoreAuditEntry.seq)
        .where(
            ScoreAuditEntry.agent_id == Agent.agent_id,
            ScoreAuditEntry.event == EVENT_FINALIZED,
            ScoreAuditEntry.payload["bench_version"].as_integer() == bench_version,
            condition,
        )
        .correlate(Agent)
        .exists()
    )


async def _candidate_predicates(
    session: AsyncSession, *, bench_version: int, required_quorum: int
) -> list[ColumnElement[bool]]:
    score_count = (
        select(func.count(Score.validator_hotkey))
        .where(
            Score.agent_id == Agent.agent_id,
            Score.bench_version == bench_version,
        )
        .correlate(Agent)
        .scalar_subquery()
    )
    predicates = [
        # Held, quarantined, rejected, banned and live agents all fail here.
        Agent.status == AgentStatus.SCORED,
        _finalized_at_version(
            bench_version,
            ScoreAuditEntry.payload["quorum"].as_integer() < required_quorum,
        ),
        ~_finalized_at_version(
            bench_version,
            ScoreAuditEntry.payload["score_count"].as_integer() >= required_quorum,
        ),
        score_count > 0,
        score_count < required_quorum,
        # Never reopen what the allocator would refuse to lease anyway. A
        # pruned screened image is not a refusal: the screener rebuilds it for
        # an ``evaluating`` agent.
        validator_queue_admission_predicate(bench_version=bench_version),
        retirement_admission_predicate(bench_version=bench_version),
    ]
    rollout = await admission_rollout_for_active_version(
        session, bench_version=bench_version
    )
    if rollout is not None:
        predicates.append(
            benchmark_admission_predicate(rollout=rollout, bench_version=bench_version)
        )
    return predicates


async def reopen_below_quorum_agents(
    session: AsyncSession,
    *,
    required_quorum: int,
    now: datetime,
    limit: int = REOPEN_BATCH_LIMIT,
) -> list[UUID]:
    """Move active-version agents finalized below ``required_quorum`` back.

    Runs in the caller's transaction and returns the reopened agent ids. A
    below-quorum agent holds no ranked place, so no rollout authority has to be
    sealed before it leaves ``scored``.
    """
    if required_quorum <= 1:
        return []
    bench_version = await active_bench_version(session)
    predicates = await _candidate_predicates(
        session, bench_version=bench_version, required_quorum=required_quorum
    )
    # Unlocked probe: the usual empty pass must not queue behind, or hold up,
    # score submissions on the audit-chain lock.
    if await session.scalar(select(Agent.agent_id).where(*predicates).limit(1)) is None:
        return []
    # Chain lock before agent rows. Score submission takes them the other way
    # round, which cannot deadlock because SKIP LOCKED never waits for a row.
    await lock_audit_chain(session)
    agents = list(
        await session.scalars(
            select(Agent)
            .where(*predicates)
            .order_by(Agent.created_at.asc(), Agent.agent_id.asc())
            .limit(limit)
            .with_for_update(of=Agent, skip_locked=True)
            .execution_options(populate_existing=True)
        )
    )
    for agent in agents:
        score_count = await session.scalar(
            select(func.count(Score.validator_hotkey)).where(
                Score.agent_id == agent.agent_id,
                Score.bench_version == bench_version,
            )
        )
        agent.status = AgentStatus.EVALUATING
        await append_audit_entry(
            session,
            agent_id=agent.agent_id,
            validator_hotkey=None,
            event=EVENT_QUORUM_REOPENED,
            payload={
                "miner_hotkey": agent.miner_hotkey,
                "bench_version": bench_version,
                "quorum": required_quorum,
                "score_count": int(score_count or 0),
                "status": AgentStatus.EVALUATING.value,
            },
            recorded_at=now,
        )
    if agents:
        await session.flush()
        logger.warning(
            "reopened %d agent(s) finalized below the %d-score quorum on v%d: %s",
            len(agents),
            required_quorum,
            bench_version,
            ", ".join(str(agent.agent_id) for agent in agents),
        )
    return [agent.agent_id for agent in agents]


async def sweep_below_quorum_agents(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    now: datetime | None = None,
) -> int:
    """Reopen every stranded agent under the quorum in force right now.

    Covers what the settings write cannot: agents stranded before it reopened
    anything, a score that finalized at the old quorum while the settings
    changed, rows it skipped as locked, and an operator clear that restores
    ``scored`` below the quorum.
    """
    from ditto.api_server import popi as popi_lane

    async with session_maker() as session, session.begin():
        settings, _ = await popi_lane.load_settings(session)
        reopened = await reopen_below_quorum_agents(
            session,
            required_quorum=popi_lane.effective_agent_stage1_quorum(settings),
            now=now or datetime.now(UTC),
        )
    return len(reopened)
