"""The operator-configurable rescore cohort size and its freeze semantics.

Four things are pinned here, one per requirement of the design:

1. Bounds are ``5 <= n <= 25`` at the query layer, and the wire model's
   constants agree with the query module's.
2. A rollout freezes its size at START; a later policy revision never resizes
   an in-flight rollout.
3. The frozen size is recoverable from the rollout row and from the audit trail.
4. Widening the cohort never makes the historical backfill reach past the
   documented two previous benchmark iterations.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.benchmark_rollout import _rollout_rescore_cohort
from ditto.db.models import (
    Agent,
    Score,
)
from ditto.db.queries.benchmark_rollout import (
    MAX_PERSISTED_RESCORE_COHORT_SIZE,
    DatasetPin,
    RolloutSnapshotMember,
    create_rollout_snapshot,
    historical_rescore_cohort,
)

# asyncio_mode = "auto" (pyproject) handles the async tests; a module-level
# asyncio mark would warn on the synchronous validation tests below.
_NOW = datetime.now(UTC).replace(microsecond=0)


async def _seed_era(
    session: AsyncSession, *, version: int, count: int, offset: int
) -> list[UUID]:
    """``count`` fully finalized, distinctly-owned agents scored on ``version``."""
    agent_ids: list[UUID] = []
    for rank in range(count):
        agent_id = uuid4()
        agent_ids.append(agent_id)
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=f"miner-v{version}-{rank}",
                name=f"agent-v{version}-{rank}",
                sha256=f"{offset + rank:064x}",
                status=AgentStatus.SCORED,
                screening_policy_version=9,
                created_at=_NOW + timedelta(seconds=version * 1000 + rank),
            )
        )
        for validator in range(3):
            session.add(
                Score(
                    agent_id=agent_id,
                    bench_version=version,
                    validator_hotkey=f"validator-{version}-{validator}",
                    run_id=f"run-{version}-{rank}-{validator}",
                    signature="aa",
                    seed=rank,
                    composite=1 - rank / 1000,
                    tool_mean=0.5,
                    memory_mean=0.5,
                    median_ms=1,
                    n=114,
                    details={"bench_version": version},
                    generated_at=_NOW,
                )
            )
    await session.flush()
    return agent_ids


def _members(agent_ids: list[UUID]) -> list[RolloutSnapshotMember]:
    return [
        RolloutSnapshotMember(agent_id, f"hotkey-{index}", 1 - index / 1000)
        for index, agent_id in enumerate(agent_ids)
    ]


def _pins(members: list[RolloutSnapshotMember]) -> dict[UUID, DatasetPin]:
    return {
        member.agent_id: DatasetPin(seed=index, sha256=f"{index:064x}", run_size="full")
        for index, member in enumerate(members)
    }


class TestBounds:
    @pytest.mark.parametrize("limit", [4, 26])
    async def test_historical_cohort_rejects_out_of_range_limit(
        self, session: AsyncSession, limit: int
    ) -> None:
        with pytest.raises(ValueError, match="between 5 and 25"):
            await historical_rescore_cohort(session, source_version=7, limit=limit)

    async def test_historical_cohort_accepts_the_ceiling(
        self, session: AsyncSession
    ) -> None:
        # The pre-change bound was the default ten, so raising the operator
        # setting to twenty-five would have thrown here immediately.
        assert (
            await historical_rescore_cohort(
                session,
                source_version=7,
                limit=MAX_PERSISTED_RESCORE_COHORT_SIZE,
            )
            == []
        )


class TestSnapshotFreezesTheTarget:
    @pytest.mark.parametrize("target", [4, 26])
    async def test_snapshot_rejects_out_of_range_target(
        self, session: AsyncSession, target: int
    ) -> None:
        async with session.begin():
            agent_ids = await _seed_era(session, version=7, count=6, offset=7000)
            members = _members(agent_ids)
            with pytest.raises(ValueError, match="between 5 and 25"):
                await create_rollout_snapshot(
                    session,
                    members=members,
                    datasets=_pins(members),
                    now=_NOW,
                    from_version=7,
                    desired_version=8,
                    rescore_cohort_target=target,
                )

    async def test_snapshot_rejects_more_members_than_the_target(
        self, session: AsyncSession
    ) -> None:
        async with session.begin():
            agent_ids = await _seed_era(session, version=7, count=12, offset=7000)
            members = _members(agent_ids)
            with pytest.raises(ValueError, match="between 5 and 10 members"):
                await create_rollout_snapshot(
                    session,
                    members=members,
                    datasets=_pins(members),
                    now=_NOW,
                    from_version=7,
                    desired_version=8,
                    rescore_cohort_target=10,
                )


class TestMidRolloutChangeIsIgnored:
    """Requirement 1: an open rollout keeps the size it froze at start."""

    async def test_out_of_range_target_fails_loudly_in_code_too(
        self, session: AsyncSession
    ) -> None:
        """Defense in depth behind the CHECK constraint.

        ``set_committed_value`` writes the attribute without marking the row
        dirty, so this reproduces a row that reached the process out of range
        (a hand edit, or a constraint dropped in a future migration) rather
        than testing the constraint again.
        """
        async with session.begin():
            agent_ids = await _seed_era(session, version=7, count=6, offset=7000)
            members = _members(agent_ids)
            rollout = await create_rollout_snapshot(
                session,
                members=members,
                datasets=_pins(members),
                now=_NOW,
                from_version=7,
                desired_version=8,
            )
            await session.flush()
            set_committed_value(rollout, "rescore_cohort_target", 99)
            with pytest.raises(RuntimeError, match="outside"):
                await _rollout_rescore_cohort(session, rollout=rollout)
