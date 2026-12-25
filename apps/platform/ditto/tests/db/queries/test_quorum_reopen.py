"""Which below-quorum ``scored`` agents may return to the validator queue."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.popi import (
    PopiMode,
    PopiSettingsUpdate,
    PopiSettingsValues,
    popi_settings_confirmation,
)
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_server import popi as popi_lane
from ditto.api_server.terminal_failure_sweep import TerminalFailureSweeper
from ditto.db.models import (
    Agent,
    BenchmarkRollout,
    ScoreAuditEntry,
    ValidatorQueueWithdrawal,
)
from ditto.db.queries.audit import (
    EVENT_FINALIZED,
    EVENT_QUORUM_REOPENED,
    append_audit_entry,
    list_audit_entries,
    verify_audit_chain,
)
from ditto.db.queries.quorum_reopen import (
    reopen_below_quorum_agents,
    sweep_below_quorum_agents,
)
from ditto.db.queries.scores import list_scores_for_agent, upsert_score

_VERSION = 8
_PRIOR = 7
_NOW = datetime.now(UTC)


@pytest.fixture(autouse=True)
async def _era(session_maker: async_sessionmaker[AsyncSession]) -> None:
    when = _NOW - timedelta(days=2)
    async with session_maker() as session, session.begin():
        session.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=_PRIOR,
                desired_version=_VERSION,
                status="activated",
                cohort_size=5,
                created_at=when,
                activated_at=when,
            )
        )


async def _seed(
    maker: async_sessionmaker[AsyncSession],
    *,
    status: AgentStatus = AgentStatus.SCORED,
    scores: int = 1,
    version: int = _VERSION,
    finalized: tuple[tuple[int, int], ...] = ((1, 1),),
    age: timedelta = timedelta(hours=1),
) -> UUID:
    """One agent; ``finalized`` lists its (quorum, score_count) audit entries."""
    agent_id = uuid4()
    async with maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=f"5Miner-{agent_id.hex[:8]}",
                name=f"agent-{agent_id.hex[:8]}",
                version=1,
                sha256=agent_id.hex * 2,
                status=status,
                screening_policy_version=SCREENING_POLICY_VERSION,
                created_at=_NOW - age,
            )
        )
        await session.flush()
        for index in range(scores):
            await upsert_score(
                session,
                agent_id=agent_id,
                validator_hotkey=f"5Validator-{index}",
                bench_version=version,
                run_id=f"run-{index}",
                seed=index,
                composite=0.8,
                tool_mean=0.8,
                memory_mean=0.8,
                median_ms=100,
                n=114,
                generated_at=_NOW,
            )
        for quorum, score_count in finalized:
            await append_audit_entry(
                session,
                agent_id=agent_id,
                validator_hotkey=None,
                event=EVENT_FINALIZED,
                payload={
                    "bench_version": version,
                    "quorum": quorum,
                    "score_count": score_count,
                },
                recorded_at=_NOW,
            )
    return agent_id


async def _status(maker: async_sessionmaker[AsyncSession], agent_id: UUID) -> str:
    async with maker() as session:
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        return agent.status


async def test_stranded_agent_reopens_once_and_keeps_its_score(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    agent_id = await _seed(session_maker)

    assert await sweep_below_quorum_agents(session_maker, now=_NOW) == 1
    assert await sweep_below_quorum_agents(session_maker, now=_NOW) == 0

    assert await _status(session_maker, agent_id) == AgentStatus.EVALUATING
    async with session_maker() as session:
        scores = await list_scores_for_agent(
            session, agent_id=agent_id, bench_version=_VERSION
        )
        assert [score.run_id for score in scores] == ["run-0"]
        entries = await list_audit_entries(session)
        assert verify_audit_chain(entries)
        assert [entry.event for entry in entries] == [
            EVENT_FINALIZED,
            EVENT_QUORUM_REOPENED,
        ]


@pytest.mark.parametrize(
    "status",
    [status for status in AgentStatus if status != AgentStatus.SCORED],
)
async def test_other_statuses_are_never_touched(
    session_maker: async_sessionmaker[AsyncSession], status: AgentStatus
) -> None:
    """Includes ath_pending_review, quarantined, rejected, banned and live."""
    agent_id = await _seed(session_maker, status=status)
    assert await sweep_below_quorum_agents(session_maker, now=_NOW) == 0
    assert await _status(session_maker, agent_id) == status


@pytest.mark.parametrize(
    "seed",
    [
        pytest.param({"version": _PRIOR}, id="prior-bench"),
        pytest.param({"scores": 3, "finalized": ((3, 3),)}, id="full-quorum"),
        pytest.param({"finalized": ((3, 3),)}, id="score-voided-after-full-quorum"),
        pytest.param(
            {"scores": 2, "finalized": ((1, 1), (3, 3))},
            id="score-voided-after-reopen",
        ),
        pytest.param({"finalized": ()}, id="no-finalization-at-this-version"),
        pytest.param({"scores": 0}, id="no-active-score"),
        pytest.param({"age": timedelta(days=9)}, id="not-admitted-to-this-era"),
    ],
)
async def test_other_scored_agents_are_not_reopened(
    session_maker: async_sessionmaker[AsyncSession], seed: dict
) -> None:
    agent_id = await _seed(session_maker, **seed)
    assert await sweep_below_quorum_agents(session_maker, now=_NOW) == 0
    assert await _status(session_maker, agent_id) == AgentStatus.SCORED


async def test_withdrawn_agent_is_not_reopened(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    agent_id = await _seed(session_maker)
    async with session_maker() as session, session.begin():
        session.add(
            ValidatorQueueWithdrawal(
                withdrawal_id=uuid4(),
                agent_id=agent_id,
                bench_version=_VERSION,
                actor="ops@test",
                reason="miner asked for removal",
                expected_snapshot="a" * 64,
                score_count=1,
                ticket_snapshot=[],
                created_at=_NOW,
            )
        )
    assert await sweep_below_quorum_agents(session_maker, now=_NOW) == 0
    assert await _status(session_maker, agent_id) == AgentStatus.SCORED


async def _apply(
    maker: async_sessionmaker[AsyncSession],
    *,
    version: int,
    mode: PopiMode,
    quorum: int,
) -> None:
    async with maker() as session, session.begin():
        await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=version,
                settings=PopiSettingsValues(mode=mode, agent_stage1_quorum=quorum),
                reason="Change the Stage-1 quorum",
                actor="ops@test",
                confirmation=popi_settings_confirmation(mode),
            ),
            now=_NOW,
        )


async def test_only_a_raised_quorum_reopens(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Raising inside enforce counts too, and only below the new quorum."""
    await _apply(session_maker, version=0, mode="enforce", quorum=1)
    one = await _seed(session_maker)
    two = await _seed(session_maker, scores=2, finalized=((1, 2),))

    # Nothing is stranded while one score is the quorum in force.
    assert await sweep_below_quorum_agents(session_maker, now=_NOW) == 0
    await _apply(session_maker, version=1, mode="enforce", quorum=1)
    assert await _status(session_maker, one) == AgentStatus.SCORED

    await _apply(session_maker, version=2, mode="enforce", quorum=2)
    assert await _status(session_maker, one) == AgentStatus.EVALUATING
    assert await _status(session_maker, two) == AgentStatus.SCORED

    await _apply(session_maker, version=3, mode="hybrid", quorum=2)
    assert await _status(session_maker, two) == AgentStatus.EVALUATING


async def test_locked_agent_is_left_for_the_next_sweep(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A settings write must not wait behind a score submission's agent lock."""
    agent_id = await _seed(session_maker)
    async with session_maker() as holder, holder.begin():
        await holder.scalar(
            select(Agent).where(Agent.agent_id == agent_id).with_for_update()
        )
        async with session_maker() as session, session.begin():
            assert (
                await reopen_below_quorum_agents(session, required_quorum=3, now=_NOW)
                == []
            )
    assert await sweep_below_quorum_agents(session_maker, now=_NOW) == 1


async def test_background_loop_recovers_stranded_agents(
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first tick after boot is enough, even if the other sweep fails."""
    agent_id = await _seed(session_maker)
    sweeper = TerminalFailureSweeper(session_maker=session_maker)

    async def _fail() -> int:
        sweeper._stop.set()
        raise RuntimeError("terminal sweep down")

    monkeypatch.setattr(sweeper, "sweep", _fail)
    await sweeper._run()

    assert await _status(session_maker, agent_id) == AgentStatus.EVALUATING
    async with session_maker() as session:
        assert await session.scalar(
            select(ScoreAuditEntry.seq).where(
                ScoreAuditEntry.event == EVENT_QUORUM_REOPENED
            )
        )
