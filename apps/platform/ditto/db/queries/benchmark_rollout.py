"""Durable, version-separated benchmark activation state machine."""

from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import case, exists, func, select, true

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.benchmark_contract import (
    BenchmarkContract,
    benchmark_contract,
    latest_benchmark_contract,
)
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_models.validator_capabilities import (
    ScorerBenchmarkCapability,
    ValidatorCapabilities,
    ValidatorStackIdentity,
)
from ditto.db.models import (
    Agent,
    BenchmarkDataset,
    BenchmarkRollout,
    BenchmarkRolloutAudit,
    BenchmarkRolloutCarryover,
    BenchmarkRolloutMember,
    InferenceProviderRoute,
    InferenceRoutingPolicy,
    Score,
    ValidatorHeartbeat,
    ValidatorTicket,
)
from ditto.db.queries.dueling_season_window import (
    DuelingSeasonWindow,
    dueling_season_window,
    season_scope_predicate,
)
from ditto_screening_protocol.dueling import is_dueling_bench_version

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql import ColumnElement, Select


# The version a rollout starts FROM when no rollout has ever activated. This
# moves forward as benchmarks activate.
DEFAULT_BENCH_VERSION = 2
# What a version-less report from a pre-bench_version validator actually ran.
# This is a statement about history and is frozen at 2 forever: it must NOT
# follow DEFAULT_BENCH_VERSION, or a future rollout-from bump would silently
# reinterpret every legacy submission as a newer benchmark.
LEGACY_BENCH_VERSION = 2
# The oldest benchmark era that may still produce a score. v2-v6 are RETIRED:
# their datasets, harness contract and model relay are gone, no quorum will ever
# be assembled on them again, and nothing in the ledger consumes their scores.
#
# This is a FLOOR, not a mirror of the active version. It is raised by hand when
# an era is retired for good, never automatically on activation -- a rollout is
# open precisely so ``from_version`` keeps scoring while the fleet migrates, and
# pinning this to ``active_bench_version()`` would kill that lane mid-transition.
#
# Enforced in the database (``scores_bench_version_floor``,
# ``confirmation_scores_bench_version_floor``, ``benchmark_rollout_desired_floor``
# and the ``validator_tickets_bench_version_floor`` insert trigger), so an
# application bug cannot write beneath it. Keep this constant and the migration
# in step: the database is the authority, this is the value the API rejects with.
MIN_SCOREABLE_BENCH_VERSION = 7
# Compatibility name for callers/tests that need the newest *shipped* contract.
# This is discovery metadata only: it no longer opens or selects a rollout.
CANARY_BENCH_VERSION = latest_benchmark_contract().version
# Two fused meanings, deliberately kept in one constant only as a FLOOR:
#
# 1. The KOTH top-five (``rolling_top_five``) -- a consensus quantity that must
#    keep matching ``MIN_DESIRED_AUTHORITY_AGENTS``. Not operator policy.
# 2. Historically also the rollout ACTIVATION GATE: how many top inherited
#    positions must hold a target-version quorum before the rollout may take
#    ledger authority.
#
# Meaning (2) is now operator policy, frozen per rollout onto
# ``BenchmarkRollout.priority_cohort_target``. Read that column, never this
# constant, when asking how wide an existing rollout's gate is. This constant
# survives as meaning (1) and as the configurable floor for meaning (2).
PRIORITY_COHORT_SIZE = 5
# How many inherited agents a new benchmark transition rescores when no operator
# revision has ever been written. This is only the DEFAULT: the effective size
# is the operator policy in ``queue_policy_settings_revisions``, read once
# at rollout start and frozen onto ``BenchmarkRollout.rescore_cohort_target``.
#
# Never read this constant to decide how large an EXISTING rollout should grow
# -- read ``rollout.rescore_cohort_target``. A rollout that froze ten members
# must stay a ten-member rollout even after the operator widens the policy to
# twenty-five, or an in-flight cohort would silently grow underneath the
# validators already scoring it.
DEFAULT_RESCORE_COHORT_SIZE = 10
# The storage ceiling, mirrored by the ``benchmark_rollout_bounded_members`` and
# ``benchmark_rollout_bounded_rescore_target`` CHECK constraints. It is also the
# upper bound an operator may configure. Older 11-25-member rollout snapshots
# predate the top-ten default; they remain readable and an in-flight rollout
# created by an older deployment still finishes without member deletion.
MAX_PERSISTED_RESCORE_COHORT_SIZE = 25
SCORING_QUORUM = 3
# A rollout may close around no more than this many terminal, scoreless members
# below its frozen priority gate. This is an integrity bound, not live operator
# policy: changing it mid-rollout would move the completion threshold beneath
# work validators have already accepted.
MAX_EXHAUSTED_ROLLOUT_TAIL_MEMBERS = 3
# Bench v9 requires transcript canonicalization that does not reorder the live
# per-case attribution slice, shipped in v0.53.10. v0.53.8/v0.53.9 correctly
# isolate unfinished request tails, but their in-place canonical sort makes the
# scorer's dataset order diverge from the transcript order at finalization.
# Leasing replacement v9 work to an older scorer would recycle the full run.
# This is a semantic capability floor, not the active release version: v8
# remains compatible and every later scorer release continues to satisfy it.
_V9_MINIMUM_SCORER_VERSION = (0, 53, 10)
# Append-only record that desired-version authority has already been earned.
# Hybrid reads stay on the desired version after a later reject would make the
# live first-flip predicates fail. Durable activation still uses its own close.
DESIRED_AUTHORITY_EARNED_EVENT = "desired_authority_earned"
# How many agents must hold a COMPLETE, ranked desired-version quorum before
# the desired version may take over. Two gates enforce it against the same count
# (``ditto.db.queries.scores.count_ranked_quorum_agents``): the first flip of
# ``active_bench_version`` / ``list_eligible_ledger``, and rollout activation
# (``maybe_activate_rollout``), which is where the ledger gate stops applying.
#
# Derived, not guessed: it is exactly the size of the KOTH emission set — the
# champion plus the participation tail. Below that count, flipping the ledger to
# the desired version would drop agents that have no desired-version quorum yet,
# and the fold would have fewer recipients than the emission split expects, so
# emissions would go sparse mid-rollout. Deriving it from KOTH_TAIL_SIZE keeps
# the two from drifting apart if the tail is ever resized.
#
# The value is ``1 (champion) + KOTH_TAIL_SIZE`` from ``ditto.api_server.koth``
# (which mirrors the frozen consensus constants of ditto-subnet's
# ``ditto/validator/weights.py`` / ``config.py``). It is spelled out rather than
# imported because ``ditto.api_server`` imports this module, so importing back
# from it here is a cycle; ``test_min_desired_authority_matches_koth_recipients``
# asserts the equality, so resizing the tail without resizing this fails CI.
MIN_DESIRED_AUTHORITY_AGENTS = 5
# Frozen membership is append-only. These statuses drop a member from ranking
# and from remaining rollout work, but they must not deadlock the transition
# or yank desired-version authority backward. ATH holds stay off this set:
# they are temporary and still block activation until resolved.
PERMANENTLY_INELIGIBLE_MEMBER_STATUSES = frozenset(
    {
        AgentStatus.SCREENING_FAILED,
        AgentStatus.QUARANTINED,
        AgentStatus.REJECTED,
        AgentStatus.BANNED,
    }
)


class RolloutConflictError(RuntimeError):
    """Raised when a rollout cannot be opened because another one is open.

    ``benchmark_rollouts_one_open_idx`` enforces this in the database; catching
    the condition first turns an opaque IntegrityError 500 into a clean 409.
    """


@dataclass(frozen=True)
class RolloutSnapshotMember:
    agent_id: UUID
    miner_hotkey: str
    composite: float


@dataclass(frozen=True)
class DatasetPin:
    seed: int
    sha256: str
    run_size: str
    seed_block: int | None = None
    seed_block_hash: str | None = None


@dataclass(frozen=True)
class InferenceActivationRequirements:
    """Live process state required before an inference-backed era activates."""

    enabled: bool
    provider_key_configured: bool
    model: str
    routing_mode: Literal["aggregate_throughput", "adaptive"]
    reviewed_manifest_sha256: str | None
    aggregate_provider: str | None = None
    aggregate_profile_revision: str | None = None
    aggregate_calibration_samples: int | None = None
    route_observation_max_age: timedelta = timedelta(minutes=5)


_INFERENCE_ACTIVATION_REQUIREMENTS_SESSION_KEY = (
    "ditto_inference_activation_requirements"
)
_UNRESOLVED_ROLLOUT = object()


def bind_inference_activation_requirements(
    session: AsyncSession,
    requirements: InferenceActivationRequirements | None,
) -> None:
    """Bind the live process readiness snapshot to every authority read."""
    session.info[_INFERENCE_ACTIVATION_REQUIREMENTS_SESSION_KEY] = requirements


async def inference_activation_ready(
    session: AsyncSession,
    *,
    bench_version: int,
    now: datetime,
    requirements: InferenceActivationRequirements | None,
) -> bool:
    """Require live proxy readiness and a recent route for the benchmark era."""
    if bench_version < 7:
        return True
    if (
        requirements is None
        or not requirements.enabled
        or not requirements.provider_key_configured
    ):
        return False
    cutoff = now - requirements.route_observation_max_age
    if not benchmark_contract(bench_version).requires_inference_route_calibration:
        route_statement = (
            select(InferenceProviderRoute)
            .join(
                InferenceRoutingPolicy,
                InferenceRoutingPolicy.model == InferenceProviderRoute.model,
            )
            .where(
                InferenceProviderRoute.model == requirements.model,
                InferenceProviderRoute.status == "healthy",
                InferenceProviderRoute.last_observed_at.is_not(None),
                InferenceProviderRoute.last_observed_at >= cutoff,
            )
        )
        if requirements.routing_mode == "aggregate_throughput":
            if (
                requirements.aggregate_provider is None
                or requirements.aggregate_profile_revision is None
            ):
                return False
            route_statement = route_statement.where(
                InferenceProviderRoute.provider == requirements.aggregate_provider,
                InferenceProviderRoute.profile_revision
                == requirements.aggregate_profile_revision,
            )
        elif requirements.routing_mode == "adaptive":
            route_statement = route_statement.where(
                InferenceRoutingPolicy.enabled.is_(True),
                InferenceProviderRoute.provider.is_not(None),
            )
        else:
            return False
        routes = list(await session.scalars(route_statement))
        routes = [
            route
            for route in routes
            if route.cooldown_until is None or route.cooldown_until <= now
        ]
        return bool(routes) and any(
            heartbeat_matches_inference_contract(
                heartbeat,
                now=now,
                bench_version=bench_version,
                model=requirements.model,
                route_contracts=set(),
            )
            for heartbeat in list(await session.scalars(select(ValidatorHeartbeat)))
        )
    if requirements.reviewed_manifest_sha256 is None:
        return False
    route_statement = (
        select(InferenceProviderRoute)
        .join(
            InferenceRoutingPolicy,
            InferenceRoutingPolicy.model == InferenceProviderRoute.model,
        )
        .where(
            InferenceProviderRoute.model == requirements.model,
            InferenceProviderRoute.status == "healthy",
            InferenceProviderRoute.calibration_status == "eligible",
            InferenceProviderRoute.calibration_manifest_sha256
            == requirements.reviewed_manifest_sha256,
            InferenceProviderRoute.last_observed_at.is_not(None),
            InferenceProviderRoute.last_observed_at >= cutoff,
            InferenceProviderRoute.calibration_tool_accuracy
            >= InferenceRoutingPolicy.min_tool_accuracy,
            InferenceProviderRoute.calibration_composite
            >= InferenceRoutingPolicy.min_composite,
        )
    )
    if requirements.routing_mode == "aggregate_throughput":
        if (
            requirements.aggregate_provider is None
            or requirements.aggregate_profile_revision is None
            or requirements.aggregate_calibration_samples is None
        ):
            return False
        route_statement = route_statement.where(
            InferenceProviderRoute.provider == requirements.aggregate_provider,
            InferenceProviderRoute.profile_revision
            == requirements.aggregate_profile_revision,
            InferenceProviderRoute.calibration_sample_count
            == requirements.aggregate_calibration_samples,
        )
    elif requirements.routing_mode == "adaptive":
        route_statement = route_statement.where(
            InferenceRoutingPolicy.enabled.is_(True),
            InferenceProviderRoute.calibration_sample_count
            >= InferenceRoutingPolicy.min_calibration_samples,
            InferenceProviderRoute.ewma_error_rate
            <= InferenceRoutingPolicy.max_error_rate,
            InferenceProviderRoute.ewma_timeout_rate
            <= InferenceRoutingPolicy.max_timeout_rate,
        )
    else:
        return False
    routes = list(await session.scalars(route_statement))
    routes = [
        route
        for route in routes
        if route.cooldown_until is None or route.cooldown_until <= now
    ]
    if not routes:
        return False
    route_contracts = {
        (
            str(route.calibration_manifest_sha256),
            route.provider,
            route.profile_revision,
        )
        for route in routes
    }
    for heartbeat in list(await session.scalars(select(ValidatorHeartbeat))):
        if heartbeat_matches_inference_contract(
            heartbeat,
            now=now,
            bench_version=bench_version,
            model=requirements.model,
            route_contracts=route_contracts,
        ):
            return True
    return False


async def rolling_top_five(
    session: AsyncSession,
    *,
    rollout: BenchmarkRollout | None | object = _UNRESOLVED_ROLLOUT,
) -> list[RolloutSnapshotMember]:
    """Return the hybrid top five for the durable rollout transition.

    While a rollout is open, an agent remains ranked by the rollout's source
    median until it has a complete target-version quorum. At quorum its target
    median atomically replaces the source median for this ranking. With no open
    rollout, only the active version is authoritative. No compiled "canary"
    constant is allowed to select or open a benchmark transition.
    """
    if rollout is _UNRESOLVED_ROLLOUT:
        rollout = await open_rollout(session)
    assert rollout is None or isinstance(rollout, BenchmarkRollout)
    source_version = rollout.from_version if rollout is not None else None
    if source_version is None:
        source_version = await active_bench_version(session)
    target_version = rollout.desired_version if rollout is not None else None
    # Column-scoped on purpose. Hydrating ORM ``Score`` entities pulls the
    # per-case ``details`` breakdown -- kilobytes per row, for every scored
    # agent -- and this ranking reads five scalars. Fetching whole rows made an
    # operator's read of the rollout status the most expensive query in the API.
    rows = (
        await session.execute(
            select(
                Agent.agent_id,
                Agent.miner_hotkey,
                Agent.created_at,
                Score.bench_version,
                Score.composite,
                Score.validator_hotkey,
                Score.n,
            )
            .join(Score, Score.agent_id == Agent.agent_id)
            .where(
                Agent.status == AgentStatus.SCORED,
                Score.bench_version.in_(
                    (source_version, target_version)
                    if target_version is not None
                    else (source_version,)
                ),
                # Bench v16+: only each version's dueling season window ranks.
                await season_scope_predicate(
                    session,
                    version_column=Score.bench_version,
                    season_column=Score.dueling_season_id,
                    bench_versions=(source_version, target_version),
                ),
            )
        )
    ).all()
    if not rows:
        return []
    identities: dict[UUID, tuple[str, datetime]] = {}
    by_agent: dict[UUID, dict[int, list[tuple[float, str, int]]]] = {}
    for row in rows:
        identities[row.agent_id] = (row.miner_hotkey, row.created_at)
        by_agent.setdefault(row.agent_id, {}).setdefault(row.bench_version, []).append(
            (row.composite, row.validator_hotkey, row.n)
        )

    candidates: list[tuple[UUID, float]] = []
    for agent_id, versions in by_agent.items():
        selected = (
            versions.get(target_version, []) if target_version is not None else []
        )
        if target_version is None or len(selected) < SCORING_QUORUM:
            selected = versions.get(source_version, [])
        if not selected:
            continue
        composite, _hotkey, cases = sorted(selected, key=lambda row: (row[0], row[1]))[
            (len(selected) - 1) // 2
        ]
        if cases < 100 or composite <= 0:
            continue
        candidates.append((agent_id, float(composite)))

    from ditto.db.queries.payments import get_miner_coldkeys_for_agents

    coldkeys = await get_miner_coldkeys_for_agents(
        session, agent_ids={agent_id for agent_id, _ in candidates}
    )
    # Keep one best generation per payment-time coldkey before taking the
    # network-wide top five. Legacy rows without payment provenance remain
    # isolated by hotkey.
    candidates.sort(key=lambda item: (-item[1], identities[item[0]][1], item[0]))
    unique: list[RolloutSnapshotMember] = []
    seen_owners: set[str] = set()
    for agent_id, composite in candidates:
        miner_hotkey = identities[agent_id][0]
        owner = (
            f"coldkey:{coldkeys[agent_id]}"
            if agent_id in coldkeys
            else f"hotkey:{miner_hotkey}"
        )
        if owner in seen_owners:
            continue
        seen_owners.add(owner)
        unique.append(RolloutSnapshotMember(agent_id, miner_hotkey, composite))
        if len(unique) == PRIORITY_COHORT_SIZE:
            break
    return unique


async def historical_rescore_cohort(
    session: AsyncSession,
    *,
    source_version: int,
    limit: int = DEFAULT_RESCORE_COHORT_SIZE,
) -> list[RolloutSnapshotMember]:
    """Freeze the prior-era rescore cohort without admitting the whole ledger.

    The immediately previous benchmark owns the cohort. If it has fewer than
    ``limit`` finalized distinct miner families, the next older scored benchmark
    fills the remaining positions. Family identity is the same payment-coldkey
    plus active mutual-attestation graph used by the public ledger; the frozen
    member rows preserve that point-in-time decision if an attestation later
    changes. No third historical era is consulted: this is the explicit
    "combine two previous benchmark iterations" fallback, not an unbounded
    backfill of every legacy submission. That contract is enforced by the
    ``.limit(2)`` on the version query below and is independent of ``limit`` --
    widening the cohort to twenty-five can only return fewer members from the
    same two eras, never reach into a third.

    The upper bound is the storage ceiling, not the default cohort size: an
    operator may configure any size in ``[5, 25]``, so validating against the
    default would make raising the setting throw.
    """
    if not PRIORITY_COHORT_SIZE <= limit <= MAX_PERSISTED_RESCORE_COHORT_SIZE:
        raise ValueError(
            f"rollout cohort limit must be between {PRIORITY_COHORT_SIZE} "
            f"and {MAX_PERSISTED_RESCORE_COHORT_SIZE}"
        )
    versions = list(
        await session.scalars(
            select(Score.bench_version)
            .where(Score.bench_version <= source_version)
            .distinct()
            .order_by(Score.bench_version.desc())
            .limit(2)
        )
    )
    if not versions:
        return []
    agents = list(
        await session.scalars(
            select(Agent).where(
                Agent.status.in_((AgentStatus.SCORED, AgentStatus.LIVE))
            )
        )
    )
    if not agents:
        return []
    # Only the ranking columns: a full v13 score row carries hundreds of KB of
    # per-case JSON, and loading every row for two eras exceeded the statement
    # timeout on the first v14 start.
    scores = (
        await session.execute(
            select(
                Score.agent_id,
                Score.bench_version,
                Score.validator_hotkey,
                Score.composite,
                Score.n,
            ).where(
                Score.agent_id.in_([agent.agent_id for agent in agents]),
                Score.bench_version.in_(versions),
                await season_scope_predicate(
                    session,
                    version_column=Score.bench_version,
                    season_column=Score.dueling_season_id,
                    bench_versions=versions,
                ),
            )
        )
    ).all()
    by_version_agent: dict[int, dict[UUID, list[Any]]] = {}
    for score in scores:
        by_version_agent.setdefault(score.bench_version, {}).setdefault(
            score.agent_id, []
        ).append(score)

    from ditto.db.queries.payments import get_miner_coldkeys_for_agents
    from ditto.db.queries.scores import (
        attested_emission_owner_roots,
        emission_owner,
    )

    coldkeys = await get_miner_coldkeys_for_agents(
        session, agent_ids={agent.agent_id for agent in agents}
    )
    owner_roots = dict(
        zip(
            (agent.agent_id for agent in agents),
            await attested_emission_owner_roots(
                session,
                [
                    (
                        agent.miner_hotkey,
                        emission_owner(
                            miner_hotkey=agent.miner_hotkey,
                            miner_coldkey=coldkeys.get(agent.agent_id),
                        ),
                    )
                    for agent in agents
                ],
            ),
            strict=True,
        )
    )
    agent_by_id = {agent.agent_id: agent for agent in agents}
    selected: list[RolloutSnapshotMember] = []
    seen_agents: set[UUID] = set()
    seen_owners: set[str] = set()
    for version in versions:
        ranked: list[tuple[Agent, float]] = []
        for agent_id, version_scores in by_version_agent.get(version, {}).items():
            # A partial score set is provisional, not a finalized historical
            # standing, and must not consume one of the bounded rescore slots.
            if len(version_scores) < SCORING_QUORUM:
                continue
            middle = sorted(
                version_scores,
                key=lambda row: (row.composite, row.validator_hotkey),
            )[(len(version_scores) - 1) // 2]
            if middle.n < 100 or middle.composite <= 0:
                continue
            ranked.append((agent_by_id[agent_id], float(middle.composite)))
        ranked.sort(key=lambda item: (-item[1], item[0].created_at, item[0].agent_id))
        for agent, composite in ranked:
            owner = owner_roots[agent.agent_id]
            if agent.agent_id in seen_agents or owner in seen_owners:
                continue
            seen_agents.add(agent.agent_id)
            seen_owners.add(owner)
            selected.append(
                RolloutSnapshotMember(agent.agent_id, agent.miner_hotkey, composite)
            )
            if len(selected) == limit:
                return selected
    return selected


async def append_rollout_member(
    session: AsyncSession,
    *,
    rollout: BenchmarkRollout,
    member: RolloutSnapshotMember,
    dataset: DatasetPin,
    now: datetime,
    audit_context: dict[str, Any] | None = None,
) -> bool:
    """Permanently qualify one member of the frozen historical cohort."""
    locked = await session.get(
        BenchmarkRollout, rollout.rollout_id, with_for_update=True
    )
    assert locked is not None
    existing = await session.get(
        BenchmarkRolloutMember, (rollout.rollout_id, member.agent_id)
    )
    if existing is not None or locked.status not in (
        "collecting",
        "blocked_ineligible",
    ):
        return False
    if locked.status == "blocked_ineligible":
        locked.status = "collecting"
        locked.blocked_reason = None
    position = (
        int(
            await session.scalar(
                select(
                    func.coalesce(func.max(BenchmarkRolloutMember.position), 0)
                ).where(BenchmarkRolloutMember.rollout_id == rollout.rollout_id)
            )
        )
        + 1
    )
    session.add(
        BenchmarkRolloutMember(
            rollout_id=rollout.rollout_id,
            agent_id=member.agent_id,
            position=position,
            frozen_miner_hotkey=member.miner_hotkey,
            frozen_composite=member.composite,
        )
    )
    existing_dataset = await session.get(
        BenchmarkDataset, (member.agent_id, locked.desired_version)
    )
    if existing_dataset is None:
        session.add(
            BenchmarkDataset(
                agent_id=member.agent_id,
                bench_version=locked.desired_version,
                seed=dataset.seed,
                sha256=dataset.sha256,
                run_size=dataset.run_size,
                seed_block=dataset.seed_block,
                seed_block_hash=dataset.seed_block_hash,
                created_at=now,
            )
        )
    elif (
        existing_dataset.seed,
        existing_dataset.sha256,
        existing_dataset.run_size,
        existing_dataset.seed_block,
        existing_dataset.seed_block_hash,
    ) != (
        dataset.seed,
        dataset.sha256,
        dataset.run_size,
        dataset.seed_block,
        dataset.seed_block_hash,
    ):
        raise ValueError("existing benchmark dataset does not match qualification")
    audit_payload: dict[str, Any] = {
        "agent_id": str(member.agent_id),
        "position": position,
        "hybrid_composite": member.composite,
        "dataset_seed": dataset.seed,
        "dataset_sha256": dataset.sha256,
        "origin": "automatic",
    }
    if audit_context is not None:
        audit_payload.update(audit_context)
    await _audit(
        session,
        locked,
        "member_qualified",
        audit_payload,
        now=now,
    )
    await session.flush()
    return True


async def _live_desired_authority_ready(
    session: AsyncSession, rollout: BenchmarkRollout
) -> bool:
    """Whether the open rollout currently satisfies the first desired flip.

    This is only the first-flip predicate. It must not depend on leftover
    wider-cohort membership: expanding a frozen rescore target or leaving
    a tail unfinished cannot unlive a bench that already has a finished
    priority prefix and a full desired emission set. Once that flip is
    recorded, :func:`desired_authority_earned` is the sticky source and
    later holds or rejects cannot roll authority back.
    """
    from ditto.db.queries.scores import count_ranked_quorum_agents

    if not await rollout_cohort_score_complete(
        session,
        rollout=rollout,
        cohort_size=rollout.priority_cohort_target,
    ):
        return False
    ready = await count_ranked_quorum_agents(
        session,
        bench_version=rollout.desired_version,
        require_v9_semantic_pass=rollout.desired_version == 9,
    )
    return ready >= MIN_DESIRED_AUTHORITY_AGENTS


async def desired_authority_earned(
    session: AsyncSession, rollout: BenchmarkRollout
) -> bool:
    """Whether this rollout has already recorded a desired-authority flip."""
    return bool(
        await session.scalar(
            select(
                exists().where(
                    BenchmarkRolloutAudit.rollout_id == rollout.rollout_id,
                    BenchmarkRolloutAudit.event == DESIRED_AUTHORITY_EARNED_EVENT,
                )
            )
        )
    )


async def preserve_desired_authority(
    session: AsyncSession,
    *,
    now: datetime,
    inference_requirements: InferenceActivationRequirements | None = None,
) -> bool:
    """Seal a live desired era before a hold, reject, or leftover close.

    Records the first flip if the live predicates hold, then closes leftover
    collecting work. Call this *before* any status change that removes an
    agent from the scored set. Returns True when desired authority is sealed.
    """
    rollout = await open_rollout(session)
    if rollout is None:
        return False
    await maybe_record_desired_authority(session, rollout, now=now)
    if not await desired_authority_earned(session, rollout):
        return False
    await maybe_activate_rollout(
        session,
        rollout,
        now=now,
        inference_requirements=inference_requirements,
    )
    return True


async def maybe_record_desired_authority(
    session: AsyncSession,
    rollout: BenchmarkRollout,
    *,
    now: datetime,
) -> bool:
    """Record that desired authority was earned, if the live flip now holds.

    Idempotent. Write-path callers (score ingest, activation, hold, reject)
    persist this so a later status change cannot yank
    ``active_bench_version`` back to the previous era. Read-only sessions
    that never commit still see desired authority from the live predicate
    until the next write seals it.
    """
    if await desired_authority_earned(session, rollout):
        return True
    if not await _live_desired_authority_ready(session, rollout):
        return False
    from ditto.db.queries.scores import count_ranked_quorum_agents

    ranked = await count_ranked_quorum_agents(
        session,
        bench_version=rollout.desired_version,
        require_v9_semantic_pass=rollout.desired_version == 9,
    )
    await _audit(
        session,
        rollout,
        DESIRED_AUTHORITY_EARNED_EVENT,
        {
            "bench_version": rollout.desired_version,
            "ranked_quorum_agents": ranked,
            "min_ranked_quorum_agents": MIN_DESIRED_AUTHORITY_AGENTS,
        },
        now=now,
    )
    await session.flush()
    return True


async def active_bench_version(
    session: AsyncSession,
    *,
    open_transition: BenchmarkRollout | None | object = _UNRESOLVED_ROLLOUT,
) -> int:
    """Resolve benchmark authority, optionally reusing an already-read rollout.

    Read-only dashboard requests resolve the rollout once and thread it through
    every derived projection.  The explicit argument avoids re-reading the
    same transition several times while preserving the default for allocator
    and mutation paths that need a fresh database view.

    The first flip requires a complete frozen snapshot, a finished priority
    prefix (skipping permanently ineligible members), and at least
    ``MIN_DESIRED_AUTHORITY_AGENTS`` ranked desired families. After that flip
    is earned, later rejects must not roll the public board or ledger back to
    the previous version. Live inference readiness stays a durable-activation
    gate, not a hybrid-authority gate: scoring the desired era already proves
    the fleet can serve it, and a stale route observation must not re-open
    the settled previous-version view.
    """
    if open_transition is _UNRESOLVED_ROLLOUT:
        open_transition = await open_rollout(session)
    assert open_transition is None or isinstance(open_transition, BenchmarkRollout)
    # The first flip needs a finished priority prefix and a full desired
    # emission set. After that flip is recorded, leftover wider-cohort
    # rescoring and later holds or rejects are enforcement, not liveness:
    # they must not resurrect the previous-version board. Closing the
    # collecting row once authority is earned drops that leftover work so
    # the next rollout can open.
    if open_transition is not None and (
        await desired_authority_earned(session, open_transition)
        or await _live_desired_authority_ready(session, open_transition)
    ):
        return open_transition.desired_version
    return await persisted_active_bench_version(session)


async def persisted_active_bench_version(session: AsyncSession) -> int:
    """Return the latest durable benchmark-authority decision.

    Normal rollout activation records authority on the rollout row. Recovery from
    an already-superseded, fully qualified rollout records an append-only
    ``authority_selected`` audit event instead of rewriting terminal history.
    Comparing both timestamps keeps the newest durable authority decision
    authoritative without adding a second mutable state table.
    """
    activated = (
        await session.execute(
            select(BenchmarkRollout.desired_version, BenchmarkRollout.activated_at)
            .where(
                BenchmarkRollout.status == "activated",
                BenchmarkRollout.activated_at.is_not(None),
            )
            .order_by(BenchmarkRollout.activated_at.desc())
            .limit(1)
        )
    ).first()
    selected = (
        await session.execute(
            select(BenchmarkRollout.desired_version, BenchmarkRolloutAudit.recorded_at)
            .join(
                BenchmarkRolloutAudit,
                BenchmarkRolloutAudit.rollout_id == BenchmarkRollout.rollout_id,
            )
            .where(BenchmarkRolloutAudit.event == "authority_selected")
            .order_by(
                BenchmarkRolloutAudit.recorded_at.desc(),
                BenchmarkRolloutAudit.audit_id.desc(),
            )
            .limit(1)
        )
    ).first()
    if selected is not None and (
        activated is None or selected.recorded_at >= activated.activated_at
    ):
        return int(selected.desired_version)
    if activated is not None:
        return int(activated.desired_version)
    # Nothing durable on record: a fresh deployment, or a ledger restored
    # without its rollout history. The honest answer is the FLOOR, not
    # ``DEFAULT_BENCH_VERSION``.
    #
    # That constant is a statement about the beginning of this subnet's history
    # and it is frozen at 2 for the same reason ``LEGACY_BENCH_VERSION`` is. It
    # stopped being a usable answer to "what era are we scoring" the moment v2
    # was retired: ``request_job`` would take it at face value, cut a v2 lease,
    # and the ``validator_tickets_bench_version_floor`` trigger would refuse the
    # insert -- an unhandled IntegrityError surfacing as a 500 on the job-claim
    # path rather than a 204.
    return MIN_SCOREABLE_BENCH_VERSION


async def open_rollout(
    session: AsyncSession, *, for_update: bool = False
) -> BenchmarkRollout | None:
    statement = (
        select(BenchmarkRollout)
        .where(BenchmarkRollout.status.in_(("collecting", "blocked_ineligible")))
        .limit(1)
    )
    if for_update:
        statement = statement.with_for_update()
    return await session.scalar(statement)


async def arrival_bench_version(session: AsyncSession, *, agent: Agent) -> int:
    """Return the benchmark era one submission's *arrival* places it in.

    A submission received after an open rollout starts enters the desired era
    immediately: its dataset is rendered there and validators lease it there
    through the fresh-submission lane. So does an older submission the rollout
    has ADOPTED as previous-generation carryover: it already holds a
    desired-version dataset pin and is leased in the new era, so a later policy
    rescreen must regenerate it there rather than back in the era it was
    stranded in. Other older submissions stay on the active version unless they
    separately qualify for the rollout cohort — cohort membership is a different
    lane with different rules, so it is deliberately not considered here;
    callers that care must check it themselves.

    This mirrors :func:`ditto.db.queries.benchmark_admission.
    benchmark_admission_predicate`'s ``created_at >= rollout.created_at`` and
    carryover disjuncts, in Python, for one already-loaded agent. The
    first-queued-in-era disjunct is deliberately not mirrored: while the rollout
    is open such a submission is served by the active era like any other
    in-flight work, and once the rollout activates the active version is the
    desired one, so this already answers the era it is admitted to.
    """
    bench_version = await active_bench_version(session)
    rollout = await open_rollout(session)
    if rollout is None:
        return bench_version
    if agent.created_at >= rollout.created_at:
        return int(rollout.desired_version)
    # The EXISTS is inlined on the model rather than delegated to
    # ``ditto.db.queries.benchmark_carryover``: that module needs this one's
    # ``DatasetPin``, so importing it back would be a cycle.
    if await session.scalar(
        select(
            exists().where(
                BenchmarkRolloutCarryover.rollout_id == rollout.rollout_id,
                BenchmarkRolloutCarryover.agent_id == agent.agent_id,
            )
        )
    ):
        return int(rollout.desired_version)
    return bench_version


async def agent_is_rollout_member(
    session: AsyncSession, *, rollout: BenchmarkRollout, agent_id: UUID
) -> bool:
    """Whether one agent is a frozen member of ``rollout``'s inherited cohort."""
    return bool(
        await session.scalar(
            select(
                exists().where(
                    BenchmarkRolloutMember.rollout_id == rollout.rollout_id,
                    BenchmarkRolloutMember.agent_id == agent_id,
                )
            )
        )
    )


async def rollout_for_transition(
    session: AsyncSession,
    *,
    from_version: int,
    desired_version: int = CANARY_BENCH_VERSION,
    for_update: bool = False,
) -> BenchmarkRollout | None:
    """Return the durable row for one transition, including after activation."""
    statement = (
        select(BenchmarkRollout)
        .where(
            BenchmarkRollout.from_version == from_version,
            BenchmarkRollout.desired_version == desired_version,
        )
        .limit(1)
    )
    if for_update:
        statement = statement.with_for_update()
    return await session.scalar(statement)


async def rollout_for_desired_version(
    session: AsyncSession, *, desired_version: int
) -> BenchmarkRollout | None:
    """Return the durable row targeting ``desired_version``, whatever it came from."""
    return await session.scalar(
        select(BenchmarkRollout)
        .where(BenchmarkRollout.desired_version == desired_version)
        .order_by(BenchmarkRollout.created_at.desc())
        .limit(1)
    )


async def latest_rollouts_by_desired_version(
    session: AsyncSession, *, desired_versions: Collection[int]
) -> dict[int, BenchmarkRollout | None]:
    """Batch-fetch the latest durable rollout row for each target version."""
    versions = sorted(set(desired_versions))
    result: dict[int, BenchmarkRollout | None] = dict.fromkeys(versions)
    if not versions:
        return result
    rows = (
        await session.scalars(
            select(BenchmarkRollout)
            .where(BenchmarkRollout.desired_version.in_(versions))
            .order_by(
                BenchmarkRollout.desired_version.asc(),
                BenchmarkRollout.created_at.desc(),
            )
        )
    ).all()
    for row in rows:
        if result[row.desired_version] is None:
            result[row.desired_version] = row
    return result


async def append_rollout_audit(
    session: AsyncSession,
    rollout: BenchmarkRollout,
    event: str,
    payload: dict[str, Any],
    *,
    now: datetime,
) -> None:
    """Append one row to a rollout's operator/public-safe history."""
    session.add(
        BenchmarkRolloutAudit(
            audit_id=uuid4(),
            rollout_id=rollout.rollout_id,
            event=event,
            payload=payload,
            recorded_at=now,
        )
    )


# Module-private alias so this module's many existing call sites read unchanged.
# The public name exists because previous-generation carryover lives in its own
# module and must not reach across for a private helper.
_audit = append_rollout_audit


async def supersede_open_rollout(
    session: AsyncSession,
    *,
    actor: str,
    reason: str,
    now: datetime,
) -> BenchmarkRollout | None:
    """Terminally abandon the open rollout so the next one can be opened.

    Returns ``None`` when no rollout is open. Refuses to touch an ``activated``
    rollout: activation already moved chain weights and published the retired
    corpus, so rewriting it would be rewriting history. The partial open index
    excludes ``superseded``, so the single open slot is freed immediately.
    """
    # Deliberately the LATEST row rather than open_rollout(): an activated
    # rollout must produce an explicit refusal, not a misleading "nothing open".
    rollout = await session.scalar(
        select(BenchmarkRollout)
        .order_by(BenchmarkRollout.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if rollout is None or rollout.status == "superseded":
        return None
    if rollout.status == "activated":
        raise RolloutConflictError(
            "an activated benchmark rollout cannot be superseded"
        )
    if await active_bench_version(session) == rollout.desired_version:
        raise RolloutConflictError(
            "a benchmark rollout that already owns active authority cannot be "
            "superseded; select another qualified active contract first"
        )
    previous_status = rollout.status
    rollout.status = "superseded"
    rollout.blocked_reason = None
    await _audit(
        session,
        rollout,
        "superseded",
        {
            "actor": actor,
            "reason": reason,
            "previous_status": previous_status,
            "from_version": rollout.from_version,
            "desired_version": rollout.desired_version,
        },
        now=now,
    )
    await session.flush()
    return rollout


async def authority_selection_state(
    session: AsyncSession,
    *,
    bench_version: int,
    rollout_by_version: dict[int, BenchmarkRollout | None] | None = None,
) -> dict[str, Any]:
    """Describe whether a historical contract can safely own weight authority."""
    if rollout_by_version is not None and bench_version in rollout_by_version:
        rollout = rollout_by_version[bench_version]
    else:
        rollout = await rollout_for_desired_version(
            session, desired_version=bench_version
        )
    if rollout is None:
        return {
            "version": bench_version,
            "ready": False,
            "ranked_quorum_agents": 0,
            "min_ranked_quorum_agents": MIN_DESIRED_AUTHORITY_AGENTS,
            "blocked_reason": "no rollout history exists for this contract",
        }
    # This rollout's own frozen gate width, so a historical contract's
    # authority verdict never changes when the live policy is retuned.
    priority_target = rollout.priority_cohort_target
    priority_ids = set(
        await session.scalars(
            select(BenchmarkRolloutMember.agent_id).where(
                BenchmarkRolloutMember.rollout_id == rollout.rollout_id,
                BenchmarkRolloutMember.position <= priority_target,
            )
        )
    )
    if len(priority_ids) != priority_target:
        return {
            "version": bench_version,
            "ready": False,
            "ranked_quorum_agents": 0,
            "min_ranked_quorum_agents": MIN_DESIRED_AUTHORITY_AGENTS,
            "blocked_reason": "the rollout does not contain a complete priority cohort",
        }
    eligible_ids = set(
        await session.scalars(
            select(Agent.agent_id).where(
                Agent.agent_id.in_(priority_ids),
                Agent.status.in_((AgentStatus.SCORED, AgentStatus.LIVE)),
            )
        )
    )
    permanently_ineligible_ids = set(
        await session.scalars(
            select(Agent.agent_id).where(
                Agent.agent_id.in_(priority_ids),
                Agent.status.in_(tuple(PERMANENTLY_INELIGIBLE_MEMBER_STATUSES)),
            )
        )
    )
    if eligible_ids | permanently_ineligible_ids != priority_ids:
        return {
            "version": bench_version,
            "ready": False,
            "ranked_quorum_agents": 0,
            "min_ranked_quorum_agents": MIN_DESIRED_AUTHORITY_AGENTS,
            "blocked_reason": "one or more priority agents are no longer eligible",
        }
    from ditto.db.queries.scores import count_ranked_quorum_agents

    ranked = await count_ranked_quorum_agents(session, bench_version=bench_version)
    ready = ranked >= MIN_DESIRED_AUTHORITY_AGENTS
    return {
        "version": bench_version,
        "ready": ready,
        "ranked_quorum_agents": ranked,
        "min_ranked_quorum_agents": MIN_DESIRED_AUTHORITY_AGENTS,
        "blocked_reason": None
        if ready
        else "the priority cohort does not yet have five ranked quorums",
    }


async def select_active_bench_version(
    session: AsyncSession,
    *,
    bench_version: int,
    actor: str,
    reason: str,
    now: datetime,
    inference_requirements: InferenceActivationRequirements | None = None,
) -> BenchmarkRollout:
    """Select a fully qualified historical contract as active authority.

    This is a recovery/control-plane action, not an arbitrary version setter.
    It is forward-only, requires the rollout target to be terminal, and refuses
    to race an open rollout. The append-only audit event becomes the durable
    authority decision while the superseded rollout row remains immutable.
    """
    rows = list(
        (
            await session.execute(
                select(BenchmarkRollout)
                .order_by(BenchmarkRollout.created_at)
                .with_for_update()
            )
        ).scalars()
    )
    if any(row.status in ("collecting", "blocked_ineligible") for row in rows):
        raise RolloutConflictError(
            "supersede the open benchmark rollout before changing active authority"
        )
    current = await persisted_active_bench_version(session)
    if bench_version <= current:
        raise RolloutConflictError(
            f"active benchmark selection is forward-only: current v{current}, "
            f"requested v{bench_version}"
        )
    rollout = next(
        (row for row in reversed(rows) if row.desired_version == bench_version),
        None,
    )
    if rollout is None or rollout.status != "superseded":
        raise RolloutConflictError(
            "only a fully qualified superseded rollout can be selected for recovery"
        )
    readiness = await authority_selection_state(session, bench_version=bench_version)
    if not readiness["ready"]:
        raise RolloutConflictError(str(readiness["blocked_reason"]))
    if not await inference_activation_ready(
        session,
        bench_version=bench_version,
        now=now,
        requirements=inference_requirements,
    ):
        raise RolloutConflictError(
            "benchmark inference is not live on the exact reviewed route"
        )
    await _audit(
        session,
        rollout,
        "authority_selected",
        {
            "actor": actor,
            "reason": reason,
            "previous_active_version": current,
            "bench_version": bench_version,
            "ranked_quorum_agents": readiness["ranked_quorum_agents"],
        },
        now=now,
    )
    await session.flush()
    return rollout


async def create_rollout_snapshot(
    session: AsyncSession,
    *,
    members: Sequence[RolloutSnapshotMember],
    datasets: dict[UUID, DatasetPin],
    now: datetime,
    # No default. A rollout's source era is never "whatever the subnet started
    # on" -- it is the era the fleet is on right now, which the sole caller
    # already passes. Defaulting it to 2 could only ever produce a nonsensical
    # 2 -> target transition, and the floor gives that no useful meaning.
    from_version: int,
    desired_version: int = CANARY_BENCH_VERSION,
    rescore_cohort_target: int = DEFAULT_RESCORE_COHORT_SIZE,
    priority_cohort_target: int = PRIORITY_COHORT_SIZE,
    audit_context: dict[str, Any] | None = None,
) -> BenchmarkRollout:
    """Freeze a bounded prior-era cohort and target dataset pins, idempotently.

    ``rescore_cohort_target`` and ``priority_cohort_target`` are the operator
    policy at the moment of the start. Both are written onto the rollout row and
    never rewritten, so a later policy revision cannot resize or re-gate this
    rollout and a historical rollout can always be explained by the shape it was
    actually built to.
    """
    if desired_version <= from_version:
        raise ValueError("a benchmark rollout must move the version forward")
    if (
        not PRIORITY_COHORT_SIZE
        <= rescore_cohort_target
        <= MAX_PERSISTED_RESCORE_COHORT_SIZE
    ):
        raise ValueError(
            f"rollout rescore cohort target must be between {PRIORITY_COHORT_SIZE} "
            f"and {MAX_PERSISTED_RESCORE_COHORT_SIZE}"
        )
    if (
        not PRIORITY_COHORT_SIZE
        <= priority_cohort_target
        <= MAX_PERSISTED_RESCORE_COHORT_SIZE
    ):
        raise ValueError(
            f"rollout priority cohort target must be between {PRIORITY_COHORT_SIZE} "
            f"and {MAX_PERSISTED_RESCORE_COHORT_SIZE}"
        )
    if priority_cohort_target > rescore_cohort_target:
        # The gate would wait on inherited positions the cohort never fills, so
        # the rollout could never activate. The wire model rejects this too; this
        # is the guard for internal callers that bypass it.
        raise ValueError(
            f"rollout priority cohort target {priority_cohort_target} cannot exceed "
            f"its rescore cohort target {rescore_cohort_target}"
        )
    if session.get_bind().dialect.name == "postgresql":
        # One global rollout lock name, deliberately NOT keyed on the version:
        # only one rollout may be open at a time, so every transition must
        # serialise against every other. The legacy literal is kept so a
        # mid-deploy mix of old and new code still shares the same lock.
        await session.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended("benchmark-v3-rollout", 0)
                )
            )
        )
    existing = await rollout_for_transition(
        session,
        from_version=from_version,
        desired_version=desired_version,
        for_update=True,
    )
    if existing is not None:
        return existing
    conflicting = await open_rollout(session, for_update=True)
    if conflicting is not None:
        raise RolloutConflictError(
            f"benchmark rollout {conflicting.from_version}->"
            f"{conflicting.desired_version} is still {conflicting.status}; only one "
            "benchmark rollout may be open at a time"
        )
    if not PRIORITY_COHORT_SIZE <= len(members) <= rescore_cohort_target:
        raise ValueError(
            f"a benchmark rollout requires between {PRIORITY_COHORT_SIZE} and "
            f"{rescore_cohort_target} members"
        )
    if len({m.agent_id for m in members}) != len(members):
        raise ValueError("benchmark rollout agents must be distinct")
    if len({m.miner_hotkey for m in members}) != len(members):
        raise ValueError("benchmark rollout miners must be distinct")
    if set(datasets) != {m.agent_id for m in members}:
        raise ValueError("every frozen rollout member requires one target dataset pin")

    rollout = BenchmarkRollout(
        rollout_id=uuid4(),
        from_version=from_version,
        desired_version=desired_version,
        status="collecting",
        cohort_size=len(members),
        rescore_cohort_target=rescore_cohort_target,
        priority_cohort_target=priority_cohort_target,
        created_at=now,
    )
    session.add(rollout)
    for position, member in enumerate(members, start=1):
        session.add(
            BenchmarkRolloutMember(
                rollout_id=rollout.rollout_id,
                agent_id=member.agent_id,
                position=position,
                frozen_miner_hotkey=member.miner_hotkey,
                frozen_composite=member.composite,
            )
        )
        pin = datasets[member.agent_id]
        existing_dataset = await session.get(
            BenchmarkDataset, (member.agent_id, desired_version)
        )
        if existing_dataset is None:
            session.add(
                BenchmarkDataset(
                    agent_id=member.agent_id,
                    bench_version=desired_version,
                    seed=pin.seed,
                    sha256=pin.sha256,
                    run_size=pin.run_size,
                    seed_block=pin.seed_block,
                    seed_block_hash=pin.seed_block_hash,
                    created_at=now,
                )
            )
        elif (
            existing_dataset.seed,
            existing_dataset.sha256,
            existing_dataset.run_size,
            existing_dataset.seed_block,
            existing_dataset.seed_block_hash,
        ) != (
            pin.seed,
            pin.sha256,
            pin.run_size,
            pin.seed_block,
            pin.seed_block_hash,
        ):
            raise ValueError("existing benchmark dataset does not match snapshot")
    audit_payload: dict[str, Any] = {
        "agent_ids": [str(member.agent_id) for member in members]
    }
    if audit_context:
        audit_payload.update(audit_context)
    await _audit(session, rollout, "cohort_frozen", audit_payload, now=now)
    await session.flush()
    return rollout


async def _validate_frozen_members(
    session: AsyncSession, rollout: BenchmarkRollout, *, now: datetime
) -> bool:
    rows = (
        await session.execute(
            select(BenchmarkRolloutMember, Agent)
            .join(Agent, Agent.agent_id == BenchmarkRolloutMember.agent_id)
            .where(BenchmarkRolloutMember.rollout_id == rollout.rollout_id)
            .order_by(BenchmarkRolloutMember.position)
        )
    ).all()
    # Membership stays append-only. Banned/rejected/quarantined members remain
    # on the snapshot so the frozen set is explainable, but they are already
    # unrankable and must not freeze the transition. Only a missing row is a
    # real integrity failure.
    if len(rows) != rollout.cohort_size:
        reason = "frozen cohort is incomplete"
        if rollout.status != "blocked_ineligible" or rollout.blocked_reason != reason:
            rollout.status = "blocked_ineligible"
            rollout.blocked_reason = reason
            await _audit(
                session, rollout, "cohort_blocked", {"reason": reason}, now=now
            )
        return False
    if rollout.status == "blocked_ineligible":
        rollout.status = "collecting"
        rollout.blocked_reason = None
        await _audit(session, rollout, "cohort_unblocked", {}, now=now)
    return True


def protocol_serves_version(protocol_version: int, *, version: int) -> bool:
    """Whether a heartbeat of this protocol can advertise ``version`` at all.

    Protocol 8 is the floor at which a heartbeat carries a SIGNED capability and
    stack-identity payload at all -- it is a wire-format floor, not a
    per-benchmark one, so it stays fixed as the benchmark version moves. Any
    validator that can advertise a post-v2 benchmark is already >= 8.

    Split out because failing *this* clause is categorically different from
    failing the ones below it: the validator's software cannot describe the
    benchmark being scored, so no probe result and no restart will change the
    answer until it is upgraded.
    """
    if protocol_version < 8:
        return False
    return not (version >= 7 and protocol_version < 12)


def verified_scorer_for_version(
    heartbeat: ValidatorHeartbeat,
    *,
    version: int,
) -> ScorerBenchmarkCapability | None:
    """The signed scorer capability that advertises ``version``, else ``None``.

    Capability only: every clause here is about what this validator's stack *is*,
    never about when it last said so. Liveness and observation freshness belong
    to :func:`heartbeat_supports_version`, which adds them before leasing work.
    Split out so a caller that wants to explain a validator's standing -- the
    public fleet view naming a legacy stack that can never score the active
    benchmark -- does not have to call a quiet validator incapable.
    """
    if not protocol_serves_version(heartbeat.protocol_version, version=version):
        return None
    try:
        capabilities = ValidatorCapabilities.model_validate_json(
            json.dumps(heartbeat.capabilities)
        )
        stack = ValidatorStackIdentity.model_validate_json(json.dumps(heartbeat.stack))
    except ValidationError:
        return None
    scorer = capabilities.scorer_benchmarks
    if (
        scorer is None
        or scorer.status != "fresh_verified"
        or version not in scorer.supported_bench_versions
    ):
        return None
    # Typed-semantic epochs retain the deterministic v13 generation surface;
    # an earlier canary scorer cannot serve these contracts.
    if version >= 13 and not scorer.deterministic_v13_datasets:
        return None
    # Bench v16+ (dueling) runs carry a generator slice: lease them only to a
    # validator that forwards the version in ``dueling_slice_bench_versions``.
    if is_dueling_bench_version(version) and version not in (
        scorer.dueling_slice_bench_versions or ()
    ):
        return None
    # A v14 target needs its own version-bound environment packet. The
    # historical v13 packet stays immutable and cannot qualify a v14 rollout.
    if version == 14 and scorer.v14_scored_runtime_env is None:
        return None
    # v15 adds the decision-lane key to the sandbox environment, so it needs
    # its own packet; a v14 packet cannot qualify a v15 rollout.
    if version == 15 and scorer.v15_scored_runtime_env is None:
        return None
    # v16 injects the v15 keys, but its packet is version-bound like the
    # others, so a v15 packet cannot qualify a v16 rollout.
    if version == 16 and scorer.v16_scored_runtime_env is None:
        return None
    if version >= 9 and not _scorer_meets_version_floor(
        heartbeat,
        scorer=scorer,
        stack=stack,
        minimum=_V9_MINIMUM_SCORER_VERSION,
    ):
        return None
    if version >= 7 and (
        not capabilities.ticket_inference or not capabilities.signed_score_quorum
    ):
        return None
    # The calibration manifest is part of the retired v7 scoring contract, not
    # a general requirement for every later benchmark. A v8-only scorer must not
    # carry v7 metadata merely to pass Platform's capability gate.
    if version == 7 and scorer.v7_calibration is None:
        return None
    # V8 accepts arbitrary-language miner images, so a scorer binary claiming
    # support is insufficient. Require an explicit signed executor boundary as
    # well. A privileged DinD executor is valid when the scorer's own policy
    # does not require rootless execution; ``unknown`` remains fail-closed.
    # V7 remains routable during the additive migration.
    if version >= 8 and capabilities.executor_isolation not in {
        "privileged_dind",
        "rootless_dind",
        "rootless_host",
        "ephemeral_vm",
    }:
        return None
    component = stack.components.dittobench_api
    if not (
        capabilities.screened_images
        and component.source_revision == scorer.source_revision
        and (component.version is None or component.version == scorer.software_version)
    ):
        return None
    return scorer


def _scorer_version_at_least(
    value: str | None, *, minimum: tuple[int, int, int]
) -> bool:
    """Compare a stable scorer release without trusting free-form labels.

    Source builds and prerelease labels intentionally fail closed. They may
    regain v9 eligibility by running a scorer that reports a stable release
    containing the complete hosted-embedding contract.
    """
    if value is None:
        return False
    parts = value.split(".")
    if len(parts) != 3 or any(not part.isdecimal() for part in parts):
        return False
    return tuple(int(part) for part in parts) >= minimum


def _scorer_meets_version_floor(
    heartbeat: ValidatorHeartbeat,
    *,
    scorer: ScorerBenchmarkCapability,
    stack: ValidatorStackIdentity,
    minimum: tuple[int, int, int],
) -> bool:
    """Accept a stable scorer version or one coherent monorepo source build.

    Older self-managed Compose stacks correctly report the scorer's build label
    as ``source-build`` even when the whole stack reports one stable monorepo
    release.  The label alone cannot clear a semantic floor, but the signed
    heartbeat also carries enough identity to prove that the scorer and worker
    are the same source tree.  In that narrow case the worker release is the
    scorer release: require a stable worker version at the floor, require the
    heartbeat and stack to agree on it, and require both components plus the
    fresh scorer probe to name one exact revision.

    Custom/mixed source stacks still fail closed.  A floating ``source-build``
    label, a mismatched root/scorer revision, or a free-form worker version is
    not promoted into a release identity.
    """
    if _scorer_version_at_least(scorer.software_version, minimum=minimum):
        return True
    if scorer.software_version != "source-build" or stack.mode != "source":
        return False
    worker = stack.components.ditto_subnet
    component = stack.components.dittobench_api
    return (
        _scorer_version_at_least(heartbeat.software_version, minimum=minimum)
        and worker.version == heartbeat.software_version
        and worker.source_revision is not None
        and worker.source_revision == scorer.source_revision
        and component.source_revision == scorer.source_revision
        and component.version == scorer.software_version
    )


def heartbeat_matches_inference_contract(
    heartbeat: ValidatorHeartbeat,
    *,
    now: datetime,
    bench_version: int,
    model: str,
    route_contracts: set[tuple[str, str, str]],
) -> bool:
    """Bind a capable scorer to the inference evidence its era publishes.

    V7 is the only scorer era that advertised provider-route calibration in its
    signed heartbeat. V8 and v9 deliberately removed that retired payload: the
    Platform proves recent route health and identity, while the heartbeat binds
    the exact scorer binary and supported benchmark version. Requiring v7-only
    calibration metadata from later scorers makes rollout activation impossible
    rather than safer, so keep the two proofs separate for post-v7 contracts.
    """
    if not heartbeat_supports_version(heartbeat, now=now, version=bench_version):
        return False
    try:
        capabilities = ValidatorCapabilities.model_validate_json(
            json.dumps(heartbeat.capabilities)
        )
    except ValidationError:
        return False
    if not benchmark_contract(bench_version).requires_inference_route_calibration:
        return True
    scorer = capabilities.scorer_benchmarks
    calibration = scorer.v7_calibration if scorer is not None else None
    return bool(
        calibration is not None
        and capabilities.ticket_inference
        and any(
            route.model == model
            and (
                calibration.manifest_sha256,
                route.provider,
                route.profile_revision,
            )
            in route_contracts
            for route in calibration.supported_routes
        )
    )


def heartbeat_supports_version(
    heartbeat: ValidatorHeartbeat,
    *,
    now: datetime,
    version: int = CANARY_BENCH_VERSION,
) -> bool:
    """Accept ``version`` only from a fresh scorer report matching its identity."""
    seen_at = (
        heartbeat.seen_at.replace(tzinfo=UTC)
        if heartbeat.seen_at.tzinfo is None
        else heartbeat.seen_at
    )
    if now - seen_at > timedelta(minutes=5):
        return False
    scorer = verified_scorer_for_version(heartbeat, version=version)
    if scorer is None:
        return False
    return (
        scorer.observed_at is not None
        and abs(int(now.timestamp()) - scorer.observed_at) <= 300
    )


async def capable_validator_counts(
    session: AsyncSession,
    *,
    versions: Sequence[int],
    now: datetime | None = None,
) -> dict[int, int]:
    """Count fresh, identity-matched scorers for many versions in one read.

    :func:`rollout_state` answers this for a single version, but it derives the
    whole cohort and quorum picture on the way. Target discovery needs the count
    for every shipped contract, and paying the cohort derivation once per
    contract is what made the operator's read of the rollout status scale with
    the number of shipped benchmarks rather than staying flat.
    """
    now = now or datetime.now(UTC)
    heartbeats = list(await session.scalars(select(ValidatorHeartbeat)))
    return {
        version: sum(
            heartbeat_supports_version(heartbeat, now=now, version=version)
            for heartbeat in heartbeats
        )
        for version in versions
    }


async def rollout_cohort_complete(
    session: AsyncSession,
    *,
    rollout: BenchmarkRollout,
    cohort_size: int,
) -> bool:
    """Return whether every ranked member through ``cohort_size`` has quorum."""
    member_ids = set(
        await session.scalars(
            select(BenchmarkRolloutMember.agent_id).where(
                BenchmarkRolloutMember.rollout_id == rollout.rollout_id,
                BenchmarkRolloutMember.position <= cohort_size,
            )
        )
    )
    if len(member_ids) != cohort_size:
        return False
    # Raw row counts are insufficient: smoke-profile and zero-composite scores
    # cannot rank or activate a benchmark. Keep this gate byte-for-byte aligned
    # with rollout activation and the authoritative ledger definition.
    from ditto.db.queries.scores import count_ranked_quorum_agents

    return (
        await count_ranked_quorum_agents(
            session,
            bench_version=rollout.desired_version,
            agent_ids=member_ids,
            require_v9_semantic_pass=rollout.desired_version == 9,
        )
        == cohort_size
    )


async def rollout_cohort_score_complete(
    session: AsyncSession,
    *,
    rollout: BenchmarkRollout,
    cohort_size: int,
) -> bool:
    """Return whether every ranked member has the frozen raw 3/3 barrier."""
    count_rows = (
        await session.execute(
            select(
                BenchmarkRolloutMember.agent_id,
                func.count(Score.validator_hotkey),
            )
            .outerjoin(
                Score,
                (Score.agent_id == BenchmarkRolloutMember.agent_id)
                & (Score.bench_version == rollout.desired_version)
                # Bench v16+: an expired season's score is not a quorum row.
                & await _desired_season_scope(session, rollout),
            )
            .where(
                BenchmarkRolloutMember.rollout_id == rollout.rollout_id,
                BenchmarkRolloutMember.position <= cohort_size,
            )
            .group_by(BenchmarkRolloutMember.agent_id)
        )
    ).all()
    if len(count_rows) != cohort_size:
        return False
    statuses: dict[UUID, AgentStatus] = {}
    for agent_id, status in (
        await session.execute(
            select(BenchmarkRolloutMember.agent_id, Agent.status)
            .join(Agent, Agent.agent_id == BenchmarkRolloutMember.agent_id)
            .where(
                BenchmarkRolloutMember.rollout_id == rollout.rollout_id,
                BenchmarkRolloutMember.position <= cohort_size,
            )
        )
    ).all():
        statuses[agent_id] = status
    short = [
        agent_id
        for agent_id, count in count_rows
        if statuses.get(agent_id) not in PERMANENTLY_INELIGIBLE_MEMBER_STATUSES
        and int(count) < SCORING_QUORUM
    ]
    if not short:
        return True
    return set(short) <= await agent_attributable_exhausted_members(
        session, rollout=rollout, agent_ids=short
    )


async def agent_attributable_exhausted_members(
    session: AsyncSession,
    *,
    rollout: BenchmarkRollout,
    agent_ids: Collection[UUID],
) -> set[UUID]:
    """Members whose desired-version quorum died on the artifact's own failure.

    The desired-version twin of the terminal close-out: every remaining slot
    the member still needs is exhausted on one named agent-attributable code
    (an oversized request, a spent allowance, ...). Re-leasing the same image
    repeats that failure, so waiting for the member deadlocks activation as
    surely as a ban would. The member stays unranked on the desired version
    until its owner resubmits; it is resolved for the barrier, never scored.

    The closed-out member keeps its status, so this reads the evidence
    instead: ``withdrawal_gate`` only accepts an ``evaluating`` submission,
    and a frozen member is ``scored`` or ``live``. Fail-closed exactly like
    the close-out -- a live lease, an infra or missing detail, or mixed
    causes keep the member blocking until an operator retry settles it.
    """
    from ditto.db.queries.retry_state import (
        HARNESS_KILLED_137_DETAIL,
        current_failure_detail,
        is_agent_attributable_exhaustion,
        is_agent_attributable_failure_detail,
    )
    from ditto.db.queries.tickets import scoring_retry_ticket

    ids = set(agent_ids)
    if not ids:
        return set()
    # ``active_bench_version`` reaches this on every call while the barrier
    # is open, so it reads plain columns, never ORM rows: no log tail or
    # per-case score breakdown is fetched, and no partial ticket or score
    # lands in a session the caller may go on to lease or write from. The
    # rows carry exactly the attributes the retry-state predicates read.
    tickets: dict[UUID, list[ValidatorTicket]] = {agent_id: [] for agent_id in ids}
    for ticket in await session.execute(
        select(
            ValidatorTicket.agent_id,
            ValidatorTicket.validator_hotkey,
            ValidatorTicket.status,
            ValidatorTicket.purpose,
            ValidatorTicket.provider_outage_epoch,
            ValidatorTicket.attempt_count,
            ValidatorTicket.manual_retry_grants,
            ValidatorTicket.failure_detail,
            ValidatorTicket.failed_at,
            ValidatorTicket.issued_at,
        ).where(
            ValidatorTicket.agent_id.in_(ids),
            ValidatorTicket.bench_version == rollout.desired_version,
            scoring_retry_ticket(),
        )
    ):
        tickets[ticket.agent_id].append(cast("ValidatorTicket", ticket))
    # Members still working, or with no agent-caused failure at all, cannot
    # qualify; skip the score read for them (the common, healthy case).
    candidates = {
        agent_id
        for agent_id, rows in tickets.items()
        if not any(ticket.status == TicketStatus.ISSUED for ticket in rows)
        and any(
            is_agent_attributable_failure_detail(
                detail := current_failure_detail(ticket)
            )
            or detail == HARNESS_KILLED_137_DETAIL
            for ticket in rows
        )
    }
    if not candidates:
        return set()
    scores: dict[UUID, list[Score]] = {agent_id: [] for agent_id in candidates}
    for score in await session.execute(
        select(Score.agent_id, Score.validator_hotkey).where(
            Score.agent_id.in_(candidates),
            Score.bench_version == rollout.desired_version,
            # The barrier's own season-scoped count, so ``needed`` matches it.
            await _desired_season_scope(session, rollout),
        )
    ):
        scores[score.agent_id].append(cast("Score", score))
    return {
        agent_id
        for agent_id in candidates
        if is_agent_attributable_exhaustion(
            scores=scores[agent_id], tickets=tickets[agent_id]
        )
    }


async def issue_rollout_ticket(
    session: AsyncSession,
    *,
    validator_hotkey: str,
    now: datetime,
    ttl: timedelta,
    artifact_mode: Literal["legacy", "prefer_screened", "screened_only"] = "legacy",
    validator_running_benchmark: bool = False,
    slot_id: str = "slot-0",
) -> ValidatorTicket | None:
    """Issue one cohort lease, balanced one score per agent per coverage round."""
    # Retained as a keyword-compatible parameter for mixed platform callers;
    # the version contract, not an operator-wide routing flag, governs this.
    _ = artifact_mode
    rollout = await open_rollout(session, for_update=True)
    if rollout is None:
        return None
    return await _issue_rollout_member_ticket(
        session,
        rollout=rollout,
        validator_hotkey=validator_hotkey,
        now=now,
        ttl=ttl,
        validator_running_benchmark=validator_running_benchmark,
        slot_id=slot_id,
    )


# ATH review is an emissions hold, not a scoring hold. The score endpoint
# deliberately accepts reports for ATH_PENDING_REVIEW so evidence gathered
# during review survives a later clear. Keep leasing the frozen member here as
# well; authority/activation still excludes it until an operator clears the
# hold via count_ranked_quorum_agents and maybe_activate_rollout.
ROLLOUT_SCOREABLE_STATUSES = (
    AgentStatus.SCORED,
    AgentStatus.LIVE,
    AgentStatus.ATH_PENDING_REVIEW,
)


async def _desired_season_scope(
    session: AsyncSession, rollout: BenchmarkRollout
) -> ColumnElement[bool]:
    """``scores`` rows of the desired version's dueling season window;
    ``true()`` below the dueling floor."""
    return await season_scope_predicate(
        session,
        version_column=Score.bench_version,
        season_column=Score.dueling_season_id,
        bench_versions=(rollout.desired_version,),
    )


def rollout_member_policy_predicate(
    contract: BenchmarkContract,
) -> ColumnElement[bool]:
    """Screening-policy gate shared by every rollout-member lease path.

    Only the contract's floor applies: it pins the screened-image handoff the
    validator requires. ``POST /validator/score`` accepts the same floor, so a
    lease issued here can always land. Source review and scheduled
    review-policy activations are retired (2026-11-07); a member is never held
    for a later review policy.
    """
    return Agent.screening_policy_version >= contract.minimum_screening_policy_version


def _rollout_member_candidates(
    *,
    rollout: BenchmarkRollout,
    validator_hotkey: str,
    now: datetime,
    extra_predicates: Sequence[ColumnElement[bool]] = (),
    score_season_scope: ColumnElement[bool] | None = None,
) -> tuple[Select, ColumnElement[int]]:
    """Frozen members this validator may advance, and their quorum occupancy.

    ``score_season_scope`` (:func:`_desired_season_scope`) counts, at a bench
    v16+ desired version, only scores of its dueling season window, so a
    member whose scores expired can be topped up by a validator that never
    scored it. A validator whose own row expired re-runs it through the season
    rotation retest instead (``already_scored`` still excludes it here).

    One candidate filter for the open rollout lane and its post-activation
    top-up, so the distinct-validator rule, the retry budget and the
    other-version lease guard cannot drift apart between them.
    """
    from ditto.db.queries.tickets import retry_budget_spent

    contract = benchmark_contract(rollout.desired_version)
    complete_screened_image = (
        Agent.screened_image_sha256.is_not(None)
        & Agent.screened_image_size_bytes.is_not(None)
        & Agent.screened_image_id.is_not(None)
        & Agent.screened_image_ref.is_not(None)
        & Agent.screened_image_upload_id.is_not(None)
        & Agent.screened_image_verified_at.is_not(None)
    )
    score_count = (
        select(func.count(Score.validator_hotkey))
        .where(
            Score.agent_id == BenchmarkRolloutMember.agent_id,
            Score.bench_version == rollout.desired_version,
            true() if score_season_scope is None else score_season_scope,
        )
        .correlate(BenchmarkRolloutMember)
        .scalar_subquery()
    )
    occupied_count = (
        select(func.count(ValidatorTicket.validator_hotkey))
        .where(
            ValidatorTicket.agent_id == BenchmarkRolloutMember.agent_id,
            ValidatorTicket.purpose != TicketPurpose.BENCHMARK_CANARY,
            ValidatorTicket.bench_version == rollout.desired_version,
            ValidatorTicket.status == TicketStatus.ISSUED,
            ValidatorTicket.deadline > now,
        )
        .correlate(BenchmarkRolloutMember)
        .scalar_subquery()
    )
    already_scored = (
        select(Score.agent_id)
        .where(
            Score.agent_id == BenchmarkRolloutMember.agent_id,
            Score.bench_version == rollout.desired_version,
            Score.validator_hotkey == validator_hotkey,
        )
        .exists()
    )
    already_ticketed = (
        select(ValidatorTicket.agent_id)
        .where(
            ValidatorTicket.agent_id == BenchmarkRolloutMember.agent_id,
            ValidatorTicket.bench_version == rollout.desired_version,
            ValidatorTicket.validator_hotkey == validator_hotkey,
            (
                ValidatorTicket.status.in_((TicketStatus.ISSUED, TicketStatus.SCORED))
                | (
                    (ValidatorTicket.status == TicketStatus.EXPIRED)
                    & ((ValidatorTicket.retry_after > now) | retry_budget_spent())
                )
            ),
        )
        .exists()
    )
    # A live lease this validator holds on the member at another version (a
    # source-version generator round or canary) would make the validator's
    # artifact fetch ambiguous: identity is (agent, version, validator) and the
    # fetch names only the agent. Serve another member instead.
    live_at_other_version = (
        select(ValidatorTicket.agent_id)
        .where(
            ValidatorTicket.agent_id == BenchmarkRolloutMember.agent_id,
            ValidatorTicket.bench_version != rollout.desired_version,
            ValidatorTicket.validator_hotkey == validator_hotkey,
            ValidatorTicket.status == TicketStatus.ISSUED,
            ValidatorTicket.deadline > now,
        )
        .exists()
    )
    statement = (
        select(BenchmarkRolloutMember)
        .join(Agent, Agent.agent_id == BenchmarkRolloutMember.agent_id)
        .where(
            BenchmarkRolloutMember.rollout_id == rollout.rollout_id,
            Agent.status.in_(ROLLOUT_SCOREABLE_STATUSES),
            rollout_member_policy_predicate(contract),
            complete_screened_image,
            ~already_scored,
            ~already_ticketed,
            ~live_at_other_version,
            score_count + occupied_count < SCORING_QUORUM,
            *extra_predicates,
        )
    )
    return statement, score_count + occupied_count


async def issue_rollout_topup_ticket(
    session: AsyncSession,
    *,
    active_version: int,
    validator_hotkey: str,
    now: datetime,
    ttl: timedelta,
    validator_running_benchmark: bool = False,
    slot_id: str = "slot-0",
) -> ValidatorTicket | None:
    """Finish a frozen member the activated rollout left below quorum.

    Activation closes on earned authority (see :func:`_activate_earned_rollout`),
    and frozen tails are deliberately not activation gates. But a member that
    was mid-rescore keeps its status (``scored``/``live``), so once the
    rollout stops being *open* neither lane can reach it: the cohort lane only
    serves an open rollout and the ordinary queue leases only ``evaluating``.
    The settled ledger serves full-quorum rows only, so such a member is
    excluded from emissions until an unrelated operator action.

    This is the cohort lane carried past activation for the active era only,
    under the same candidate filter: one more lease from a validator that has
    not scored, does not hold, and has not exhausted its budget on the member,
    never beside a live lease at another version, and never past quorum.
    Queue withdrawal and retirement still apply, so an operator can still pull
    a member. Callers place it ahead of ordinary issuance, as the open lane
    is, which bounds what it can claim to the tail's missing quorum slots. It
    only fills an empty slot: unlike the open lane it never revokes a lease,
    idle or not, to make room.

    The fleet-wide existence check runs unlocked, so a steady state with no
    incomplete member never takes the rollout row lock on a poll.
    """
    from ditto.db.queries.benchmark_admission import (
        activated_rollout_for_version,
        validator_queue_admission_predicate,
    )
    from ditto.db.queries.retirement import retirement_admission_predicate
    from ditto.db.queries.validator_slot_occupancy import lock_validator_slot

    if await open_rollout(session) is not None:
        return None
    # The same slot lock ``issue_ticket`` takes first (it is transaction-scoped
    # and re-entrant), so the emptiness check below is authoritative against a
    # concurrent claim on this slot through either lane. Lock order stays
    # slot -> rollout row -> agent row.
    await lock_validator_slot(
        session, validator_hotkey=validator_hotkey, slot_id=slot_id
    )
    # A live lease on this slot -- ordinary work or an earlier top-up -- is
    # the ordinary path's to resume. The open lane may revoke an idle
    # source-era lease for cohort work; a top-up must never revoke same-era
    # work to make room for itself.
    if (
        await session.scalar(
            select(ValidatorTicket.agent_id)
            .where(
                ValidatorTicket.validator_hotkey == validator_hotkey,
                ValidatorTicket.slot_id == slot_id,
                ValidatorTicket.status == TicketStatus.ISSUED,
                ValidatorTicket.deadline > now,
            )
            .limit(1)
        )
        is not None
    ):
        return None
    rollout = await activated_rollout_for_version(session, bench_version=active_version)
    if rollout is None:
        return None
    extra_predicates = (
        validator_queue_admission_predicate(bench_version=active_version),
        retirement_admission_predicate(bench_version=active_version),
    )
    pending, _occupancy = _rollout_member_candidates(
        rollout=rollout,
        validator_hotkey=validator_hotkey,
        now=now,
        extra_predicates=extra_predicates,
        score_season_scope=await _desired_season_scope(session, rollout),
    )
    if (
        await session.scalar(
            pending.with_only_columns(BenchmarkRolloutMember.agent_id).limit(1)
        )
        is None
    ):
        return None
    # Serialize top-up issuance exactly as the open lane serializes on its
    # rollout row, so two validators cannot both read the last free quorum
    # slot of one member.
    locked = await session.scalar(
        select(BenchmarkRollout)
        .where(BenchmarkRollout.rollout_id == rollout.rollout_id)
        .with_for_update()
    )
    if locked is None or locked.status != "activated":
        return None
    return await _issue_rollout_member_ticket(
        session,
        rollout=locked,
        validator_hotkey=validator_hotkey,
        now=now,
        ttl=ttl,
        validator_running_benchmark=validator_running_benchmark,
        slot_id=slot_id,
        extra_predicates=extra_predicates,
    )


async def _rollout_dueling_slice_states(
    session: AsyncSession,
    *,
    rollout: BenchmarkRollout,
    validator_hotkey: str,
) -> tuple[set[UUID], set[UUID]]:
    """Return ``(ready_agent_ids, pending_agent_ids)`` for this validator's open season.

    Below the dueling floor, or when no season is open for ``rollout.desired_version``,
    both sets are empty and candidate ordering falls back unchanged to
    ``(occupancy, position)``.
    """
    if not is_dueling_bench_version(rollout.desired_version):
        return set(), set()
    from ditto.api_server.onchain_seed import derive_validator_seed
    from ditto.db.models import DuelingSeason, DuelingSlicePreparation

    season_id = await session.scalar(
        select(DuelingSeason.id).where(
            DuelingSeason.bench_version == rollout.desired_version,
            DuelingSeason.status == "open",
            DuelingSeason.season_seed.is_not(None),
        )
    )
    if season_id is None:
        return set(), set()
    seed_rows = (
        await session.execute(
            select(
                BenchmarkRolloutMember.agent_id,
                BenchmarkDataset.seed_block_hash,
                Agent.dataset_seed_block_hash,
            )
            .join(Agent, Agent.agent_id == BenchmarkRolloutMember.agent_id)
            .outerjoin(
                BenchmarkDataset,
                (BenchmarkDataset.agent_id == BenchmarkRolloutMember.agent_id)
                & (BenchmarkDataset.bench_version == rollout.desired_version),
            )
            .where(BenchmarkRolloutMember.rollout_id == rollout.rollout_id)
        )
    ).all()
    agents_by_seed: dict[int, list[UUID]] = {}
    for agent_id, ds_block_hash, agent_block_hash in seed_rows:
        block_hash = ds_block_hash or agent_block_hash
        if not block_hash:
            continue
        run_seed = derive_validator_seed(block_hash, agent_id, validator_hotkey)
        agents_by_seed.setdefault(run_seed, []).append(agent_id)
    if not agents_by_seed:
        return set(), set()
    slice_rows = (
        await session.execute(
            select(
                DuelingSlicePreparation.run_seed,
                DuelingSlicePreparation.status,
                DuelingSlicePreparation.slice_bytes.is_not(None),
            ).where(
                DuelingSlicePreparation.season_id == season_id,
                DuelingSlicePreparation.run_seed.in_(agents_by_seed.keys()),
            )
        )
    ).all()
    ready_agent_ids: set[UUID] = set()
    pending_agent_ids: set[UUID] = set()
    for run_seed, status, has_bytes in slice_rows:
        for agent_id in agents_by_seed.get(run_seed, ()):
            if status == "ready" and has_bytes:
                ready_agent_ids.add(agent_id)
            elif status in ("pending", "leased"):
                pending_agent_ids.add(agent_id)
    return ready_agent_ids, pending_agent_ids


async def _issue_rollout_member_ticket(
    session: AsyncSession,
    *,
    rollout: BenchmarkRollout,
    validator_hotkey: str,
    now: datetime,
    ttl: timedelta,
    validator_running_benchmark: bool,
    slot_id: str,
    extra_predicates: Sequence[ColumnElement[bool]] = (),
) -> ValidatorTicket | None:
    """Lease one frozen ``rollout`` member to ``validator_hotkey``'s slot."""
    from ditto.db.queries.tickets import (
        expire_overdue_tickets,
        release_foreign_dataset_pin,
        ticket_attempt_cap,
    )

    # Mirrors the canonical issuance path. This lane could previously be entered
    # without any sweep, so the only thing clearing an overdue lease off the slot
    # was the revocation below -- which is why that query had to match overdue
    # rows and could not carry a ``deadline > now`` filter. Sweeping first lets
    # the revocation narrow to genuinely live leases without stranding the slot
    # behind the one-issued-per-validator-slot unique index.
    await expire_overdue_tickets(session, now=now)
    heartbeat = await session.get(ValidatorHeartbeat, validator_hotkey)
    if heartbeat is None or not heartbeat_supports_version(
        heartbeat, now=now, version=rollout.desired_version
    ):
        return None
    contract = benchmark_contract(rollout.desired_version)
    complete_screened_image = (
        Agent.screened_image_sha256.is_not(None)
        & Agent.screened_image_size_bytes.is_not(None)
        & Agent.screened_image_id.is_not(None)
        & Agent.screened_image_ref.is_not(None)
        & Agent.screened_image_upload_id.is_not(None)
        & Agent.screened_image_verified_at.is_not(None)
    )
    existing_statement = (
        select(ValidatorTicket)
        .join(
            BenchmarkRolloutMember,
            BenchmarkRolloutMember.agent_id == ValidatorTicket.agent_id,
        )
        .join(Agent, Agent.agent_id == ValidatorTicket.agent_id)
        .where(
            BenchmarkRolloutMember.rollout_id == rollout.rollout_id,
            ValidatorTicket.validator_hotkey == validator_hotkey,
            ValidatorTicket.slot_id == slot_id,
            ValidatorTicket.bench_version == rollout.desired_version,
            ValidatorTicket.status == TicketStatus.ISSUED,
            ValidatorTicket.purpose == TicketPurpose.CANONICAL_QUORUM,
            ValidatorTicket.purpose_revision > 0,
            ValidatorTicket.deadline > now,
        )
        .limit(1)
        .with_for_update()
    )
    existing_statement = existing_statement.where(
        Agent.status.in_(ROLLOUT_SCOREABLE_STATUSES),
        rollout_member_policy_predicate(contract),
        complete_screened_image,
    )
    existing = await session.scalar(existing_statement)
    if existing is not None:
        return existing
    # This rollout's frozen gate width, so retuning the live policy never
    # changes which members an in-flight rollout prioritises.
    priority_target = rollout.priority_cohort_target
    priority_complete = await rollout_cohort_score_complete(
        session,
        rollout=rollout,
        cohort_size=priority_target,
    )
    member_statement, occupancy = _rollout_member_candidates(
        rollout=rollout,
        validator_hotkey=validator_hotkey,
        now=now,
        extra_predicates=extra_predicates,
        score_season_scope=await _desired_season_scope(session, rollout),
    )

    ready_agent_ids, pending_agent_ids = await _rollout_dueling_slice_states(
        session,
        rollout=rollout,
        validator_hotkey=validator_hotkey,
    )

    def ordered_candidate(statement: Select) -> Select:
        order_clauses: list[Any] = []
        if ready_agent_ids:
            order_clauses.append(
                case(
                    (BenchmarkRolloutMember.agent_id.in_(ready_agent_ids), 0),
                    else_=1,
                )
            )
        order_clauses.extend((occupancy.asc(), BenchmarkRolloutMember.position))
        return (
            statement.order_by(*order_clauses)
            .limit(1)
            .with_for_update(skip_locked=True)
        )

    if priority_complete:
        member = await session.scalar(ordered_candidate(member_statement))
    else:
        # Preserve the rollout's priority contract without parking capacity.
        # Every validator first asks for work in the frozen activation cohort.
        # If this validator already scored or holds every incomplete priority
        # member, another lease from it cannot move the activation gate. Let
        # that otherwise-idle slot score the tail while the validators that can
        # still close priority quorum continue to receive priority work first.
        #
        # Activation remains fleet-wide and still requires every priority
        # member to reach quorum; this fallback changes issuance only. A locked
        # priority row is already being assigned by another transaction, so
        # SKIP LOCKED may also fall through safely instead of idling a sibling
        # slot behind the same in-flight allocation.
        member = await session.scalar(
            ordered_candidate(
                member_statement.where(
                    BenchmarkRolloutMember.position <= priority_target
                )
            )
        )
        if member is None:
            member = await session.scalar(
                ordered_candidate(
                    member_statement.where(
                        BenchmarkRolloutMember.position > priority_target
                    )
                )
            )
        elif (
            ready_agent_ids
            and member.agent_id not in ready_agent_ids
            and member.agent_id in pending_agent_ids
        ):
            # This validator's top priority candidate is already queued for
            # dueling-slice preparation (returning it would only 503 without
            # reserving new work). If a tail member already has a ready slice
            # for this validator, dispatch that productive work now instead of
            # idling behind the slice build queue.
            ready_tail = await session.scalar(
                ordered_candidate(
                    member_statement.where(
                        BenchmarkRolloutMember.position > priority_target,
                        BenchmarkRolloutMember.agent_id.in_(ready_agent_ids),
                    )
                )
            )
            if ready_tail is not None:
                member = ready_tail
    if member is None:
        return None
    # Re-check under the agent row lock every other issuer takes, so a
    # generator round leased between the candidate read and here cannot end
    # up live beside this lease.
    await session.scalar(
        select(Agent.agent_id)
        .where(Agent.agent_id == member.agent_id)
        .with_for_update()
    )
    from ditto.db.queries.tickets import live_ticket_for_agent_on_validator

    if (
        await live_ticket_for_agent_on_validator(
            session,
            agent_id=member.agent_id,
            validator_hotkey=validator_hotkey,
            now=now,
            other_than_bench_version=rollout.desired_version,
        )
        is not None
    ):
        return None
    # A rollout can open while this validator still owns an ordinary source-
    # version lease. Preserve genuinely running work, but an idle/polling
    # validator must not keep resuming that lower-priority lease ahead of the
    # target-version cohort. The database allows only one issued ticket per
    # validator slot across all benchmark versions, so release any non-resumable
    # lease only after proving that eligible rollout work exists.
    competing_ticket = await session.scalar(
        select(ValidatorTicket)
        .where(
            ValidatorTicket.validator_hotkey == validator_hotkey,
            ValidatorTicket.slot_id == slot_id,
            ValidatorTicket.status == TicketStatus.ISSUED,
            # Overdue leases are the deadline sweep's business, not a
            # revocation's: the sweep above has already flipped them and set the
            # cooldown from the deadline rather than from now. Without this the
            # sweep and this branch disagreed about the same row.
            ValidatorTicket.deadline > now,
        )
        .limit(1)
        .with_for_update()
    )
    if competing_ticket is not None:
        if (
            competing_ticket.purpose != TicketPurpose.CANONICAL_QUORUM
            or competing_ticket.purpose_revision <= 0
        ):
            return None
        # Same fail-safe rule as the canonical issuance path, through the same
        # gate: revoke only on fresh, post-issuance, positive evidence that the
        # slot is idle. This copy was the looser of the two (it matched overdue
        # leases as well), so routing both through one helper is what keeps them
        # from drifting apart again.
        from ditto.db.queries.lease_liveness import maybe_force_expire_lease

        if not await maybe_force_expire_lease(
            session,
            ticket=competing_ticket,
            validator_hotkey=validator_hotkey,
            slot_id=slot_id,
            now=now,
            context="issue_rollout_ticket",
            running_benchmark_reported=validator_running_benchmark,
            requested_bench_version=rollout.desired_version,
        ):
            return None
    ticket = await session.scalar(
        select(ValidatorTicket)
        .where(
            ValidatorTicket.agent_id == member.agent_id,
            ValidatorTicket.bench_version == rollout.desired_version,
            ValidatorTicket.validator_hotkey == validator_hotkey,
        )
        .with_for_update()
    )
    if ticket is None:
        ticket = ValidatorTicket(
            agent_id=member.agent_id,
            bench_version=rollout.desired_version,
            validator_hotkey=validator_hotkey,
            slot_id=slot_id,
            status=TicketStatus.ISSUED,
            purpose=TicketPurpose.CANONICAL_QUORUM,
            purpose_revision=1,
            issued_at=now,
            deadline=now + ttl,
            attempt_count=1,
            manual_retry_grants=0,
        )
        session.add(ticket)
    else:
        retry_after = ticket.retry_after
        if retry_after is not None and retry_after.tzinfo is None:
            retry_after = retry_after.replace(tzinfo=UTC)
        # The candidate predicate above is the fast path, but fail_job can
        # mutate the ticket between that read and this row lock. Re-check the
        # bounded retry contract under the lock so a rollout lease cannot skip
        # its cooldown or mint attempts past its cap during that race.
        if (
            ticket.status != TicketStatus.EXPIRED
            or (retry_after is not None and retry_after > now)
            or (
                ticket.purpose != TicketPurpose.BENCHMARK_CANARY
                and ticket.provider_outage_epoch is None
                and ticket.attempt_count >= ticket_attempt_cap(ticket)
            )
        ):
            return None
        if ticket.purpose == TicketPurpose.BENCHMARK_CANARY:
            ticket.attempt_count = 0
            ticket.seed = None
            ticket.dataset_sha256 = None
            ticket.seed_block = None
            ticket.seed_block_hash = None
            ticket.provider_outage_epoch = None
            ticket.provider_outage_attempted_epoch = None
        release_foreign_dataset_pin(ticket)
        ticket.status = TicketStatus.ISSUED
        ticket.purpose = TicketPurpose.CANONICAL_QUORUM
        ticket.purpose_revision += 1
        ticket.legacy_completion_allowed = False
        ticket.slot_id = slot_id
        ticket.issued_at = now
        ticket.deadline = now + ttl
        parked_epoch = ticket.provider_outage_epoch
        if parked_epoch is None:
            ticket.attempt_count += 1
        else:
            ticket.provider_outage_attempted_epoch = parked_epoch
        ticket.provider_outage_epoch = None
        ticket.retry_after = None
        ticket.first_reported_at = None
    await session.flush()
    return ticket


@dataclass(frozen=True)
class ActivationBlockingQuorum:
    """An open rollout's priority members still short of the 3/3 barrier.

    These are the members ``rollout_retry_diagnostics`` reports as
    ``blocks_activation`` that :func:`rollout_cohort_score_complete` still
    waits for: the same frozen ``priority_cohort_target`` width and the same
    season-scoped raw score count. Re-score lanes read it to decide whether
    their work supplies a missing quorum score or would only re-buy evidence
    while an activation-blocking member waits for the slot.
    """

    rollout: BenchmarkRollout
    members: frozenset[UUID]
    window: DuelingSeasonWindow | None

    def supplies_missing_score(
        self, agent_id: UUID, *, score_season_id: UUID | None
    ) -> bool:
        """Whether re-scoring this member's row from one validator adds a
        quorum score: the member blocks, and that row no longer counts
        (at bench v16+, its season left the comparable window)."""
        if agent_id not in self.members:
            return False
        if self.window is None:
            return False
        return score_season_id not in self.window.comparable


async def activation_blocking_quorum(
    session: AsyncSession, *, bench_versions: Collection[int]
) -> ActivationBlockingQuorum | None:
    """The open rollout's blocking members, if it targets one of
    ``bench_versions``; otherwise ``None``.

    ``None`` outside an open rollout, at another version, or once every
    priority member holds its raw quorum, so callers leave non-rollout and
    post-barrier ordering untouched. One rollout read however many versions
    the caller holds work for: only the open rollout's target can block.
    """
    if not bench_versions:
        return None
    rollout = await open_rollout(session)
    if rollout is None or rollout.desired_version not in bench_versions:
        return None
    score_count = (
        select(func.count(Score.validator_hotkey))
        .where(
            Score.agent_id == BenchmarkRolloutMember.agent_id,
            Score.bench_version == rollout.desired_version,
            await _desired_season_scope(session, rollout),
        )
        .correlate(BenchmarkRolloutMember)
        .scalar_subquery()
    )
    members = frozenset(
        await session.scalars(
            select(BenchmarkRolloutMember.agent_id)
            .join(Agent, Agent.agent_id == BenchmarkRolloutMember.agent_id)
            .where(
                BenchmarkRolloutMember.rollout_id == rollout.rollout_id,
                BenchmarkRolloutMember.position <= rollout.priority_cohort_target,
                Agent.status.not_in(tuple(PERMANENTLY_INELIGIBLE_MEMBER_STATUSES)),
                score_count < SCORING_QUORUM,
            )
        )
    )
    if members:
        members -= await agent_attributable_exhausted_members(
            session, rollout=rollout, agent_ids=members
        )
    if not members:
        return None
    return ActivationBlockingQuorum(
        rollout=rollout,
        members=members,
        window=await dueling_season_window(session, rollout.desired_version),
    )


async def blocking_quorum_lease_available(
    session: AsyncSession,
    *,
    blocking: ActivationBlockingQuorum,
    validator_hotkey: str,
    now: datetime,
) -> bool:
    """Whether ``validator_hotkey`` could lease a blocking member's missing
    quorum score right now through :func:`issue_rollout_ticket`.

    The rollout lane's own gates, narrowed to the priority positions: a fresh
    heartbeat that serves the desired version (as
    :func:`_issue_rollout_member_ticket` requires), and a distinct validator
    that has not scored, does not hold, and is not cooling down on a member
    whose scores plus live leases are below quorum. A member whose third score
    is already leased elsewhere, or that this validator cannot advance, does
    not hold the slot.
    """
    rollout = blocking.rollout
    heartbeat = await session.get(ValidatorHeartbeat, validator_hotkey)
    if heartbeat is None or not heartbeat_supports_version(
        heartbeat, now=now, version=rollout.desired_version
    ):
        return False
    statement, _occupancy = _rollout_member_candidates(
        rollout=rollout,
        validator_hotkey=validator_hotkey,
        now=now,
        extra_predicates=(
            BenchmarkRolloutMember.position <= rollout.priority_cohort_target,
        ),
        score_season_scope=await _desired_season_scope(session, rollout),
    )
    return (
        await session.scalar(
            statement.with_only_columns(BenchmarkRolloutMember.agent_id).limit(1)
        )
    ) is not None


async def _terminal_exhausted_rollout_tail(
    session: AsyncSession,
    *,
    rollout: BenchmarkRollout,
    member_positions: dict[UUID, int],
    incomplete_ids: set[UUID],
    counts: dict[UUID, int],
) -> set[UUID]:
    """Return the terminal scoreless tail members a rollout may suppress.

    Authority may already belong to the desired benchmark while the wider
    rescore cohort finishes. Do not leave that rollout open forever when its
    final non-priority members have exhausted every quorum validator's
    canonical retry budget with zero accepted rows. This is deliberately
    narrower than treating an exhausted ticket as a score: at most three
    members, all outside the frozen priority gate, each with zero accepted
    rows and no live or retryable canonical lease. An automatic budget
    exhaustion is enough; requiring an audited operator retry would pin the
    transition open on a member nobody will grant another lease to.
    """
    if not 1 <= len(incomplete_ids) <= MAX_EXHAUSTED_ROLLOUT_TAIL_MEMBERS:
        return set()
    if any(
        member_positions.get(agent_id, 0) <= rollout.priority_cohort_target
        or counts.get(agent_id, 0) != 0
        for agent_id in incomplete_ids
    ):
        return set()

    from ditto.db.queries.tickets import generator_round_free_ticket, ticket_attempt_cap

    tickets = list(
        await session.scalars(
            select(ValidatorTicket).where(
                ValidatorTicket.agent_id.in_(incomplete_ids),
                ValidatorTicket.bench_version == rollout.desired_version,
                # A live round lease or a round-only row is not a canonical
                # lease, so it neither proves nor refutes exhaustion.
                generator_round_free_ticket(),
            )
        )
    )
    tickets_by_agent: dict[UUID, list[ValidatorTicket]] = {
        agent_id: [] for agent_id in incomplete_ids
    }
    for ticket in tickets:
        tickets_by_agent[ticket.agent_id].append(ticket)

    for agent_tickets in tickets_by_agent.values():
        if len(agent_tickets) < SCORING_QUORUM or any(
            ticket.purpose != TicketPurpose.CANONICAL_QUORUM
            or ticket.purpose_revision <= 0
            or ticket.status != TicketStatus.EXPIRED
            or ticket.provider_outage_epoch is not None
            or ticket.attempt_count < ticket_attempt_cap(ticket)
            for ticket in agent_tickets
        ):
            return set()
    return set(incomplete_ids)


async def _activate_earned_rollout(
    session: AsyncSession,
    rollout: BenchmarkRollout,
    *,
    now: datetime,
) -> bool:
    """Close a live era's leftover collecting work.

    Authority is already sticky. Frozen tails, later holds, and later
    rejects are not activation gates: leaving the row open occupies the
    single open-rollout slot and recreates a hybrid state operators have
    to tiptoe around.
    """
    from ditto.db.queries.scores import count_ranked_quorum_agents

    count_rows = (
        await session.execute(
            select(BenchmarkRolloutMember.agent_id, func.count(Score.validator_hotkey))
            .outerjoin(
                Score,
                (Score.agent_id == BenchmarkRolloutMember.agent_id)
                & (Score.bench_version == rollout.desired_version)
                # Bench v16+: an expired season's score is not a quorum row.
                & await _desired_season_scope(session, rollout),
            )
            .where(BenchmarkRolloutMember.rollout_id == rollout.rollout_id)
            .group_by(BenchmarkRolloutMember.agent_id)
        )
    ).all()
    counts = {agent_id: int(count) for agent_id, count in count_rows}
    ranked_cohort_agents = await count_ranked_quorum_agents(
        session,
        bench_version=rollout.desired_version,
        require_v9_semantic_pass=rollout.desired_version == 9,
    )
    rollout.status = "activated"
    rollout.activated_at = now
    rollout.blocked_reason = None
    await _audit(
        session,
        rollout,
        "activated",
        {
            "bench_version": rollout.desired_version,
            "score_counts": {str(key): value for key, value in counts.items()},
            "ranked_quorum_agents": ranked_cohort_agents,
            "suppressed_tail_agent_ids": [],
            "close_reason": "desired_authority_earned",
        },
        now=now,
    )
    await session.flush()
    return True


async def maybe_activate_rollout(
    session: AsyncSession,
    rollout: BenchmarkRollout,
    *,
    now: datetime,
    inference_requirements: InferenceActivationRequirements | None = None,
) -> bool:
    """Close after authority is earned, or after leftover tails are suppressed."""
    # A superseded (or already activated) rollout is terminal and must never be
    # revived by a refresh sweep that still holds a stale reference to it.
    if rollout.status not in ("collecting", "blocked_ineligible"):
        return False
    # Seal first, before leftover-membership checks. Expanding a rescore
    # target or leaving a tail unfinished must not prevent the flip from
    # becoming durable, and must not keep a live bench in hybrid state.
    await maybe_record_desired_authority(session, rollout, now=now)
    if await desired_authority_earned(session, rollout):
        return await _activate_earned_rollout(session, rollout, now=now)
    if not await _validate_frozen_members(session, rollout, now=now):
        await session.flush()
        return False
    count_rows = (
        await session.execute(
            select(BenchmarkRolloutMember.agent_id, func.count(Score.validator_hotkey))
            .outerjoin(
                Score,
                (Score.agent_id == BenchmarkRolloutMember.agent_id)
                & (Score.bench_version == rollout.desired_version)
                # Bench v16+: an expired season's score is not a quorum row.
                & await _desired_season_scope(session, rollout),
            )
            .where(BenchmarkRolloutMember.rollout_id == rollout.rollout_id)
            .group_by(BenchmarkRolloutMember.agent_id)
        )
    ).all()
    counts: dict[UUID, int] = {agent_id: int(count) for agent_id, count in count_rows}
    # Fewer than quorum is "not ready yet"; MORE than quorum is still ready. An
    # equality test deadlocks the rollout permanently the first time any member
    # picks up a 4th score (a retry grant, an admin recovery, or a lost race),
    # with no operator escape hatch.
    member_rows = (
        await session.execute(
            select(BenchmarkRolloutMember, Agent)
            .join(Agent, Agent.agent_id == BenchmarkRolloutMember.agent_id)
            .where(BenchmarkRolloutMember.rollout_id == rollout.rollout_id)
        )
    ).all()
    if len(member_rows) != rollout.cohort_size:
        return False
    eligible_rows = [
        (member, agent)
        for member, agent in member_rows
        if agent.status not in PERMANENTLY_INELIGIBLE_MEMBER_STATUSES
    ]
    if any(
        agent.status not in (AgentStatus.SCORED, AgentStatus.LIVE)
        for _member, agent in eligible_rows
    ):
        return False
    eligible_ids = {member.agent_id for member, _agent in eligible_rows}
    member_positions = {
        member.agent_id: member.position for member, _agent in member_rows
    }
    incomplete_ids = {
        agent_id
        for agent_id in eligible_ids
        if counts.get(agent_id, 0) < SCORING_QUORUM
    }
    suppressed_tail_ids: set[UUID] = set()
    if incomplete_ids:
        suppressed_tail_ids = await _terminal_exhausted_rollout_tail(
            session,
            rollout=rollout,
            member_positions=member_positions,
            incomplete_ids=incomplete_ids,
            counts=counts,
        )
        if incomplete_ids != suppressed_tail_ids:
            return False
    # Activation is the LAST point at which the full-emission-set guarantee can
    # be enforced. Before activation, list_eligible_ledger's own threshold holds
    # the ledger on the active version until MIN_DESIRED_AUTHORITY_AGENTS agents
    # hold a ranked desired-version quorum. After activation open_rollout()
    # returns None, so desired_version is None, the ledger reads the desired
    # version unconditionally, and that threshold is bypassed entirely — an agent
    # without desired-version scores simply drops out.
    #
    # A completed member may legitimately score zero under the new contract;
    # that result must not deadlock the transition. Permanently ineligible
    # members are skipped; remaining eligible members must finish or be a
    # suppressed tail. This independent threshold proves the desired ledger
    # still has a full semantic-pass emission set before authority becomes
    # durable.
    from ditto.db.queries.scores import count_ranked_quorum_agents

    ranked_cohort_agents = await count_ranked_quorum_agents(
        session,
        bench_version=rollout.desired_version,
        require_v9_semantic_pass=rollout.desired_version == 9,
    )
    if ranked_cohort_agents < MIN_DESIRED_AUTHORITY_AGENTS:
        return False
    if not await inference_activation_ready(
        session,
        bench_version=rollout.desired_version,
        now=now,
        requirements=inference_requirements,
    ):
        return False
    rollout.status = "activated"
    rollout.activated_at = now
    rollout.blocked_reason = None
    ordered_suppressed_tail_ids = sorted(suppressed_tail_ids, key=str)
    if suppressed_tail_ids:
        await _audit(
            session,
            rollout,
            "tail_suppressed",
            {
                "agent_ids": [
                    str(agent_id) for agent_id in ordered_suppressed_tail_ids
                ],
                "maximum_agent_count": MAX_EXHAUSTED_ROLLOUT_TAIL_MEMBERS,
                "reason": "canonical retry budgets exhausted without a score",
            },
            now=now,
        )
    await _audit(
        session,
        rollout,
        "activated",
        {
            "bench_version": rollout.desired_version,
            "score_counts": {str(k): v for k, v in counts.items()},
            "ranked_quorum_agents": ranked_cohort_agents,
            "suppressed_tail_agent_ids": [
                str(agent_id) for agent_id in ordered_suppressed_tail_ids
            ],
        },
        now=now,
    )
    await session.flush()
    return True


def bench_promotion_requirement(
    *,
    emission_version: int,
    rollout_version: int,
    priority_cohort_size: int,
) -> str:
    """The remaining condition for emission authority to move, in one sentence.

    Worded from the two gates that actually implement the first flip
    (:func:`_live_desired_authority_ready`), with their live values, so the
    public explanation cannot drift from the code:

    - :func:`rollout_cohort_score_complete` over the rollout's frozen
      ``priority_cohort_target``: every position needs ``SCORING_QUORUM``
      accepted desired-version scores, permanently ineligible members and
      agent-attributable exhaustions skipped;
    - ``count_ranked_quorum_agents(desired) >= MIN_DESIRED_AUTHORITY_AGENTS``:
      the emission set (champion plus participation tail) must all hold a
      ranked desired-version quorum before any of them are ranked on it.

    During the Bench 13 rollout, scoring on v13 while v12 still paid was read
    as a stalled rollout; this is the answer to "what is it waiting for".
    """
    return (
        f"Bench v{rollout_version} scoring is in progress; Bench "
        f"v{emission_version} still controls emissions. Emission authority "
        f"moves to v{rollout_version} only once the first {priority_cohort_size} "
        "inherited priority-cohort positions each hold a complete "
        f"{SCORING_QUORUM}-score v{rollout_version} quorum (permanently "
        "ineligible members, and members whose own failure exhausted that "
        "quorum, are skipped) and at least "
        f"{MIN_DESIRED_AUTHORITY_AGENTS} agents hold a complete ranked "
        f"v{rollout_version} quorum, the champion plus the full participation "
        "tail. The whole ledger then flips at once."
    )


async def rollout_state(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    capability_version: int | None = None,
    heartbeats: Sequence[ValidatorHeartbeat] | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    rollout = await session.scalar(
        select(BenchmarkRollout).order_by(BenchmarkRollout.created_at.desc()).limit(1)
    )
    # Single source of truth for the active version: whatever the weight-setting
    # guard (`active_bench_version`) resolves. This endpoint's `active_version` is
    # what operators read and echo back as `expected_active_version` when starting
    # a rollout, so deriving it from the same authority the start guard checks means
    # the two can never disagree and spuriously 409 ("active benchmark changed").
    # In the normal open-rollout case this is identical to the row-derived value
    # (the flip predicates are equivalent when MIN_DESIRED_AUTHORITY_AGENTS ==
    # PRIORITY_COHORT_SIZE); it only reconciles the terminal/edge cases where the
    # most-recent row and the latest activated row differ.
    open_transition = (
        rollout
        if rollout is not None
        and rollout.status in ("collecting", "blocked_ineligible")
        else None
    )
    active_version = await active_bench_version(
        session, open_transition=open_transition
    )
    version = capability_version or (
        rollout.desired_version if rollout is not None else active_version
    )
    if heartbeats is None:
        heartbeats = (await session.execute(select(ValidatorHeartbeat))).scalars().all()
    capable_count = sum(
        heartbeat_supports_version(heartbeat, now=now, version=version)
        for heartbeat in heartbeats
    )
    # The authority switch is gated on this count, not on the cohort's raw score
    # counts: the whole ledger flips to the desired version only once at least
    # MIN_DESIRED_AUTHORITY_AGENTS agents hold a complete RANKED quorum there, so
    # the emission set (champion + tail) is never short. Exposing it is the only
    # way a reader can answer "when do weights switch?" without re-deriving it.
    from ditto.db.queries.scores import count_ranked_quorum_agents

    if rollout is None:
        return {
            "active_version": active_version,
            "desired_version": active_version,
            "status": "inactive",
            "capability_bench_version": version,
            # The era the fleet is ACTUALLY on, not DEFAULT_BENCH_VERSION.
            #
            # This is the "when do weights switch?" telemetry, and with no
            # rollout open it was counting quorum agents at v2 while the fleet
            # scored v7 -- answering the question about an era nobody is in.
            # The floor makes that unambiguous rather than merely stale: nothing
            # new can ever be written at v2, so the count could only shrink
            # toward the historical remainder.
            "ranked_quorum_agents": await count_ranked_quorum_agents(
                session, bench_version=active_version
            ),
            "min_ranked_quorum_agents": MIN_DESIRED_AUTHORITY_AGENTS,
            "canary_capable_validator_count": capable_count,
            # DEPRECATED alias of canary_capable_validator_count. It counts
            # validators capable of capability_bench_version, which is no longer
            # always 3. Kept because it is public API; read the new key.
            "v3_capable_validator_count": capable_count,
            "current_hybrid_top_five": [],
            "qualification_converged": False,
            "cohort_size": 0,
            "cohort_ready_count": 0,
            # No rollout row, so nothing has frozen a target yet. The size the
            # NEXT start will freeze is the operator policy, served by
            # GET /admin/queue-policy-settings.
            "rescore_cohort_target": None,
            "max_rescore_cohort_size": MAX_PERSISTED_RESCORE_COHORT_SIZE,
            "priority_cohort_size": PRIORITY_COHORT_SIZE,
            "priority_cohort_target": None,
            "priority_cohort_ready_count": 0,
            "priority_complete": False,
            # Nothing is being collected, so nothing is waiting to promote.
            "promotion_pending": False,
            "promotion_requirement": None,
            "members": [],
        }
    count_rows = (
        await session.execute(
            select(
                BenchmarkRolloutMember.agent_id,
                func.count(Score.validator_hotkey),
                Agent.status,
            )
            .join(Agent, Agent.agent_id == BenchmarkRolloutMember.agent_id)
            .outerjoin(
                Score,
                (Score.agent_id == BenchmarkRolloutMember.agent_id)
                & (Score.bench_version == rollout.desired_version)
                # Bench v16+: an expired season's score is not a quorum row.
                & await _desired_season_scope(session, rollout),
            )
            .where(BenchmarkRolloutMember.rollout_id == rollout.rollout_id)
            .group_by(BenchmarkRolloutMember.agent_id, Agent.status)
        )
    ).all()
    counts: dict[UUID, int] = {
        agent_id: int(count) for agent_id, count, _status in count_rows
    }
    member_statuses: dict[UUID, AgentStatus] = {
        agent_id: status for agent_id, _count, status in count_rows
    }
    members = (
        (
            await session.execute(
                select(BenchmarkRolloutMember)
                .where(BenchmarkRolloutMember.rollout_id == rollout.rollout_id)
                .order_by(BenchmarkRolloutMember.position)
            )
        )
        .scalars()
        .all()
    )
    current_top = await rolling_top_five(session, rollout=open_transition)
    current_top_ids = {member.agent_id for member in current_top}
    qualified_ids = {member.agent_id for member in members}
    # This rollout's frozen activation gate width.
    priority_target = rollout.priority_cohort_target
    ranked_quorum_agents = await count_ranked_quorum_agents(
        session,
        bench_version=rollout.desired_version,
        require_v9_semantic_pass=rollout.desired_version == 9,
    )
    cohort_ready_count = sum(
        counts.get(member.agent_id, 0) >= SCORING_QUORUM for member in members
    )
    priority_members = [
        member for member in members if member.position <= priority_target
    ]
    # Same first-five barrier as rollout_cohort_score_complete: a permanently
    # ineligible member, or one whose own failure exhausted the quorum, is
    # satisfied. Computed from the member/status rows already loaded above.
    priority_short = [
        member.agent_id
        for member in priority_members
        if member_statuses.get(member.agent_id)
        not in PERMANENTLY_INELIGIBLE_MEMBER_STATUSES
        and counts.get(member.agent_id, 0) < SCORING_QUORUM
    ]
    priority_ready_count = len(priority_members) - len(priority_short)
    if priority_short:
        priority_ready_count += len(
            await agent_attributable_exhausted_members(
                session, rollout=rollout, agent_ids=priority_short
            )
        )
    priority_complete = (
        len(priority_members) == priority_target
        and priority_ready_count == priority_target
    )
    # Scoring has moved to the desired version but emissions have not. A
    # collecting rollout whose desired authority is already earned resolves
    # `active_version` to the desired version, so it is correctly NOT pending
    # even though the row stays open for leftover cohort work.
    promotion_pending = (
        rollout.status in ("collecting", "blocked_ineligible")
        and rollout.desired_version > active_version
    )
    return {
        "active_version": active_version,
        "desired_version": rollout.desired_version,
        "status": rollout.status,
        "blocked_reason": rollout.blocked_reason,
        "capability_bench_version": version,
        "ranked_quorum_agents": ranked_quorum_agents,
        "min_ranked_quorum_agents": MIN_DESIRED_AUTHORITY_AGENTS,
        "canary_capable_validator_count": capable_count,
        # DEPRECATED alias of canary_capable_validator_count; see above.
        "v3_capable_validator_count": capable_count,
        "current_hybrid_top_five": [str(member.agent_id) for member in current_top],
        # Deliberately still PRIORITY_COHORT_SIZE: `current_top` is
        # `rolling_top_five`, the KOTH top five, which is a consensus quantity
        # rather than this rollout's activation gate. Swapping it for the
        # tunable target would silently redefine "converged".
        "qualification_converged": len(current_top) == PRIORITY_COHORT_SIZE
        and current_top_ids.issubset(qualified_ids),
        "cohort_size": rollout.cohort_size,
        "cohort_ready_count": cohort_ready_count,
        # What this rollout froze at start. Immune to later policy revisions,
        # so a historical rollout is always explainable by the size it aimed
        # for -- `cohort_size` is how many members it actually qualified.
        "rescore_cohort_target": rollout.rescore_cohort_target,
        "max_rescore_cohort_size": MAX_PERSISTED_RESCORE_COHORT_SIZE,
        # The gate width this rollout froze at start. Identical to
        # PRIORITY_COHORT_SIZE for every rollout that predates the setting.
        "priority_cohort_size": priority_target,
        "priority_cohort_target": priority_target,
        # Gate-one PROGRESS, not just its boolean, counted exactly as the
        # barrier counts it: a permanently ineligible member is satisfied. A
        # client re-deriving this from `members` cannot see member status, so
        # a banned leader read as "4 of 5" forever while the gate had closed.
        "priority_cohort_ready_count": priority_ready_count,
        "priority_complete": priority_complete,
        "promotion_pending": promotion_pending,
        "promotion_requirement": (
            bench_promotion_requirement(
                emission_version=active_version,
                rollout_version=rollout.desired_version,
                priority_cohort_size=priority_target,
            )
            if promotion_pending
            else None
        ),
        "members": [
            {
                "agent_id": str(member.agent_id),
                "position": member.position,
                "score_count": int(counts.get(member.agent_id, 0)),
                "currently_top_five": member.agent_id in current_top_ids,
            }
            for member in members
        ],
    }
