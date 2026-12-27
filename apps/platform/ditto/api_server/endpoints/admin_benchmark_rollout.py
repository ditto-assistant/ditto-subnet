"""Audited operator control for bounded benchmark cohort qualification."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.benchmark_contract import (
    benchmark_contract,
    benchmark_contracts,
)
from ditto.api_models.inference_concurrency_settings import InferenceConcurrencySettings
from ditto.api_server.benchmark_rollout import (
    admit_stranded_previous_era_agent,
    expand_rolling_qualification,
    inference_activation_requirements,
    qualification_candidate,
    refresh_rolling_qualification,
)
from ditto.api_server.config import InferenceProxyConfig
from ditto.api_server.datapipeline import DataPipelineError, DatasetGenerator
from ditto.api_server.dependencies import get_dataset_generator, get_session
from ditto.api_server.dueling_season_gate import dueling_season_gate, round_schedule
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.generator_competition import load_settings
from ditto.api_server.inference_concurrency_settings import settings_from_row
from ditto.api_server.inference_routing import (
    AGGREGATE_CALIBRATION_SAMPLES,
    AGGREGATE_PROVIDER,
    aggregate_profile_revision,
    benchmark_model,
)
from ditto.api_server.queue_policy_settings import (
    resolve_queue_policy_settings,
)
from ditto.db.models import (
    Agent,
    BenchmarkRollout,
    BenchmarkRolloutMember,
    BenchSwitchSettlement,
    InferenceProviderRoute,
    InferenceRoutingPolicy,
    ValidatorHeartbeat,
)
from ditto.db.queries.bench_switch import (
    BENCH_SWITCH_CARRYOVER_LIMIT,
    bench_switch_verdicts,
    stored_verdicts,
    upload_identities,
)
from ditto.db.queries.benchmark_admission import activated_rollout_for_version
from ditto.db.queries.benchmark_era_stranded import stranded_previous_era_agents
from ditto.db.queries.benchmark_rollout import (
    MIN_SCOREABLE_BENCH_VERSION,
    PRIORITY_COHORT_SIZE,
    DatasetPin,
    RolloutConflictError,
    active_bench_version,
    agent_attributable_exhausted_members,
    authority_selection_state,
    capable_validator_counts,
    create_rollout_snapshot,
    heartbeat_matches_inference_contract,
    historical_rescore_cohort,
    latest_rollouts_by_desired_version,
    open_rollout,
    rollout_for_desired_version,
    rollout_state,
    select_active_bench_version,
    supersede_open_rollout,
)
from ditto.db.queries.heartbeats import live_validator_fleet_supports_protocol
from ditto.db.queries.inference_concurrency_settings import (
    latest_inference_concurrency_settings_revision,
)
from ditto.db.queries.retry_state import classify_agent_retry_states
from ditto.db.queries.scores import payout_receipt_coverage
from ditto.db.queries.stranded_admission import (
    StrandedAgentNotFoundError,
    stranded_admission_confirmation,
    stranded_admissions,
)
from ditto_screening_protocol.dueling import is_dueling_bench_version

router = APIRouter(prefix="/admin/benchmark-rollout", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
GeneratorDep = Annotated[DatasetGenerator, Depends(get_dataset_generator)]
AdminDep = Annotated[None, Depends(require_admin)]
MINIMUM_ROLLOUT_START_VALIDATORS = 1
# Wall-clock budget for one read of the rollout status. Deliberately shorter
# than the operator console's own request timeout so a slow read comes back as
# a named 503 (or a flagged partial) from this service, rather than as a client
# abort that names no dependency and reads like an auth failure.
ROLLOUT_STATUS_BUDGET_SECONDS = 12.0

_Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3)]
_Actor = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]


class AdminRolloutSupersedeRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reason: _Reason
    actor: _Actor = "admin_api"
    confirmation: str


class AdminRolloutStartRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reason: _Reason
    actor: _Actor = "admin_api"
    confirmation: str
    expected_active_version: int


class AdminRolloutExpandRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reason: _Reason
    actor: _Actor = "admin_api"
    confirmation: str
    expected_active_version: int
    expected_current_target: int
    new_target: int


class AdminActiveContractRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reason: _Reason
    actor: _Actor = "admin_api"
    confirmation: str
    expected_active_version: int


# Heartbeat protocol 37 is the first validator release that signs a payout
# receipt with every score (#2661). Platform gates nothing on it; the console
# reports it so an operator can tell when a bench version's scores all carry
# receipts and the validator-side floor is safe to set.
PAYOUT_RECEIPT_PROTOCOL = 37


async def _payout_receipt_coverage(
    session: AsyncSession, *, bench_version: int
) -> dict[str, object]:
    """Receipt coverage of one bench version's canonical scores (#2661).

    ``MIN_PAYOUT_RECEIPT_BENCH_VERSION`` is a validator constant, so readiness is
    two facts: whether every live scorer of the version signs receipts, and
    whether its stored scores carry them. Report-only.
    """
    score_rows, with_receipt = await payout_receipt_coverage(
        session, bench_version=bench_version
    )
    return {
        "bench_version": bench_version,
        "score_rows": score_rows,
        "score_rows_with_receipt": with_receipt,
        "score_rows_without_receipt": score_rows - with_receipt,
        "required_protocol": PAYOUT_RECEIPT_PROTOCOL,
        "fleet_supports_protocol": await live_validator_fleet_supports_protocol(
            session,
            minimum_protocol=PAYOUT_RECEIPT_PROTOCOL,
            bench_version=bench_version,
            now=datetime.now(UTC),
        ),
    }


def _remaining(deadline: float) -> float:
    """Seconds left before ``deadline``, never negative enough to skip the await."""
    return max(deadline - monotonic(), 0.0)


def _parse_desired_version(desired_version: str) -> int:
    """Accept both the legacy ``/v3`` path and a bare ``/4``.

    Keeping the ``v`` prefix parseable is what preserves every already-deployed
    caller pinned to ``/admin/benchmark-rollout/v3``.
    """
    text = (
        desired_version[1:] if desired_version[:1].lower() == "v" else desired_version
    )
    if not text.isdigit():
        raise HTTPException(status_code=404, detail="unknown benchmark rollout version")
    version = int(text)
    try:
        benchmark_contract(version)
    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"benchmark version {version} has no shipped contract",
        ) from exc
    return version


def _generator_unavailable(target: int, exc: DataPipelineError) -> HTTPException:
    """502 for a generate-service that cannot render the target benchmark.

    The generator is deployed separately and pinned to a datagen release, so it
    lags this API whenever a new benchmark ships. Left unhandled this reached the
    operator as a bare 500 naming nothing -- not the dependency, not the version,
    not the fix.
    """
    return HTTPException(
        status_code=502,
        detail=(
            f"dataset generator could not render benchmark v{target} ({exc}). "
            f"Deploy the generate-service at a datagen release that ships "
            f"v{target} before starting this rollout."
        ),
    )


async def _require_rollout_start_capacity(
    session: AsyncSession,
    *,
    now: datetime,
    desired_version: int,
    routing_mode: str = "adaptive",
    reviewed_manifest_sha256: str | None = None,
) -> dict[str, object]:
    """Fail closed until one independently verified target scorer is online."""
    state = await rollout_state(session, now=now, capability_version=desired_version)
    blocker = await _rollout_start_capacity_blocker(
        session,
        now=now,
        desired_version=desired_version,
        capable=int(state["canary_capable_validator_count"]),
        routing_mode=routing_mode,
        reviewed_manifest_sha256=reviewed_manifest_sha256,
    )
    if blocker is not None:
        raise HTTPException(status_code=409, detail=blocker)
    return state


async def _rollout_start_capacity_blocker(
    session: AsyncSession,
    *,
    now: datetime,
    desired_version: int,
    capable: int,
    routing_mode: str,
    reviewed_manifest_sha256: str | None,
) -> str | None:
    """Return the exact read-only blocker enforced by the rollout POST."""
    if capable < MINIMUM_ROLLOUT_START_VALIDATORS:
        return (
            f"benchmark v{desired_version} rollout requires at least "
            f"{MINIMUM_ROLLOUT_START_VALIDATORS} fresh, identity-matched "
            f"v{desired_version} scorer validators"
        )
    if desired_version >= 7:
        model = benchmark_model(desired_version)
        requires_route_calibration = benchmark_contract(
            desired_version
        ).requires_inference_route_calibration
        if not requires_route_calibration:
            route_statement = (
                select(InferenceProviderRoute)
                .join(
                    InferenceRoutingPolicy,
                    InferenceRoutingPolicy.model == InferenceProviderRoute.model,
                )
                .where(
                    InferenceProviderRoute.model == model,
                    InferenceProviderRoute.status.in_(("discovered", "healthy")),
                    (
                        InferenceProviderRoute.provider == AGGREGATE_PROVIDER
                        if routing_mode == "aggregate_throughput"
                        else InferenceRoutingPolicy.enabled.is_(True)
                    ),
                    (
                        InferenceProviderRoute.profile_revision
                        == aggregate_profile_revision(
                            model, bench_version=desired_version
                        )
                        if routing_mode == "aggregate_throughput"
                        else InferenceProviderRoute.provider.is_not(None)
                    ),
                )
            )
        else:
            route_statement = (
                select(InferenceProviderRoute)
                .join(
                    InferenceRoutingPolicy,
                    InferenceRoutingPolicy.model == InferenceProviderRoute.model,
                )
                .where(
                    InferenceProviderRoute.model == model,
                    (
                        InferenceRoutingPolicy.enabled.is_(True)
                        if routing_mode == "adaptive"
                        else InferenceProviderRoute.provider == AGGREGATE_PROVIDER
                    ),
                    (
                        InferenceProviderRoute.profile_revision
                        == aggregate_profile_revision(
                            model, bench_version=desired_version
                        )
                        if routing_mode == "aggregate_throughput"
                        else InferenceProviderRoute.provider.is_not(None)
                    ),
                    InferenceProviderRoute.status.in_(("discovered", "healthy")),
                    InferenceProviderRoute.calibration_status == "eligible",
                    InferenceProviderRoute.calibration_tool_accuracy
                    >= InferenceRoutingPolicy.min_tool_accuracy,
                    InferenceProviderRoute.calibration_composite
                    >= InferenceRoutingPolicy.min_composite,
                    (
                        InferenceProviderRoute.calibration_sample_count
                        == AGGREGATE_CALIBRATION_SAMPLES
                        if routing_mode == "aggregate_throughput"
                        else InferenceProviderRoute.calibration_sample_count
                        >= InferenceRoutingPolicy.min_calibration_samples
                    ),
                    InferenceProviderRoute.calibration_manifest_sha256.is_not(None),
                )
            )
            if reviewed_manifest_sha256 is not None:
                route_statement = route_statement.where(
                    InferenceProviderRoute.calibration_manifest_sha256
                    == reviewed_manifest_sha256
                )
        candidate_routes = list(await session.scalars(route_statement))
        if not candidate_routes:
            return (
                f"benchmark v{desired_version} rollout requires its exact "
                "inference route"
                if not requires_route_calibration
                else f"benchmark v{desired_version} rollout requires at least one "
                "healthy reviewed inference calibration"
            )
        heartbeats = list(await session.scalars(select(ValidatorHeartbeat)))
        route_contracts = {
            (
                str(row.calibration_manifest_sha256),
                row.provider,
                row.profile_revision,
            )
            for row in candidate_routes
            if row.model == model
        }
        matching_identity = False
        for heartbeat in heartbeats:
            if heartbeat_matches_inference_contract(
                heartbeat,
                now=now,
                bench_version=desired_version,
                model=model,
                route_contracts=route_contracts,
            ):
                matching_identity = True
                break
        if not matching_identity:
            return (
                f"benchmark v{desired_version} rollout requires a fresh compatible "
                "validator for the selected inference route"
                if not requires_route_calibration
                else f"benchmark v{desired_version} rollout requires a capable "
                "validator whose exact route and manifest match an eligible "
                "inference calibration"
            )
    return None


def _inference_proxy_start_blocker(
    desired_version: int, inference_config: InferenceProxyConfig | None
) -> str | None:
    """Return the proxy/config blocker shared by preview and execution."""
    if desired_version < 7 or inference_config is None:
        return None
    requires_route_calibration = benchmark_contract(
        desired_version
    ).requires_inference_route_calibration
    if (
        not inference_config.enabled
        or inference_config.openrouter_api_key is None
        or (
            requires_route_calibration
            and inference_config.reviewed_calibration_manifest_sha256 is None
        )
    ):
        suffix = (
            " and a deployed reviewed calibration manifest"
            if requires_route_calibration
            else " and its provider key"
        )
        return (
            f"benchmark v{desired_version} rollout requires the enabled platform "
            f"inference proxy{suffix}"
        )
    return None


DECISION_LANE_MIN_BENCH_VERSION = 15
"""The first bench version whose scored runs carry the locked decision lane."""


async def _decision_lane_start_blocker(
    session: AsyncSession,
    desired_version: int,
    inference_config: InferenceProxyConfig | None,
    settings_cache: dict[str, InferenceConcurrencySettings] | None = None,
) -> str | None:
    """A v15+ rollout needs the operator's decision lane on with a pinned model.

    v15 scored grants carry the lane (``_decision_grant_stamps``); opening a
    rollout while the board is off would score the cohort without the lane the
    contract promises, so the start is refused until the board pins a model.
    Like the proxy blocker, it applies only where an inference proxy config is
    bound (the running API), never to a config-free direct call.
    """
    if desired_version < DECISION_LANE_MIN_BENCH_VERSION or inference_config is None:
        return None
    # One status read evaluates every decision-lane contract (v15 and later);
    # the caller passes one cache so the settings row is read once per read,
    # not once per shipped contract.
    if settings_cache is not None and "settings" in settings_cache:
        settings = settings_cache["settings"]
    else:
        settings = settings_from_row(
            await latest_inference_concurrency_settings_revision(session)
        )
        if settings_cache is not None:
            settings_cache["settings"] = settings
    lane = settings.decision_lane
    if not lane.enabled or lane.model is None:
        return (
            f"benchmark v{desired_version} rollout requires the decision lane "
            "enabled with a pinned model (set_inference_concurrency_settings "
            "decision_lane)"
        )
    return None


async def _dueling_start_blocker(
    session: AsyncSession,
    desired_version: int,
    inference_config: InferenceProxyConfig | None = None,
) -> str | None:
    """A v16+ (dueling) rollout needs a dueling season to be able to open.

    Every v16+ ticket leases only with a ready slice from an open dueling
    season, and a season opens only while ``dueling_enabled`` is on and the
    competition is not off (``dueling_seasons.dueling_target``). Opening the
    rollout without them would admit a cohort whose every lease answers 503,
    so the start is refused. Unlike the proxy and decision-lane blockers this
    is not about inference, so it applies on every call path.
    """
    del inference_config  # Same call shape as the other config blockers.
    if not is_dueling_bench_version(desired_version):
        return None
    settings = (await load_settings(session)).settings
    if settings.mode == "off" or not settings.dueling_enabled:
        return (
            f"benchmark v{desired_version} rollout requires dueling_enabled with "
            "the generator competition on (set_generator_competition_settings); "
            "its tickets lease only with a ready dueling slice"
        )
    return None


def _require_confirmation(actual: str, *, action: str, version: int) -> None:
    expected = f"{action} BENCHMARK V{version}"
    if actual != expected:
        raise HTTPException(
            status_code=409,
            detail=f'type "{expected}" exactly to confirm this operation',
        )


@router.get("")
async def get_rollout_control(
    _: AdminDep,
    session: SessionDep,
    request: Request,
) -> dict[str, object]:
    """Advertise shipped targets and durable state without changing either.

    Strictly read-only and deadline-bounded. Nothing here renders a dataset,
    calls the generate-service, or writes a row: the operator console loads this
    on every page view, and a rollout only ever moves on a deliberate POST.

    The per-contract validator count comes from one heartbeat read rather than a
    full :func:`rollout_state` per shipped contract. The qualification lookups
    that remain are the genuinely heavy part, so they run under the request's
    remaining budget and degrade to an empty, explicitly-flagged list instead of
    holding the whole page hostage. Empty is the fail-closed answer: the console
    offers no activation it cannot prove is qualified.
    """
    deadline = monotonic() + ROLLOUT_STATUS_BUDGET_SECONDS
    contracts = benchmark_contracts()
    try:
        async with asyncio.timeout(_remaining(deadline)):
            state = await rollout_state(session)
            state["retry_diagnostics"] = await rollout_retry_diagnostics(session)
            capability_counts = await capable_validator_counts(
                session, versions=[contract.version for contract in contracts]
            )
            season_gate = await dueling_season_gate(
                session,
                schedule=(
                    round_schedule(request.app.state) if request is not None else None
                ),
                now=datetime.now(UTC),
                active_version=int(state["active_version"]),
            )
    except TimeoutError as exc:
        await session.invalidate()
        raise HTTPException(
            status_code=503,
            detail=(
                "benchmark rollout status exceeded its "
                f"{ROLLOUT_STATUS_BUDGET_SECONDS:.0f}s read budget. The platform "
                "database, not the operator token, is the dependency to check."
            ),
        ) from exc
    active = int(state["active_version"])
    degraded: list[str] = []
    # Bounded on its own, before the heavy qualification loop, so a slow
    # qualification read cannot starve it; an overrun names the section.
    payout_coverage: dict[str, object] | None = None
    try:
        async with asyncio.timeout(_remaining(deadline)):
            payout_coverage = await _payout_receipt_coverage(
                session, bench_version=active
            )
    except TimeoutError:
        await session.invalidate()
        degraded.append("payout_receipt_coverage")
    # Above the active version AND at or above the floor. The second half is
    # not redundant when the ledger has no activation on record: `active` then
    # falls back to the floor, but a console that listed every shipped contract
    # above it would still offer retired targets that the start path now
    # refuses. Do not offer what cannot be started.
    targets = [
        contract.version
        for contract in contracts
        if contract.version > active and contract.version >= MIN_SCOREABLE_BENCH_VERSION
    ]
    candidates: list[dict[str, object]] = []
    start_readiness: dict[int, tuple[bool, list[str]]] = {}
    lane_settings_cache: dict[str, InferenceConcurrencySettings] = {}
    try:
        async with asyncio.timeout(_remaining(deadline)):
            rollouts_by_version = await latest_rollouts_by_desired_version(
                session, desired_versions=targets
            )
            for version in targets:
                candidates.append(
                    await authority_selection_state(
                        session,
                        bench_version=version,
                        rollout_by_version=rollouts_by_version,
                    )
                )
                blockers: list[str] = []
                inference_config = (
                    request.app.state.config.inference_proxy
                    if request is not None
                    else None
                )
                config_blocker = _inference_proxy_start_blocker(
                    version, inference_config
                )
                if config_blocker is None:
                    config_blocker = await _decision_lane_start_blocker(
                        session, version, inference_config, lane_settings_cache
                    )
                if config_blocker is None:
                    config_blocker = await _dueling_start_blocker(
                        session, version, inference_config
                    )
                if config_blocker is not None:
                    blockers.append(config_blocker)
                else:
                    blocker = await _rollout_start_capacity_blocker(
                        session,
                        now=datetime.now(UTC),
                        desired_version=version,
                        capable=capability_counts[version],
                        routing_mode=(
                            inference_config.routing_mode
                            if inference_config is not None
                            else "adaptive"
                        ),
                        reviewed_manifest_sha256=(
                            inference_config.reviewed_calibration_manifest_sha256
                            if version >= 7 and inference_config is not None
                            else None
                        ),
                    )
                    if blocker is not None:
                        blockers.append(blocker)
                start_readiness[version] = (not blockers, blockers)
    except TimeoutError:
        await session.invalidate()
        candidates = []
        start_readiness = {}
        degraded.extend(["active_contract_candidates", "start_readiness"])
    return {
        **state,
        "contracts": [
            {
                "version": contract.version,
                "minimum_screening_policy_version": (
                    contract.minimum_screening_policy_version
                ),
                "requires_screened_image": contract.requires_screened_image,
                "capable_validator_count": capability_counts[contract.version],
                "start_ready": start_readiness.get(contract.version, (False, []))[0],
                "start_blockers": start_readiness.get(contract.version, (False, []))[1],
            }
            for contract in contracts
        ],
        "available_target_versions": targets,
        "active_contract_candidates": candidates,
        "dueling_season": (
            {
                "bench_version": season_gate.bench_version,
                "open": season_gate.open,
                "next_round_epoch": season_gate.next_round_epoch,
                "next_opens_at": (
                    season_gate.next_opens_at.isoformat()
                    if season_gate.next_opens_at is not None
                    else None
                ),
                "scheduled": season_gate.scheduled,
            }
            if season_gate is not None
            else None
        ),
        "payout_receipt_coverage": payout_coverage,
        "degraded_sections": degraded,
    }


async def rollout_retry_diagnostics(session: AsyncSession) -> list[dict[str, object]]:
    """Explain parked cohort work using the same read-only gates as recovery.

    Durable rollout status is not a dispatch diagnosis: collecting can require
    an operator after fail-once exhaustion. Do not change status, mint grants,
    or reuse qualification_blockers (which describes screening enrollment).
    """
    rollout = await open_rollout(session)
    if rollout is None:
        return []
    rows = (
        await session.execute(
            select(Agent, BenchmarkRolloutMember.position)
            .join(
                BenchmarkRolloutMember,
                BenchmarkRolloutMember.agent_id == Agent.agent_id,
            )
            .where(BenchmarkRolloutMember.rollout_id == rollout.rollout_id)
            .order_by(BenchmarkRolloutMember.position)
        )
    ).all()
    states = await classify_agent_retry_states(
        session,
        agents=[agent for agent, _position in rows],
        now=datetime.now(UTC),
        require_work_available_validator=True,
        rollout=rollout,
        canonical_version=rollout.desired_version,
    )
    resolved = await agent_attributable_exhausted_members(
        session,
        rollout=rollout,
        agent_ids=[
            agent.agent_id
            for agent, position in rows
            if position <= rollout.priority_cohort_target
        ],
    )
    return [
        {
            "agent_id": str(agent.agent_id),
            "agent_name": agent.name,
            "bench_version": retry.bench_version,
            # A member its own failure closed out no longer gates the flip.
            "blocks_activation": position <= rollout.priority_cohort_target
            and agent.agent_id not in resolved,
            "state": retry.state,
            "score_count": retry.score_count,
            "recovery_allowed": retry.recovery_allowed,
            "blocking_reason": retry.blocking_reason,
            "earliest_retry_after": retry.earliest_retry_after,
        }
        for agent, position in rows
        if (retry := states.get(agent.agent_id)) is not None
        and retry.bench_version == rollout.desired_version
    ]


class StrandedEraAgentRow(BaseModel):
    """One scored previous-era submission the active era does not admit."""

    agent_id: UUID
    agent_name: str
    agent_version: int | None
    miner_hotkey: str
    owner_key: str
    status: str
    submitted_at: datetime
    first_screening_pass_at: datetime | None
    previous_score_count: int
    previous_median_composite: float | None
    previous_finalized: bool
    has_active_dataset: bool
    queue_withdrawn: bool
    cohort_sibling_agent_id: UUID | None
    owner_best_stranded: bool
    reason: Literal["owner_in_cohort", "owner_outside_cohort"]


class StrandedEraRolloutSummary(BaseModel):
    rollout_id: UUID
    from_version: int
    desired_version: int
    status: str
    created_at: datetime
    activated_at: datetime | None
    cohort_size: int


class StrandedEraResponse(BaseModel):
    """Scored previous-era work with no admission path into the active era."""

    active_bench_version: int
    previous_bench_version: int | None
    rollout: StrandedEraRolloutSummary | None
    prev_gen_carryover_enabled: bool
    total: int
    owner_count: int
    finalized_count: int
    owner_in_cohort_count: int
    owner_outside_cohort_count: int
    truncated: bool
    limit: int
    offset: int
    items: list[StrandedEraAgentRow]


@router.get("/stranded-previous-era", response_model=StrandedEraResponse)
async def get_stranded_previous_era(
    _: AdminDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
    owner_best_only: bool = False,
) -> StrandedEraResponse:
    """List scored previous-era submissions the active benchmark era excludes.

    Read-only. These are ``scored``/``live`` submissions with accepted scores
    on the admission rollout's ``from_version``, no active-version score, and
    no admission disjunct (not a frozen cohort member, not carryover, not
    first queued in the new era, no audited contract refresh). By design no
    active-version dataset is pinned for them and no validator leases them, so
    they are absent from the active leaderboard. Registered before
    ``/{desired_version}`` so the literal path wins.
    """

    report = await stranded_previous_era_agents(session)
    settings = await resolve_queue_policy_settings(session)
    items = [
        item for item in report.items if item.owner_best_stranded or not owner_best_only
    ]
    rollout = report.rollout
    return StrandedEraResponse(
        active_bench_version=report.active_bench_version,
        previous_bench_version=rollout.from_version if rollout is not None else None,
        rollout=(
            StrandedEraRolloutSummary(
                rollout_id=rollout.rollout_id,
                from_version=rollout.from_version,
                desired_version=rollout.desired_version,
                status=rollout.status,
                created_at=rollout.created_at,
                activated_at=rollout.activated_at,
                cohort_size=rollout.cohort_size,
            )
            if rollout is not None
            else None
        ),
        prev_gen_carryover_enabled=settings.prev_gen_carryover.enabled,
        total=len(items),
        owner_count=report.owner_count,
        finalized_count=report.finalized_count,
        owner_in_cohort_count=report.owner_in_cohort_count,
        owner_outside_cohort_count=report.owner_outside_cohort_count,
        truncated=report.truncated,
        limit=limit,
        offset=offset,
        items=[
            StrandedEraAgentRow(**asdict(item))
            for item in items[offset : offset + limit]
        ],
    )


class BenchSwitchUploadRow(BaseModel):
    """One upload that was still waiting for scores at a bench switch."""

    agent_id: UUID
    agent_name: str
    miner_hotkey: str
    miner_coldkey: str | None
    fee_paid_rao: int | None
    score_count: int
    outcome: Literal["carried", "closed", "needs_credit"]
    reason: Literal[
        "no_fair_try",
        "agent_failure",
        "replaced_by_newer_upload",
        "carryover_full",
        "cannot_run_on_new_bench",
    ]
    credit_granted: bool


class BenchSwitchResponse(BaseModel):
    """What a bench switch did, or would do now, with waiting uploads."""

    #: ``preview``: the switch is still open, so the rows can change.
    #: ``pending``: it activated and settles when the old leases are done; the
    #: rows are what it would do now. ``settled``: the stored decisions.
    #: ``not_tracked``: it activated before this existed and is never settled.
    state: Literal["preview", "pending", "settled", "not_tracked"]
    from_version: int
    desired_version: int
    activated_at: datetime | None
    settled_at: datetime | None
    carryover_limit: int
    counts: dict[str, int]
    uploads: list[BenchSwitchUploadRow]


@router.get("/switch-carryover", response_model=BenchSwitchResponse)
async def get_bench_switch_carryover(
    _: AdminDep,
    session: SessionDep,
    desired_version: Annotated[int | None, Query(ge=1)] = None,
) -> BenchSwitchResponse:
    """Which waiting uploads a bench switch carries, closes or owes a credit.

    Defaults to the open switch, else the newest activated one. Read-only.
    Registered before ``/{desired_version}`` so the literal path wins.
    """
    rollout: BenchmarkRollout | None
    if desired_version is not None:
        rollout = await rollout_for_desired_version(
            session, desired_version=desired_version
        )
    else:
        rollout = await open_rollout(session) or await activated_rollout_for_version(
            session, bench_version=await active_bench_version(session)
        )
    if rollout is None:
        raise HTTPException(status_code=404, detail="no benchmark switch found")
    settlement = await session.get(BenchSwitchSettlement, rollout.rollout_id)
    state: Literal["preview", "pending", "settled", "not_tracked"]
    if settlement is not None:
        state = "settled" if settlement.settled_at is not None else "pending"
    elif rollout.status in ("collecting", "blocked_ineligible"):
        state = "preview"
    else:
        state = "not_tracked"
    verdicts = []
    if state == "settled":
        verdicts = await stored_verdicts(session, rollout_id=rollout.rollout_id)
    elif state != "not_tracked":
        verdicts = await bench_switch_verdicts(session, rollout=rollout)
    known = await upload_identities(
        session, agent_ids=[row.agent_id for row in verdicts]
    )
    uploads = [
        BenchSwitchUploadRow(
            agent_id=row.agent_id,
            agent_name=known[row.agent_id].agent_name,
            miner_hotkey=row.miner_hotkey,
            miner_coldkey=known[row.agent_id].miner_coldkey,
            fee_paid_rao=known[row.agent_id].amount_rao,
            score_count=row.score_count,
            outcome=row.outcome,
            reason=row.reason,
            credit_granted=known[row.agent_id].credit_granted,
        )
        for row in verdicts
    ]
    return BenchSwitchResponse(
        state=state,
        from_version=rollout.from_version,
        desired_version=rollout.desired_version,
        activated_at=rollout.activated_at,
        settled_at=settlement.settled_at if settlement is not None else None,
        carryover_limit=BENCH_SWITCH_CARRYOVER_LIMIT,
        counts={
            outcome: sum(row.outcome == outcome for row in uploads)
            for outcome in ("carried", "closed", "needs_credit")
        },
        uploads=uploads,
    )


class AdminStrandedAdmissionRequest(BaseModel):
    """Guards for admitting ONE stranded previous-era submission."""

    model_config = ConfigDict(extra="ignore")
    reason: _Reason
    actor: _Actor = "admin_api"
    confirmation: str
    expected_active_version: int
    expected_sha256: Annotated[
        str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9a-fA-F]{64}$")
    ]
    expected_previous_score_count: int = Field(ge=1)
    category: Literal["ditto_fault", "owner_policy"] | None = None
    """Why this free admission is granted, audited so free admissions can be
    counted against paid readmissions (SN-485). Omitted reads as
    ``unspecified``."""


class StrandedAdmissionTicketRow(BaseModel):
    validator_hotkey: str
    slot_id: str
    status: str
    purpose: str
    issued_at: datetime
    deadline: datetime
    attempt_count: int


class StrandedAdmissionRow(BaseModel):
    """One audited stranded admission and its live active-era effect."""

    agent_id: UUID
    agent_name: str
    miner_hotkey: str
    status: str
    admitted_at: datetime
    actor: str | None
    reason: str | None
    origin: str = "operator_stranded_admission"
    """``operator_stranded_admission`` (free, operator) or ``paid_readmission``
    (the miner's self-serve paid readmission)."""
    category: str | None = None
    """``ditto_fault``, ``owner_policy``, ``unspecified`` or ``paid``; null on
    an admission from before SN-485."""
    payment_ref: dict[str, Any] | None = None
    """For a paid readmission: the proof (``block_hash``,
    ``extrinsic_index``), ``amount_rao`` and ``funding``."""
    position: int | None
    agent_sha256: str | None
    previous_bench_version: int | None
    previous_score_count: int | None
    previous_median_composite: float | None
    dataset_sha256: str | None
    is_member: bool
    admitted: bool
    active_score_count: int
    active_median_composite: float | None
    first_lease_at: datetime | None
    live_lease_count: int
    ticket_state: Literal[
        "awaiting_first_lease", "leased", "awaiting_next_lease", "quorum_complete"
    ]
    tickets: list[StrandedAdmissionTicketRow]


class StrandedAdmissionsResponse(BaseModel):
    active_bench_version: int
    rollout_id: UUID | None
    total: int
    items: list[StrandedAdmissionRow]


class StrandedAdmissionReceipt(BaseModel):
    rollout_id: UUID
    bench_version: int
    position: int
    dataset_sha256: str
    seed_source: str
    rendered: bool


class StrandedAdmissionResponse(BaseModel):
    admission: StrandedAdmissionReceipt
    effect: StrandedAdmissionRow


async def _stranded_admissions_response(
    session: AsyncSession, *, agent_id: UUID | None
) -> StrandedAdmissionsResponse:
    report = await stranded_admissions(
        session, now=datetime.now(UTC), agent_id=agent_id
    )
    return StrandedAdmissionsResponse(
        active_bench_version=report.active_bench_version,
        rollout_id=report.rollout.rollout_id if report.rollout is not None else None,
        total=len(report.items),
        items=[
            StrandedAdmissionRow(
                **{
                    **asdict(item),
                    "tickets": [
                        StrandedAdmissionTicketRow(**asdict(ticket))
                        for ticket in item.tickets
                    ],
                }
            )
            for item in report.items
        ],
    )


@router.get(
    "/stranded-previous-era/admissions", response_model=StrandedAdmissionsResponse
)
async def get_stranded_admissions(
    _: AdminDep,
    session: SessionDep,
    agent_id: UUID | None = None,
) -> StrandedAdmissionsResponse:
    """Read every audited stranded admission on the active era and its effect.

    Read-only. ``admitted`` is the live admission predicate; ``ticket_state``
    and ``tickets`` show active-version lease progress toward quorum, and
    ``first_lease_at`` is the earliest active-version lease.
    """

    return await _stranded_admissions_response(session, agent_id=agent_id)


@router.post(
    "/stranded-previous-era/{agent_id}/admit",
    response_model=StrandedAdmissionResponse,
)
async def admit_stranded_previous_era(
    _: AdminDep,
    session: SessionDep,
    generator: GeneratorDep,
    agent_id: UUID,
    payload: AdminStrandedAdmissionRequest,
) -> StrandedAdmissionResponse:
    """Admit ONE stranded previous-era submission onto the activated era.

    Guards: the exact confirmation phrase, the expected active version, the
    exact artifact SHA, the expected previous-era score count, membership of
    the stranded list (scored/live, previous-era scores, no active score, no
    admission path), not withdrawn, and a screened image the active contract
    can lease. Pins the active-version dataset, appends the agent to the
    activated rollout after its frozen cohort, and audits actor and reason, so
    the post-activation top-up lane leases it out of ``scored``.
    """
    expected_confirmation = stranded_admission_confirmation(
        agent_id, payload.expected_active_version
    )
    if payload.confirmation != expected_confirmation:
        raise HTTPException(
            status_code=409,
            detail=f'type "{expected_confirmation}" exactly to confirm this operation',
        )
    try:
        result = await admit_stranded_previous_era_agent(
            session,
            generator=generator,
            now=datetime.now(UTC),
            agent_id=agent_id,
            expected_active_version=payload.expected_active_version,
            expected_sha256=payload.expected_sha256.lower(),
            expected_previous_score_count=payload.expected_previous_score_count,
            actor=payload.actor,
            reason=payload.reason,
            category=payload.category or "unspecified",
        )
    except StrandedAgentNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DataPipelineError as exc:
        raise _generator_unavailable(payload.expected_active_version, exc) from exc
    except RolloutConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    effects = await _stranded_admissions_response(session, agent_id=agent_id)
    if not effects.items:
        raise HTTPException(
            status_code=500, detail="admission committed but its audit row is missing"
        )
    return StrandedAdmissionResponse(
        admission=StrandedAdmissionReceipt(
            rollout_id=result.rollout_id,
            bench_version=result.bench_version,
            position=result.position,
            dataset_sha256=result.dataset_sha256,
            seed_source=result.seed_source,
            rendered=result.rendered,
        ),
        effect=effects.items[0],
    )


@router.get("/{desired_version}")
async def get_rollout(
    _: AdminDep,
    session: SessionDep,
    desired_version: str,
) -> dict[str, object]:
    """Return rollout telemetry without starting or refreshing qualification."""
    target = _parse_desired_version(desired_version)
    return await rollout_state(session, capability_version=target)


@router.post("/{desired_version}/supersede")
async def supersede_rollout(
    _: AdminDep,
    session: SessionDep,
    desired_version: str,
    payload: AdminRolloutSupersedeRequest,
) -> dict[str, object]:
    """Terminally abandon the open rollout so a newer one can be opened.

    Refuses an activated rollout: activation already moved chain weights and
    released the superseded corpus, so it is history, not state.
    """
    target = _parse_desired_version(desired_version)
    _require_confirmation(payload.confirmation, action="SUPERSEDE", version=target)
    now = datetime.now(UTC)
    try:
        rollout = await supersede_open_rollout(
            session, actor=payload.actor, reason=payload.reason, now=now
        )
    except RolloutConflictError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if rollout is None:
        await session.rollback()
        raise HTTPException(
            status_code=409, detail="no open benchmark rollout to supersede"
        )
    if rollout.desired_version != target:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail=(
                f"the open rollout targets v{rollout.desired_version}, not v{target}"
            ),
        )
    await session.commit()
    return await rollout_state(session, capability_version=target)


@router.post("/{desired_version}/expand")
async def expand_rollout(
    _: AdminDep,
    session: SessionDep,
    generator: GeneratorDep,
    desired_version: str,
    payload: AdminRolloutExpandRequest,
) -> dict[str, object]:
    """Explicitly append a larger ordered suffix to one open rollout."""
    target = _parse_desired_version(desired_version)
    expected_confirmation = f"EXPAND BENCHMARK V{target} TO {payload.new_target}"
    if payload.confirmation != expected_confirmation:
        raise HTTPException(
            status_code=409,
            detail=f'type "{expected_confirmation}" exactly to confirm this operation',
        )
    try:
        result = await expand_rolling_qualification(
            session,
            generator=generator,
            now=datetime.now(UTC),
            desired_version=target,
            expected_active_version=payload.expected_active_version,
            expected_current_target=payload.expected_current_target,
            new_target=payload.new_target,
            actor=payload.actor,
            reason=payload.reason,
        )
    except DataPipelineError as exc:
        raise _generator_unavailable(target, exc) from exc
    except RolloutConflictError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    state = await rollout_state(session, capability_version=target)
    state["expansion"] = {
        "previous_target": result.previous_target,
        "new_target": result.new_target,
        "appended_members": result.appended_members,
    }
    return state


@router.post("/{desired_version}/select-active")
async def select_active_contract(
    _: AdminDep,
    session: SessionDep,
    desired_version: str,
    payload: AdminActiveContractRequest,
    request: Request = None,  # type: ignore[assignment]
) -> dict[str, object]:
    """Select a fully qualified superseded contract as weight authority."""
    target = _parse_desired_version(desired_version)
    _require_confirmation(payload.confirmation, action="ACTIVATE", version=target)
    current = await active_bench_version(session)
    if payload.expected_active_version != current:
        raise HTTPException(
            status_code=409,
            detail=(
                "active benchmark changed: expected "
                f"v{payload.expected_active_version}, found v{current}"
            ),
        )
    try:
        await select_active_bench_version(
            session,
            bench_version=target,
            actor=payload.actor,
            reason=payload.reason,
            now=datetime.now(UTC),
            inference_requirements=inference_activation_requirements(
                (
                    request.app.state.config.inference_proxy
                    if request is not None
                    else None
                ),
                bench_version=target,
            ),
        )
    except RolloutConflictError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    return await get_rollout_control(None, session, request)


@router.post("/{desired_version}")
async def start_rollout(
    _: AdminDep,
    session: SessionDep,
    generator: GeneratorDep,
    desired_version: str,
    payload: AdminRolloutStartRequest,
    request: Request = None,  # type: ignore[assignment]
) -> dict[str, object]:
    """Seed the bounded historical rescore cohort and target datasets."""
    target = _parse_desired_version(desired_version)
    _require_confirmation(payload.confirmation, action="START", version=target)
    # The retired-era floor, named before anything else touches the database.
    #
    # ``benchmark_rollout_desired_floor`` would refuse the INSERT anyway, but a
    # CheckViolation escaping here is an unhandled IntegrityError -- a 500 on an
    # operator action, with the constraint name as the only explanation. The
    # forward-only guard below already answers this shape of mistake with a 409
    # naming both versions, and so should this one.
    if target < MIN_SCOREABLE_BENCH_VERSION:
        raise HTTPException(
            status_code=409,
            detail=(
                f"benchmark v{target} is retired; a rollout can only target "
                f"v{MIN_SCOREABLE_BENCH_VERSION} or later"
            ),
        )
    from_version = await active_bench_version(session)
    if payload.expected_active_version != from_version:
        raise HTTPException(
            status_code=409,
            detail=(
                "active benchmark changed: expected "
                f"v{payload.expected_active_version}, found v{from_version}"
            ),
        )
    # Idempotence first: a rollout already targeting this version is returned
    # as-is, whatever it started from. Only then does the forward-only guard
    # apply, so re-POSTing an already-activated version is not a 409.
    existing = await rollout_for_desired_version(session, desired_version=target)
    if (
        existing is not None
        and existing.status == "superseded"
        and existing.from_version != from_version
    ):
        # A recovered authority creates a new transition lineage. The terminal
        # superseded row remains immutable history; it must not make the fresh
        # active->target transition look idempotently complete.
        existing = None
    if existing is None and target <= from_version:
        raise HTTPException(
            status_code=409,
            detail=(
                f"cannot start benchmark {target} rollout while "
                f"active benchmark is {from_version}"
            ),
        )
    if existing is not None:
        await session.rollback()  # close the read-only autobegin before the service
        # This refresh renders datasets too, so a lagging generate-service fails
        # here exactly as it does on the fresh-start path below. Re-POSTing a
        # version whose rollout already exists is the natural operator retry, so
        # it must not be the one route that still answers with an opaque 500.
        #
        # Unlike validator/screener ingest -- which deliberately swallow this so a
        # renderer outage cannot fail an already-committed score or verdict -- an
        # admin POST exists to report whether the action succeeded, so it surfaces.
        try:
            await refresh_rolling_qualification(
                session,
                generator=generator,
                now=datetime.now(UTC),
                inference_config=(
                    request.app.state.config.inference_proxy
                    if request is not None
                    else None
                ),
            )
        except DataPipelineError as exc:
            raise _generator_unavailable(target, exc) from exc
        return await rollout_state(session, capability_version=target)
    now = datetime.now(UTC)
    inference_config = (
        request.app.state.config.inference_proxy if request is not None else None
    )
    config_blocker = _inference_proxy_start_blocker(target, inference_config)
    if config_blocker is None:
        config_blocker = await _decision_lane_start_blocker(
            session, target, inference_config
        )
    if config_blocker is None:
        config_blocker = await _dueling_start_blocker(session, target, inference_config)
    if config_blocker is not None:
        raise HTTPException(status_code=409, detail=config_blocker)
    await _require_rollout_start_capacity(
        session,
        now=now,
        desired_version=target,
        routing_mode=(
            inference_config.routing_mode
            if inference_config is not None
            else "adaptive"
        ),
        reviewed_manifest_sha256=(
            inference_config.reviewed_calibration_manifest_sha256
            if target >= 7 and inference_config is not None
            else None
        ),
    )
    # Read the operator policy exactly once, here, and freeze it onto the
    # rollout below. Everything downstream (backfill, blockers, telemetry) reads
    # the frozen value, so a later revision cannot resize this rollout.
    queue_policy = await resolve_queue_policy_settings(session)
    rescore_cohort_target = queue_policy.rescore_cohort_size
    priority_cohort_target = queue_policy.priority_cohort_size
    members = await historical_rescore_cohort(
        session, source_version=from_version, limit=rescore_cohort_target
    )
    if len(members) < PRIORITY_COHORT_SIZE:
        raise HTTPException(
            status_code=409,
            detail=(
                f"benchmark v{target} rollout requires "
                f"{PRIORITY_COHORT_SIZE} eligible distinct miners"
            ),
        )
    pins: dict = {}
    seed_sources: dict[str, str] = {}
    for member in members:
        candidate, blocker = await qualification_candidate(
            session,
            source_bench_version=from_version,
            target_bench_version=target,
            member=member,
            generator_run_size=generator.run_size,
        )
        if candidate is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"cohort agent {member.agent_id} cannot qualify for "
                    f"v{target}: {blocker}"
                ),
            )
        try:
            sha256 = candidate.existing_sha256 or await generator.generate(
                candidate.seed, bench_version=target
            )
        except DataPipelineError as exc:
            raise _generator_unavailable(target, exc) from exc
        pins[member.agent_id] = DatasetPin(
            seed=candidate.seed,
            sha256=sha256,
            run_size=candidate.run_size,
            seed_block=candidate.seed_block,
            seed_block_hash=candidate.seed_block_hash,
        )
        seed_sources[str(member.agent_id)] = candidate.seed_source
    try:
        await create_rollout_snapshot(
            session,
            members=members,
            datasets=pins,
            now=now,
            from_version=from_version,
            desired_version=target,
            rescore_cohort_target=rescore_cohort_target,
            priority_cohort_target=priority_cohort_target,
            audit_context={
                "origin": "admin",
                "actor": payload.actor,
                "reason": payload.reason,
                "from_version": from_version,
                "desired_version": target,
                "seed_sources": seed_sources,
                # Recorded in the immutable audit trail as well as on the row,
                # so the size this rollout was built to is recoverable even if
                # the row is later inspected without its policy history.
                "rescore_cohort_target": rescore_cohort_target,
                "priority_cohort_target": priority_cohort_target,
            },
        )
    except RolloutConflictError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail=(
                f"{exc}. Supersede it first with "
                f"POST /admin/benchmark-rollout/<version>/supersede."
            ),
        ) from exc
    await session.commit()
    return await rollout_state(session, capability_version=target)
