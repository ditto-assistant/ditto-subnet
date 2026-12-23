"""Audited operator control and inspection for generator-competition rounds.

Every round fact an operator needs to run or debug the matrix is readable
here: the chain schedule, each round's commitment and which elected
validators published it on-chain, frozen columns and panel, generation per
column, every validator lease and result, the agents still pending, the
scored matrix, and the round driver's last tick. Writes are
confirmation-gated and guarded by the round's current status. The round
secret is never served before the reveal; the seed and dataset are served to
operators only once the round closed (or, for the dataset, through the
artifact-scoped download used to reproduce a round).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import LargeBinary, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from ditto.api_models.generator import MAX_SOURCE_ARCHIVE_BYTES
from ditto.api_models.generator_round_validator import GENERATOR_ROUND_BENCH_VERSIONS
from ditto.api_models.generator_rounds import (
    DEFAULT_FRONTIER_RESELECT_DATASETS,
    DEFAULT_GENERATOR_UPLOAD_CONTENT_TYPE,
    DEFAULT_GENERATOR_UPLOAD_PREFIX,
    DEFAULT_GENERATOR_UPLOAD_TTL_SECONDS,
    FRONTIER_RESELECT_CONFIRMATION,
    MAX_FRONTIER_RESELECT_DATASETS,
    REGISTER_DEFAULT_GENERATOR_CONFIRMATION,
    RELEASE_ROUND_LEASE_CONFIRMATION,
    REPUBLISH_COMMITMENT_CONFIRMATION,
    AdminDefaultGeneratorRequest,
    AdminDefaultGeneratorResponse,
    AdminDefaultGeneratorUploadResponse,
    AdminGeneratorPrescreenListResponse,
    AdminGeneratorRoundActionRequest,
    AdminGeneratorRoundDetail,
    AdminGeneratorRoundLeaseReleaseRequest,
    AdminGeneratorRoundListResponse,
    AdminGeneratorRoundPreview,
    ChallengerQueueStatus,
    GeneratorChallengerQueueEntry,
    GeneratorFrontierAffectedReport,
    GeneratorFrontierAuditDetail,
    GeneratorFrontierAuditListResponse,
    GeneratorFrontierAuditRuling,
    GeneratorFrontierRerunRequest,
    GeneratorFrontierReselectRequest,
    GeneratorFrontierSettleRequest,
    GeneratorFrontierView,
    GeneratorPrescreenView,
    GeneratorRoundBenchContractPreview,
    GeneratorRoundColumnSlot,
    GeneratorRoundLoopStatus,
    GeneratorRoundPanelSlot,
    GeneratorRoundSchedule,
    GeneratorRoundSkippedAgent,
    GeneratorRoundSkipView,
    frontier_audit_confirmation,
    frontier_replace_settled_confirmation,
    frontier_rerun_confirmation,
    frontier_settle_confirmation,
    void_round_confirmation,
)
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_server import popi as popi_lane
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_ath_rulings import ActorDep, actor_slug
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.generator_challenger_queue import QueueEntry
from ditto.api_server.generator_competition import (
    InspectedUpload,
    UploadRejected,
    inspect_source,
    inspect_upload,
    load_settings,
)
from ditto.api_server.generator_frontier import (
    STATE_SETTLED,
    FrontierRejected,
    audit_case_views,
    audit_views,
    execute_frontier_affected_reselection,
    frontier_view,
    live_oracle_lease,
    lock_oracle_tickets,
    oracle_agent_image_refusal,
    pending_audits,
    plan_frontier_affected_reselection,
    rerun_frontier_oracle,
    rule_audit,
    settle_frontier,
)
from ditto.api_server.generator_rounds import (
    FINAL_ROUND_STATUSES,
    ROUND_COMMITMENT_PUBLISHERS,
    ROUND_OPEN_CAPACITY_GRACE,
    SINGLE_PASS_GENERATOR_GATE_SKIP_REASON,
    GeneratorRoundLoop,
    attempt_views,
    choose_round_bench_version,
    close_round,
    column_views,
    commitment_publication_views,
    expire_round_tickets,
    get_round,
    list_rounds,
    pending_panel_agents,
    public_default_generator,
    reconcile_voided_round_scores,
    result_views,
    round_contract_capacity,
    round_counts_by_status,
    round_settings,
    round_summaries,
    round_summary,
    select_round_columns,
    select_round_panel,
    skipped_round_views,
    standing_views,
    void_round,
)
from ditto.api_server.hippius import HippiusClient, normalize_object_key
from ditto.api_server.storage.errors import (
    ObjectDownloadFailedError,
    ObjectNotFoundError,
)
from ditto.db.models import (
    GeneratorPrescreen,
    GeneratorRound,
    GeneratorRoundAttempt,
    GeneratorRoundCommitmentPublication,
    GeneratorSubmission,
    ValidatorTicket,
)
from ditto.db.queries.audit import append_audit_entry
from ditto.db.queries.generator import (
    get_submission_by_sha,
    get_submission_by_tree,
    lock_source_tree,
    record_operator_action,
)
from ditto.db.queries.generator_unreleased_copy import (
    prepare_submission_index,
    store_generator_items,
)
from ditto.db.queries.inference import revoke_ticket_inference
from ditto.db.queries.tickets import finish_generator_round_ticket

router = APIRouter(prefix="/admin/generator-competition", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]
MIN_REASON_LENGTH = 8


class GeneratorRoundLoopResponse(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    available: bool
    """``False`` when this process does not run the round driver."""
    status: GeneratorRoundLoopStatus | None
    schedule: GeneratorRoundSchedule | None
    skip_unchanged_rounds: bool | None = None
    """The governing ``skip_unchanged_rounds`` setting: rounds that would only
    repeat the last scored round are ``skipped`` and spend no inference."""
    skipped_rounds: int = 0
    """Rounds ever skipped as unchanged."""
    last_skipped_round: GeneratorRoundSkipView | None = None
    """The newest skipped round and the scored round it carried forward."""
    single_pass_generator_gate: bool | None = None
    """Whether ``popi_settings.single_pass_generator_gate`` is suppressing new
    legacy multi-epoch round commitments and openings."""


class GeneratorRoundTickResponse(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    actions: list[str]
    schedule: GeneratorRoundSchedule | None
    error: str | None = None


class GeneratorRoundDatasetResponse(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    round_index: int
    dataset_sha256: str
    seed: str
    size_bytes: int
    dataset_base64: str


# One chunk of a round dataset stays well under the 1 MiB a single MCP tool
# result may carry once base64 (4/3) and the JSON envelope are added: 512 KiB
# encodes to ~683 KiB. A whole dataset (5.4 MB for an 8-column round) does not
# fit one tool result and does not reliably finish inside Backroom's 20 s
# Platform budget, so Backroom pages it by byte offset.
DATASET_CHUNK_MAX_BYTES = 512 * 1024


class GeneratorRoundDatasetChunkResponse(BaseModel):
    """``limit`` bytes of a round dataset from ``offset``. Concatenating the
    decoded chunks from offset 0 until ``next_offset`` is null rebuilds the
    exact dataset, whose SHA-256 is ``dataset_sha256``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    round_index: int
    dataset_sha256: str
    seed: str
    size_bytes: int
    offset: int
    chunk_bytes: int
    chunk_sha256: str
    next_offset: int | None
    chunk_base64: str


def _loop(request: Request) -> GeneratorRoundLoop | None:
    return getattr(request.app.state, "generator_round_loop", None)


def _schedule(request: Request, mode: str, per: int) -> GeneratorRoundSchedule:
    loop = _loop(request)
    if loop is not None and loop.schedule is not None:
        return loop.schedule
    return GeneratorRoundSchedule(mode=mode, epochs_per_round=per)


def _check_reason(reason: str, actor: str) -> tuple[str, str]:
    reason, actor = reason.strip(), actor.strip()
    if len(reason) < MIN_REASON_LENGTH or not 1 <= len(actor) <= 120:
        raise HTTPException(status_code=422, detail="reason and actor are required")
    return reason, actor


@router.get("/rounds", response_model=AdminGeneratorRoundListResponse)
async def admin_list_rounds(
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminGeneratorRoundListResponse:
    """Recent rounds newest first, the chain schedule, and counts by status."""
    resolved = await load_settings(session)
    rows = await list_rounds(session, limit=limit, offset=offset)
    return AdminGeneratorRoundListResponse(
        schedule=_schedule(
            request, resolved.settings.mode, resolved.settings.epochs_per_round
        ),
        rounds=await round_summaries(session, rows, operator=True),
        counts_by_status=await round_counts_by_status(session),
    )


@router.get("/rounds/loop", response_model=GeneratorRoundLoopResponse)
async def admin_round_loop(
    request: Request, _admin: AdminDep, session: SessionDep
) -> GeneratorRoundLoopResponse:
    """The round driver's last tick: actions taken, errors, chain position,
    and whether (and when last) it skipped an unchanged round."""
    resolved = await load_settings(session)
    popi_settings, _ = await popi_lane.load_settings(session)
    skipped = await skipped_round_views(session, limit=1)
    loop = _loop(request)
    return GeneratorRoundLoopResponse(
        available=loop is not None,
        status=loop.status if loop is not None else None,
        schedule=loop.schedule if loop is not None else None,
        skip_unchanged_rounds=resolved.settings.skip_unchanged_rounds,
        skipped_rounds=(await round_counts_by_status(session)).get("skipped", 0),
        last_skipped_round=skipped[0] if skipped else None,
        single_pass_generator_gate=popi_settings.single_pass_generator_gate,
    )


@router.post("/rounds/tick", response_model=GeneratorRoundTickResponse)
async def admin_round_tick(
    request: Request, _admin: AdminDep
) -> GeneratorRoundTickResponse:
    """Run one round-driver tick now instead of waiting for the next one.

    Ticks are idempotent: at a given chain position a second tick changes
    nothing, so this only ever applies transitions that are already due.
    """
    loop = _loop(request)
    if loop is None:
        loop = GeneratorRoundLoop(
            app_state=request.app.state, session_maker=request.app.state.session_maker
        )
    try:
        actions = await loop.tick()
    except Exception as exc:  # noqa: BLE001 - surfaced to the operator
        return GeneratorRoundTickResponse(
            actions=[],
            schedule=loop.schedule,
            error=f"{type(exc).__name__}: {exc}"[:500],
        )
    return GeneratorRoundTickResponse(actions=actions.actions, schedule=loop.schedule)


def _challenger_queue_view(
    queue: list[QueueEntry], columns: list[dict[str, Any]]
) -> list[GeneratorChallengerQueueEntry]:
    """The challenger queue, each entry marked with what ``columns`` do."""
    by_submission = {column["submission_id"]: column for column in columns}
    owners = {column["owner_key"] for column in columns if not column["public_default"]}
    view: list[GeneratorChallengerQueueEntry] = []
    position = 0
    for entry in queue:
        row = entry.row
        column = by_submission.get(str(row.submission_id))
        if entry.in_flight_round is None:
            position += 1
        status: ChallengerQueueStatus
        if column is not None:
            status = "counted" if column["counted"] else "challenger"
        elif entry.in_flight_round is not None:
            status = "in_flight"
        elif row.owner_key in owners:
            status = "owner_has_column"
        else:
            status = "waiting"
        view.append(
            GeneratorChallengerQueueEntry(
                queue_position=position if entry.in_flight_round is None else None,
                submission_id=row.submission_id,
                miner_hotkey=row.miner_hotkey,
                owner_key=row.owner_key,
                module=row.module,
                file_count=row.file_count,
                size_bytes=row.size_bytes,
                qualified_at=row.qualified_at,
                family=entry.family,
                family_size=entry.family_size,
                family_measured=entry.family_measured,
                family_position=entry.family_position,
                novelty=None if entry.novelty is None else round(entry.novelty, 4),
                prescreen_index=row.prescreen_index,
                prescreen_score=row.prescreen_score,
                status=status,
                column_id=column["column_id"] if column is not None else None,
                in_flight_round=entry.in_flight_round,
            )
        )
    return view


@router.get("/rounds/preview", response_model=AdminGeneratorRoundPreview)
async def admin_round_preview(
    request: Request, _admin: AdminDep, session: SessionDep
) -> AdminGeneratorRoundPreview:
    """What a round opened now would freeze, and every reason it could not."""
    resolved = await load_settings(session)
    settings = resolved.settings
    selection = await select_round_columns(session, settings)
    columns = selection.columns
    frozen = await select_round_panel(session, settings)
    panel, skipped = frozen.panel, frozen.skipped_references
    qualified = int(
        await session.scalar(
            select(func.count()).where(
                GeneratorSubmission.status == "active",
                GeneratorSubmission.qualified_at.is_not(None),
                GeneratorSubmission.public_default.is_(False),
            )
        )
        or 0
    )
    awaiting = int(
        await session.scalar(
            select(func.count()).where(
                GeneratorSubmission.status == "active",
                GeneratorSubmission.qualified_at.is_(None),
            )
        )
        or 0
    )
    blockers: list[str] = list(skipped)
    if settings.mode == "off":
        blockers.append("settings mode is off")
    if not resolved.valid:
        blockers.append("the governing settings revision is invalid")
    if not any(column["counted"] for column in columns):
        default = await public_default_generator(session)
        blockers.append(
            "no counted columns: no qualified generator and "
            + (
                "the public default generator is not qualified yet"
                if default is not None
                else "no public default generator is registered"
            )
        )
    if len(panel) < settings.min_panel:
        blockers.append(
            f"panel has {len(panel)} agent(s), min_panel {settings.min_panel}"
        )
    if not settings.validator_rounds_enabled:
        blockers.append(
            "validator_rounds_enabled is false: rounds generate but no validator "
            "runs the panel"
        )
    popi_settings, _ = await popi_lane.load_settings(session)
    if popi_settings.single_pass_generator_gate:
        blockers.append(
            f"{SINGLE_PASS_GENERATOR_GATE_SKIP_REASON}: "
            "popi_settings.single_pass_generator_gate is true; legacy "
            "multi-epoch generator rounds are paused while single-pass "
            "Stage-1 qualification and PoBI council run"
        )
    now = datetime.now(UTC)
    contract = await choose_round_bench_version(
        session,
        cases_per_column=settings.cases_per_seed,
        now=now,
        min_round_validators=settings.min_round_validators,
    )
    if contract.bench_version is None:
        blockers.append(
            f"no generator-round contract can run: {contract.reason}"
            + (
                "; validator capacity is the only blocker, so a round opening "
                "now would stay committed and retry for "
                f"{int(ROUND_OPEN_CAPACITY_GRACE.total_seconds() // 60)} minutes "
                "before voiding"
                if contract.capacity_blocked
                else ""
            )
        )
    capable = await round_contract_capacity(
        session, cases_per_column=settings.cases_per_seed, now=now
    )
    return AdminGeneratorRoundPreview(
        schedule=_schedule(request, settings.mode, settings.epochs_per_round),
        columns=[GeneratorRoundColumnSlot(**c) for c in columns],
        panel=[GeneratorRoundPanelSlot(**p) for p in panel],
        qualified_generators=qualified,
        awaiting_qualification=awaiting,
        blockers=blockers,
        skipped_panel_agents=[
            GeneratorRoundSkippedAgent(**slot) for slot in frozen.skipped_agents
        ],
        bench_contract=GeneratorRoundBenchContractPreview(
            active_version=contract.active_version,
            bench_version=contract.bench_version,
            reason=contract.reason,
            round_contracts=list(GENERATOR_ROUND_BENCH_VERSIONS),
            capable_validators=capable,
            previous_version=contract.previous_version,
            min_round_validators=contract.min_round_validators,
            scorer_grading_versions=list(contract.scorer_grading_versions),
        ),
        challenger_queue=_challenger_queue_view(selection.queue, columns),
    )


def prescreen_view(row: GeneratorPrescreen) -> GeneratorPrescreenView:
    return GeneratorPrescreenView(
        prescreen_index=row.prescreen_index,
        kind=row.kind,  # type: ignore[arg-type]
        status=row.status,  # type: ignore[arg-type]
        opened_at=row.opened_at,
        expires_at=row.expires_at,
        closed_at=row.closed_at,
        settings_revision=row.settings_revision,
        cases_per_column=row.cases_per_column,
        bench_version=row.bench_version,
        columns=[GeneratorRoundColumnSlot(**c) for c in row.columns],
        panel=[GeneratorRoundPanelSlot(**p) for p in row.panel],
        dataset_sha256=row.dataset_sha256,
        lease_attempts=row.lease_attempts,
        void_reason=row.void_reason,
    )


@router.get("/prescreens", response_model=AdminGeneratorPrescreenListResponse)
async def admin_list_prescreens(
    _admin: AdminDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminGeneratorPrescreenListResponse:
    """Pre-screen batches, newest first, without their datasets."""
    rows = await session.scalars(
        select(GeneratorPrescreen)
        .options(defer(GeneratorPrescreen.dataset_bytes, raiseload=True))
        .order_by(GeneratorPrescreen.prescreen_index.desc())
        .limit(limit)
        .offset(offset)
    )
    counts = {
        str(status): int(count)
        for status, count in await session.execute(
            select(GeneratorPrescreen.status, func.count()).group_by(
                GeneratorPrescreen.status
            )
        )
    }
    return AdminGeneratorPrescreenListResponse(
        prescreens=[prescreen_view(row) for row in rows],
        counts_by_status=counts,
    )


@router.get("/rounds/{round_index}", response_model=AdminGeneratorRoundDetail)
async def admin_round_detail(
    round_index: int, _admin: AdminDep, session: SessionDep
) -> AdminGeneratorRoundDetail:
    row = await get_round(session, round_index)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown round")
    closed = row.status in {"scoring", "scored", "skipped", "void"}
    now = datetime.now(UTC)
    publications, elected = await commitment_publication_views(session, row, now=now)
    frontier_image_unavailable = (
        row.frontier is not None
        and await oracle_agent_image_refusal(session, row) is not None
    )
    frontier_oracle_running = (
        row.frontier is not None
        and await live_oracle_lease(session, row, now=now) is not None
    )
    return AdminGeneratorRoundDetail(
        summary=await round_summary(session, row, operator=True),
        settings_revision=row.settings_revision,
        cases_per_column=row.cases_per_column,
        bench_version=row.bench_version,
        seed=row.seed if closed else None,
        columns=[GeneratorRoundColumnSlot(**c) for c in row.columns or ()],
        panel=[GeneratorRoundPanelSlot(**p) for p in row.panel or ()],
        generation=row.generation,
        column_case_counts={k: len(v) for k, v in (row.column_cases or {}).items()},
        dataset_bytes=len(row.dataset_bytes) if row.dataset_bytes else None,
        lease_id=row.lease_id,
        lease_expires_at=row.lease_expires_at,
        lease_attempts=row.lease_attempts,
        commitment_published_at=row.commitment_published_at,
        commitment_error=row.commitment_error,
        commitment_publishers_target=ROUND_COMMITMENT_PUBLISHERS,
        commitment_publications=publications,
        commitment_elected=elected,
        attempts=await attempt_views(session, round_index),
        results=await result_views(session, row),
        pending_agents=(
            await pending_panel_agents(session, row, now=now)
            if row.status == "running"
            else []
        ),
        skipped_panel_agents=[
            GeneratorRoundSkippedAgent(**slot)
            for slot in (row.generation or {}).get("skipped_panel_agents", ())
        ],
        score=row.score,
        scorer_version=row.scorer_version,
        standings=standing_views(row),
        columns_scored=column_views(row),
        frontier=frontier_view(
            row,
            oracle_image_unavailable=frontier_image_unavailable,
            oracle_running=frontier_oracle_running,
        ),
    )


# --- frontier cases ----------------------------------------------------------


@router.get("/frontier/audits", response_model=GeneratorFrontierAuditListResponse)
async def admin_frontier_audits(
    _admin: AdminDep,
    session: SessionDep,
    include_ruled: bool = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> GeneratorFrontierAuditListResponse:
    """The frontier audit queue: sampled oracle-attested cases awaiting an
    operator ruling, oldest round first. ``include_ruled`` also lists ruled
    audits of rounds that have not settled yet."""
    audits, total = await pending_audits(
        session, include_ruled=include_ruled, limit=limit, offset=offset
    )
    return GeneratorFrontierAuditListResponse(
        audits=audits,
        count=total,
        returned=len(audits),
        limit=limit,
        offset=offset,
        has_more=offset + len(audits) < total,
    )


@router.get("/rounds/{round_index}/frontier", response_model=GeneratorFrontierView)
async def admin_round_frontier(
    round_index: int, _admin: AdminDep, session: SessionDep
) -> GeneratorFrontierView:
    """A scored round's frontier lane: candidates, the oracle run, the
    attestations, each column's audit, and the credit applied."""
    row = await get_round(session, round_index, read_view=True)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown round")
    now = datetime.now(UTC)
    image_unavailable = (
        row.frontier is not None
        and await oracle_agent_image_refusal(session, row) is not None
    )
    oracle_running = (
        row.frontier is not None
        and await live_oracle_lease(session, row, now=now) is not None
    )
    view = frontier_view(
        row,
        oracle_image_unavailable=image_unavailable,
        oracle_running=oracle_running,
    )
    if view is None:
        raise HTTPException(status_code=404, detail="round has no frontier lane")
    return view


@router.get(
    "/rounds/{round_index}/frontier/audits/{column_id}",
    response_model=GeneratorFrontierAuditDetail,
)
async def admin_frontier_audit_detail(
    round_index: int,
    column_id: str,
    _admin: AdminDep,
    session: SessionDep,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> GeneratorFrontierAuditDetail:
    """One column's audit sample as the generator wrote it: question, gold
    and declared competitors, cited evidence, the panel's and the oracle's
    outcomes, and the user's visible memory (filtered by ``q``) to look for a
    contradicting fact."""
    row = await get_round(session, round_index)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown round")
    audit = next((a for a in audit_views(row) if a.column_id == column_id), None)
    if audit is None:
        raise HTTPException(status_code=404, detail="column has no frontier audit")
    if row.dataset_bytes is None:
        raise HTTPException(status_code=409, detail="round dataset is unavailable")
    try:
        cases = audit_case_views(
            row, row.dataset_bytes, column_id=column_id, case_ids=audit.sample, query=q
        )
    except FrontierRejected as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return GeneratorFrontierAuditDetail(audit=audit, cases=cases)


@router.post(
    "/rounds/{round_index}/frontier/audits/{column_id}",
    response_model=GeneratorFrontierView,
)
async def admin_rule_frontier_audit(
    round_index: int,
    column_id: str,
    payload: GeneratorFrontierAuditRuling,
    _admin: AdminDep,
    session: SessionDep,
) -> GeneratorFrontierView:
    """Rule one column's frontier audit. ``valid`` keeps every oracle
    attestation on the column; an invalid ruling names the sampled cases that
    are not fair memory questions and voids all of the column's frontier
    credit for the round. The round settles once every audit is ruled."""
    expected = frontier_audit_confirmation(round_index, column_id, payload.valid)
    if payload.confirmation != expected:
        raise HTTPException(
            status_code=409, detail=f"confirmation must be exactly {expected}"
        )
    reason, actor = _check_reason(payload.reason, payload.actor)
    row = await get_round(session, round_index, for_update=True)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown round")
    try:
        audit = rule_audit(
            row,
            column_id=column_id,
            valid=payload.valid,
            invalid_case_ids=payload.invalid_case_ids,
            reason=reason,
            actor=actor,
            now=datetime.now(UTC),
        )
    except FrontierRejected as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    column = next((c for c in row.columns or () if c["column_id"] == column_id), None)
    record_operator_action(
        session,
        action="frontier_audit_valid" if payload.valid else "frontier_audit_invalid",
        subject=f"round:{round_index}:column:{column_id}",
        actor=actor,
        reason=reason,
        detail={
            "sample": audit["sample"],
            "invalid_case_ids": audit["invalid_case_ids"],
            "submission_id": (column or {}).get("submission_id"),
            "miner_hotkey": (column or {}).get("miner_hotkey"),
        },
    )
    await session.commit()
    return await admin_round_frontier(round_index, _admin, session)


@router.post(
    "/rounds/{round_index}/frontier/settle", response_model=GeneratorFrontierView
)
async def admin_settle_frontier(
    round_index: int,
    payload: GeneratorFrontierSettleRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> GeneratorFrontierView:
    """Settle a round's frontier lane now, without waiting for its audits or
    the oracle: attestations of columns whose audit did not fail apply (none
    while the oracle has not reported)."""
    expected = frontier_settle_confirmation(round_index)
    if payload.confirmation != expected:
        raise HTTPException(
            status_code=409, detail=f"confirmation must be exactly {expected}"
        )
    reason, actor = _check_reason(payload.reason, payload.actor)
    # Ticket locks first, then the round: the order a concurrent oracle result
    # submission takes them, so the two never deadlock.
    await lock_oracle_tickets(session, round_index)
    row = await get_round(session, round_index, for_update=True)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown round")
    if row.status != "scored" or not row.frontier:
        raise HTTPException(status_code=404, detail="round has no frontier lane")
    if row.frontier.get("state") == STATE_SETTLED:
        raise HTTPException(status_code=409, detail="frontier is already settled")
    params = dict((await round_settings(session, row)).score_params())
    applied = await settle_frontier(
        session,
        row,
        params=params,
        reason=f"operator ({actor}): {reason}",
        now=datetime.now(UTC),
        operator_override=True,
    )
    record_operator_action(
        session,
        action="frontier_settle",
        subject=f"round:{round_index}",
        actor=actor,
        reason=reason,
        detail={"applied": applied},
    )
    await session.commit()
    return await admin_round_frontier(round_index, _admin, session)


@router.post(
    "/rounds/{round_index}/frontier/rerun", response_model=GeneratorFrontierView
)
async def admin_rerun_frontier(
    round_index: int,
    payload: GeneratorFrontierRerunRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> GeneratorFrontierView:
    """Re-run a held or zero-credit settled round's frontier oracle under the
    current generator-competition oracle settings (or replace a settled
    nonzero-credit round when ``replace_settled=True``), routing its results
    through the normal oracle -> audit -> settle lifecycle."""
    expected = (
        frontier_replace_settled_confirmation(round_index)
        if payload.replace_settled
        else frontier_rerun_confirmation(round_index)
    )
    if payload.confirmation != expected:
        raise HTTPException(
            status_code=409, detail=f"confirmation must be exactly {expected}"
        )
    reason, actor = _check_reason(payload.reason, payload.actor)
    # Lock oracle tickets before the round, matching result submission order.
    await lock_oracle_tickets(session, round_index)
    row = await get_round(session, round_index, for_update=True)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown round")
    if row.status != "scored" or not row.frontier:
        raise HTTPException(status_code=404, detail="round has no frontier lane")
    settings = (await load_settings(session)).settings
    try:
        prior = await rerun_frontier_oracle(
            session,
            row,
            settings=settings,
            reason=reason,
            actor=actor,
            now=datetime.now(UTC),
            replace_settled=payload.replace_settled,
        )
    except FrontierRejected as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    record_operator_action(
        session,
        action="frontier_rerun",
        subject=f"round:{round_index}",
        actor=actor,
        reason=reason,
        detail={
            "prior": prior,
            "replace_settled": payload.replace_settled,
            "oracle_model": (row.frontier or {}).get("oracle_model"),
            "oracle_agent_id": (row.frontier or {}).get("oracle_agent_id"),
            "audit_cases": (row.frontier or {}).get("audit_cases"),
        },
    )
    await session.commit()
    return await admin_round_frontier(round_index, _admin, session)


@router.get(
    "/frontier/affected-datasets", response_model=GeneratorFrontierAffectedReport
)
async def admin_frontier_affected_datasets(
    _admin: AdminDep,
    session: SessionDep,
    max_datasets: Annotated[
        int, Query(ge=1, le=MAX_FRONTIER_RESELECT_DATASETS)
    ] = DEFAULT_FRONTIER_RESELECT_DATASETS,
    min_round_index: Annotated[int | None, Query(ge=0)] = None,
    max_round_index: Annotated[int | None, Query(ge=0)] = None,
    include_no_frontier_lane: bool = False,
) -> GeneratorFrontierAffectedReport:
    """Read-only dry-run report of non-top-N datasets whose latest scored round
    had unsolved cases in a broken-oracle window (held or zero-credit settled).
    Writes nothing."""
    if (
        min_round_index is not None
        and max_round_index is not None
        and min_round_index > max_round_index
    ):
        raise HTTPException(
            status_code=422, detail="min_round_index must not exceed max_round_index"
        )
    if include_no_frontier_lane and min_round_index is None and max_round_index is None:
        raise HTTPException(
            status_code=422,
            detail=(
                "include_no_frontier_lane requires an explicit round window "
                "(min_round_index or max_round_index)"
            ),
        )
    settings = (await load_settings(session)).settings
    return await plan_frontier_affected_reselection(
        session,
        settings=settings,
        now=datetime.now(UTC),
        max_datasets=max_datasets,
        min_round_index=min_round_index,
        max_round_index=max_round_index,
        include_no_frontier_lane=include_no_frontier_lane,
    )


@router.post(
    "/frontier/reselect-affected", response_model=GeneratorFrontierAffectedReport
)
async def admin_reselect_frontier_affected_datasets(
    payload: GeneratorFrontierReselectRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> GeneratorFrontierAffectedReport:
    """Dry-run (default) or execute bounded re-selection of non-top-N datasets
    penalized during a broken-oracle window.

    When ``dry_run=True`` (the default), returns the candidate report without
    modifying any rows. When ``dry_run=False``, requires exact confirmation
    ``RESELECT FRONTIER AFFECTED DATASETS``, records an audited
    ``broken_oracle_reselect`` operator action for at most ``max_datasets``
    affected submissions so ``select_round_columns`` prioritizes them in
    ``exploration_pool`` for fresh frontier evaluation without clearing
    ``round_score``, overtaking never-scored miners, touching live ledger
    verdicts, or displacing top-N counted columns. Pair
    ``include_no_frontier_lane=True`` with an explicit round window.
    """
    reason, actor = _check_reason(payload.reason, payload.actor)
    settings = (await load_settings(session)).settings
    now = datetime.now(UTC)
    if payload.dry_run:
        return await plan_frontier_affected_reselection(
            session,
            settings=settings,
            now=now,
            max_datasets=payload.max_datasets,
            min_round_index=payload.min_round_index,
            max_round_index=payload.max_round_index,
            include_no_frontier_lane=payload.include_no_frontier_lane,
            submission_ids=payload.submission_ids,
        )
    if payload.confirmation != FRONTIER_RESELECT_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {FRONTIER_RESELECT_CONFIRMATION}",
        )
    try:
        report = await execute_frontier_affected_reselection(
            session,
            settings=settings,
            reason=reason,
            actor=actor,
            now=now,
            max_datasets=payload.max_datasets,
            min_round_index=payload.min_round_index,
            max_round_index=payload.max_round_index,
            include_no_frontier_lane=payload.include_no_frontier_lane,
            submission_ids=payload.submission_ids,
        )
    except FrontierRejected as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    return report


@router.get(
    "/rounds/{round_index}/dataset", response_model=GeneratorRoundDatasetResponse
)
async def admin_round_dataset(
    round_index: int, _admin: AdminDep, session: SessionDep
) -> GeneratorRoundDatasetResponse:
    """The exact round dataset bytes, for reproducing a closed round.

    Whole-dataset callers outside Backroom only: a round dataset can exceed
    one MCP tool result, so Backroom reads ``/dataset/chunk`` instead."""
    found = (
        await session.execute(
            select(
                GeneratorRound.status,
                GeneratorRound.seed,
                GeneratorRound.dataset_sha256,
                GeneratorRound.dataset_bytes,
            ).where(GeneratorRound.round_index == round_index)
        )
    ).one_or_none()
    seed, dataset_sha256, dataset = _released_dataset(found)
    return GeneratorRoundDatasetResponse(
        round_index=round_index,
        dataset_sha256=dataset_sha256,
        seed=seed,
        size_bytes=len(dataset),
        dataset_base64=base64.b64encode(dataset).decode("ascii"),
    )


@router.get(
    "/rounds/{round_index}/dataset/chunk",
    response_model=GeneratorRoundDatasetChunkResponse,
)
async def admin_round_dataset_chunk(
    round_index: int,
    _admin: AdminDep,
    session: SessionDep,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[
        int, Query(ge=1, le=DATASET_CHUNK_MAX_BYTES)
    ] = DATASET_CHUNK_MAX_BYTES,
) -> GeneratorRoundDatasetChunkResponse:
    """One byte range of a closed round's exact dataset. Postgres slices the
    bytes, so neither the whole dataset nor the round's other large columns
    leave the database; read from offset 0 and follow ``next_offset``."""
    found = (
        await session.execute(
            select(
                GeneratorRound.status,
                GeneratorRound.seed,
                GeneratorRound.dataset_sha256,
                func.octet_length(GeneratorRound.dataset_bytes),
                func.substr(
                    GeneratorRound.dataset_bytes, offset + 1, limit, type_=LargeBinary
                ),
            ).where(GeneratorRound.round_index == round_index)
        )
    ).one_or_none()
    seed, dataset_sha256, size = _released_dataset(found)
    assert found is not None
    chunk = bytes(found[4] or b"")
    if offset >= size:
        raise HTTPException(
            status_code=416,
            detail=f"offset {offset} is past the end of the {size}-byte dataset",
        )
    end = offset + len(chunk)
    return GeneratorRoundDatasetChunkResponse(
        round_index=round_index,
        dataset_sha256=dataset_sha256,
        seed=seed,
        size_bytes=size,
        offset=offset,
        chunk_bytes=len(chunk),
        chunk_sha256=hashlib.sha256(chunk).hexdigest(),
        next_offset=end if end < size else None,
        chunk_base64=base64.b64encode(chunk).decode("ascii"),
    )


def _released_dataset(found: Any) -> tuple[str, str, Any]:
    """(seed, sha256, dataset or its size) from a ``(status, seed, sha256,
    dataset or size, ...)`` row: 404 without a dataset, 409 while the round
    still runs."""
    if found is None or found[2] is None or found[3] is None:
        raise HTTPException(status_code=404, detail="round has no dataset")
    if found[0] not in {"scoring", "scored", "void"}:
        raise HTTPException(
            status_code=409, detail="the dataset is private while the round runs"
        )
    assert found[1] is not None
    return found[1], found[2], found[3]


async def _locked_round(
    session: AsyncSession, round_index: int, payload: AdminGeneratorRoundActionRequest
):
    reason, actor = _check_reason(payload.reason, payload.actor)
    row = await get_round(session, round_index, for_update=True)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown round")
    if row.status != payload.expected_status:
        raise HTTPException(
            status_code=409,
            detail=f"round is {row.status}, not {payload.expected_status}; re-read it",
        )
    return row, reason, actor


@router.post("/rounds/{round_index}/void", response_model=AdminGeneratorRoundDetail)
async def admin_void_round(
    round_index: int,
    payload: AdminGeneratorRoundActionRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminGeneratorRoundDetail:
    """Void a round by operator ruling. Live round leases are expired and no
    column score from it is ever credited."""
    if payload.confirmation != void_round_confirmation(round_index):
        raise HTTPException(
            status_code=409,
            detail=(
                f"confirmation must be exactly {void_round_confirmation(round_index)}"
            ),
        )
    row, reason, actor = await _locked_round(session, round_index, payload)
    if row.status in FINAL_ROUND_STATUSES:
        raise HTTPException(status_code=409, detail=f"a {row.status} round is final")
    now = datetime.now(UTC)
    await expire_round_tickets(session, row, now=now, detail=f"operator void: {reason}")
    void_round(row, f"operator ({actor}): {reason}", now=now)
    await reconcile_voided_round_scores(session, row.round_index, now=now)
    record_operator_action(
        session,
        action="void",
        subject=f"round:{round_index}",
        actor=actor,
        reason=reason,
    )
    await session.commit()
    return await admin_round_detail(round_index, _admin, session)


@router.post("/rounds/{round_index}/close", response_model=AdminGeneratorRoundDetail)
async def admin_close_round(
    round_index: int,
    payload: AdminGeneratorRoundActionRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminGeneratorRoundDetail:
    """Close a running round now and score it with the results it has.

    For a round that will not complete (a panel agent no validator can run).
    Fewer than ``min_panel`` results voids it instead.
    """
    if payload.confirmation != f"CLOSE GENERATOR ROUND {round_index}":
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly CLOSE GENERATOR ROUND {round_index}",
        )
    row, reason, actor = await _locked_round(session, round_index, payload)
    if row.status != "running":
        raise HTTPException(status_code=409, detail="only a running round closes")
    # close_round judges min_panel by the round's own settings revision.
    outcome = await close_round(
        session,
        row,
        now=datetime.now(UTC),
        reason=f"operator ({actor}): {reason}",
    )
    record_operator_action(
        session,
        action="close",
        subject=f"round:{round_index}",
        actor=actor,
        reason=reason,
        detail={"outcome": outcome},
    )
    await session.commit()
    return await admin_round_detail(round_index, _admin, session)


@router.post(
    "/rounds/{round_index}/republish-commitment",
    response_model=AdminGeneratorRoundDetail,
)
async def admin_republish_commitment(
    round_index: int,
    payload: AdminGeneratorRoundActionRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminGeneratorRoundDetail:
    """Ask elected validators to publish a committed round's commitment again.

    Platform never publishes a commitment itself. This reopens publication
    (``pending``) and forgets every failed or unconfirmed validator claim, so
    the round's publisher order elects again from the validators fresh now.
    Confirmed publications are kept and still count toward the target.
    """
    if payload.confirmation != REPUBLISH_COMMITMENT_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {REPUBLISH_COMMITMENT_CONFIRMATION}",
        )
    row, reason, actor = await _locked_round(session, round_index, payload)
    if row.status != "committed":
        raise HTTPException(
            status_code=409,
            detail="a commitment published after the round opened proves nothing",
        )
    if row.commitment_publication == "published":
        raise HTTPException(
            status_code=409,
            detail="commitment publication already reached its validator target",
        )
    cleared = await session.execute(
        delete(GeneratorRoundCommitmentPublication).where(
            GeneratorRoundCommitmentPublication.round_index == round_index,
            GeneratorRoundCommitmentPublication.status != "confirmed",
        )
    )
    record_operator_action(
        session,
        action="republish_commitment",
        subject=f"round:{round_index}",
        actor=actor,
        reason=reason,
        detail={
            "previous": row.commitment_publication,
            "cleared_claims": int(cleared.rowcount or 0),  # type: ignore[attr-defined]
        },
    )
    row.commitment_publication = "pending"
    row.commitment_error = None
    await session.commit()
    session.expire_all()
    return await admin_round_detail(round_index, _admin, session)


@router.post(
    "/rounds/{round_index}/release-lease", response_model=AdminGeneratorRoundDetail
)
async def admin_release_round_lease(
    round_index: int,
    payload: AdminGeneratorRoundLeaseReleaseRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminGeneratorRoundDetail:
    """Release one validator's live round lease so the agent can be re-leased.

    For a validator that took a panel run and went quiet: the lease would
    otherwise hold the agent until it expires.
    """
    if payload.confirmation != RELEASE_ROUND_LEASE_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {RELEASE_ROUND_LEASE_CONFIRMATION}",
        )
    reason, actor = _check_reason(payload.reason, payload.actor)
    row = await get_round(session, round_index)
    if row is None or row.dataset_sha256 is None:
        raise HTTPException(status_code=404, detail="round has no dataset")
    now = datetime.now(UTC)
    # The round's own leased attempt names the exact ticket (by deadline), so a
    # ticket another round issued on an identical dataset is never touched.
    attempt = await session.scalar(
        select(GeneratorRoundAttempt)
        .where(
            GeneratorRoundAttempt.round_index == round_index,
            GeneratorRoundAttempt.agent_id == payload.agent_id,
            GeneratorRoundAttempt.validator_hotkey == payload.validator_hotkey,
            GeneratorRoundAttempt.status == "leased",
        )
        .with_for_update()
    )
    ticket = (
        await session.scalar(
            select(ValidatorTicket)
            .where(
                ValidatorTicket.agent_id == payload.agent_id,
                ValidatorTicket.validator_hotkey == payload.validator_hotkey,
                ValidatorTicket.purpose == TicketPurpose.GENERATOR_ROUND,
                ValidatorTicket.status == TicketStatus.ISSUED,
                ValidatorTicket.dataset_sha256 == row.dataset_sha256,
                ValidatorTicket.deadline == attempt.ticket_deadline,
            )
            .with_for_update()
        )
        if attempt is not None
        else None
    )
    if attempt is None or ticket is None:
        raise HTTPException(status_code=409, detail="no live round lease to release")
    await revoke_ticket_inference(session, ticket=ticket, now=now)
    finish_generator_round_ticket(ticket)
    attempt.status = "failed"
    attempt.detail = f"operator ({actor}): {reason}"
    attempt.finished_at = now
    record_operator_action(
        session,
        action="release_lease",
        subject=f"round:{round_index}",
        actor=actor,
        reason=reason,
        detail={
            "agent_id": str(payload.agent_id),
            "validator_hotkey": payload.validator_hotkey,
        },
    )
    await append_audit_entry(
        session,
        agent_id=payload.agent_id,
        validator_hotkey=payload.validator_hotkey,
        event="generator_round_lease_released",
        payload={"round_index": round_index, "actor": actor, "reason": reason},
        recorded_at=now,
    )
    await session.commit()
    return await admin_round_detail(round_index, _admin, session)


def _default_generator_store(request: Request) -> HippiusClient:
    # The private inference-trace bucket, as ATH rulings uploads use; never a
    # bucket that may serve a public prefix.
    client = getattr(request.app.state, "traces_hippius", None)
    if client is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "default generator upload storage is not configured; send source_base64"
            ),
        )
    return client


def _default_generator_prefix(actor: str) -> str:
    # The slug is readable but lossy (case and punctuation fold), so a digest
    # of the exact actor keeps two operators with one slug in distinct scopes.
    digest = hashlib.sha256(actor.encode()).hexdigest()[:16]
    return f"{DEFAULT_GENERATOR_UPLOAD_PREFIX}{actor_slug(actor)}-{digest}/"


def _header_actor(x_admin_actor: str | None) -> str:
    actor = (x_admin_actor or "").strip()
    if not 1 <= len(actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    return actor


@router.post(
    "/default-generator/upload-url",
    response_model=AdminDefaultGeneratorUploadResponse,
)
async def admin_create_default_generator_upload(
    request: Request, _admin: AdminDep, x_admin_actor: ActorDep = None
) -> AdminDefaultGeneratorUploadResponse:
    """Issue a five-minute presigned PUT for one default-generator archive.

    Register it with ``POST /default-generator`` and ``upload_key``; the key is
    scoped to the issuing operator.
    """
    actor = _header_actor(x_admin_actor)
    client = _default_generator_store(request)
    now = datetime.now(UTC)
    key = f"{_default_generator_prefix(actor)}{now:%Y-%m-%d}/{uuid4()}.tar.gz"
    url = await client.presigned_put_url(
        key=key,
        content_type=DEFAULT_GENERATOR_UPLOAD_CONTENT_TYPE,
        expires_in=DEFAULT_GENERATOR_UPLOAD_TTL_SECONDS,
    )
    return AdminDefaultGeneratorUploadResponse(
        bucket=client.bucket,
        key=key,
        url=url,
        content_type=DEFAULT_GENERATOR_UPLOAD_CONTENT_TYPE,
        expires_in=DEFAULT_GENERATOR_UPLOAD_TTL_SECONDS,
        max_bytes=MAX_SOURCE_ARCHIVE_BYTES,
    )


async def _inspect_default_source(
    request: Request,
    payload: AdminDefaultGeneratorRequest,
    x_admin_actor: str | None,
) -> InspectedUpload:
    if payload.upload_key is None:
        assert payload.source_base64 is not None
        return inspect_upload(
            source_base64=payload.source_base64, source_sha256=payload.source_sha256
        )
    key = normalize_object_key(payload.upload_key)
    # Scope by the authenticated actor header, as the issuing route does, never
    # by the free-form body actor.
    scope = _default_generator_prefix(_header_actor(x_admin_actor))
    if not key.startswith(scope):
        raise HTTPException(
            status_code=403,
            detail=f"upload_key must be under this operator's prefix {scope}",
        )
    client = _default_generator_store(request)
    try:
        raw = await client.get_object(key=key, max_bytes=MAX_SOURCE_ARCHIVE_BYTES)
    except ObjectNotFoundError:
        raise HTTPException(
            status_code=404,
            detail="default generator upload not found; upload it first",
        ) from None
    except ObjectDownloadFailedError as exc:
        raise HTTPException(
            status_code=422,
            detail=(
                "default generator upload could not be read within "
                f"{MAX_SOURCE_ARCHIVE_BYTES} bytes: {exc}"
            ),
        ) from None
    return inspect_source(raw, source_sha256=payload.source_sha256)


@router.post("/default-generator", response_model=AdminDefaultGeneratorResponse)
async def admin_register_default_generator(
    payload: AdminDefaultGeneratorRequest,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: ActorDep = None,
) -> AdminDefaultGeneratorResponse:
    """Register the public default generator that fills empty counted columns.

    The source is checked like any upload, owned by nobody, never on the
    ledger, and qualified by the scorer like any generator before it can fill
    a column. A new registration supersedes the previous default.
    """
    if payload.confirmation != REGISTER_DEFAULT_GENERATOR_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=(
                "confirmation must be exactly "
                f"{REGISTER_DEFAULT_GENERATOR_CONFIRMATION}"
            ),
        )
    reason, actor = _check_reason(payload.reason, payload.actor)
    try:
        inspected = await _inspect_default_source(request, payload, x_admin_actor)
    except UploadRejected as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    info = inspected.info
    index_keys, index_error = await asyncio.to_thread(
        prepare_submission_index, inspected.raw
    )
    # The same tree lock miner uploads take, so a concurrent upload of these
    # files cannot also register them.
    await lock_source_tree(session, info.tree_sha256)
    existing = await get_submission_by_sha(session, payload.source_sha256)
    if existing is None:
        existing = await get_submission_by_tree(session, info.tree_sha256)
    if existing is not None and not existing.public_default:
        raise HTTPException(
            status_code=409,
            detail=f"this source is already miner submission {existing.submission_id}",
        )
    if existing is not None and existing.status == "active":
        return AdminDefaultGeneratorResponse(
            submission_id=existing.submission_id,
            source_sha256=existing.source_sha256,
            tree_sha256=existing.tree_sha256,
            status="active",
        )
    now = datetime.now(UTC)
    superseded = list(
        await session.scalars(
            update(GeneratorSubmission)
            .where(
                GeneratorSubmission.public_default.is_(True),
                GeneratorSubmission.status == "active",
            )
            .values(
                status="superseded",
                status_reason=f"default generator replaced by operator ({actor})",
                updated_at=now,
            )
            .returning(GeneratorSubmission.submission_id)
        )
    )
    row = GeneratorSubmission(
        submission_id=uuid4(),
        miner_hotkey=payload.miner_hotkey,
        owner_key="public-default",
        source_sha256=payload.source_sha256,
        tree_sha256=info.tree_sha256,
        source_bytes=inspected.raw,
        size_bytes=len(inspected.raw),
        module=info.module,
        go_version=info.go_version,
        file_count=info.files,
        status="active",
        status_reason=f"public default generator: {reason}"[:1000],
        attempts=0,
        next_run_at=now,
        submitted_at=now,
        updated_at=now,
        public_default=True,
    )
    session.add(row)
    await session.flush()
    await store_generator_items(
        session,
        submission_id=row.submission_id,
        keys=index_keys,
        error=index_error,
    )
    record_operator_action(
        session,
        action="register_default_generator",
        subject=str(row.submission_id),
        actor=actor,
        reason=reason,
        detail={
            "source_sha256": payload.source_sha256,
            "upload_key": payload.upload_key,
            "superseded": [str(sid) for sid in superseded],
        },
    )
    await session.commit()
    assert hashlib.sha256(inspected.raw).hexdigest() == payload.source_sha256
    return AdminDefaultGeneratorResponse(
        submission_id=row.submission_id,
        source_sha256=row.source_sha256,
        tree_sha256=row.tree_sha256,
        status="active",
        superseded=superseded,
    )
