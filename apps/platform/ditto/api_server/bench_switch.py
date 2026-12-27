"""Settle unfinished uploads once, after a bench switch.

Runs from the rollout convergence pass, so every validator poll and accepted score
gives it a chance. It costs one small query when nothing is waiting.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_server.benchmark_rollout import (
    PendingQualification,
    qualification_candidate,
)
from ditto.api_server.datapipeline import DatasetGenerator
from ditto.db.models import (
    BenchmarkRollout,
    BenchSwitchDecision,
    BenchSwitchSettlement,
)
from ditto.db.queries.bench_switch import (
    SwitchVerdict,
    bench_switch_verdicts,
    closed_bench_still_running,
)
from ditto.db.queries.benchmark_carryover import (
    StrandedCandidate,
    adopt_carryover_agent,
)
from ditto.db.queries.benchmark_rollout import (
    DatasetPin,
    RolloutSnapshotMember,
    active_bench_version,
    append_rollout_audit,
)

logger = logging.getLogger(__name__)

EVENT_BENCH_SWITCH_SETTLED: Final = "bench_switch_settled"
_CLAIM = timedelta(minutes=15)
"""How long one process may render datasets before another may take over. Also the
wait before a retry when rendering fails."""

_PARALLEL_RENDERS = 5


@dataclass(frozen=True)
class _Plan:
    verdicts: list[SwitchVerdict]
    datasets: dict[UUID, PendingQualification]


async def _plan(
    session: AsyncSession, *, rollout: BenchmarkRollout, run_size: str | None
) -> _Plan | None:
    """The verdicts and the dataset of every carried upload.

    ``None`` when datasets cannot be made right now (the generator is off). That
    is our problem, so no upload is judged by it.
    """
    missing: set[UUID] = set()
    datasets: dict[UUID, PendingQualification] = {}
    while True:
        verdicts = await bench_switch_verdicts(
            session, rollout=rollout, without_dataset=missing
        )
        for verdict in verdicts:
            if verdict.outcome != "carried" or verdict.agent_id in datasets:
                continue
            dataset, problem = await qualification_candidate(
                session,
                source_bench_version=rollout.from_version,
                target_bench_version=rollout.desired_version,
                member=RolloutSnapshotMember(
                    verdict.agent_id, verdict.miner_hotkey, 0.0
                ),
                generator_run_size=run_size,
            )
            if dataset is not None:
                datasets[verdict.agent_id] = dataset
            elif problem == "missing_dataset_seed":
                missing.add(verdict.agent_id)
            else:
                logger.warning("bench switch cannot make datasets: %s", problem)
                return None
        carried = {row.agent_id for row in verdicts if row.outcome == "carried"}
        if not carried & missing:
            return _Plan(verdicts, {key: datasets[key] for key in carried})


async def settle_bench_switch(
    session: AsyncSession, *, generator: DatasetGenerator, now: datetime
) -> bool:
    """Settle the newest switch if it is waiting and its old leases are done.

    Datasets are rendered between two transactions, like the rollout cohort. The
    second one plans again and writes only if nothing changed, so every decision
    is made on the state it is stored with.
    """
    async with session.begin():
        found = (
            await session.execute(
                select(BenchSwitchSettlement, BenchmarkRollout)
                .join(
                    BenchmarkRollout,
                    BenchmarkRollout.rollout_id == BenchSwitchSettlement.rollout_id,
                )
                .where(
                    BenchSwitchSettlement.settled_at.is_(None),
                    or_(
                        BenchSwitchSettlement.claimed_until.is_(None),
                        BenchSwitchSettlement.claimed_until <= now,
                    ),
                )
                .order_by(BenchSwitchSettlement.created_at.desc())
                .limit(1)
                .with_for_update(of=BenchSwitchSettlement, skip_locked=True)
            )
        ).first()
        if found is None:
            return False
        settlement, rollout = found
        if await active_bench_version(session) != rollout.desired_version:
            return False
        if await closed_bench_still_running(session, rollout=rollout, now=now):
            return False
        plan = await _plan(session, rollout=rollout, run_size=generator.run_size)
        if plan is None:
            return False
        settlement.claimed_until = now + _CLAIM
        rollout_id, desired_version = rollout.rollout_id, rollout.desired_version

    renders = asyncio.Semaphore(_PARALLEL_RENDERS)

    async def render(dataset: PendingQualification) -> str:
        async with renders:
            return dataset.existing_sha256 or await generator.generate(
                dataset.seed, bench_version=desired_version
            )

    rendered = dict(
        zip(
            plan.datasets,
            await asyncio.gather(*map(render, plan.datasets.values())),
            strict=True,
        )
    )

    async with session.begin():
        rollout = await session.get_one(
            BenchmarkRollout, rollout_id, with_for_update=True
        )
        settlement = await session.get_one(
            BenchSwitchSettlement, rollout_id, with_for_update=True
        )
        if settlement.settled_at is not None:
            return False
        settlement.claimed_until = None
        if (
            await active_bench_version(session) != desired_version
            or await _plan(session, rollout=rollout, run_size=generator.run_size)
            != plan
        ):
            logger.info("bench switch changed while datasets were made; will retry")
            return False
        for verdict in plan.verdicts:
            session.add(
                BenchSwitchDecision(
                    rollout_id=rollout_id,
                    agent_id=verdict.agent_id,
                    outcome=verdict.outcome,
                    reason=verdict.reason,
                    score_count=verdict.score_count,
                    owner_key=verdict.owner_key,
                    decided_at=now,
                )
            )
            if verdict.outcome != "carried":
                continue
            dataset = plan.datasets[verdict.agent_id]
            await adopt_carryover_agent(
                session,
                rollout=rollout,
                candidate=StrandedCandidate(
                    agent_id=verdict.agent_id,
                    miner_hotkey=verdict.miner_hotkey,
                    owner_key=verdict.owner_key,
                    # The column holds a count below quorum. A dueling bench can
                    # leave more rows than that from closed seasons.
                    score_count=min(verdict.score_count, 2),
                    created_at=now,
                ),
                dataset=DatasetPin(
                    seed=dataset.seed,
                    sha256=rendered[verdict.agent_id],
                    run_size=dataset.run_size,
                    seed_block=dataset.seed_block,
                    seed_block_hash=dataset.seed_block_hash,
                ),
                now=now,
                audit_context={
                    "origin": "bench_switch",
                    "seed_source": dataset.seed_source,
                },
                after_activation=True,
            )
        counts = {
            outcome: sum(row.outcome == outcome for row in plan.verdicts)
            for outcome in ("carried", "closed", "needs_credit")
        }
        await append_rollout_audit(
            session, rollout, EVENT_BENCH_SWITCH_SETTLED, dict(counts), now=now
        )
        settlement.settled_at = now
    logger.info("bench switch settled rollout_id=%s %s", rollout_id, counts)
    return True
