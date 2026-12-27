"""Trusted generator-competition scorer: qualification runs and round work.

The scorer (``services/dittobench-api/cmd/challenge-scorer``) authenticates
with ``DITTO_GENERATOR_SCORER_TOKEN``; unset disables every endpoint. The
token is compared in constant time and never logged.

Qualification: ``GET /generator-scorer/work`` row-locks the most overdue
unqualified generator, creates a run on fresh secret seeds with the current
probe seed, and serves the exact uploaded source archive. ``POST
/generator-scorer/results`` accepts an evaluation only for the current lease.

Faults: ``POST /generator-scorer/fault`` reports a leased item the scorer could
not do through no fault of the generator: a request its pack contract refuses
(``unsupported_request``, e.g. a stale scorer below the leased case count) or a
sandbox failure. A qualification backs off and stays active; a round is voided
with an infrastructure reason or re-leased. A fault never rejects a generator.

Rounds: ``GET /generator-scorer/round-work`` leases a round that needs its
dataset generated (``kind=generate``: frozen columns, their sources, the round
seed) or its matrix scored (``kind=score``: the columns' case refs, every
panel agent's validator results, claimed fingerprints, and the score
parameters). ``POST /round-results`` and ``POST /round-score`` accept work only
for the round's current lease, so the scorer never chooses a seed, a column,
a panel agent, an owner, or the champion.

Dueling seasons (bench v16+): ``GET /generator-scorer/dueling-work`` leases a
slice preparation (``kind=slice``: the season pin, every column's source and
slice seed, the public default fallback) or a season's battery candidates
(``kind=battery``: 32 fresh secret seeds), and answers ``{"work": null}``
when idle. Only kinds the poll advertises in ``dueling_work_kinds`` are
leased. ``POST /dueling-battery`` and ``POST /dueling-slice`` accept results
only for the current lease; faults use ``POST /fault`` with ``work:
"dueling"``.
"""

from __future__ import annotations

import base64
import logging
import secrets
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.dueling import (
    DuelingBatteryAck,
    DuelingBatteryResult,
    DuelingRealizationBankFillRequest,
    DuelingRealizationBankFillResponse,
    DuelingSliceAck,
    DuelingSliceResult,
    DuelingWorkResponse,
)
from ditto.api_models.generator import (
    GeneratorResultRequest,
    GeneratorResultResponse,
    GeneratorScorerFault,
    GeneratorScorerFaultAck,
    GeneratorWorkItem,
    GeneratorWorkResponse,
)
from ditto.api_models.generator_rounds import (
    GeneratorRoundAck,
    GeneratorRoundGenerateResult,
    GeneratorRoundScoreResult,
    GeneratorRoundWorkResponse,
)
from ditto.api_server.artifact_audit import client_ip, request_detail
from ditto.api_server.dependencies import get_session
from ditto.api_server.dueling_seasons import (
    DUELING_WORK_KINDS,
    DuelingResultRejected,
    lease_dueling_work,
    record_battery,
    record_dueling_fault,
    record_slice,
)
from ditto.api_server.generator_competition import (
    ResultRejected,
    lease_next,
    load_settings,
    record_result,
    record_scorer_fault,
    settings_at,
)
from ditto.api_server.generator_prescreens import (
    is_prescreen_index,
    lease_prescreen_work,
    record_prescreen_fault,
    record_prescreen_generation,
    record_prescreen_score,
)
from ditto.api_server.generator_rounds import (
    RoundResultRejected,
    lease_round_work,
    qualification_bench_version,
    record_generation,
    record_round_fault,
    record_round_score,
)
from ditto.api_server.generator_scorer_capability import (
    Poll,
    ScorerCapability,
    record_heartbeat,
    refusal,
)
from ditto.db.models import (
    GeneratorPrescreen,
    GeneratorProbeEpoch,
    GeneratorRound,
    GeneratorRun,
)
from ditto.db.queries.artifact_fetch_audit import (
    ENDPOINT_GENERATOR_SCORER_DUELING_BATTERY,
    ENDPOINT_GENERATOR_SCORER_DUELING_SLICE,
    ENDPOINT_GENERATOR_SCORER_PRESCREEN_WORK,
    ENDPOINT_GENERATOR_SCORER_ROUND_WORK,
    ENDPOINT_GENERATOR_SCORER_WORK,
    record_artifact_fetch,
)
from ditto.db.queries.generator import get_run, get_submission
from ditto.db.queries.generator_unreleased_copy import ensure_generator_items_indexed

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/generator-scorer", tags=["generator"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def require_generator_scorer(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> None:
    expected = request.app.state.config.generator_scorer_token
    if expected is None:
        raise HTTPException(
            status_code=503, detail="generator scorer is not configured"
        )
    prefix = "Bearer "
    if authorization is None or not authorization.startswith(prefix):
        raise HTTPException(status_code=401, detail="missing scorer bearer token")
    if not secrets.compare_digest(authorization[len(prefix) :], expected):
        raise HTTPException(status_code=401, detail="invalid scorer bearer token")


ScorerDep = Annotated[None, Depends(require_generator_scorer)]


def advertised_capability(
    scorer_id: Annotated[
        str | None, Query(max_length=120, pattern=r"^[A-Za-z0-9._:-]+$")
    ] = None,
    scorer_version: Annotated[str | None, Query(max_length=64)] = None,
    min_cases: Annotated[int | None, Query(ge=1, le=100_000)] = None,
    max_cases: Annotated[int | None, Query(ge=1, le=100_000)] = None,
    sandbox: Annotated[str | None, Query(max_length=32)] = None,
    build_revision: Annotated[
        str | None, Query(max_length=64, pattern=r"^[0-9a-f]{7,64}$")
    ] = None,
    grading_bench_versions: Annotated[
        str | None, Query(max_length=64, pattern=r"^[0-9]{1,3}(,[0-9]{1,3}){0,15}$")
    ] = None,
    dueling_work_kinds: Annotated[
        str | None, Query(max_length=64, pattern=r"^[a-z]{1,16}(,[a-z]{1,16}){0,7}$")
    ] = None,
) -> ScorerCapability | None:
    """The capability a poll advertised, or ``None`` for a scorer predating it.

    ``grading_bench_versions`` is a strictly ascending comma list ("13,14");
    absent is a scorer that predates the list (treated as v13-only)."""
    if not scorer_version:
        return None
    versions: tuple[int, ...] | None = None
    if grading_bench_versions:
        versions = tuple(int(v) for v in grading_bench_versions.split(","))
        if any(b <= a for a, b in zip(versions, versions[1:], strict=False)):
            raise HTTPException(
                status_code=422,
                detail="grading_bench_versions must be strictly ascending",
            )
    if (min_cases is None) != (max_cases is None) or (
        min_cases is not None and max_cases is not None and max_cases < min_cases
    ):
        raise HTTPException(
            status_code=422, detail="min_cases and max_cases go together, min <= max"
        )
    return ScorerCapability(
        scorer_id=scorer_id or "default",
        scorer_version=scorer_version,
        min_cases=min_cases,
        max_cases=max_cases,
        sandbox=sandbox or None,
        build_revision=build_revision,
        grading_bench_versions=versions,
        dueling_work_kinds=(
            tuple(sorted(set(dueling_work_kinds.split(","))))
            if dueling_work_kinds
            else None
        ),
    )


CapabilityDep = Annotated[ScorerCapability | None, Depends(advertised_capability)]


async def _heartbeat(
    session: AsyncSession,
    capability: ScorerCapability | None,
    *,
    poll: Poll,
    now: datetime,
) -> None:
    if capability is not None:
        await record_heartbeat(session, capability, poll=poll, now=now)


def _scorer_identity(capability: ScorerCapability | None) -> tuple[str, str | None]:
    if capability is None:
        return "generator_scorer", None
    return (
        capability.scorer_id or "generator_scorer",
        capability.build_revision or capability.scorer_version,
    )


@router.get("/work", response_model=GeneratorWorkResponse)
async def lease_work(
    request: Request, _scorer: ScorerDep, session: SessionDep, capability: CapabilityDep
) -> GeneratorWorkResponse:
    """Lease the most overdue qualification run, or return ``{"work": null}``.

    Nothing is leased while ``cases_per_seed`` is outside the polling scorer's
    advertised bounds: a stale scorer would only fail it.
    """
    now = datetime.now(UTC)
    await _heartbeat(session, capability, poll="qualification", now=now)
    resolved = await load_settings(session)
    if resolved.settings.mode == "off":
        await session.commit()
        return GeneratorWorkResponse()
    refused = refusal(capability, resolved.settings.cases_per_seed)
    if refused is not None:
        await session.commit()
        logger.warning("generator qualification not leased: %s", refused)
        return GeneratorWorkResponse()
    lease = await lease_next(session, resolved=resolved, now=now)
    if lease is None:
        # A backoff may have been written while scanning; keep it.
        await session.commit()
        return GeneratorWorkResponse()
    row, run = lease.submission, lease.run
    work = GeneratorWorkItem(
        lease_id=row.lease_id,  # type: ignore[arg-type]
        run_id=run.run_id,
        submission_id=row.submission_id,
        miner_hotkey=row.miner_hotkey,
        source_sha256=row.source_sha256,
        source_base64=base64.b64encode(row.source_bytes).decode("ascii"),
        seeds=list(run.seeds),
        probe_seed=lease.probe_seed,
        cases_per_seed=run.cases_per_seed,
        lease_expires_at=row.lease_expires_at,  # type: ignore[arg-type]
        bench_version=await qualification_bench_version(session, capability),
    )
    await session.commit()
    requester_id, instance_id = _scorer_identity(capability)
    await record_artifact_fetch(
        session,
        agent_id=work.submission_id,
        endpoint=ENDPOINT_GENERATOR_SCORER_WORK,
        requester_kind="generator_scorer",
        requester_id=requester_id,
        requester_instance_id=instance_id,
        lease_id=work.lease_id,
        bench_version=work.bench_version,
        artifact_sha256=work.source_sha256,
        source_ip=client_ip(request),
        detail=request_detail(
            request,
            served_source=True,
            work_kind="qualification",
            run_id=str(work.run_id),
        ),
    )
    logger.info(
        "generator qualification leased submission_id=%s run_id=%s attempt=%d",
        row.submission_id,
        run.run_id,
        run.attempt,
    )
    return GeneratorWorkResponse(work=work)


@router.post("/results", response_model=GeneratorResultResponse)
async def post_results(
    payload: GeneratorResultRequest, _scorer: ScorerDep, session: SessionDep
) -> GeneratorResultResponse:
    """Record one scorer evaluation for the current lease."""
    # Pre-index any unindexed historical archives outside row and advisory locks
    # whenever the run's leased settings revision runs the copy check (even if
    # current settings later switched off), so cold backfills commit per archive
    # and never stall concurrent scorers.
    pre_run = await session.get(GeneratorRun, payload.run_id)
    if pre_run is not None:
        leased_settings = await settings_at(session, pre_run.settings_revision)
        if leased_settings.unreleased_copy_mode != "off":
            await ensure_generator_items_indexed(session, commit_each=True)
        else:
            await session.rollback()
    row = await get_submission(session, payload.submission_id, for_update=True)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown submission")
    run = await get_run(session, payload.run_id, for_update=True)
    if run is None or run.submission_id != row.submission_id:
        raise HTTPException(status_code=404, detail="unknown run")
    probe = await session.get(GeneratorProbeEpoch, run.probe_epoch)
    if probe is None:
        await session.rollback()
        raise HTTPException(
            status_code=409, detail="the run's probe epoch no longer exists"
        )
    try:
        recorded = await record_result(
            session,
            row,
            run,
            payload,
            probe_seed=probe.seed,
            now=datetime.now(UTC),
        )
    except ResultRejected as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    logger.info(
        "generator run result submission_id=%s run_id=%s status=%s outcome=%s score=%s",
        payload.submission_id,
        payload.run_id,
        recorded.status,
        recorded.outcome,
        recorded.score,
    )
    return GeneratorResultResponse(
        run_id=payload.run_id,
        status=recorded.status,  # type: ignore[arg-type]
        outcome=recorded.outcome,
        score=recorded.score,
        submission_status=recorded.submission_status,  # type: ignore[arg-type]
    )


@router.post("/fault", response_model=GeneratorScorerFaultAck)
async def post_fault(
    payload: GeneratorScorerFault, _scorer: ScorerDep, session: SessionDep
) -> GeneratorScorerFaultAck:
    """Record a scorer-side fault for the current lease; never blames a generator."""
    now = datetime.now(UTC)
    if payload.work == "dueling":
        try:
            action = await record_dueling_fault(session, payload, now=now)
        except DuelingResultRejected as exc:
            await session.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await session.commit()
        logger.warning(
            "generator scorer dueling fault lease=%s kind=%s action=%s scorer=%s",
            payload.lease_id,
            payload.error_kind,
            action,
            payload.scorer_version,
        )
        return GeneratorScorerFaultAck(
            work="dueling",
            action="voided" if action == "voided" else "released",
        )
    if payload.work == "round":
        try:
            if payload.round_index is not None and is_prescreen_index(
                payload.round_index
            ):
                prescreen = await record_prescreen_fault(session, payload, now=now)
                index, status = prescreen.prescreen_index, prescreen.status
            else:
                row = await record_round_fault(session, payload, now=now)
                index, status = row.round_index, row.status
        except RoundResultRejected as exc:
            await session.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await session.commit()
        logger.warning(
            "generator scorer fault round=%s kind=%s status=%s scorer=%s",
            index,
            payload.error_kind,
            status,
            payload.scorer_version,
        )
        return GeneratorScorerFaultAck(
            work="round",
            action="voided" if status == "void" else "released",
            round_status=status,
        )
    if payload.submission_id is None or payload.run_id is None:
        raise HTTPException(
            status_code=422, detail="a qualification fault names its run"
        )
    sub = await get_submission(session, payload.submission_id, for_update=True)
    if sub is None:
        raise HTTPException(status_code=404, detail="unknown submission")
    run = await get_run(session, payload.run_id, for_update=True)
    if run is None or run.submission_id != sub.submission_id:
        raise HTTPException(status_code=404, detail="unknown run")
    try:
        recorded = await record_scorer_fault(session, sub, run, payload, now=now)
    except ResultRejected as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    logger.warning(
        "generator scorer fault submission_id=%s run_id=%s kind=%s scorer=%s",
        payload.submission_id,
        payload.run_id,
        payload.error_kind,
        payload.scorer_version,
    )
    return GeneratorScorerFaultAck(
        work="qualification",
        action="backed_off",
        submission_status=recorded.submission_status,  # type: ignore[arg-type]
    )


@router.get("/round-work", response_model=GeneratorRoundWorkResponse)
async def lease_round(
    request: Request, _scorer: ScorerDep, session: SessionDep, capability: CapabilityDep
) -> GeneratorRoundWorkResponse:
    """Lease the oldest round needing generation or scoring, if any, else the
    oldest pre-screen batch (its index rides in ``round_index``).

    A generating round whose ``cases_per_column`` the polling scorer refuses
    is voided with an ``infra:`` reason instead of leased.
    """
    now = datetime.now(UTC)
    await _heartbeat(session, capability, poll="round", now=now)
    resolved = await load_settings(session)
    try:
        lease = await lease_round_work(
            session, resolved=resolved, now=now, capability=capability
        )
        prescreen = (
            await lease_prescreen_work(
                session, resolved=resolved, now=now, capability=capability
            )
            if lease is None
            else None
        )
    except RoundResultRejected as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    requester_id, instance_id = _scorer_identity(capability)
    if lease is not None:
        if lease.work.kind == "generate":
            for col in lease.work.columns or ():
                await record_artifact_fetch(
                    session,
                    agent_id=col.submission_id,
                    endpoint=ENDPOINT_GENERATOR_SCORER_ROUND_WORK,
                    requester_kind="generator_scorer",
                    requester_id=requester_id,
                    requester_instance_id=instance_id,
                    lease_id=lease.work.lease_id,
                    bench_version=lease.work.bench_version,
                    artifact_sha256=col.source_sha256,
                    source_ip=client_ip(request),
                    detail=request_detail(
                        request,
                        served_source=True,
                        work_kind="round_generate",
                        round_index=lease.work.round_index,
                        column_id=col.column_id,
                    ),
                )
        logger.info(
            "generator round leased round=%s kind=%s attempt=%d",
            lease.row.round_index,
            lease.work.kind,
            lease.row.lease_attempts,
        )
        return GeneratorRoundWorkResponse(work=lease.work)
    if prescreen is not None:
        if prescreen.work.kind == "generate":
            for col in prescreen.work.columns or ():
                await record_artifact_fetch(
                    session,
                    agent_id=col.submission_id,
                    endpoint=ENDPOINT_GENERATOR_SCORER_PRESCREEN_WORK,
                    requester_kind="generator_scorer",
                    requester_id=requester_id,
                    requester_instance_id=instance_id,
                    lease_id=prescreen.work.lease_id,
                    bench_version=prescreen.work.bench_version,
                    artifact_sha256=col.source_sha256,
                    source_ip=client_ip(request),
                    detail=request_detail(
                        request,
                        served_source=True,
                        work_kind="prescreen_generate",
                        round_index=prescreen.work.round_index,
                        column_id=col.column_id,
                    ),
                )
        logger.info(
            "generator pre-screen leased prescreen=%s kind=%s attempt=%d",
            prescreen.row.prescreen_index,
            prescreen.work.kind,
            prescreen.row.lease_attempts,
        )
        return GeneratorRoundWorkResponse(work=prescreen.work)
    return GeneratorRoundWorkResponse()


@router.post("/round-results", response_model=GeneratorRoundAck)
async def post_round_results(
    payload: GeneratorRoundGenerateResult, _scorer: ScorerDep, session: SessionDep
) -> GeneratorRoundAck:
    """Store a round's (or a pre-screen batch's) generated dataset for the
    current generation lease."""
    now = datetime.now(UTC)
    try:
        row: GeneratorRound | GeneratorPrescreen
        if is_prescreen_index(payload.round_index):
            row = await record_prescreen_generation(session, payload, now=now)
        else:
            row = await record_generation(session, payload, now=now)
    except RoundResultRejected as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    logger.info(
        "generator round generated round=%s status=%s dataset=%s",
        payload.round_index,
        row.status,
        row.dataset_sha256,
    )
    return GeneratorRoundAck(round_index=payload.round_index, status=row.status)  # type: ignore[arg-type]


@router.post("/round-score", response_model=GeneratorRoundAck)
async def post_round_score(
    payload: GeneratorRoundScoreResult, _scorer: ScorerDep, session: SessionDep
) -> GeneratorRoundAck:
    """Store a round's (or a pre-screen batch's) scored matrix for the current
    scoring lease."""
    now = datetime.now(UTC)
    try:
        row: GeneratorRound | GeneratorPrescreen
        if is_prescreen_index(payload.round_index):
            row = await record_prescreen_score(session, payload, now=now)
        else:
            row = await record_round_score(session, payload, now=now)
    except RoundResultRejected as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    logger.info("generator round scored round=%s", payload.round_index)
    return GeneratorRoundAck(round_index=payload.round_index, status=row.status)  # type: ignore[arg-type]


@router.get("/dueling-work", response_model=DuelingWorkResponse)
async def lease_dueling(
    request: Request,
    _scorer: ScorerDep,
    session: SessionDep,
    capability: CapabilityDep,
    work_kind: Annotated[Literal["slice", "battery"] | None, Query()] = None,
) -> DuelingWorkResponse:
    """Lease a dueling slice preparation (first) or season battery, if any.

    When ``work_kind`` is passed, only that kind is leased while the scorer's
    full ``dueling_work_kinds`` capability is still recorded on the heartbeat,
    letting dedicated slice workers run concurrently with long batteries.
    """
    now = datetime.now(UTC)
    await _heartbeat(session, capability, poll="dueling", now=now)
    kinds = frozenset(
        kind
        for kind in (capability.dueling_work_kinds if capability else None) or ()
        if kind in DUELING_WORK_KINDS
    )
    if work_kind is not None:
        kinds = kinds & frozenset({work_kind})
    resolved = await load_settings(session)
    try:
        work = await lease_dueling_work(
            session, resolved=resolved, kinds=kinds, now=now
        )
    except DuelingResultRejected as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    if work is None:
        return DuelingWorkResponse()
    requester_id, instance_id = _scorer_identity(capability)
    if work.kind == "slice":
        for slice_col in work.columns or ():
            await record_artifact_fetch(
                session,
                agent_id=slice_col.submission_id,
                endpoint=ENDPOINT_GENERATOR_SCORER_DUELING_SLICE,
                requester_kind="generator_scorer",
                requester_id=requester_id,
                requester_instance_id=instance_id,
                lease_id=work.lease_id,
                bench_version=work.bench_version,
                artifact_sha256=slice_col.source_sha256,
                source_ip=client_ip(request),
                detail=request_detail(
                    request,
                    served_source=True,
                    work_kind="dueling_slice",
                    season_id=str(work.season_id),
                    column_id=slice_col.column_id,
                ),
            )
        if work.fallback is not None:
            await record_artifact_fetch(
                session,
                agent_id=work.fallback.submission_id,
                endpoint=ENDPOINT_GENERATOR_SCORER_DUELING_SLICE,
                requester_kind="generator_scorer",
                requester_id=requester_id,
                requester_instance_id=instance_id,
                lease_id=work.lease_id,
                bench_version=work.bench_version,
                artifact_sha256=work.fallback.source_sha256,
                source_ip=client_ip(request),
                detail=request_detail(
                    request,
                    served_source=True,
                    work_kind="dueling_slice_fallback",
                    season_id=str(work.season_id),
                ),
            )
    elif work.kind == "battery":
        for cand in work.candidates or ():
            await record_artifact_fetch(
                session,
                agent_id=cand.submission_id,
                endpoint=ENDPOINT_GENERATOR_SCORER_DUELING_BATTERY,
                requester_kind="generator_scorer",
                requester_id=requester_id,
                requester_instance_id=instance_id,
                lease_id=work.lease_id,
                bench_version=work.bench_version,
                artifact_sha256=cand.source_sha256,
                source_ip=client_ip(request),
                detail=request_detail(
                    request,
                    served_source=True,
                    work_kind="dueling_battery",
                    season_id=str(work.season_id),
                ),
            )
    logger.info(
        "generator dueling leased kind=%s season=%s lease=%s",
        work.kind,
        work.season_id,
        work.lease_id,
    )
    return DuelingWorkResponse(work=work)


@router.post("/dueling-battery", response_model=DuelingBatteryAck)
async def post_dueling_battery(
    payload: DuelingBatteryResult, _scorer: ScorerDep, session: SessionDep
) -> DuelingBatteryAck:
    """Record a season battery for the current battery lease."""
    try:
        ack = await record_battery(session, payload, now=datetime.now(UTC))
    except DuelingResultRejected as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    logger.info(
        "generator dueling battery season=%s passed=%d failed=%d released=%d",
        payload.season_id,
        len(ack.passed),
        len(ack.failed),
        len(ack.released),
    )
    return ack


@router.post("/dueling-slice", response_model=DuelingSliceAck)
async def post_dueling_slice(
    payload: DuelingSliceResult, _scorer: ScorerDep, session: SessionDep
) -> DuelingSliceAck:
    """Pin a generator slice for the current slice lease."""
    try:
        row = await record_slice(session, payload, now=datetime.now(UTC))
    except DuelingResultRejected as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    logger.info(
        "generator dueling slice preparation=%s status=%s sha=%s",
        row.id,
        row.status,
        row.slice_sha256,
    )
    return DuelingSliceAck(
        preparation_id=row.id,
        status=row.status,  # type: ignore[arg-type]
        slice_sha256=row.slice_sha256,
    )


@router.post("/realization-bank", response_model=DuelingRealizationBankFillResponse)
async def post_realization_bank_fill(
    request: Request,
    payload: DuelingRealizationBankFillRequest,
    _scorer: ScorerDep,
    session: SessionDep,
) -> DuelingRealizationBankFillResponse:
    """Populate missing bench v20+ realization bank entries for an active lease."""
    from ditto.api_server.dueling_realization import (
        RealizationBankError,
        fill_season_realization_bank,
    )

    resolved = await load_settings(session)
    inference_config = getattr(request.app.state.config, "inference_proxy", None)
    try:
        return await fill_season_realization_bank(
            session,
            payload=payload,
            settings=resolved.settings,
            inference_config=inference_config,
        )
    except RealizationBankError as exc:
        await session.rollback()
        logger.warning(
            "dueling realization bank fill failed season=%s status=%d detail=%s",
            payload.season_id,
            exc.status_code,
            exc.detail,
        )
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
