"""Audited operator control and inspection for the generator competition.

Settings are append-only, whole-object revisions guarded by
``expected_revision`` and an exact confirmation phrase naming the mode.
Submission and qualification-run detail expose the evaluation (build,
per-seed validation, determinism, probe) and its outcome. Generator source is
served only through the bounded, audited source reads (manifest, line range,
search), never in submission or run detail; a run's seeds are revealed only
after it finished, and probe seeds are never served at all. Round control
lives in ``admin_generator_rounds``.
"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from ditto.api_models.admin_artifact_download import AdminArchiveChunk
from ditto.api_models.benchmark_contract import benchmark_contract
from ditto.api_models.generator import (
    CLEAR_COPY_HOLD_CONFIRMATION,
    PROBE_ROTATION_CONFIRMATION,
    REINSTATE_SUBMISSION_CONFIRMATION,
    REJECT_SUBMISSION_CONFIRMATION,
    REVIEW_HOLD_CONFIRMATION,
    REVIEW_HOLD_NOTICE,
    AdminGeneratorProbeResponse,
    AdminGeneratorProbeRotateRequest,
    AdminGeneratorPromotionCandidatesResponse,
    AdminGeneratorReinstateRequest,
    AdminGeneratorRunDetail,
    AdminGeneratorScorerStatus,
    AdminGeneratorSettingsRequest,
    AdminGeneratorSettingsResponse,
    AdminGeneratorSourceExcerpt,
    AdminGeneratorSourceListing,
    AdminGeneratorSourceSearchResult,
    AdminGeneratorSubmissionActionRequest,
    AdminGeneratorSubmissionDetail,
    AdminGeneratorSubmissionListResponse,
    AdminGeneratorUnreleasedCopyCoverage,
    AdminGeneratorUnreleasedCopyIndex,
    AdminGeneratorUnreleasedCopySignal,
    AdminGeneratorUnreleasedCopySignalList,
    AdminGeneratorUnreleasedCopySummary,
    EffectiveGeneratorSettings,
    GeneratorCaseVerdictView,
    GeneratorProbeEpochView,
    GeneratorPromotionCandidate,
    GeneratorScorerHeartbeatView,
    GeneratorSettingsRevision,
    GeneratorUnreleasedCopyEvaluation,
    generator_settings_confirmation,
)
from ditto.api_server.admin_artifact_download import (
    DEFAULT_ARCHIVE_CHUNK_BYTES,
    MAX_ARCHIVE_CHUNK_BYTES,
    ArchiveChunk,
    verified_chunk,
)
from ditto.api_server.artifact_audit import client_ip, request_detail
from ditto.api_server.dependencies import get_session
from ditto.api_server.dueling_seasons import agent_scoring_stop_refusal
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.generator_competition import (
    DEFAULT_SETTINGS,
    load_settings,
    run_summary,
    settings_checksum,
    settings_from_row,
    submission_summary,
)
from ditto.api_server.generator_round_reservation import (
    invalidate_round_reservation,
)
from ditto.api_server.generator_rounds import active_round_contract, void_round
from ditto.api_server.generator_scorer_capability import (
    SCORER_CAPABILITY_TTL,
    grading_versions,
    is_live,
    list_heartbeats,
    live_scorer,
    refusal,
)
from ditto.api_server.generator_unreleased_copy import SIGNAL_VERSION
from ditto.api_server.source_inspect import (
    MAX_READ_LINES,
    MAX_SEARCH_CONTEXT,
    MAX_SEARCH_MATCHES,
    MAX_SEARCH_PATTERN_CHARS,
    SourceInspectError,
    TarSourceInspector,
)
from ditto.db.models import GeneratorCompetitionSettingsRevision as RevisionRow
from ditto.db.models import (
    GeneratorDistinctiveItems,
    GeneratorOperatorAction,
    GeneratorProbeEpoch,
    GeneratorRound,
    GeneratorRoundCaseVerdict,
    GeneratorSubmission,
    GeneratorUnreleasedCopySignal,
)
from ditto.db.queries.artifact_fetch_audit import (
    ENDPOINT_ADMIN_GENERATOR_SOURCE_ARCHIVE,
    ENDPOINT_ADMIN_GENERATOR_SOURCE_FILE,
    ENDPOINT_ADMIN_GENERATOR_SOURCE_FILES,
    ENDPOINT_ADMIN_GENERATOR_SOURCE_SEARCH,
    record_artifact_fetch,
)
from ditto.db.queries.generator import (
    abandon_run,
    case_status_counts,
    clear_lease,
    current_probe_epoch,
    get_run,
    get_submission,
    insert_generator_settings_revision,
    latest_generator_settings_revision,
    latest_runs,
    list_generator_settings_revisions,
    list_probe_epochs,
    list_runs,
    list_submissions,
    list_verdicts,
    lock_hotkey_uploads,
    record_operator_action,
    rotate_probe_epoch,
    submission_counts_by_status,
    supersede_active,
)
from ditto.db.queries.generator_unreleased_copy import (
    generator_index_coverage,
    generator_signal_payload,
    list_generator_signals,
    score_generator_signal,
)
from ditto.generator_archive import ArchiveRejected, inspect_archive

router = APIRouter(prefix="/admin/generator-competition", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]
MIN_REASON_LENGTH = 8
MAX_ACTOR_LENGTH = 120


def _revision(row: RevisionRow) -> GeneratorSettingsRevision:
    settings, valid = settings_from_row(row)
    return GeneratorSettingsRevision(
        revision=row.revision,
        parent_revision=row.parent_revision,
        scope=row.scope,
        settings=settings,
        settings_valid=valid,
        reason=row.reason,
        actor=row.actor,
        created_at=row.created_at,
        checksum=row.checksum,
    )


@router.get("/settings", response_model=AdminGeneratorSettingsResponse)
async def get_settings(
    _admin: AdminDep, session: SessionDep
) -> AdminGeneratorSettingsResponse:
    """Current policy, append-only history, the default, and what is in force."""
    latest = await latest_generator_settings_revision(session)
    history = await list_generator_settings_revisions(session)
    current = _revision(latest) if latest is not None else None
    return AdminGeneratorSettingsResponse(
        current=[current] if current is not None else [],
        history=[_revision(row) for row in history],
        default=DEFAULT_SETTINGS,
        effective=EffectiveGeneratorSettings(
            revision=latest.revision if latest is not None else 0,
            settings=current.settings if current is not None else DEFAULT_SETTINGS,
            checksum=latest.checksum if latest is not None else "",
            source="revision"
            if current is not None and current.settings_valid
            else "default",
            settings_valid=current.settings_valid if current is not None else True,
        ),
    )


async def _retire_rounds_for_interval_change(
    session: AsyncSession, *, old: int, new: int, actor: str, reason: str
) -> None:
    """Rounds freeze their span when committed, and indexes continue from the
    latest round (``generator_rounds.round_clock``), so a new interval only
    sets the length of rounds committed after it. A round that has opened
    (seeded, generating or running) still blocks the change, so no round runs
    beside a policy it did not open under; a committed round that never
    opened holds no seed and is voided in this same transaction, so the new
    interval starts with the round after it."""
    open_rows = list(
        await session.scalars(
            select(GeneratorRound)
            .where(GeneratorRound.status.in_(("committed", "generating", "running")))
            .with_for_update()
        )
    )
    started = [r.round_index for r in open_rows if r.status != "committed"]
    if started:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail=(
                f"epochs_per_round cannot change while round(s) {started} are "
                "open; let them finish or void them, then retry"
            ),
        )
    now = datetime.now(UTC)
    for row in open_rows:
        void_round(row, f"round interval changed from {old} to {new}", now=now)
        record_operator_action(
            session,
            action="void",
            subject=f"round:{row.round_index}",
            actor=actor,
            reason=f"epochs_per_round {old} -> {new}: {reason}",
        )


@router.post("/settings", response_model=GeneratorSettingsRevision)
async def create_settings_revision(
    request: Request,
    payload: AdminGeneratorSettingsRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> GeneratorSettingsRevision:
    """Append one optimistic, confirmation-gated revision."""
    reason = payload.reason.strip()
    actor = payload.actor.strip()
    expected_confirmation = generator_settings_confirmation(payload.settings.mode)
    if len(reason) < MIN_REASON_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=(
                f"reason must be at least {MIN_REASON_LENGTH} characters after trimming"
            ),
        )
    if not 1 <= len(actor) <= MAX_ACTOR_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=f"actor must be 1-{MAX_ACTOR_LENGTH} characters after trimming",
        )
    if payload.scope != "*":
        raise HTTPException(
            status_code=422,
            detail=(
                "generator competition settings are subnet-global; scope must be '*'"
            ),
        )
    if payload.confirmation != expected_confirmation:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {expected_confirmation}",
        )
    season_refused = payload.settings.dueling_season_refusal()
    shadow_version = payload.settings.dueling_shadow_bench_version
    if season_refused is None and shadow_version is not None:
        try:
            benchmark_contract(shadow_version)
        except ValueError:
            season_refused = (
                f"dueling_shadow_bench_version {shadow_version} is not a shipped "
                "bench contract"
            )
    if season_refused is not None:
        raise HTTPException(status_code=422, detail=season_refused)
    latest = await latest_generator_settings_revision(session)
    actual = latest.revision if latest is not None else 0
    if payload.expected_revision != actual:
        raise HTTPException(
            status_code=409,
            detail=(
                "generator competition settings changed; refresh before applying "
                f"(expected {payload.expected_revision}, current {actual})"
            ),
        )
    if payload.settings.mode != "off" and not payload.override_scorer_capability:
        refused = refusal(
            await live_scorer(session, now=datetime.now(UTC)),
            payload.settings.cases_per_seed,
        )
        if refused is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{refused}: redeploy the scorer first, or pass "
                    "override_scorer_capability to apply it anyway (its rounds "
                    "void and its qualifications wait until a capable scorer polls)"
                ),
            )
    current = (await load_settings(session)).settings
    if not payload.override_dueling_stop:
        stops = await agent_scoring_stop_refusal(
            session, current=current, proposed=payload.settings
        )
        if stops is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{stops}. To close uploads only, set uploads_paused and keep "
                    "mode and dueling_enabled as they are. To stop agent scoring "
                    "on purpose, pass override_dueling_stop"
                ),
            )
    if payload.settings.epochs_per_round != current.epochs_per_round:
        await _retire_rounds_for_interval_change(
            session,
            old=current.epochs_per_round,
            new=payload.settings.epochs_per_round,
            actor=actor,
            reason=reason,
        )
    try:
        row = await insert_generator_settings_revision(
            session,
            parent_revision=actual,
            settings=payload.settings.model_dump(mode="json"),
            checksum=settings_checksum(payload.settings),
            reason=reason,
            actor=actor,
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="generator competition settings changed concurrently; refresh",
        ) from exc
    await session.refresh(row)
    # Round slot reservations follow mode/validator_rounds_enabled; land the
    # change on this worker now, the others within the resolver TTL.
    invalidate_round_reservation(request.app.state)
    return _revision(row)


@router.get("/scorer", response_model=AdminGeneratorScorerStatus)
async def get_scorer_status(
    _admin: AdminDep, session: SessionDep
) -> AdminGeneratorScorerStatus:
    """What each generator scorer last advertised, and whether the live one
    can run the governing ``cases_per_seed``."""
    now = datetime.now(UTC)
    rows = await list_heartbeats(session)
    live = await live_scorer(session, now=now)
    cases = (await load_settings(session)).settings.cases_per_seed
    refused = refusal(live, cases)
    contract = await active_round_contract(session)
    known = (
        live is not None and live.min_cases is not None and live.max_cases is not None
    )
    return AdminGeneratorScorerStatus(
        scorers=[
            GeneratorScorerHeartbeatView(
                scorer_id=row.scorer_id,
                scorer_version=row.scorer_version,
                min_cases=row.min_cases,
                max_cases=row.max_cases,
                sandbox=row.sandbox,
                build_revision=row.build_revision,
                last_poll=row.last_poll,
                first_seen_at=row.first_seen_at,
                last_seen_at=row.last_seen_at,
                live=is_live(row, now=now),
                grading_bench_versions=row.grading_bench_versions,
                effective_grading_bench_versions=list(grading_versions(row)),
                dueling_work_kinds=row.dueling_work_kinds,
            )
            for row in rows
        ],
        live_scorer_id=live.scorer_id if live is not None else None,
        capability_ttl_seconds=int(SCORER_CAPABILITY_TTL.total_seconds()),
        cases_per_seed=cases,
        supports_cases_per_seed=(refused is None) if known else None,
        refusal=refused,
        round_contract=contract,
        supports_round_contract=(
            contract in grading_versions(live) if live is not None else None
        ),
    )


SubmissionStatusFilter = Literal["active", "superseded", "rejected"]


@router.get("/submissions", response_model=AdminGeneratorSubmissionListResponse)
async def admin_list_submissions(
    _admin: AdminDep,
    session: SessionDep,
    hotkey: Annotated[str | None, Query(max_length=64)] = None,
    status: SubmissionStatusFilter | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminGeneratorSubmissionListResponse:
    rows = await list_submissions(
        session, miner_hotkey=hotkey, status=status, limit=limit, offset=offset
    )
    latest = await latest_runs(session, [row.submission_id for row in rows])
    counts = await case_status_counts(session, [run.run_id for run in latest.values()])
    return AdminGeneratorSubmissionListResponse(
        submissions=[
            submission_summary(
                row,
                latest.get(row.submission_id),
                counts.get(latest[row.submission_id].run_id)
                if row.submission_id in latest
                else None,
            )
            for row in rows
        ],
        counts_by_status=await submission_counts_by_status(session),
    )


@router.get(
    "/submissions/{submission_id}", response_model=AdminGeneratorSubmissionDetail
)
async def admin_submission_detail(
    submission_id: UUID, _admin: AdminDep, session: SessionDep
) -> AdminGeneratorSubmissionDetail:
    row = await get_submission(session, submission_id)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown submission")
    runs = await list_runs(session, submission_id)
    counts = await case_status_counts(session, [run.run_id for run in runs])
    latest = next((run for run in runs if run.status != "abandoned"), None)
    rejected = row.status == "rejected"
    ruling = await _operator_ruling(session, row) if rejected else False
    blockers = (
        await _reinstate_blockers(session, row, override_operator_ruling=False)
        if rejected
        else []
    )
    return AdminGeneratorSubmissionDetail(
        summary=submission_summary(
            row, latest, counts.get(latest.run_id) if latest else None
        ),
        owner_key=row.owner_key,
        attempts=row.attempts,
        lease_run_id=row.lease_run_id,
        lease_expires_at=row.lease_expires_at,
        runs=[
            summary
            for run in runs
            if (summary := run_summary(run, counts.get(run.run_id))) is not None
        ],
        operator_ruling=ruling,
        reinstate_blockers=blockers,
        copy_hold_reason=None if row.review_held else row.copy_hold_reason,
        copy_hold_matched_submission_id=row.copy_hold_matched_submission_id,
        copy_hold_cleared_at=row.copy_hold_cleared_at,
        copy_hold_cleared_by=row.copy_hold_cleared_by,
        review_held_at=(
            row.copy_held_at if row.status == "active" and row.review_held else None
        ),
    )


def _require_actor(x_admin_actor: str | None) -> str:
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= MAX_ACTOR_LENGTH:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    return x_admin_actor


async def _source_inspector(
    session: AsyncSession, submission_id: UUID
) -> tuple[str, TarSourceInspector]:
    """Open one generator's stored archive after re-checking its digest.

    Returns the verified ``source_sha256`` and a bounded reader. The archive
    is the exact upload the miner signed (at most 4 MiB), so the screening
    source reader's bounds cover it.
    """
    row = await get_submission(session, submission_id)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown submission")
    source = bytes(row.source_bytes)
    source_sha256 = row.source_sha256

    def _verify_and_open() -> TarSourceInspector:
        # Hashing and archive characterization are CPU-bound over
        # miner-supplied bytes; keep them off the event loop.
        if hashlib.sha256(source).hexdigest() != source_sha256:
            raise HTTPException(
                status_code=502, detail="stored source does not match its digest"
            )
        return TarSourceInspector(source)

    try:
        return source_sha256, await asyncio.to_thread(_verify_and_open)
    except SourceInspectError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get(
    "/submissions/{submission_id}/source-files",
    response_model=AdminGeneratorSourceListing,
)
async def admin_generator_source_files(
    submission_id: UUID,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminGeneratorSourceListing:
    """Audited, bounded file inventory of one generator's source archive."""
    actor = _require_actor(x_admin_actor)
    source_sha256, inspector = await _source_inspector(session, submission_id)
    listing = await asyncio.to_thread(inspector.listing)
    await record_artifact_fetch(
        session,
        agent_id=submission_id,
        endpoint=ENDPOINT_ADMIN_GENERATOR_SOURCE_FILES,
        requester_kind="admin",
        requester_id=actor,
        artifact_sha256=source_sha256,
        source_ip=client_ip(request),
        detail=request_detail(request),
    )
    return AdminGeneratorSourceListing(
        submission_id=submission_id,
        source_sha256=source_sha256,
        **listing,  # type: ignore[arg-type]
    )


@router.get(
    "/submissions/{submission_id}/source-file",
    response_model=AdminGeneratorSourceExcerpt,
)
async def admin_generator_source_file(
    submission_id: UUID,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    path: Annotated[str, Query(min_length=1, max_length=240)],
    start_line: Annotated[int, Query(ge=1)] = 1,
    end_line: Annotated[int, Query(ge=1)] = MAX_READ_LINES,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminGeneratorSourceExcerpt:
    """Audited, bounded line excerpt from one generator source file.

    A generator that ships hand-built cases (a JSON world file, an answer
    table) can be audited here before any round runs it.
    """
    actor = _require_actor(x_admin_actor)
    source_sha256, inspector = await _source_inspector(session, submission_id)
    try:
        excerpt = await asyncio.to_thread(inspector.read, path, start_line, end_line)
    except SourceInspectError as error:
        status = 404 if error.code == "file-not-found" else 422
        raise HTTPException(status_code=status, detail=str(error)) from error
    await record_artifact_fetch(
        session,
        agent_id=submission_id,
        endpoint=ENDPOINT_ADMIN_GENERATOR_SOURCE_FILE,
        requester_kind="admin",
        requester_id=actor,
        artifact_sha256=source_sha256,
        source_ip=client_ip(request),
        detail=request_detail(
            request,
            path=path,
            start_line=excerpt["start_line"],
            end_line=excerpt["end_line"],
        ),
    )
    return AdminGeneratorSourceExcerpt(
        submission_id=submission_id,
        source_sha256=source_sha256,
        **excerpt,  # type: ignore[arg-type]
    )


@router.get(
    "/submissions/{submission_id}/source-archive",
    response_model=AdminArchiveChunk,
)
async def admin_generator_source_archive(
    submission_id: UUID,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    offset: Annotated[int, Query(ge=0)] = 0,
    max_bytes: Annotated[
        int, Query(ge=1, le=MAX_ARCHIVE_CHUNK_BYTES)
    ] = DEFAULT_ARCHIVE_CHUNK_BYTES,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminArchiveChunk:
    """Audited, digest-verified bytes of one generator's stored archive.

    Any status and any version: the exact upload the miner signed, so an
    operator can audit the whole tree offline instead of through 400-line
    windows or the public release endpoint (which serves only released
    sources). Every chunk re-hashes the whole archive against
    ``source_sha256`` and re-derives ``tree_sha256``, and leaves one audit row.
    """
    actor = _require_actor(x_admin_actor)
    row = await get_submission(session, submission_id)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown submission")
    source = bytes(row.source_bytes)

    def _verify() -> tuple[ArchiveChunk, bool | None]:
        # Hashing and decompression are CPU-bound over miner-supplied bytes.
        chunk = verified_chunk(
            source,
            expected_sha256=row.source_sha256,
            offset=offset,
            max_bytes=max_bytes,
        )
        try:
            tree_ok: bool | None = inspect_archive(source).tree_sha256 == (
                row.tree_sha256
            )
        except ArchiveRejected:
            # Upload rules tightened since this archive was accepted; its
            # bytes are still digest-verified, the tree just cannot be
            # re-derived by today's inspector.
            tree_ok = None
        return chunk, tree_ok

    chunk, tree_ok = await asyncio.to_thread(_verify)
    await record_artifact_fetch(
        session,
        agent_id=submission_id,
        endpoint=ENDPOINT_ADMIN_GENERATOR_SOURCE_ARCHIVE,
        requester_kind="admin",
        requester_id=actor,
        artifact_sha256=row.source_sha256,
        source_ip=client_ip(request),
        detail=request_detail(
            request,
            offset=chunk.offset,
            chunk_bytes=chunk.chunk_bytes,
            size_bytes=chunk.size_bytes,
        ),
    )
    return AdminArchiveChunk(
        kind="generator_source",
        submission_id=submission_id,
        miner_hotkey=row.miner_hotkey,
        status=row.status,
        filename=f"ditto-generator-{submission_id}.tar.gz",
        sha256=row.source_sha256,
        tree_sha256=row.tree_sha256,
        tree_sha256_verified=tree_ok,
        size_bytes=chunk.size_bytes,
        offset=chunk.offset,
        chunk_bytes=chunk.chunk_bytes,
        chunk_sha256=chunk.chunk_sha256,
        data_base64=chunk.data_base64,
        next_offset=chunk.next_offset,
    )


@router.get(
    "/submissions/{submission_id}/source-search",
    response_model=AdminGeneratorSourceSearchResult,
)
async def admin_generator_source_search(
    submission_id: UUID,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    pattern: Annotated[str, Query(min_length=1, max_length=MAX_SEARCH_PATTERN_CHARS)],
    mode: Literal["regex", "literal"] = "regex",
    ignore_case: bool = False,
    path_glob: Annotated[str | None, Query(max_length=240)] = None,
    context: Annotated[int, Query(ge=0, le=MAX_SEARCH_CONTEXT)] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_SEARCH_MATCHES)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminGeneratorSourceSearchResult:
    """Audited grep across one generator's readable source, in one request.

    Finds where a generator builds its cases or which data file holds a case
    id, so the operator reads only the region a match names.
    """
    actor = _require_actor(x_admin_actor)
    source_sha256, inspector = await _source_inspector(session, submission_id)
    try:
        found = await asyncio.to_thread(
            inspector.search,
            pattern,
            mode=mode,
            ignore_case=ignore_case,
            path_glob=path_glob,
            context=context,
            limit=limit,
            offset=offset,
        )
    except SourceInspectError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    await record_artifact_fetch(
        session,
        agent_id=submission_id,
        endpoint=ENDPOINT_ADMIN_GENERATOR_SOURCE_SEARCH,
        requester_kind="admin",
        requester_id=actor,
        artifact_sha256=source_sha256,
        source_ip=client_ip(request),
        # The pattern is recorded, as for screening source: the trail shows
        # what an operator went looking for, not merely that they looked.
        detail=request_detail(
            request,
            pattern=pattern,
            mode=mode,
            path_glob=path_glob,
            match_count=found["match_count"],
        ),
    )
    return AdminGeneratorSourceSearchResult(
        submission_id=submission_id,
        source_sha256=source_sha256,
        **found,  # type: ignore[arg-type]
    )


async def _operator_ruling(session: AsyncSession, row: GeneratorSubmission) -> bool:
    """Whether the current rejection is an operator ruling.

    The audit log decides: the latest ``reject``/``reinstate`` action on the
    submission is a ``reject`` and the stored reason is still the one
    ``reject_submission`` stamped (a reinstated generator that a scorer verdict
    rejects again carries the verdict's reason instead). With no audit row,
    the ``operator (`` prefix alone decides.
    """
    latest = await session.scalar(
        select(GeneratorOperatorAction.action)
        .where(
            GeneratorOperatorAction.subject == str(row.submission_id),
            GeneratorOperatorAction.action.in_(("reject", "reinstate")),
        )
        .order_by(
            GeneratorOperatorAction.created_at.desc(),
            GeneratorOperatorAction.id.desc(),
        )
        .limit(1)
    )
    stamped = (row.status_reason or "").startswith("operator (")
    if latest == "reinstate":
        return False
    return stamped


async def _reinstate_blockers(
    session: AsyncSession,
    row: GeneratorSubmission,
    *,
    override_operator_ruling: bool,
) -> list[str]:
    """Every reason ``reinstate`` refuses this submission now.

    Shared by the write and the submission detail, so the operator sees the
    exact guard before acting. Uploads keep at most one active submission per
    hotkey, and a newer upload is the miner's choice; neither is undone here.
    """
    if row.status != "rejected":
        return [f"submission is {row.status}, not rejected"]
    blockers: list[str] = []
    if not override_operator_ruling and await _operator_ruling(session, row):
        blockers.append(
            "rejected by an operator ruling; pass override_operator_ruling to "
            "undo the ruling"
        )
    others = await session.execute(
        select(
            GeneratorSubmission.submission_id,
            GeneratorSubmission.status,
            GeneratorSubmission.submitted_at,
        )
        .where(
            GeneratorSubmission.miner_hotkey == row.miner_hotkey,
            GeneratorSubmission.submission_id != row.submission_id,
        )
        .order_by(GeneratorSubmission.submitted_at, GeneratorSubmission.submission_id)
    )
    for other_id, other_status, submitted_at in others.tuples():
        newer = _aware(submitted_at) > _aware(row.submitted_at)
        if other_status == "active" and not newer:
            # The generator this upload superseded, restored when it was
            # rejected (restore_superseded). Reinstating supersedes it again,
            # as the upload did.
            continue
        if other_status == "active":
            blockers.append(
                f"hotkey already has active submission {other_id}; one active "
                "generator per hotkey"
            )
        elif newer:
            blockers.append(
                f"hotkey uploaded newer submission {other_id} ({other_status}); "
                "a newer upload supersedes this one"
            )
    if row.public_default:
        other_default = await session.scalar(
            select(GeneratorSubmission.submission_id).where(
                GeneratorSubmission.public_default.is_(True),
                GeneratorSubmission.status == "active",
                GeneratorSubmission.submission_id != row.submission_id,
            )
        )
        if other_default is not None:
            blockers.append(
                f"public default generator {other_default} is already active"
            )
    return blockers


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def _locked_submission(
    session: AsyncSession,
    submission_id: UUID,
    payload: AdminGeneratorSubmissionActionRequest,
):
    reason = payload.reason.strip()
    actor = payload.actor.strip()
    if len(reason) < MIN_REASON_LENGTH or not 1 <= len(actor) <= MAX_ACTOR_LENGTH:
        raise HTTPException(status_code=422, detail="reason and actor are required")
    row = await get_submission(session, submission_id, for_update=True)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown submission")
    if row.status != payload.expected_status:
        raise HTTPException(
            status_code=409,
            detail=(
                f"submission is {row.status}, not {payload.expected_status}; "
                "re-read it and retry"
            ),
        )
    return row, reason, actor


@router.post(
    "/submissions/{submission_id}/rescore",
    response_model=AdminGeneratorSubmissionDetail,
)
async def rescore_submission(
    submission_id: UUID,
    payload: AdminGeneratorSubmissionActionRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminGeneratorSubmissionDetail:
    """Re-qualify an active generator now on fresh seeds (build, validity,
    determinism, probe). It stays out of new round columns until it passes
    again; an in-flight qualification run is left to finish."""
    row, reason, actor = await _locked_submission(session, submission_id, payload)
    if row.status != "active":
        raise HTTPException(status_code=409, detail="only an active generator runs")
    if row.copy_held_at is not None:
        raise HTTPException(
            status_code=409, detail="submission is held; clear the hold first"
        )
    now = datetime.now(UTC)
    row.next_run_at = now
    row.qualified_at = None
    row.attempts = 0
    row.updated_at = now
    record_operator_action(
        session,
        action="rescore",
        subject=str(row.submission_id),
        actor=actor,
        reason=reason,
    )
    await session.commit()
    return await admin_submission_detail(submission_id, _admin, session)


@router.post(
    "/submissions/{submission_id}/reject",
    response_model=AdminGeneratorSubmissionDetail,
)
async def reject_submission(
    submission_id: UUID,
    payload: AdminGeneratorSubmissionActionRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminGeneratorSubmissionDetail:
    """Reject a generator by operator ruling (abuse, a copy the probe missed).

    It leaves the ledger at once, an in-flight qualification run is abandoned,
    and it never holds another round column. A column it holds in a round
    already generated keeps running (the dataset is frozen) but its score is
    never credited. The miner can still upload a new generator.
    """
    if payload.confirmation != REJECT_SUBMISSION_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {REJECT_SUBMISSION_CONFIRMATION}",
        )
    row, reason, actor = await _locked_submission(session, submission_id, payload)
    if row.status == "rejected":
        raise HTTPException(status_code=409, detail="submission is already rejected")
    now = datetime.now(UTC)
    if row.lease_run_id is not None:
        await abandon_run(session, row.lease_run_id, now=now)
        clear_lease(row, now=now)
    row.status = "rejected"
    row.status_reason = f"operator ({actor}): {reason}"[:1000]
    row.updated_at = now
    record_operator_action(
        session,
        action="reject",
        subject=str(row.submission_id),
        actor=actor,
        reason=reason,
    )
    await session.commit()
    return await admin_submission_detail(submission_id, _admin, session)


@router.post(
    "/submissions/{submission_id}/review-hold",
    response_model=AdminGeneratorSubmissionDetail,
)
async def hold_submission_for_review(
    submission_id: UUID,
    payload: AdminGeneratorSubmissionActionRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminGeneratorSubmissionDetail:
    """Hold one active generator while an operator reviews it.

    It takes no round, challenger or dueling place and earns no generator pay
    until ``clear-copy-hold`` ends the review or it is rejected. Its
    qualification, scores and place in line stay as they are. The miner sees
    :data:`REVIEW_HOLD_NOTICE`; the operator's reason goes to the audit only.
    """
    if payload.confirmation != REVIEW_HOLD_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {REVIEW_HOLD_CONFIRMATION}",
        )
    row, reason, actor = await _locked_submission(session, submission_id, payload)
    if row.status != "active" or row.public_default:
        raise HTTPException(
            status_code=409, detail="only an active miner generator can be held"
        )
    if row.copy_held_at is not None:
        raise HTTPException(status_code=409, detail="submission is already held")
    now = datetime.now(UTC)
    detail = {
        "previous_status_reason": row.status_reason,
        "previous_matched_submission_id": (
            str(row.copy_hold_matched_submission_id)
            if row.copy_hold_matched_submission_id
            else None
        ),
    }
    if row.lease_run_id is not None:
        # Its result would overwrite the hold; it qualifies after the review.
        await abandon_run(session, row.lease_run_id, now=now)
        clear_lease(row, now=now)
    row.copy_held_at = now
    row.copy_hold_reason = REVIEW_HOLD_NOTICE
    row.copy_hold_matched_submission_id = None
    row.status_reason = REVIEW_HOLD_NOTICE
    row.updated_at = now
    record_operator_action(
        session,
        action="hold_for_review",
        subject=str(row.submission_id),
        actor=actor,
        reason=reason,
        detail=detail,
        # The payment replay reads the hold's start and end from the audit.
        created_at=now,
    )
    await session.commit()
    return await admin_submission_detail(submission_id, _admin, session)


@router.post(
    "/submissions/{submission_id}/clear-copy-hold",
    response_model=AdminGeneratorSubmissionDetail,
)
async def clear_submission_copy_hold(
    submission_id: UUID,
    payload: AdminGeneratorSubmissionActionRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminGeneratorSubmissionDetail:
    """Clear an active hold on one generator submission, copy or review.

    After a review hold it is exactly where it was: same qualification, same
    place in line. The rest applies to an unreleased-copy hold.

    Audited with ``CLEAR GENERATOR COPY HOLD``. If the submission's latest
    qualification run passed in the current probe epoch, it becomes qualified
    immediately; otherwise it is queued for a fresh qualification run.
    """
    if payload.confirmation != CLEAR_COPY_HOLD_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {CLEAR_COPY_HOLD_CONFIRMATION}",
        )
    row, reason, actor = await _locked_submission(session, submission_id, payload)
    if row.status != "active" or row.copy_held_at is None:
        raise HTTPException(
            status_code=409,
            detail="submission does not have an active hold",
        )
    now = datetime.now(UTC)
    previous_reason = row.copy_hold_reason
    review = row.review_held
    matched_id = row.copy_hold_matched_submission_id
    row.copy_held_at = None
    row.copy_hold_reason = None
    if not review:
        # Exempts it from the copy check from now on, which a review says
        # nothing about.
        row.copy_hold_cleared_at = now
        row.copy_hold_cleared_by = actor
    row.status_reason = None
    row.updated_at = now
    runs = await list_runs(session, submission_id, limit=5)
    latest = next((r for r in runs if r.status != "abandoned"), None)
    probe = await current_probe_epoch(session, create=False)
    if review:
        # Its place in line is its qualification time: leave it. One held
        # before it qualified runs now.
        if row.qualified_at is None:
            row.next_run_at = now
    elif (
        latest is not None
        and latest.status == "qualified"
        and probe is not None
        and latest.probe_epoch == probe.epoch
    ):
        row.qualified_at = now
    else:
        row.qualified_at = None
        row.next_run_at = now
    record_operator_action(
        session,
        action="clear_copy_hold",
        subject=str(row.submission_id),
        actor=actor,
        reason=reason,
        detail={
            "review_hold": review,
            "previous_copy_hold_reason": previous_reason,
            "matched_submission_id": str(matched_id) if matched_id else None,
            "qualified_immediately": row.qualified_at is not None,
        },
        created_at=now,
    )
    await session.commit()
    return await admin_submission_detail(submission_id, _admin, session)


@router.get(
    "/unreleased-copy/signals",
    response_model=AdminGeneratorUnreleasedCopySignalList,
)
async def list_generator_unreleased_copy_signals(
    _admin: AdminDep,
    session: SessionDep,
    flagged_only: Annotated[bool, Query()] = True,
    min_score: Annotated[float, Query(ge=0.0)] = 0.0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminGeneratorUnreleasedCopySignalList:
    """Page recorded generator unreleased-copy signals, highest score first.

    Names no source text or file lines; read
    ``GET /unreleased-copy/submissions/{submission_id}`` for path:line evidence.
    """
    settings = (await load_settings(session)).settings
    total, rows = await list_generator_signals(
        session,
        signal_version=SIGNAL_VERSION,
        flagged_only=flagged_only,
        min_score=min_score,
        limit=limit,
        offset=offset,
    )
    matched_ids = {
        sig.top_matched_submission_id
        for sig, _ in rows
        if sig.top_matched_submission_id is not None
    }
    matched_subs = (
        {
            s.submission_id: s
            for s in (
                await session.scalars(
                    select(GeneratorSubmission)
                    .options(defer(GeneratorSubmission.source_bytes))
                    .where(GeneratorSubmission.submission_id.in_(matched_ids))
                )
            ).all()
        }
        if matched_ids
        else {}
    )
    items: list[AdminGeneratorUnreleasedCopySummary] = []
    for sig, sub in rows:
        top = (
            matched_subs.get(sig.top_matched_submission_id)
            if sig.top_matched_submission_id
            else None
        )
        enforcement = (sig.evidence or {}).get("enforcement") or {}
        items.append(
            AdminGeneratorUnreleasedCopySummary(
                submission_id=sub.submission_id,
                miner_hotkey=sub.miner_hotkey,
                owner_key=sub.owner_key,
                name=sub.name,
                status=sub.status,
                copy_held=(
                    sub.status == "active"
                    and sub.copy_held_at is not None
                    and not sub.review_held
                ),
                submitted_at=sub.submitted_at,
                mode=sig.mode,
                flagged=sig.flagged,
                top_score=sig.top_score,
                top_matched_submission_id=sig.top_matched_submission_id,
                top_matched_hotkey=top.miner_hotkey if top is not None else None,
                top_matched_name=top.name if top is not None else None,
                computed_at=sig.computed_at,
                enforcement_outcome=enforcement.get("outcome"),
                excluded=(sig.evidence or {}).get("excluded"),
                candidate_item_count=sig.candidate_item_count,
                compared_submission_count=sig.compared_submission_count,
            )
        )
    coverage = await generator_index_coverage(session, signal_version=SIGNAL_VERSION)
    return AdminGeneratorUnreleasedCopySignalList(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        coverage=AdminGeneratorUnreleasedCopyCoverage.model_validate(coverage),
        effective_mode=settings.unreleased_copy_mode,
        effective_threshold=settings.unreleased_copy_threshold,
    )


@router.get(
    "/unreleased-copy/submissions/{submission_id}",
    response_model=AdminGeneratorUnreleasedCopySignal,
)
async def get_generator_unreleased_copy_signal(
    submission_id: UUID,
    _admin: AdminDep,
    session: SessionDep,
    live: Annotated[bool, Query()] = False,
) -> AdminGeneratorUnreleasedCopySignal:
    """One generator submission's unreleased-copy signal and path:line evidence.

    ``live=true`` recomputes read-only against the current index without writing
    a signal or placing a hold.
    """
    sub = await get_submission(session, submission_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="unknown submission")
    settings = (await load_settings(session)).settings
    index = await session.get(GeneratorDistinctiveItems, submission_id)
    recorded = await session.get(
        GeneratorUnreleasedCopySignal, (submission_id, SIGNAL_VERSION)
    )
    copy_held = (
        sub.status == "active" and sub.copy_held_at is not None and not sub.review_held
    )
    sub_id = sub.submission_id
    miner_hotkey = sub.miner_hotkey
    owner_key = sub.owner_key
    name = sub.name
    status = sub.status
    copy_held_at = sub.copy_held_at if copy_held else None
    copy_hold_cleared_at = sub.copy_hold_cleared_at
    submitted_at = sub.submitted_at
    index_view = (
        AdminGeneratorUnreleasedCopyIndex(
            items_version=index.items_version,
            item_count=index.item_count,
            error=index.error,
            indexed_at=index.indexed_at,
        )
        if index is not None
        else None
    )
    recorded_mode = recorded.mode if recorded is not None else None
    recorded_at = recorded.computed_at if recorded is not None else None
    recorded_eval = (
        GeneratorUnreleasedCopyEvaluation.model_validate(recorded.evidence)
        if recorded is not None
        else None
    )
    live_eval: GeneratorUnreleasedCopyEvaluation | None = None
    live_reason: str | None = None
    if live:
        scored = await score_generator_signal(
            session,
            sub,
            threshold=settings.unreleased_copy_threshold,
            ensure_indexed=False,
        )
        if scored is None:
            live_reason = (
                "submission archive is not indexed yet or could not be indexed"
            )
        else:
            sig, evidence_status = scored
            live_eval = GeneratorUnreleasedCopyEvaluation.model_validate(
                generator_signal_payload(sig, evidence_status=evidence_status)
            )
    return AdminGeneratorUnreleasedCopySignal(
        submission_id=sub_id,
        miner_hotkey=miner_hotkey,
        owner_key=owner_key,
        name=name,
        status=status,
        copy_held=copy_held,
        copy_held_at=copy_held_at,
        copy_hold_cleared_at=copy_hold_cleared_at,
        submitted_at=submitted_at,
        index=index_view,
        mode=recorded_mode,
        computed_at=recorded_at,
        recorded=recorded_eval,
        live=live_eval,
        live_unavailable_reason=live_reason,
        effective_mode=settings.unreleased_copy_mode,
        effective_threshold=settings.unreleased_copy_threshold,
    )


@router.post(
    "/submissions/{submission_id}/reinstate",
    response_model=AdminGeneratorSubmissionDetail,
)
async def reinstate_submission(
    submission_id: UUID,
    payload: AdminGeneratorReinstateRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminGeneratorSubmissionDetail:
    """Return a rejected generator to ``active`` for a fresh qualification.

    For a rejection that was not the generator's fault (a scorer or
    infrastructure failure read as a generator verdict). The submission
    qualifies again from scratch on fresh secret seeds and holds no round
    column until it passes. Guarded by the exact status and status_reason the
    operator read. Refused while the hotkey has a newer submission or another
    active one uploaded after it, and for an operator ruling unless
    ``override_operator_ruling``. An older active generator (the one this
    submission superseded, restored when it was rejected) is superseded again.
    """
    if payload.confirmation != REINSTATE_SUBMISSION_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {REINSTATE_SUBMISSION_CONFIRMATION}",
        )
    reason = payload.reason.strip()
    actor = payload.actor.strip()
    if len(reason) < MIN_REASON_LENGTH or not 1 <= len(actor) <= MAX_ACTOR_LENGTH:
        raise HTTPException(status_code=422, detail="reason and actor are required")
    hotkey = await session.scalar(
        select(GeneratorSubmission.miner_hotkey).where(
            GeneratorSubmission.submission_id == submission_id
        )
    )
    if hotkey is None:
        raise HTTPException(status_code=404, detail="unknown submission")
    # The upload path's per-hotkey lock: an upload racing this reinstate would
    # otherwise leave the hotkey with two active submissions.
    await lock_hotkey_uploads(session, hotkey)
    row = await get_submission(session, submission_id, for_update=True)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown submission")
    status, status_reason = row.status, row.status_reason
    if status != payload.expected_status:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail=(
                f"submission is {status}, not {payload.expected_status}; "
                "re-read it and retry"
            ),
        )
    if status_reason != payload.expected_status_reason:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail=(
                "status_reason changed since it was read; re-read the submission "
                f"(current: {status_reason!r})"
            ),
        )
    blockers = await _reinstate_blockers(
        session, row, override_operator_ruling=payload.override_operator_ruling
    )
    if blockers:
        await session.rollback()
        raise HTTPException(status_code=409, detail="; ".join(blockers))
    ruling = await _operator_ruling(session, row)
    now = datetime.now(UTC)
    if row.lease_run_id is not None:
        await abandon_run(session, row.lease_run_id, now=now)
        clear_lease(row, now=now)
    previous_reason = row.status_reason
    # Only an older generator restored when this one was rejected can be
    # active here (_reinstate_blockers refuses a newer one).
    resuperseded = await supersede_active(
        session, miner_hotkey=row.miner_hotkey, keep=row.submission_id, now=now
    )
    row.status = "active"
    # A hold set before the rejection still applies until it is cleared.
    row.status_reason = row.copy_hold_reason if row.copy_held_at is not None else None
    row.qualified_at = None
    row.attempts = 0
    row.next_run_at = now
    row.updated_at = now
    record_operator_action(
        session,
        action="reinstate",
        subject=str(row.submission_id),
        actor=actor,
        reason=reason,
        detail={
            "previous_status_reason": previous_reason,
            "operator_ruling": ruling,
            "override_operator_ruling": payload.override_operator_ruling,
            "superseded": [str(sid) for sid in resuperseded],
        },
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="submission changed concurrently; re-read it and retry",
        ) from exc
    return await admin_submission_detail(submission_id, _admin, session)


@router.get("/runs/{run_id}", response_model=AdminGeneratorRunDetail)
async def admin_run_detail(
    run_id: UUID, _admin: AdminDep, session: SessionDep
) -> AdminGeneratorRunDetail:
    run = await get_run(session, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="unknown run")
    row = await get_submission(session, run.submission_id)
    assert row is not None
    counts = await case_status_counts(session, [run.run_id])
    verdicts = await list_verdicts(session, run.run_id)
    summary = run_summary(run, counts.get(run.run_id))
    assert summary is not None
    return AdminGeneratorRunDetail(
        summary=summary,
        submission_id=row.submission_id,
        miner_hotkey=row.miner_hotkey,
        # A leased run's seeds are live secrets, and an abandoned run's were
        # exposed to a scorer that never reported. Only a run that reported
        # reveals them, so an operator can reproduce the exact packs.
        seeds=list(run.seeds) if run.status not in ("leased", "abandoned") else None,
        probe_epoch=run.probe_epoch,
        cases_per_seed=run.cases_per_seed,
        settings_revision=run.settings_revision,
        scorer_version=run.scorer_version,
        panel=[],
        evaluation=run.evaluation,
        score_summary=run.score_summary,
        verdicts=[
            GeneratorCaseVerdictView(
                seed_index=v.seed_index,
                case_id=v.case_id,
                position=v.position,
                fingerprint=v.fingerprint,
                status=v.status,  # type: ignore[arg-type]
                panel_size=v.panel_size,
                solvers=v.solvers,
                solver_owners=v.solver_owners,
                mean_score=v.mean_score,
                champion_failed=v.champion_failed,
                credit=v.credit,
            )
            for v in verdicts
        ],
    )


def _epoch_view(epoch: GeneratorProbeEpoch, probed: int) -> GeneratorProbeEpochView:
    return GeneratorProbeEpochView(
        epoch=epoch.epoch,
        reason=epoch.reason,
        actor=epoch.actor,
        created_at=epoch.created_at,
        retired_at=epoch.retired_at,
        probed_submissions=probed,
    )


@router.get("/probe", response_model=AdminGeneratorProbeResponse)
async def get_probe(
    _admin: AdminDep, session: SessionDep
) -> AdminGeneratorProbeResponse:
    """Probe epochs and how many submissions each has compared (never the seed)."""
    epochs = await list_probe_epochs(session)
    current = next((_epoch_view(e, n) for e, n in epochs if e.retired_at is None), None)
    return AdminGeneratorProbeResponse(
        current=current, history=[_epoch_view(e, n) for e, n in epochs]
    )


@router.post("/probe/rotate", response_model=AdminGeneratorProbeResponse)
async def rotate_probe(
    payload: AdminGeneratorProbeRotateRequest, _admin: AdminDep, session: SessionDep
) -> AdminGeneratorProbeResponse:
    """Retire the probe seed (for example after a suspected leak).

    Copy detection only compares submissions probed in the same epoch, so every
    active submission is re-probed on its next run.
    """
    reason = payload.reason.strip()
    actor = payload.actor.strip()
    if len(reason) < MIN_REASON_LENGTH or not 1 <= len(actor) <= MAX_ACTOR_LENGTH:
        raise HTTPException(status_code=422, detail="reason and actor are required")
    if payload.confirmation != PROBE_ROTATION_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {PROBE_ROTATION_CONFIRMATION}",
        )
    try:
        await rotate_probe_epoch(
            session, reason=reason, actor=actor, now=datetime.now(UTC)
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409, detail="probe epoch rotated concurrently; refresh"
        ) from exc
    return await get_probe(_admin, session)


@router.get(
    "/promotion-candidates", response_model=AdminGeneratorPromotionCandidatesResponse
)
async def promotion_candidates(
    _admin: AdminDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminGeneratorPromotionCandidatesResponse:
    """Discriminating cases from scored rounds, highest credit first.

    The public default generator's cases are included: a default family that
    still splits the top agents is as useful to promote as a miner's.
    """
    rows = await session.execute(
        select(GeneratorRoundCaseVerdict, GeneratorRound, GeneratorSubmission)
        .join(
            GeneratorRound,
            GeneratorRound.round_index == GeneratorRoundCaseVerdict.round_index,
        )
        .join(
            GeneratorSubmission,
            GeneratorSubmission.submission_id
            == GeneratorRoundCaseVerdict.submission_id,
        )
        .where(
            GeneratorRoundCaseVerdict.status == "discriminating",
            GeneratorRound.status == "scored",
            GeneratorSubmission.status != "rejected",
        )
        .order_by(
            GeneratorRoundCaseVerdict.credit.desc(),
            GeneratorRound.round_index.desc(),
            GeneratorRoundCaseVerdict.column_id,
            GeneratorRoundCaseVerdict.case_id,
        )
        .limit(limit)
        .offset(offset)
    )
    return AdminGeneratorPromotionCandidatesResponse(
        candidates=[
            GeneratorPromotionCandidate(
                round_index=rnd.round_index,
                column_id=verdict.column_id,
                submission_id=sub.submission_id,
                miner_hotkey=sub.miner_hotkey,
                case_id=verdict.case_id,
                fingerprint=verdict.fingerprint,
                mean_score=verdict.mean_score,
                solver_owners=verdict.solver_owners,
                champion_failed=verdict.champion_failed,
                credit=verdict.credit,
                scored_at=rnd.scored_at,  # type: ignore[arg-type]
            )
            for verdict, rnd, sub in rows.tuples()
        ]
    )
