"""Authenticated operator API for durable screening quarantines."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import AwareDatetime, StringConstraints, ValidationError
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from ditto.api_models.admin_artifact_download import AdminArchiveChunk
from ditto.api_models.admin_quarantine import (
    MANDATORY_V13_VERIFICATION_CHECKS,
    AdminAdjudicationAttemptTelemetry,
    AdminAdjudicationAttemptTelemetryList,
    AdminArtifactDuplicate,
    AdminBaselineDiffFileDetail,
    AdminBaselineDiffManifest,
    AdminBenchmarkContractMigrationDetail,
    AdminBenchmarkContractMigrationRequest,
    AdminBenchmarkContractMigrationResponse,
    AdminBenchmarkContractRefreshDetail,
    AdminBenchmarkContractRefreshRequest,
    AdminBenchmarkContractRefreshResponse,
    AdminBenchmarkQualificationDetail,
    AdminBenchmarkQualificationRequest,
    AdminBenchmarkQualificationResponse,
    AdminDuplicateSummary,
    AdminExpireRunningScreeningRequest,
    AdminExpireRunningScreeningResponse,
    AdminMinerContext,
    AdminMinerQuarantineSummary,
    AdminQuarantineAgentContext,
    AdminQuarantineBatchContextRequest,
    AdminQuarantineBatchContextResponse,
    AdminQuarantineBatchContextResult,
    AdminQuarantineBatchDecision,
    AdminQuarantineBatchExecuteItem,
    AdminQuarantineBatchExecuteRequest,
    AdminQuarantineBatchExecuteResponse,
    AdminQuarantineBatchPreviewItem,
    AdminQuarantineBatchPreviewRequest,
    AdminQuarantineBatchPreviewResponse,
    AdminQuarantineContext,
    AdminQuarantineItem,
    AdminQuarantineList,
    AdminQuarantineReasonAmendRequest,
    AdminQuarantineReasonAmendResponse,
    AdminQuarantineResolutionEvent,
    AdminQuarantineResolveRequest,
    AdminQuarantineResolveResponse,
    AdminQuarantineTerminalRuling,
    AdminRejectScreeningRequest,
    AdminRejectScreeningResponse,
    AdminScreenedImageRebuildDetail,
    AdminScreenedImageRebuildRequest,
    AdminScreenedImageRebuildResponse,
    AdminScreeningAttempt,
    AdminScreeningDisputeItem,
    AdminScreeningDisputeList,
    AdminScreeningDisputeResolveRequest,
    AdminScreeningDisputeResolveResponse,
    AdminScreeningFailureDiagnostic,
    AdminScreeningFailureExample,
    AdminScreeningFailureGroup,
    AdminScreeningFailureSummary,
    AdminScreeningImageBuild,
    AdminScreeningRescreenRequest,
    AdminScreeningRescreenResponse,
    AdminScreeningRetryNowRequest,
    AdminScreeningRetryNowResponse,
    AdminScreeningReviewDeadlineAttempt,
    AdminScreeningReviewDeadlineDiagnostic,
    AdminScreeningReviewEvent,
    AdminScreeningReviewEventList,
    AdminScreeningSubmission,
    AdminScreeningSubmissionList,
    AdminScreeningVerificationCheck,
    AdminScreeningVerificationReadiness,
    AdminScreeningVerificationReceipt,
    AdminSourceExcerpt,
    AdminSourceListing,
    AdminSourceSearchResult,
    AdminStarterKitProvenance,
    AdminV13PrivatePackageReadiness,
    AdminV13PrivatePrerequisite,
    AdminValidatorAssignment,
    AdminValidatorAssignmentList,
    AdminValidatorAssignmentReleaseRequest,
    AdminValidatorAssignmentReleaseResponse,
    AdminVerifiedV13ClearReleaseRequest,
    AdminVerifiedV13ClearReleaseResponse,
    resolution_reason_code,
    review_event_resolution_reason_code,
)
from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.benchmark_contract import benchmark_contract
from ditto.api_models.screener import (
    ScreenEvidenceItem,
    ScreenReviewAudit,
    SourceReviewFinding,
)
from ditto.api_models.screener_review_settings import ScreenerReviewSettings
from ditto.api_models.ticket_status import TicketStatus
from ditto.api_models.validator import ArtifactResponse
from ditto.api_server.admin_artifact_download import (
    DEFAULT_ARCHIVE_CHUNK_BYTES,
    MAX_ARCHIVE_CHUNK_BYTES,
    VERIFIED_TARBALLS,
    cut_chunk,
    verify_archive,
)
from ditto.api_server.artifact_audit import client_ip, request_detail
from ditto.api_server.benchmark_rollout import (
    PendingQualification,
    inference_activation_requirements,
    qualification_candidate,
)
from ditto.api_server.datapipeline import DatasetGenerator
from ditto.api_server.dependencies import (
    get_dataset_generator,
    get_session,
    get_storage_client,
)
from ditto.api_server.endpoints.screener import (
    _derive_dataset_seed,
    completion_receipt_verifies,
)
from ditto.api_server.endpoints.validator import ChainDep
from ditto.api_server.shadow_review import shadow_review_observation
from ditto.api_server.source_diff import (
    build_baseline_diff_manifest,
    unified_diff_for_file,
)
from ditto.api_server.source_inspect import (
    MAX_READ_LINES,
    MAX_SEARCH_CONTEXT,
    MAX_SEARCH_MATCHES,
    MAX_SEARCH_PATTERN_CHARS,
    MAX_TARBALL_BYTES,
    SourceInspectError,
    TarSourceInspector,
)
from ditto.api_server.source_review_evidence import stored_source_review_evidence
from ditto.api_server.starter_kit import (
    is_stock_kit_text,
    starter_kit_head_text,
    starter_kit_provenance,
    strip_wrapping_root,
    wrapping_root,
)
from ditto.api_server.storage import (
    ObjectDownloadFailedError,
    ObjectNotFoundError,
    S3StorageClient,
)
from ditto.api_server.submission_status import public_statuses
from ditto.db.models import (
    Agent,
    BenchmarkDataset,
    BenchmarkRollout,
    BenchmarkRolloutMember,
    EvaluationPayment,
    Score,
    ScreenedImageUpload,
    ScreenerReviewSettingsRevision,
    ScreenerShadowReview,
    ScreeningAttempt,
    ScreeningDispute,
    ScreeningPrivatePackageRegistration,
    ScreeningQuarantine,
    ScreeningQuarantineResolution,
    ScreeningRetryOverride,
    ScreeningReviewDeadlineActivation,
    ScreeningReviewEvent,
    ScreeningVerificationReceipt,
    SubmissionImageBuild,
    SubmissionSourceReview,
    ValidatorHeartbeat,
    ValidatorTicket,
)
from ditto.db.queries.artifact_fetch_audit import (
    ENDPOINT_ADMIN_SCREENING_ARTIFACT,
    ENDPOINT_ADMIN_SCREENING_ARTIFACT_DOWNLOAD,
    ENDPOINT_ADMIN_SOURCE_FILE,
    ENDPOINT_ADMIN_SOURCE_FILES,
    ENDPOINT_ADMIN_SOURCE_SEARCH,
    record_artifact_fetch,
)
from ditto.db.queries.audit import (
    append_audit_entry,
    benchmark_contract_refresh_event,
    screened_image_rebuild_event,
)
from ditto.db.queries.benchmark_admission import (
    admission_rollout_for_active_version,
    benchmark_admission_predicate,
)
from ditto.db.queries.benchmark_rollout import (
    SCORING_QUORUM,
    active_bench_version,
    append_rollout_member,
    historical_rescore_cohort,
    maybe_activate_rollout,
    open_rollout,
)
from ditto.db.queries.benchmark_rollout import (
    DatasetPin as RolloutDatasetPin,
)
from ditto.db.queries.dueling_season_window import season_scope_predicate
from ditto.db.queries.moderation_audit import (
    ACTION_PROVENANCE_REVOCATION,
    ACTION_REJECT,
    ACTION_RESCREEN,
    ModerationAuditUnavailable,
    preview_moderation_record,
    public_status,
    record_moderation_audit_if_enabled,
)
from ditto.db.queries.payments import (
    get_miner_coldkey_for_agent,
    get_miner_coldkeys_for_agents,
)
from ditto.db.queries.screening_review_deadlines import review_deadline_binding
from ditto.db.queries.screening_review_events import append_manual_review_event
from ditto.db.queries.terminal_quarantine_reconciliation import (
    TERMINAL_QUARANTINE_AGENT_STATUSES,
    TERMINAL_RECONCILIATION_RESOLUTION,
    TerminalRuling,
    current_terminal_ruling,
    is_terminal_quarantine_ghost,
    reconcile_terminal_quarantine,
    terminal_reconciliation_record,
)
from ditto.db.queries.tickets import RETRY_COOLDOWN, ticket_attempt_cap
from ditto.screener_policy_state import (
    effective_screening_policy_version,
    lease_screening_policy_floor,
)
from ditto_screening_protocol import (
    AdjudicationCompletionReceipt,
    AdjudicationRunDiagnostic,
    SourceReviewAdjudication,
    SourceReviewNote,
    source_review_notes_digest,
)
from ditto_screening_protocol.mechanical_verification import (
    MECHANICAL_PROFILE_SHA256,
    mechanical_evidence_sha256,
)
from ditto_screening_protocol.v13_private_package import V13_PRIVATE_PROFILE_SHA256

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["admin"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
GeneratorDep = Annotated[DatasetGenerator, Depends(get_dataset_generator)]
StorageDep = Annotated[S3StorageClient, Depends(get_storage_client)]
DatasetPin = tuple[int, int, str, str, int | None, str | None]
BATCH_PREVIEW_TTL = timedelta(minutes=10)
V13_AWAITING_VERIFICATION_CODE = "source-review-awaiting-v13-verification"
_USE_AGENT_IMAGE = object()


async def _publish_moderation(
    session: AsyncSession,
    *,
    action_type: str,
    agent: Agent,
    previous_status: object,
    resulting_status: object,
    recorded_at: datetime,
    artifact_sha256: str | None = None,
    screened_image_sha256: str | None | object = _USE_AGENT_IMAGE,
    related_action_id: str | None = None,
) -> None:
    """Append the public moderation record in the caller's transaction."""
    image_sha = (
        agent.screened_image_sha256
        if screened_image_sha256 is _USE_AGENT_IMAGE
        else screened_image_sha256
    )
    try:
        await record_moderation_audit_if_enabled(
            session,
            action_type=action_type,
            agent_id=agent.agent_id,
            miner_hotkey=agent.miner_hotkey,
            artifact_sha256=artifact_sha256 or agent.sha256,
            screened_image_sha256=image_sha if isinstance(image_sha, str) else None,
            previous_status=public_status(previous_status),
            resulting_status=public_status(resulting_status),
            recorded_at=recorded_at,
            related_action_id=related_action_id,
        )
    except ModerationAuditUnavailable as exc:
        raise HTTPException(
            status_code=503,
            detail="public audit record could not be published",
        ) from exc


async def require_admin(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    from ditto.api_server.admin_activity import begin_admin_activity

    expected = request.app.state.config.admin_api_token
    if expected is None:
        raise HTTPException(status_code=503, detail="admin API is not configured")
    prefix = "Bearer "
    if authorization is None or not authorization.startswith(prefix):
        raise HTTPException(status_code=401, detail="missing admin bearer token")
    if not secrets.compare_digest(authorization[len(prefix) :], expected):
        raise HTTPException(status_code=401, detail="invalid admin bearer token")
    await begin_admin_activity(request)


AdminDep = Annotated[None, Depends(require_admin)]


@router.get("/screening-review-events", response_model=AdminScreeningReviewEventList)
async def list_screening_review_events(
    _admin: AdminDep,
    session: SessionDep,
    agent_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminScreeningReviewEventList:
    """Read immutable snapshots; a missing receipt remains missing, never CLEAR.

    Each event reports two distinct codes: ``screening_reason_code`` is the
    screening-origin code the screener's verdict carried, and
    ``resolution_reason_code`` is the operator ruling's own code, non-null only
    on a manual event. They disagree by design on a manual ruling, because the
    ruling is a decision *about* the screening lead, not a replacement for it.
    """
    predicate = (
        ScreeningReviewEvent.agent_id == agent_id if agent_id is not None else None
    )
    statement = select(ScreeningReviewEvent)
    count_statement = select(func.count()).select_from(ScreeningReviewEvent)
    if predicate is not None:
        statement = statement.where(predicate)
        count_statement = count_statement.where(predicate)
    rows = (
        await session.scalars(
            statement.order_by(
                ScreeningReviewEvent.created_at.desc(),
                ScreeningReviewEvent.event_id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
    ).all()
    count = int(await session.scalar(count_statement) or 0)
    return AdminScreeningReviewEventList(
        items=[_review_event(row) for row in rows],
        count=count,
        limit=limit,
        offset=offset,
    )


def _review_event(row: ScreeningReviewEvent) -> AdminScreeningReviewEvent:
    """Project one immutable ledger row onto the wire.

    The ledger stores exactly one code per event and is append-only, so it is
    never restated here: ``screening_reason_code`` passes the stored value
    through verbatim, which on a manual event is the screening-origin code of
    the quarantine the operator ruled on. The operator's own basis is derived
    from ``effective_decision`` at read time and is ``None`` for automated
    events — an automated rejection is the screener's verdict arriving over the
    signed screening path, never an operator ruling. Deriving it keeps every
    row already in the ledger correct without rewriting an append-only table.
    """
    return AdminScreeningReviewEvent(
        event_id=row.event_id,
        agent_id=row.agent_id,
        attempt_id=row.attempt_id,
        quarantine_id=row.quarantine_id,
        resolution_id=row.resolution_id,
        previous_event_id=row.previous_event_id,
        event_kind=row.event_kind,  # type: ignore[arg-type]
        artifact_sha256=row.artifact_sha256,
        policy_version=row.policy_version,
        actor=row.actor,
        reviewer_model=row.reviewer_model,
        outcome=row.outcome,
        effective_decision=row.effective_decision,
        screening_reason_code=row.reason_code,
        resolution_reason_code=review_event_resolution_reason_code(
            row.event_kind, row.effective_decision
        ),
        reason=row.reason,
        prior_agent_status=row.prior_agent_status,
        next_agent_status=row.next_agent_status,
        evidence=row.evidence,
        created_at=row.created_at,
    )


def _review_payloads(
    row: ScreeningQuarantine, agent: Agent
) -> tuple[list[ScreenEvidenceItem] | None, SourceReviewFinding | None, bool]:
    """Parse the stored review payloads, tolerating legacy/foreign shapes.

    Rows written before the payloads landed have nulls; a row whose JSON no
    longer parses (schema drift) degrades to null rather than breaking the
    whole listing. ``finding_verified`` re-derives the digest binding at read
    time — and requires the finding to name THIS agent's artifact digest — so
    the console never has to trust a stored boolean and a finding copied from
    another submission can never present as verified.
    """
    evidence: list[ScreenEvidenceItem] | None = None
    if isinstance(row.evidence, list):
        try:
            evidence = [
                ScreenEvidenceItem.model_validate(item) for item in row.evidence[:16]
            ]
        except ValueError:
            evidence = None
    finding: SourceReviewFinding | None = None
    if isinstance(row.finding, dict):
        try:
            finding = SourceReviewFinding.model_validate(row.finding)
        except ValueError:
            finding = None
    verified = (
        finding is not None
        and row.finding_digest is not None
        and finding.canonical_digest() == row.finding_digest
        and finding.artifact_sha256 == agent.sha256
    )
    return evidence, finding, verified


def _item(
    row: ScreeningQuarantine,
    agent: Agent,
    history: list[ScreeningQuarantineResolution] | None = None,
    miner_coldkey: str | None = None,
) -> AdminQuarantineItem:
    evidence, finding, finding_verified = _review_payloads(row, agent)
    review_audit: ScreenReviewAudit | None = None
    if isinstance(row.review_audit, dict) and row.review_audit_digest is not None:
        try:
            parsed_audit = ScreenReviewAudit.model_validate(row.review_audit)
        except ValueError:
            pass
        else:
            if parsed_audit.canonical_digest() == row.review_audit_digest:
                review_audit = parsed_audit
    review_notes: list[SourceReviewNote] | None = None
    if isinstance(row.review_notes, list) and row.review_notes_digest is not None:
        try:
            parsed_notes = [
                SourceReviewNote.model_validate(note) for note in row.review_notes
            ]
        except ValueError:
            pass
        else:
            if source_review_notes_digest(parsed_notes) == row.review_notes_digest:
                review_notes = parsed_notes
    return AdminQuarantineItem(
        quarantine_id=row.quarantine_id,
        agent_id=row.agent_id,
        attempt_id=row.attempt_id,
        miner_hotkey=agent.miner_hotkey,
        miner_coldkey=miner_coldkey,
        agent_name=agent.name,
        agent_version=agent.version,
        artifact_sha256=agent.sha256,
        policy_version=row.policy_version,
        manifest_digest=row.manifest_digest,
        finding_digest=row.finding_digest,
        screening_reason_code=row.reason_code,
        review_audit_digest=(
            row.review_audit_digest if review_audit is not None else None
        ),
        review_audit=review_audit,
        review_notes_digest=(
            row.review_notes_digest if review_notes is not None else None
        ),
        review_notes=review_notes,
        evidence=evidence,
        finding=finding,
        finding_verified=finding_verified,
        status=row.status,  # type: ignore[arg-type]
        created_at=row.created_at,
        resolved_at=row.resolved_at,
        resolved_by=row.resolved_by,
        resolution=row.resolution,  # type: ignore[arg-type]
        resolution_reason=row.resolution_reason,
        resolution_reason_code=resolution_reason_code(row.resolution),
        resolution_history=[
            AdminQuarantineResolutionEvent(
                resolution=event.resolution,  # type: ignore[arg-type]
                reason=event.reason,
                actor=event.actor,
                created_at=event.created_at,
                resolution_reason_code=resolution_reason_code(event.resolution),
            )
            for event in history or []
        ],
        agent_status=agent.status.value,
        terminal_ghost=is_terminal_quarantine_ghost(row, agent),
    )


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def _resolution_history(
    session: AsyncSession, quarantine_ids: list[UUID]
) -> dict[UUID, list[ScreeningQuarantineResolution]]:
    history: dict[UUID, list[ScreeningQuarantineResolution]] = defaultdict(list)
    if not quarantine_ids:
        return history
    events = await session.scalars(
        select(ScreeningQuarantineResolution)
        .where(ScreeningQuarantineResolution.quarantine_id.in_(quarantine_ids))
        .order_by(
            ScreeningQuarantineResolution.created_at,
            ScreeningQuarantineResolution.resolution_id,
        )
    )
    for event in events:
        history[event.quarantine_id].append(event)
    return history


async def _prepare_release_dataset(
    session: AsyncSession,
    chain: ChainDep,
    generator: DatasetGenerator,
    quarantine_id: UUID,
) -> DatasetPin | None:
    run_size = generator.run_size
    if run_size is None:
        return None
    async with session.begin():
        agent = await session.scalar(
            select(Agent)
            .join(
                ScreeningQuarantine,
                ScreeningQuarantine.agent_id == Agent.agent_id,
            )
            .where(ScreeningQuarantine.quarantine_id == quarantine_id)
        )
        if agent is None:
            raise HTTPException(status_code=404, detail="quarantine not found")
        bench_version = await active_bench_version(session)
        versioned_dataset = await session.get(
            BenchmarkDataset, (agent.agent_id, bench_version)
        )
        existing_seed = agent.dataset_seed
        existing_seed_block = agent.dataset_seed_block
        existing_seed_block_hash = agent.dataset_seed_block_hash
    if versioned_dataset is not None:
        return None
    if existing_seed is None:
        seed, block_number, block_hash = await _derive_dataset_seed(
            chain, agent.agent_id
        )
    else:
        seed = existing_seed
        block_number = existing_seed_block
        block_hash = existing_seed_block_hash
    dataset_sha256 = await generator.generate(seed, bench_version=bench_version)
    return (
        bench_version,
        seed,
        dataset_sha256,
        run_size,
        block_number,
        block_hash,
    )


async def _apply_dataset(
    session: AsyncSession, agent: Agent, dataset: DatasetPin | None
) -> None:
    if dataset is None:
        return
    (
        bench_version,
        seed,
        dataset_sha256,
        run_size,
        block_number,
        block_hash,
    ) = dataset
    existing = await session.get(BenchmarkDataset, (agent.agent_id, bench_version))
    if existing is None:
        session.add(
            BenchmarkDataset(
                agent_id=agent.agent_id,
                bench_version=bench_version,
                seed=seed,
                sha256=dataset_sha256,
                run_size=run_size,
                seed_block=block_number,
                seed_block_hash=block_hash,
            )
        )
    elif (
        existing.seed,
        existing.sha256,
        existing.run_size,
        existing.seed_block,
        existing.seed_block_hash,
    ) != (seed, dataset_sha256, run_size, block_number, block_hash):
        raise HTTPException(
            status_code=409,
            detail="active benchmark dataset changed during quarantine release",
        )
    # Preserve the original/v2 compatibility pin. A current-version release may
    # backfill a newer BenchmarkDataset row but must not rewrite older scores'
    # dataset authority.
    if agent.dataset_seed is not None:
        return
    (
        agent.dataset_seed,
        agent.dataset_sha256,
        agent.dataset_run_size,
        agent.dataset_seed_block,
        agent.dataset_seed_block_hash,
    ) = (seed, dataset_sha256, run_size, block_number, block_hash)


def _preview_signature_payload(
    actor: str,
    decisions: list[AdminQuarantineBatchDecision],
    issued_at: int,
) -> bytes:
    return json.dumps(
        {
            "actor": actor,
            "decisions": [decision.model_dump(mode="json") for decision in decisions],
            "issued_at": issued_at,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


def _terminal_fence_payload(
    decisions_digest: str,
    terminal_rulings: list[AdminQuarantineTerminalRuling | None],
    terminal_reconciliations: list[bool],
) -> bytes:
    return json.dumps(
        {
            "decisions_digest": decisions_digest,
            "terminal_reconciliations": terminal_reconciliations,
            "terminal_rulings": [
                ruling.model_dump(mode="json") if ruling is not None else None
                for ruling in terminal_rulings
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


def _sign_batch_preview(
    secret: str,
    actor: str,
    decisions: list[AdminQuarantineBatchDecision],
    issued_at: int,
    terminal_rulings: list[AdminQuarantineTerminalRuling | None],
    terminal_reconciliations: list[bool],
) -> str:
    """``issued_at.decisions_digest.terminal_fence_digest``.

    The second digest binds each item's previewed terminal ruling (or its
    absence) and terminal classification, so an unidentified terminal ruling
    cannot be confused with a nonterminal preview. Execution refuses a batch
    whose terminal state moved
    (ditto-subnet#2038) with its own message.
    """
    digest = hmac.new(
        secret.encode(),
        _preview_signature_payload(actor, decisions, issued_at),
        hashlib.sha256,
    ).hexdigest()
    fence = hmac.new(
        secret.encode(),
        _terminal_fence_payload(digest, terminal_rulings, terminal_reconciliations),
        hashlib.sha256,
    ).hexdigest()
    return f"{issued_at}.{digest}.{fence}"


def _verify_batch_preview(
    token: str,
    secret: str,
    actor: str,
    decisions: list[AdminQuarantineBatchDecision],
    terminal_rulings: list[AdminQuarantineTerminalRuling | None],
    terminal_reconciliations: list[bool],
) -> None:
    try:
        issued_text, digest, fence = token.split(".")
        issued_at = int(issued_text)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=422, detail="invalid batch preview token"
        ) from None
    now = int(datetime.now(UTC).timestamp())
    if issued_at > now + 30 or now - issued_at > int(BATCH_PREVIEW_TTL.total_seconds()):
        raise HTTPException(
            status_code=409, detail="batch preview expired; preview again"
        )
    expected = _sign_batch_preview(
        secret, actor, decisions, issued_at, terminal_rulings, terminal_reconciliations
    )
    _issued, expected_digest, expected_fence = expected.split(".")
    if not secrets.compare_digest(digest, expected_digest):
        raise HTTPException(
            status_code=409,
            detail="batch decisions changed after preview; preview again",
        )
    if not secrets.compare_digest(fence, expected_fence):
        raise HTTPException(
            status_code=409,
            detail="terminal ruling changed after preview; preview again",
        )


def _dispute_item(
    dispute: ScreeningDispute,
    agent: Agent,
    quarantine: ScreeningQuarantine | None,
    history: list[ScreeningQuarantineResolution],
) -> AdminScreeningDisputeItem:
    # A gate-notes dispute appeals accepted-score evidence, not a quarantine:
    # it has no rejection reason to quote.
    original_reason = next(
        (event.reason for event in history if event.resolution == "reject"),
        quarantine.resolution_reason if quarantine is not None else None,
    )
    return AdminScreeningDisputeItem(
        dispute_id=dispute.dispute_id,
        agent_id=dispute.agent_id,
        kind=dispute.kind,  # type: ignore[arg-type]
        quarantine_id=dispute.quarantine_id,
        miner_hotkey=dispute.miner_hotkey,
        agent_name=agent.name,
        agent_version=agent.version,
        artifact_sha256=agent.sha256,
        message=dispute.message,
        status=dispute.status,  # type: ignore[arg-type]
        created_at=dispute.created_at,
        original_reason=original_reason,
        resolved_at=dispute.resolved_at,
        resolved_by=dispute.resolved_by,
        resolution=dispute.resolution,  # type: ignore[arg-type]
        resolution_reason=dispute.resolution_reason,
        gate_note_ids=(
            [str(item) for item in dispute.gate_note_ids]
            if isinstance(dispute.gate_note_ids, list)
            else None
        ),
    )


@router.get("/validator-assignments", response_model=AdminValidatorAssignmentList)
async def list_validator_assignments(
    _admin: AdminDep,
    session: SessionDep,
    generation: Annotated[Literal["active", "all"], Query()] = "active",
) -> AdminValidatorAssignmentList:
    """List current-era live scoring leases unless history is requested.

    An issued lease can survive a benchmark activation.  It is still useful
    forensic evidence, but re-leasing it is not current recovery work, so the
    default inventory excludes tickets below the active version.  A newer
    ticket remains visible while its rollout is in progress.  ``generation``
    is explicit rather than inferred from the agent's latest score because a
    ticket is already the authoritative record of which benchmark it runs.
    """
    now = datetime.now(UTC)
    active_version = await active_bench_version(session)
    score_count = (
        select(func.count(Score.validator_hotkey))
        .where(
            Score.agent_id == ValidatorTicket.agent_id,
            Score.details["bench_version"].as_integer()
            == ValidatorTicket.bench_version,
        )
        .correlate(ValidatorTicket)
        .scalar_subquery()
    )
    provisional_composite = (
        select(func.avg(Score.composite))
        .where(
            Score.agent_id == ValidatorTicket.agent_id,
            Score.details["bench_version"].as_integer()
            == ValidatorTicket.bench_version,
        )
        .correlate(ValidatorTicket)
        .scalar_subquery()
    )
    where: list[ColumnElement[bool]] = [
        ValidatorTicket.status == TicketStatus.ISSUED,
        ValidatorTicket.deadline > now,
    ]
    if generation == "active":
        # Keep forward rollout work visible but exclude leases left behind by
        # a completed older era.  ``generation=all`` is the deliberate audit
        # opt-in for those historical tickets.
        where.append(ValidatorTicket.bench_version >= active_version)
    rows = (
        await session.execute(
            select(
                ValidatorTicket,
                Agent,
                score_count,
                provisional_composite,
            )
            .join(Agent, Agent.agent_id == ValidatorTicket.agent_id)
            .where(*where)
            .order_by(ValidatorTicket.deadline.asc(), ValidatorTicket.agent_id.asc())
        )
    ).all()
    items = [
        AdminValidatorAssignment(
            agent_id=ticket.agent_id,
            agent_name=agent.name,
            miner_hotkey=agent.miner_hotkey,
            validator_hotkey=ticket.validator_hotkey,
            issued_at=ticket.issued_at,
            deadline=ticket.deadline,
            bench_version=ticket.bench_version,
            attempt_count=ticket.attempt_count,
            score_count=int(score_count),
            provisional_composite=(
                float(provisional_composite)
                if provisional_composite is not None
                else None
            ),
            slot_id=ticket.slot_id,
            purpose=str(ticket.purpose),  # type: ignore[arg-type]
            agent_status=agent.status.value,
            first_reported_at=ticket.first_reported_at,
            seed=str(ticket.seed) if ticket.seed is not None else None,
        )
        for ticket, agent, score_count, provisional_composite in rows
    ]
    return AdminValidatorAssignmentList(
        items=items,
        count=len(items),
        generation=generation,
        active_bench_version=active_version,
    )


@router.post(
    "/validator-assignments/{agent_id}/{validator_hotkey}/release",
    response_model=AdminValidatorAssignmentReleaseResponse,
)
async def release_validator_assignment(
    agent_id: UUID,
    validator_hotkey: str,
    payload: AdminValidatorAssignmentReleaseRequest,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminValidatorAssignmentReleaseResponse:
    """Expire one exact live lease without deleting its submission or scores."""
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")

    now = datetime.now(UTC)
    async with session.begin():
        ticket = await session.scalar(
            select(ValidatorTicket)
            .where(
                ValidatorTicket.agent_id == agent_id,
                ValidatorTicket.validator_hotkey == validator_hotkey,
            )
            .with_for_update()
        )
        if ticket is None:
            raise HTTPException(
                status_code=404, detail="validator assignment not found"
            )
        if (
            ticket.status != TicketStatus.ISSUED
            or _as_utc(ticket.deadline) <= now
            or _as_utc(ticket.deadline) != _as_utc(payload.expected_deadline)
        ):
            raise HTTPException(
                status_code=409,
                detail="validator assignment changed or is no longer active",
            )
        ticket.status = TicketStatus.EXPIRED
        # Manual release starts the same full cooldown from the operator's
        # intervention. Using the original future deadline would make a stuck
        # assignment wait longer than the standard retry interval after it has
        # already been explicitly cleared.
        ticket.retry_after = now + RETRY_COOLDOWN

    logger.warning(
        "admin released validator assignment actor=%s agent_id=%s validator=%s "
        "deadline=%s retry_after=%s reason=%r",
        x_admin_actor,
        agent_id,
        validator_hotkey,
        payload.expected_deadline.isoformat(),
        ticket.retry_after.isoformat(),
        payload.reason,
    )
    return AdminValidatorAssignmentReleaseResponse(
        agent_id=agent_id,
        validator_hotkey=validator_hotkey,
        status="expired",
        retry_after=ticket.retry_after,
    )


@router.get("/screening-quarantines", response_model=AdminQuarantineList)
async def list_quarantines(
    _admin: AdminDep,
    session: SessionDep,
    status: Annotated[Literal["active", "resolved", "all"], Query()] = "active",
    sort: Annotated[Literal["oldest", "newest"], Query()] = "oldest",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminQuarantineList:
    order = (
        (
            ScreeningQuarantine.created_at.asc(),
            ScreeningQuarantine.quarantine_id.asc(),
        )
        if sort == "oldest"
        else (
            ScreeningQuarantine.created_at.desc(),
            ScreeningQuarantine.quarantine_id.desc(),
        )
    )
    stmt = (
        select(ScreeningQuarantine, Agent)
        .join(Agent, Agent.agent_id == ScreeningQuarantine.agent_id)
        .order_by(*order)
        .offset(offset)
        .limit(limit)
    )
    if status != "all":
        stmt = stmt.where(ScreeningQuarantine.status == status)
    count_stmt = select(func.count()).select_from(ScreeningQuarantine)
    if status != "all":
        count_stmt = count_stmt.where(ScreeningQuarantine.status == status)
    total = int((await session.scalar(count_stmt)) or 0)
    terminal_ghost_count = 0
    actionable_count: int | None = None
    oldest_actionable_created_at: datetime | None = None
    if status != "resolved":
        # An active row behind an already-terminal agent is reconciliation
        # work, not review backlog: keep it out of the actionable count and
        # the oldest-age clock (ditto-subnet#2038).
        is_ghost = Agent.status.in_(tuple(TERMINAL_QUARANTINE_AGENT_STATUSES))
        active = (
            await session.execute(
                select(
                    func.count().filter(is_ghost),
                    func.count().filter(~is_ghost),
                    func.min(ScreeningQuarantine.created_at).filter(~is_ghost),
                )
                .select_from(ScreeningQuarantine)
                .join(Agent, Agent.agent_id == ScreeningQuarantine.agent_id)
                .where(ScreeningQuarantine.status == "active")
            )
        ).one()
        terminal_ghost_count = int(active[0] or 0)
        actionable_count = int(active[1] or 0)
        oldest_actionable_created_at = active[2]
    rows = (await session.execute(stmt)).all()
    history = await _resolution_history(
        session, [quarantine.quarantine_id for quarantine, _agent in rows]
    )
    coldkeys = await get_miner_coldkeys_for_agents(
        session, agent_ids={agent.agent_id for _quarantine, agent in rows}
    )
    items = [
        _item(
            quarantine,
            agent,
            history[quarantine.quarantine_id],
            coldkeys.get(agent.agent_id),
        )
        for quarantine, agent in rows
    ]
    return AdminQuarantineList(
        items=items,
        count=total,
        terminal_ghost_count=terminal_ghost_count,
        actionable_count=actionable_count,
        oldest_actionable_created_at=oldest_actionable_created_at,
    )


@router.post(
    "/screening-quarantines/batch-context",
    response_model=AdminQuarantineBatchContextResponse,
)
async def get_quarantine_batch_context(
    payload: AdminQuarantineBatchContextRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminQuarantineBatchContextResponse:
    """Fetch bounded full-review contexts without one HTTP round-trip per row."""
    if len(set(payload.quarantine_ids)) != len(payload.quarantine_ids):
        raise HTTPException(status_code=422, detail="quarantine_ids must be unique")
    items: list[AdminQuarantineBatchContextResult] = []
    for quarantine_id in payload.quarantine_ids:
        try:
            context = await _build_quarantine_context(quarantine_id, session)
            items.append(
                AdminQuarantineBatchContextResult(
                    quarantine_id=quarantine_id,
                    context=context,
                )
            )
        except HTTPException as exc:
            items.append(
                AdminQuarantineBatchContextResult(
                    quarantine_id=quarantine_id,
                    error=str(exc.detail),
                )
            )
    return AdminQuarantineBatchContextResponse(items=items, count=len(items))


async def _failed_release_conflict(
    session: AsyncSession,
    *,
    agent: Agent,
    quarantine: ScreeningQuarantine,
    decision: AdminQuarantineBatchDecision,
) -> str | None:
    """Shared preview/write fence for manually approving a parked failure.

    The caller holds the agent row lock on writes, as screening claims do.
    Attempt and quarantine evidence are retained verbatim; release authorizes
    scoring through the ordinary build/health gates, never fabricates a pass.
    """
    if decision.expected_attempt_id is None or decision.expected_score_count is None:
        return "failed release requires latest attempt and score count guards"
    latest_attempts = list(
        await session.scalars(
            select(ScreeningAttempt)
            .where(ScreeningAttempt.agent_id == agent.agent_id)
            .order_by(ScreeningAttempt.started_at.desc())
            .limit(2)
        )
    )
    # UUIDs do not encode chronology. A tied timestamp cannot establish the
    # latest attempt, so refuse rather than silently choosing an older one.
    if (
        len(latest_attempts) > 1
        and latest_attempts[0].started_at == latest_attempts[1].started_at
    ):
        return "latest screening attempt order is ambiguous"
    latest = latest_attempts[0] if latest_attempts else None
    if (
        latest is None
        or latest.attempt_id != decision.expected_attempt_id
        or quarantine.attempt_id != latest.attempt_id
        or latest.artifact_sha256 != agent.sha256
        or latest.status not in {"failed", "expired"}
    ):
        return "latest failed screening attempt changed"
    pending_retry = await session.scalar(
        select(ScreeningRetryOverride.override_id).where(
            ScreeningRetryOverride.agent_id == agent.agent_id,
            ScreeningRetryOverride.attempt_id == latest.attempt_id,
        )
    )
    if pending_retry is not None:
        return "screening retry is pending"
    score_count = int(
        await session.scalar(
            select(func.count())
            .select_from(Score)
            .where(Score.agent_id == agent.agent_id)
        )
        or 0
    )
    if score_count != decision.expected_score_count:
        return "score count changed"
    running = await session.scalar(
        select(ScreeningAttempt.attempt_id)
        .where(
            ScreeningAttempt.agent_id == agent.agent_id,
            ScreeningAttempt.status == "running",
        )
        .limit(1)
    )
    build = await session.scalar(
        select(SubmissionImageBuild.build_id)
        .where(
            SubmissionImageBuild.agent_id == agent.agent_id,
            or_(
                SubmissionImageBuild.status.in_(("queued", "leased", "running")),
                SubmissionImageBuild.runtime_status.in_(("pending", "running")),
            ),
        )
        .limit(1)
    )
    review = await session.scalar(
        select(SubmissionSourceReview.review_id)
        .where(
            SubmissionSourceReview.agent_id == agent.agent_id,
            SubmissionSourceReview.status.in_(("queued", "leased", "running")),
        )
        .limit(1)
    )
    if running is not None or build is not None or review is not None:
        return "screening work is active"
    return None


def _is_failed_release(
    quarantine: ScreeningQuarantine,
    agent: Agent,
    decision: AdminQuarantineBatchDecision,
) -> bool:
    return (
        quarantine.status == "resolved"
        and quarantine.resolution == "rescreen"
        and agent.status == AgentStatus.SCREENING_FAILED
        and decision.resolution == "release"
    )


def _failed_release_guard_misuse(
    quarantine: ScreeningQuarantine,
    agent: Agent,
    decision: AdminQuarantineBatchDecision,
) -> str | None:
    """Why this row cannot carry the failed-release attempt and score guards.

    The guards are the operator's claim that the row is a parked screening
    failure, so a row that is not one is refused instead of resolved under a
    claim that does not hold. The refusal names what the row actually is:
    reporting a submission state change asserted a concurrent write that never
    happened, and sent operators back to re-derive the same guards for the same
    decision (ditto-subnet#3069).
    """
    if decision.expected_attempt_id is None and decision.expected_score_count is None:
        return None
    if _is_failed_release(quarantine, agent, decision):
        return None
    if decision.resolution != "release":
        return (
            "expected_attempt_id and expected_score_count apply only to a "
            f"release; omit both guards to {decision.resolution} this quarantine"
        )
    return (
        "expected_attempt_id and expected_score_count apply only to releasing a "
        f"parked screening failure; omit both guards for this {quarantine.status} "
        f"quarantine on a {agent.status.value} agent"
    )


async def _preview_batch_decision(
    session: AsyncSession,
    decision: AdminQuarantineBatchDecision,
    actor: str,
) -> AdminQuarantineBatchPreviewItem:
    result = (
        await session.execute(
            select(ScreeningQuarantine, Agent)
            .join(Agent, Agent.agent_id == ScreeningQuarantine.agent_id)
            .where(ScreeningQuarantine.quarantine_id == decision.quarantine_id)
        )
    ).one_or_none()
    if result is None:
        return AdminQuarantineBatchPreviewItem(
            quarantine_id=decision.quarantine_id,
            resolution=decision.resolution,
            reason=decision.reason,
            disposition="not_found",
            message="quarantine not found",
        )
    quarantine, agent = result
    base = {
        "quarantine_id": decision.quarantine_id,
        "agent_id": agent.agent_id,
        "agent_name": agent.name,
        "artifact_sha256": agent.sha256,
        "resolution": decision.resolution,
        "reason": decision.reason,
    }
    if (
        agent.agent_id != decision.expected_agent_id
        or agent.sha256 != decision.expected_artifact_sha256
    ):
        return AdminQuarantineBatchPreviewItem(
            **base,
            disposition="conflict",
            message="submission identity changed",
        )
    reconciled = await terminal_reconciliation_record(session, quarantine=quarantine)
    if reconciled is not None or is_terminal_quarantine_ghost(quarantine, agent):
        return await _preview_terminal_reconciliation(
            session,
            decision=decision,
            agent=agent,
            reconciled=reconciled,
            base=base,
        )
    target = {
        "release": AgentStatus.EVALUATING,
        "rescreen": AgentStatus.SCREENING_FAILED,
        "reject": AgentStatus.REJECTED,
    }[decision.resolution]
    public_reason_code, public_record_hash = preview_moderation_record(
        action_type=decision.resolution,
        artifact_sha256=agent.sha256,
        screened_image_sha256=agent.screened_image_sha256,
        previous_status=public_status(agent.status),
        resulting_status=public_status(target),
    )
    if (
        quarantine.status == "resolved"
        and quarantine.resolution == decision.resolution
        and quarantine.resolution_reason == decision.reason
        and quarantine.resolved_by == actor
        and agent.status == target
    ):
        return AdminQuarantineBatchPreviewItem(
            **base,
            disposition="already_applied",
            resulting_agent_status=target,
            public_reason_code=public_reason_code,
            public_record_hash=public_record_hash,
            message="this exact operator decision is already recorded",
        )
    is_initial = (
        quarantine.status == "active" and agent.status == AgentStatus.QUARANTINED
    )
    is_correction = (
        quarantine.status == "resolved"
        and quarantine.resolution == "reject"
        and agent.status == AgentStatus.REJECTED
        and decision.resolution == "release"
    )
    is_failed_release = _is_failed_release(quarantine, agent, decision)
    misused_guards = _failed_release_guard_misuse(quarantine, agent, decision)
    if misused_guards is not None:
        return AdminQuarantineBatchPreviewItem(
            **base,
            disposition="conflict",
            message=misused_guards,
        )
    if is_failed_release:
        conflict = await _failed_release_conflict(
            session, agent=agent, quarantine=quarantine, decision=decision
        )
        if conflict is not None:
            return AdminQuarantineBatchPreviewItem(
                **base, disposition="conflict", message=conflict
            )
    if not is_initial and not is_correction and not is_failed_release:
        return AdminQuarantineBatchPreviewItem(
            **base,
            disposition="conflict",
            message="quarantine is no longer actionable with this decision",
        )
    return AdminQuarantineBatchPreviewItem(
        **base,
        disposition="ready",
        resulting_agent_status=target,
        public_reason_code=public_reason_code,
        public_record_hash=public_record_hash,
        message=f"will set submission status to {target}",
    )


def _terminal_ruling_wire(
    ruling: TerminalRuling | None,
) -> AdminQuarantineTerminalRuling | None:
    if ruling is None:
        return None
    return AdminQuarantineTerminalRuling(
        agent_status=ruling.agent_status,
        artifact_sha256=ruling.artifact_sha256,
        ath_review_id=ruling.ath_review_id,
        ath_action_id=ruling.ath_action_id,
        ath_resolved_at=ruling.ath_resolved_at,
    )


async def _preview_terminal_reconciliation(
    session: AsyncSession,
    *,
    decision: AdminQuarantineBatchDecision,
    agent: Agent,
    reconciled: ScreeningReviewEvent | None,
    base: dict[str, object],
) -> AdminQuarantineBatchPreviewItem:
    """Preview a quarantine behind an already-terminal agent (ditto-subnet#2038).

    Only ``reject`` agrees with a terminal ruling; it closes the quarantine
    without changing the agent or publishing a new record. It is ready only
    against the identified current ATH reject for this exact agent and
    artifact, which the preview returns and its token signs. A quarantine
    already closed behind a terminal ruling -- by the ruling itself or by any
    operator -- replays as ``already_applied``.
    """
    ruling = _terminal_ruling_wire(await current_terminal_ruling(session, agent=agent))
    status = agent.status.value
    if reconciled is not None:
        if decision.resolution != TERMINAL_RECONCILIATION_RESOLUTION:
            return AdminQuarantineBatchPreviewItem(
                **base,  # type: ignore[arg-type]
                disposition="conflict",
                terminal_reconciliation=True,
                terminal_ruling=ruling,
                message=(
                    "quarantine was already closed behind a terminal ruling; "
                    "no screening decision applies"
                ),
            )
        return AdminQuarantineBatchPreviewItem(
            **base,  # type: ignore[arg-type]
            disposition="already_applied",
            resulting_agent_status=status,
            terminal_reconciliation=True,
            terminal_ruling=ruling,
            message=(
                f"orphaned quarantine already closed by {reconciled.actor}; "
                "terminal agent ruling unchanged"
            ),
        )
    if ruling is None:
        return AdminQuarantineBatchPreviewItem(
            **base,  # type: ignore[arg-type]
            disposition="conflict",
            terminal_reconciliation=True,
            message=(
                f"submission is already {status}, but no current ATH reject "
                "identifies this exact agent and artifact; not reconcilable"
            ),
        )
    if decision.resolution != TERMINAL_RECONCILIATION_RESOLUTION:
        return AdminQuarantineBatchPreviewItem(
            **base,  # type: ignore[arg-type]
            disposition="conflict",
            terminal_reconciliation=True,
            terminal_ruling=ruling,
            message=(
                f"submission is already {status}; only reject can close this "
                "orphaned quarantine"
            ),
        )
    return AdminQuarantineBatchPreviewItem(
        **base,  # type: ignore[arg-type]
        disposition="ready",
        resulting_agent_status=status,
        terminal_reconciliation=True,
        terminal_ruling=ruling,
        message=(
            f"will close the orphaned quarantine; submission stays {status} "
            "under its terminal ruling"
        ),
    )


@router.post(
    "/screening-quarantines/batch-preview",
    response_model=AdminQuarantineBatchPreviewResponse,
)
async def preview_quarantine_batch(
    payload: AdminQuarantineBatchPreviewRequest,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminQuarantineBatchPreviewResponse:
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    ids = [decision.quarantine_id for decision in payload.decisions]
    if len(set(ids)) != len(ids):
        raise HTTPException(
            status_code=422, detail="quarantine decisions must be unique"
        )
    items = [
        await _preview_batch_decision(session, decision, x_admin_actor)
        for decision in payload.decisions
    ]
    issued_at = int(datetime.now(UTC).timestamp())
    secret = request.app.state.config.admin_api_token
    assert secret is not None
    return AdminQuarantineBatchPreviewResponse(
        preview_token=_sign_batch_preview(
            secret,
            x_admin_actor,
            payload.decisions,
            issued_at,
            [item.terminal_ruling for item in items],
            [item.terminal_reconciliation for item in items],
        ),
        expires_at=datetime.fromtimestamp(issued_at, UTC) + BATCH_PREVIEW_TTL,
        items=items,
        ready_count=sum(item.disposition == "ready" for item in items),
        already_applied_count=sum(
            item.disposition == "already_applied" for item in items
        ),
        blocked_count=sum(
            item.disposition in {"conflict", "not_found"} for item in items
        ),
    )


async def _apply_batch_resolution(
    session: AsyncSession,
    *,
    agent: Agent,
    quarantine: ScreeningQuarantine,
    decision: AdminQuarantineBatchDecision,
    actor: str,
    new_dataset: DatasetPin | None,
) -> AgentStatus:
    """Apply one previewed ruling to a locked quarantine and its locked agent."""
    prior_agent_status = agent.status
    target = {
        "release": AgentStatus.EVALUATING,
        "rescreen": AgentStatus.SCREENING_FAILED,
        "reject": AgentStatus.REJECTED,
    }[decision.resolution]
    now = datetime.now(UTC)
    agent.status = target
    if (
        prior_agent_status == AgentStatus.SCREENING_FAILED
        and decision.resolution == "release"
    ):
        agent.screening_policy_version = effective_screening_policy_version()
    agent.screening_reason = decision.reason
    agent.screening_reason_code = resolution_reason_code(decision.resolution)
    await _apply_dataset(session, agent, new_dataset)
    quarantine.status = "resolved"
    quarantine.resolved_at = now
    quarantine.resolved_by = actor
    quarantine.resolution = decision.resolution
    quarantine.resolution_reason = decision.reason
    if decision.resolution == "rescreen":
        score_count = int(
            await session.scalar(
                select(func.count())
                .select_from(Score)
                .where(Score.agent_id == agent.agent_id)
            )
            or 0
        )
        await _authorize_screening_retry(
            session,
            agent=agent,
            attempt_id=quarantine.attempt_id,
            expected_score_count=score_count,
            reason=decision.reason,
            actor=actor,
            now=now,
        )
    resolution_id = uuid4()
    session.add(
        ScreeningQuarantineResolution(
            resolution_id=resolution_id,
            quarantine_id=quarantine.quarantine_id,
            resolution=decision.resolution,
            reason=decision.reason,
            actor=actor,
            created_at=now,
        )
    )
    await append_manual_review_event(
        session,
        agent=agent,
        quarantine=quarantine,
        resolution_id=resolution_id,
        resolution=decision.resolution,
        reason=decision.reason,
        actor=actor,
        prior_agent_status=prior_agent_status,
        next_agent_status=target,
        created_at=now,
    )
    return target


@router.post(
    "/screening-quarantines/batch-resolve",
    response_model=AdminQuarantineBatchExecuteResponse,
)
async def execute_quarantine_batch(
    payload: AdminQuarantineBatchExecuteRequest,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    chain: ChainDep,
    generator: GeneratorDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminQuarantineBatchExecuteResponse:
    """Apply separately audited decisions; failures never hide successful rows."""
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    ids = [decision.quarantine_id for decision in payload.decisions]
    if len(set(ids)) != len(ids):
        raise HTTPException(
            status_code=422, detail="quarantine decisions must be unique"
        )
    secret = request.app.state.config.admin_api_token
    assert secret is not None
    # The token signs each item's previewed terminal ruling. Re-derive them now
    # so a batch whose terminal state moved since the preview is refused whole.
    previewed_items = [
        await _preview_batch_decision(session, decision, x_admin_actor)
        for decision in payload.decisions
    ]
    previewed_rulings = [item.terminal_ruling for item in previewed_items]
    previewed_terminal = [item.terminal_reconciliation for item in previewed_items]
    await session.rollback()
    _verify_batch_preview(
        payload.preview_token,
        secret,
        x_admin_actor,
        payload.decisions,
        previewed_rulings,
        previewed_terminal,
    )

    results: list[AdminQuarantineBatchExecuteItem] = []
    for decision, previewed_ruling, was_terminal in zip(
        payload.decisions, previewed_rulings, previewed_terminal, strict=True
    ):
        try:
            preview = await _preview_batch_decision(session, decision, x_admin_actor)
            # End the read-only implicit transaction before the per-item write
            # transaction (and before release dataset preparation).
            await session.rollback()
            if (
                preview.terminal_ruling != previewed_ruling
                or preview.terminal_reconciliation != was_terminal
            ):
                raise HTTPException(
                    status_code=409,
                    detail="terminal ruling changed after preview; preview again",
                )
            if preview.disposition == "already_applied":
                results.append(
                    AdminQuarantineBatchExecuteItem(
                        quarantine_id=decision.quarantine_id,
                        status="already_applied",
                        agent_status=preview.resulting_agent_status,
                        terminal_reconciliation=preview.terminal_reconciliation,
                        terminal_ruling=preview.terminal_ruling,
                        message=preview.message,
                    )
                )
                continue
            if preview.disposition != "ready":
                results.append(
                    AdminQuarantineBatchExecuteItem(
                        quarantine_id=decision.quarantine_id,
                        status="failed",
                        message=preview.message,
                    )
                )
                continue
            new_dataset = (
                await _prepare_release_dataset(
                    session, chain, generator, decision.quarantine_id
                )
                if decision.resolution == "release"
                else None
            )
            async with session.begin():
                quarantine = await session.scalar(
                    select(ScreeningQuarantine)
                    .where(ScreeningQuarantine.quarantine_id == decision.quarantine_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if quarantine is None:
                    raise HTTPException(status_code=404, detail="quarantine not found")
                agent = await session.scalar(
                    select(Agent)
                    .where(Agent.agent_id == quarantine.agent_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if agent is None:
                    raise HTTPException(status_code=404, detail="agent not found")
                if (
                    agent.agent_id != decision.expected_agent_id
                    or agent.sha256 != decision.expected_artifact_sha256
                ):
                    raise HTTPException(
                        status_code=409, detail="submission identity changed"
                    )
                is_initial = (
                    quarantine.status == "active"
                    and agent.status == AgentStatus.QUARANTINED
                )
                is_correction = (
                    quarantine.status == "resolved"
                    and quarantine.resolution == "reject"
                    and agent.status == AgentStatus.REJECTED
                    and decision.resolution == "release"
                )
                is_failed_release = _is_failed_release(quarantine, agent, decision)
                if is_failed_release:
                    conflict = await _failed_release_conflict(
                        session, agent=agent, quarantine=quarantine, decision=decision
                    )
                    if conflict is not None:
                        raise HTTPException(status_code=409, detail=conflict)
                # Fence the previewed terminal state under both row locks
                # (ditto-subnet#2038): the same classification, and for a
                # reconciliation the same ruling on the same artifact.
                is_terminal_ghost = is_terminal_quarantine_ghost(quarantine, agent)
                replayed = (
                    previewed_ruling is not None
                    and not is_terminal_ghost
                    and await terminal_reconciliation_record(
                        session, quarantine=quarantine
                    )
                    is not None
                )
                locked_ruling = (
                    await current_terminal_ruling(session, agent=agent)
                    if is_terminal_ghost or replayed
                    else None
                )
                if (
                    _terminal_ruling_wire(locked_ruling) != previewed_ruling
                    or (is_terminal_ghost or replayed) != was_terminal
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="terminal ruling changed after preview",
                    )
                # The preview classifies a terminal reconciliation before it
                # reads these guards, so execution reads them in the same
                # order. Reading them first turned a reconciliation the
                # operator had previewed as ready into a 409 naming a state
                # change (ditto-subnet#3069).
                if not is_terminal_ghost and not replayed:
                    misused_guards = _failed_release_guard_misuse(
                        quarantine, agent, decision
                    )
                    if misused_guards is not None:
                        raise HTTPException(status_code=409, detail=misused_guards)
                if replayed:
                    # A concurrent execution closed it behind this same ruling.
                    target = agent.status
                elif (
                    is_terminal_ghost
                    and locked_ruling is not None
                    and decision.resolution == TERMINAL_RECONCILIATION_RESOLUTION
                ):
                    await reconcile_terminal_quarantine(
                        session,
                        agent=agent,
                        quarantine=quarantine,
                        actor=x_admin_actor,
                        reason=decision.reason,
                        now=datetime.now(UTC),
                        source="operator_reconciliation",
                        ruling=locked_ruling,
                    )
                    target = agent.status
                elif not is_initial and not is_correction and not is_failed_release:
                    raise HTTPException(
                        status_code=409,
                        detail="quarantine changed after preview",
                    )
                else:
                    target = await _apply_batch_resolution(
                        session,
                        agent=agent,
                        quarantine=quarantine,
                        decision=decision,
                        actor=x_admin_actor,
                        new_dataset=new_dataset,
                    )
            results.append(
                AdminQuarantineBatchExecuteItem(
                    quarantine_id=decision.quarantine_id,
                    status="already_applied" if replayed else "applied",
                    agent_status=target,
                    terminal_reconciliation=previewed_ruling is not None,
                    terminal_ruling=previewed_ruling,
                    message=(
                        "orphaned quarantine was already closed behind this "
                        "terminal ruling"
                    )
                    if replayed
                    else (
                        "orphaned quarantine closed and audit event recorded; "
                        "terminal agent ruling unchanged"
                    )
                    if previewed_ruling is not None
                    else "decision applied and audit event recorded",
                )
            )
        except HTTPException as exc:
            results.append(
                AdminQuarantineBatchExecuteItem(
                    quarantine_id=decision.quarantine_id,
                    status="failed",
                    message=str(exc.detail),
                )
            )
        except Exception:
            logger.exception(
                "batch quarantine resolution failed actor=%s quarantine_id=%s",
                x_admin_actor,
                decision.quarantine_id,
            )
            results.append(
                AdminQuarantineBatchExecuteItem(
                    quarantine_id=decision.quarantine_id,
                    status="failed",
                    message="internal error while applying decision",
                )
            )
    return AdminQuarantineBatchExecuteResponse(
        items=results,
        applied_count=sum(item.status == "applied" for item in results),
        already_applied_count=sum(item.status == "already_applied" for item in results),
        failed_count=sum(item.status == "failed" for item in results),
    )


@router.get(
    "/screening-quarantines/{quarantine_id}", response_model=AdminQuarantineItem
)
async def get_quarantine(
    quarantine_id: UUID, _admin: AdminDep, session: SessionDep
) -> AdminQuarantineItem:
    result = (
        await session.execute(
            select(ScreeningQuarantine, Agent)
            .join(Agent, Agent.agent_id == ScreeningQuarantine.agent_id)
            .where(ScreeningQuarantine.quarantine_id == quarantine_id)
        )
    ).one_or_none()
    if result is None:
        raise HTTPException(status_code=404, detail="quarantine not found")
    quarantine, agent = result
    history = await _resolution_history(session, [quarantine.quarantine_id])
    coldkey = await get_miner_coldkey_for_agent(session, agent_id=agent.agent_id)
    return _item(quarantine, agent, history[quarantine.quarantine_id], coldkey)


async def _build_quarantine_context(
    quarantine_id: UUID, session: AsyncSession
) -> AdminQuarantineContext:
    """One-stop review context: finding, attempts, miner history, duplicates."""
    result = (
        await session.execute(
            select(ScreeningQuarantine, Agent)
            .join(Agent, Agent.agent_id == ScreeningQuarantine.agent_id)
            .where(ScreeningQuarantine.quarantine_id == quarantine_id)
        )
    ).one_or_none()
    if result is None:
        raise HTTPException(status_code=404, detail="quarantine not found")
    quarantine, agent = result

    attempts = (
        (
            await session.execute(
                select(ScreeningAttempt)
                .where(ScreeningAttempt.agent_id == agent.agent_id)
                .order_by(
                    ScreeningAttempt.started_at.desc(),
                    ScreeningAttempt.attempt_id.desc(),
                )
            )
        )
        .scalars()
        .all()
    )

    # Advisory L2/L3 telemetry for this quarantine's own attempt. Optional by
    # construction: shadow mode can be off, and quarantines predating the
    # reviewer have no row at all.
    shadow_row = await session.scalar(
        select(ScreenerShadowReview).where(
            ScreenerShadowReview.attempt_id == quarantine.attempt_id
        )
    )

    total_submissions = int(
        (
            await session.scalar(
                select(func.count())
                .select_from(Agent)
                .where(Agent.miner_hotkey == agent.miner_hotkey)
            )
        )
        or 0
    )
    # Aggregate in SQL: a prolific miner must not make the console
    # materialize their entire quarantine history per request.
    resolution_rows = (
        await session.execute(
            select(ScreeningQuarantine.resolution, func.count())
            .join(Agent, Agent.agent_id == ScreeningQuarantine.agent_id)
            .where(Agent.miner_hotkey == agent.miner_hotkey)
            .group_by(ScreeningQuarantine.resolution)
        )
    ).all()
    resolution_counts = {
        resolution: int(count) for resolution, count in resolution_rows
    }
    quarantine_count = sum(resolution_counts.values())
    miner_rows = (
        await session.execute(
            select(ScreeningQuarantine, Agent)
            .join(Agent, Agent.agent_id == ScreeningQuarantine.agent_id)
            .where(
                Agent.miner_hotkey == agent.miner_hotkey,
                ScreeningQuarantine.quarantine_id != quarantine_id,
            )
            .order_by(
                ScreeningQuarantine.created_at.desc(),
                ScreeningQuarantine.quarantine_id.desc(),
            )
            .limit(10)
        )
    ).all()
    recent = [
        AdminMinerQuarantineSummary(
            quarantine_id=row.quarantine_id,
            agent_id=row.agent_id,
            agent_name=other.name,
            screening_reason_code=row.reason_code,
            status=row.status,  # type: ignore[arg-type]
            resolution=row.resolution,  # type: ignore[arg-type]
            resolution_reason=row.resolution_reason,
            resolution_reason_code=resolution_reason_code(row.resolution),
            created_at=row.created_at,
            resolved_at=row.resolved_at,
        )
        for row, other in miner_rows
    ]

    # Exact-duplicate signals only: identical tarball bytes, or identical
    # canonicalized source (reformat/re-comment/reorder repack). Fuzzy MinHash
    # similarity stays in the scoring gate; here a hit must be self-evident.
    duplicate_conditions = [Agent.sha256 == agent.sha256]
    if agent.normalized_source_hash is not None:
        duplicate_conditions.append(
            Agent.normalized_source_hash == agent.normalized_source_hash
        )
    duplicate_filter = (
        Agent.agent_id != agent.agent_id,
        or_(*duplicate_conditions),
    )
    # Authoritative aggregate counts, independent of the bounded sample below:
    # attribution claims ("another miner submitted this exact code") must
    # never be derived from whether a 20-row sample happened to include one.
    cross_miner_count = int(
        (
            await session.scalar(
                select(func.count())
                .select_from(Agent)
                .where(*duplicate_filter, Agent.miner_hotkey != agent.miner_hotkey)
            )
        )
        or 0
    )
    same_miner_count = int(
        (
            await session.scalar(
                select(func.count())
                .select_from(Agent)
                .where(*duplicate_filter, Agent.miner_hotkey == agent.miner_hotkey)
            )
        )
        or 0
    )
    candidate_coldkey = await session.scalar(
        select(EvaluationPayment.miner_coldkey).where(
            EvaluationPayment.agent_id == agent.agent_id
        )
    )
    # Every coldkey that ever funded THIS hotkey. Usually one; several is
    # ordinary miner behaviour, and the reviewer needs to see it rather than
    # infer it from a single submission's payment row.
    miner_coldkeys = sorted(
        {
            coldkey
            for coldkey in (
                await session.scalars(
                    select(EvaluationPayment.miner_coldkey)
                    .where(EvaluationPayment.miner_hotkey == agent.miner_hotkey)
                    .distinct()
                )
            ).all()
            if coldkey is not None
        }
    )
    duplicate_payment = aliased(EvaluationPayment)
    same_owner_filter = Agent.miner_hotkey == agent.miner_hotkey
    if candidate_coldkey is not None:
        same_owner_filter = or_(
            same_owner_filter,
            duplicate_payment.miner_coldkey == candidate_coldkey,
        )
    cross_owner_filter = Agent.miner_hotkey != agent.miner_hotkey
    if candidate_coldkey is not None:
        cross_owner_filter = and_(
            cross_owner_filter,
            or_(
                duplicate_payment.miner_coldkey.is_(None),
                duplicate_payment.miner_coldkey != candidate_coldkey,
            ),
        )
    same_owner_count = int(
        (
            await session.scalar(
                select(func.count())
                .select_from(Agent)
                .outerjoin(
                    duplicate_payment,
                    duplicate_payment.agent_id == Agent.agent_id,
                )
                .where(*duplicate_filter, same_owner_filter)
            )
        )
        or 0
    )
    cross_owner_count = int(
        (
            await session.scalar(
                select(func.count())
                .select_from(Agent)
                .outerjoin(
                    duplicate_payment,
                    duplicate_payment.agent_id == Agent.agent_id,
                )
                .where(*duplicate_filter, cross_owner_filter)
            )
        )
        or 0
    )
    duplicate_rows = (
        await session.execute(
            select(Agent, duplicate_payment.miner_coldkey)
            .outerjoin(
                duplicate_payment,
                duplicate_payment.agent_id == Agent.agent_id,
            )
            .where(*duplicate_filter)
            .order_by(Agent.created_at.desc(), Agent.agent_id.desc())
            .limit(20)
        )
    ).all()
    duplicates = [
        AdminArtifactDuplicate(
            agent_id=other.agent_id,
            miner_hotkey=other.miner_hotkey,
            agent_name=other.name,
            agent_status=other.status,
            submitted_at=other.created_at,
            miner_coldkey=other_coldkey,
            match=(
                "identical_artifact"
                if other.sha256 == agent.sha256
                else "identical_normalized_source"
            ),
            same_owner=(
                other.miner_hotkey == agent.miner_hotkey
                or bool(
                    candidate_coldkey is not None and other_coldkey == candidate_coldkey
                )
            ),
        )
        for other, other_coldkey in duplicate_rows
    ]

    return AdminQuarantineContext(
        quarantine=_item(quarantine, agent, None, candidate_coldkey),
        agent=AdminQuarantineAgentContext(
            agent_id=agent.agent_id,
            miner_hotkey=agent.miner_hotkey,
            miner_coldkey=candidate_coldkey,
            agent_name=agent.name,
            artifact_sha256=agent.sha256,
            agent_status=agent.status,
            size_bytes=agent.size_bytes,
            submitted_at=agent.created_at,
            screening_policy_version=agent.screening_policy_version,
            screening_reason=agent.screening_reason,
            score_count=int(
                await session.scalar(
                    select(func.count())
                    .select_from(Score)
                    .where(Score.agent_id == agent.agent_id)
                )
                or 0
            ),
        ),
        attempts=[
            AdminScreeningAttempt(
                attempt_id=attempt.attempt_id,
                policy_version=attempt.policy_version,
                status=attempt.status,  # type: ignore[arg-type]
                screener_hotkey=attempt.screener_hotkey,
                started_at=attempt.started_at,
                deadline=attempt.deadline,
                finished_at=attempt.finished_at,
                reason=attempt.public_reason,
                reason_code=attempt.reason_code,
                duplicate_of=attempt.duplicate_of,
                lineage_parent_agent_id=attempt.lineage_parent_agent_id,
                lineage_scope=attempt.lineage_scope,  # type: ignore[arg-type]
                lineage_packet_sha256=attempt.lineage_packet_sha256,
                lineage_full_review_reasons=attempt.lineage_full_review_reasons,
                lineage_reference_kind=attempt.lineage_reference_kind,  # type: ignore[arg-type]
            )
            for attempt in attempts
        ],
        miner=AdminMinerContext(
            miner_hotkey=agent.miner_hotkey,
            miner_coldkeys=miner_coldkeys,
            total_submissions=total_submissions,
            quarantine_count=quarantine_count,
            released_count=resolution_counts.get("release", 0),
            rescreened_count=resolution_counts.get("rescreen", 0),
            rejected_count=resolution_counts.get("reject", 0),
            recent_quarantines=recent,
        ),
        duplicates=duplicates,
        duplicate_summary=AdminDuplicateSummary(
            total=cross_miner_count + same_miner_count,
            cross_miner=cross_miner_count,
            same_miner=same_miner_count,
            cross_owner=cross_owner_count,
            same_owner=same_owner_count,
            sample_truncated=cross_owner_count + same_owner_count > len(duplicate_rows),
        ),
        shadow_review=(
            shadow_review_observation(shadow_row) if shadow_row is not None else None
        ),
    )


@router.get(
    "/screening-quarantines/{quarantine_id}/context",
    response_model=AdminQuarantineContext,
)
async def get_quarantine_context(
    quarantine_id: UUID, _admin: AdminDep, session: SessionDep
) -> AdminQuarantineContext:
    return await _build_quarantine_context(quarantine_id, session)


async def _released_agent_status(
    session: AsyncSession, *, quarantine: ScreeningQuarantine, agent: Agent
) -> AgentStatus:
    """The status a ``release`` returns this submission to.

    A release normally sends the submission to ``evaluating`` so validators can
    score it. That is wrong for a scored or live agent whose *policy rescreen*
    was quarantined: it already holds a complete active-era quorum, so no lane
    will lease it again (the canonical lane sees a full quorum, the rollout
    cohort lane leases only scored/live members) and it is stranded in
    ``evaluating`` forever. Bench v17's priority member crown-v210 sat there
    after its v14 rescreen quarantine was released on 2026-11-06.

    The quarantine's opening review event recorded the status it displaced. When
    that was ``scored`` or ``live`` and the active-era quorum is still complete,
    restore it, exactly as the copy court restores ``previous_status`` on a
    clear. Anything else (a first-time screen, an ATH hold, a quorum that no
    longer counts) keeps the conservative ``evaluating`` default.
    """
    displaced = await session.scalar(
        select(ScreeningReviewEvent.prior_agent_status)
        .where(
            ScreeningReviewEvent.quarantine_id == quarantine.quarantine_id,
            ScreeningReviewEvent.resolution_id.is_(None),
        )
        .order_by(
            ScreeningReviewEvent.created_at.asc(),
            ScreeningReviewEvent.event_id.asc(),
        )
        .limit(1)
    )
    if displaced not in (AgentStatus.SCORED.value, AgentStatus.LIVE.value):
        return AgentStatus.EVALUATING
    bench_version = await active_bench_version(session)
    # Count the quorum the ranked ledger counts: distinct validators, and on a
    # dueling version (v16+) only rows inside the current season window, so
    # an expired season's scores cannot restore a ledger position.
    active_scores = int(
        await session.scalar(
            select(func.count(func.distinct(Score.validator_hotkey))).where(
                Score.agent_id == agent.agent_id,
                Score.bench_version == bench_version,
                await season_scope_predicate(
                    session,
                    version_column=Score.bench_version,
                    season_column=Score.dueling_season_id,
                    bench_versions=(bench_version,),
                ),
            )
        )
        or 0
    )
    if active_scores < SCORING_QUORUM:
        return AgentStatus.EVALUATING
    return AgentStatus(displaced)


@router.post(
    "/screening-quarantines/{quarantine_id}/resolve",
    response_model=AdminQuarantineResolveResponse,
)
async def resolve_quarantine(
    quarantine_id: UUID,
    payload: AdminQuarantineResolveRequest,
    _admin: AdminDep,
    session: SessionDep,
    chain: ChainDep,
    generator: GeneratorDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminQuarantineResolveResponse:
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")

    new_dataset = (
        await _prepare_release_dataset(session, chain, generator, quarantine_id)
        if payload.resolution == "release"
        else None
    )

    async with session.begin():
        quarantine = await session.scalar(
            select(ScreeningQuarantine)
            .where(ScreeningQuarantine.quarantine_id == quarantine_id)
            .with_for_update()
        )
        if quarantine is None:
            raise HTTPException(status_code=404, detail="quarantine not found")
        agent = await session.scalar(
            select(Agent).where(Agent.agent_id == quarantine.agent_id).with_for_update()
        )
        if agent is None:
            raise HTTPException(status_code=404, detail="agent not found")
        is_initial_resolution = (
            quarantine.status == "active" and agent.status == AgentStatus.QUARANTINED
        )
        is_rejection_correction = (
            quarantine.status == "resolved"
            and quarantine.resolution == "reject"
            and agent.status == AgentStatus.REJECTED
            and payload.resolution == "release"
        )
        # A release that stranded a scored rescreen in ``evaluating`` (before
        # ``_released_agent_status`` existed) can be re-applied once to restore
        # the displaced status. Fenced to exactly that state: the release is
        # already the ruling, the agent is still waiting in ``evaluating``, and
        # the restored status differs, so a second call is refused.
        is_release_correction = (
            quarantine.status == "resolved"
            and quarantine.resolution == "release"
            and agent.status == AgentStatus.EVALUATING
            and payload.resolution == "release"
            and await _released_agent_status(
                session, quarantine=quarantine, agent=agent
            )
            != AgentStatus.EVALUATING
        )
        if (
            not is_initial_resolution
            and not is_rejection_correction
            and not is_release_correction
        ):
            if is_terminal_quarantine_ghost(quarantine, agent):
                # This route has no exact identity fence, so it never closes
                # an orphan behind a terminal ruling (ditto-subnet#2038).
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"submission is already {agent.status.value}; close "
                        "this orphaned quarantine with a fenced batch reject"
                    ),
                )
            raise HTTPException(
                status_code=409,
                detail="quarantine is not active or a correctable rejection",
            )

        prior_agent_status = agent.status
        target = (
            await _released_agent_status(session, quarantine=quarantine, agent=agent)
            if payload.resolution == "release"
            else {
                "rescreen": AgentStatus.SCREENING_FAILED,
                "reject": AgentStatus.REJECTED,
            }[payload.resolution]
        )
        agent.status = target
        agent.screening_reason = payload.reason
        # The miner-facing pair must agree: ``screening_reason`` is the
        # operator's prose for this outcome, so its code is the operator's
        # ruling, not the screening-origin code the hold was opened under.
        agent.screening_reason_code = resolution_reason_code(payload.resolution)
        await _apply_dataset(session, agent, new_dataset)
        quarantine.status = "resolved"
        quarantine.resolved_at = datetime.now(UTC)
        quarantine.resolved_by = x_admin_actor
        quarantine.resolution = payload.resolution
        quarantine.resolution_reason = payload.reason
        if payload.resolution == "rescreen":
            score_count = int(
                await session.scalar(
                    select(func.count())
                    .select_from(Score)
                    .where(Score.agent_id == agent.agent_id)
                )
                or 0
            )
            await _authorize_screening_retry(
                session,
                agent=agent,
                attempt_id=quarantine.attempt_id,
                expected_score_count=score_count,
                reason=payload.reason,
                actor=x_admin_actor,
                now=quarantine.resolved_at,
            )
        resolution_id = uuid4()
        session.add(
            ScreeningQuarantineResolution(
                resolution_id=resolution_id,
                quarantine_id=quarantine.quarantine_id,
                resolution=payload.resolution,
                reason=payload.reason,
                actor=x_admin_actor,
                created_at=quarantine.resolved_at,
            )
        )
        await append_manual_review_event(
            session,
            agent=agent,
            quarantine=quarantine,
            resolution_id=resolution_id,
            resolution=payload.resolution,
            reason=payload.reason,
            actor=x_admin_actor,
            prior_agent_status=prior_agent_status,
            next_agent_status=target,
            created_at=quarantine.resolved_at,
        )

    history = await _resolution_history(session, [quarantine.quarantine_id])
    coldkey = await get_miner_coldkey_for_agent(session, agent_id=agent.agent_id)
    return AdminQuarantineResolveResponse(
        quarantine=_item(quarantine, agent, history[quarantine.quarantine_id], coldkey),
        agent_status=agent.status,
    )


async def _verified_v13_court_clear(
    session: AsyncSession, quarantine: ScreeningQuarantine, agent: Agent
) -> dict[str, object]:
    """Re-verify a held v13 court clear from the evidence Platform retained.

    Platform accepts a v13 court clear only as a held quarantine. Releasing it
    needs the proof the verdict receipt gate checked, re-derived from stored
    rows rather than trusted: the exact attempt and artifact, an enforced
    adjudicator posture bound to the claim, a ``clear`` adjudication matching
    its signed digest, and the screener's completion-receipt signature over
    both. Any gap refuses with 409 and the hold stays for ordinary review.
    """
    if quarantine.policy_version < 13:
        raise HTTPException(
            status_code=409,
            detail="only a policy v13 court clear can be released this way",
        )
    codes = {
        item.get("code") for item in quarantine.evidence or [] if isinstance(item, dict)
    }
    if (
        quarantine.reason_code != "adjudicated-source-review-clear"
        or V13_AWAITING_VERIFICATION_CODE not in codes
    ):
        raise HTTPException(
            status_code=409,
            detail="quarantine is not a v13 court clear awaiting verification",
        )
    attempt = await session.get(ScreeningAttempt, quarantine.attempt_id)
    if (
        attempt is None
        or attempt.agent_id != agent.agent_id
        or attempt.policy_version != quarantine.policy_version
        or attempt.screener_hotkey != quarantine.screener_hotkey
        or attempt.artifact_sha256 is None
        or attempt.artifact_sha256.lower() != agent.sha256.lower()
    ):
        raise HTTPException(
            status_code=409, detail="court clear is not bound to this artifact"
        )
    revision = (
        await session.get(
            ScreenerReviewSettingsRevision, attempt.review_settings_revision
        )
        if attempt.review_settings_revision is not None
        else None
    )
    if (
        revision is None
        or revision.checksum != attempt.review_settings_checksum
        or revision.scope != attempt.review_settings_scope
        or ScreenerReviewSettings.model_validate(revision.settings).adjudicator_mode
        != "enforce"
    ):
        raise HTTPException(
            status_code=409,
            detail="court clear was not produced under an enforced adjudicator",
        )
    event = await session.scalar(
        select(ScreeningReviewEvent).where(
            ScreeningReviewEvent.attempt_id == attempt.attempt_id,
            ScreeningReviewEvent.event_kind == "automated",
            ScreeningReviewEvent.quarantine_id == quarantine.quarantine_id,
        )
    )
    evidence = event.evidence if event is not None else {}
    try:
        adjudication = SourceReviewAdjudication.model_validate(
            evidence.get("adjudication")
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=409, detail="signed court adjudication was not retained"
        ) from exc
    if adjudication.decision != "clear":
        raise HTTPException(
            status_code=409,
            detail=f"court decision is {adjudication.decision}, not clear",
        )
    if (
        adjudication.policy_version != attempt.policy_version
        or not adjudication.prompt_revision.endswith(
            f"-policy-v{attempt.policy_version}"
        )
    ):
        raise HTTPException(
            status_code=409, detail="court adjudication policy mismatch"
        )
    digest = adjudication.canonical_digest()
    if evidence.get("adjudication_digest") != digest:
        raise HTTPException(
            status_code=409,
            detail="retained adjudication does not match its signed digest",
        )
    receipt = adjudication.completion_receipt
    signature = evidence.get("completion_receipt_signature")
    if (
        receipt is None
        or receipt.model_dump(mode="json") != quarantine.court_completion_receipt
        or not isinstance(signature, str)
    ):
        raise HTTPException(
            status_code=409, detail="court completion receipt was not retained"
        )
    if not completion_receipt_verifies(
        screener_hotkey=attempt.screener_hotkey,
        agent_id=agent.agent_id,
        attempt_id=attempt.attempt_id,
        artifact_sha256=attempt.artifact_sha256.lower(),
        adjudication_digest=digest,
        receipt=receipt,
        signature=signature,
    ):
        raise HTTPException(
            status_code=409,
            detail="court completion receipt signature did not verify",
        )
    return {
        "attempt_id": str(attempt.attempt_id),
        "adjudication_digest": digest,
        "completion_receipt_signer": attempt.screener_hotkey,
        "review_settings_revision": revision.revision,
    }


async def _verified_clear_release_target(
    session: AsyncSession,
    quarantine_id: UUID,
    payload: AdminVerifiedV13ClearReleaseRequest,
    actor: str,
    *,
    for_update: bool,
) -> tuple[ScreeningQuarantine, Agent, dict[str, object], bool]:
    """Return the rows, verified court evidence, and whether already released.

    Only this exact operator decision (actor and reason) recorded by this path
    replays as idempotent; any other resolved quarantine is a conflict.
    """
    quarantine_stmt = select(ScreeningQuarantine).where(
        ScreeningQuarantine.quarantine_id == quarantine_id
    )
    quarantine = await session.scalar(
        quarantine_stmt.with_for_update() if for_update else quarantine_stmt
    )
    if quarantine is None:
        raise HTTPException(status_code=404, detail="quarantine not found")
    agent_stmt = select(Agent).where(Agent.agent_id == quarantine.agent_id)
    agent = await session.scalar(
        agent_stmt.with_for_update() if for_update else agent_stmt
    )
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    if agent.sha256 != payload.expected_sha256:
        raise HTTPException(status_code=409, detail="artifact identity changed")
    if (
        quarantine.status == "resolved"
        and quarantine.resolution == "release"
        and quarantine.resolved_by == actor
        and quarantine.resolution_reason == payload.reason
    ):
        released = await session.scalar(
            select(ScreeningReviewEvent.evidence)
            .where(
                ScreeningReviewEvent.quarantine_id == quarantine_id,
                ScreeningReviewEvent.event_kind == "manual",
                ScreeningReviewEvent.effective_decision == "release",
            )
            .order_by(
                ScreeningReviewEvent.created_at.desc(),
                ScreeningReviewEvent.event_id.desc(),
            )
            .limit(1)
        )
        if released is not None and "verified_v13_court_clear" in released:
            return quarantine, agent, released["verified_v13_court_clear"], True
    if quarantine.status != "active" or agent.status != AgentStatus.QUARANTINED:
        raise HTTPException(status_code=409, detail="quarantine is not active")
    # Only the hold on the agent's latest attempt may be released: an older
    # court clear must never release a quarantine from a later screen, even of
    # the same artifact. Same ordering as the claim path's latest attempt.
    latest_attempt_id = await session.scalar(
        select(ScreeningAttempt.attempt_id)
        .where(ScreeningAttempt.agent_id == agent.agent_id)
        .order_by(
            ScreeningAttempt.started_at.desc(), ScreeningAttempt.attempt_id.desc()
        )
        .limit(1)
    )
    if quarantine.attempt_id is None or quarantine.attempt_id != latest_attempt_id:
        raise HTTPException(
            status_code=409, detail="a later screening attempt supersedes this hold"
        )
    return (
        quarantine,
        agent,
        await _verified_v13_court_clear(session, quarantine, agent),
        False,
    )


@router.post(
    "/screening-quarantines/{quarantine_id}/release-verified-v13-clear",
    response_model=AdminVerifiedV13ClearReleaseResponse,
)
async def release_verified_v13_court_clear(
    quarantine_id: UUID,
    payload: AdminVerifiedV13ClearReleaseRequest,
    _admin: AdminDep,
    session: SessionDep,
    chain: ChainDep,
    generator: GeneratorDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminVerifiedV13ClearReleaseResponse:
    """Release one held v13 court clear after re-verifying its signed receipt.

    A narrow path beside ``resolve_quarantine`` for the
    ``source-review-awaiting-v13-verification`` hold only; it never releases
    automatically. The court evidence is verified before dataset generation and
    again under the row locks. The submission then moves to ``evaluating``
    exactly like an ordinary release, where a missing screened image is rebuilt
    by the fail-closed build-only claim before validators can score it.
    """
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    async with session.begin():
        *_, already_released = await _verified_clear_release_target(
            session, quarantine_id, payload, x_admin_actor, for_update=False
        )
    new_dataset = (
        None
        if already_released
        else await _prepare_release_dataset(session, chain, generator, quarantine_id)
    )

    async with session.begin():
        (
            quarantine,
            agent,
            verified,
            already_released,
        ) = await _verified_clear_release_target(
            session, quarantine_id, payload, x_admin_actor, for_update=True
        )
        if not already_released:
            prior_agent_status = agent.status
            now = datetime.now(UTC)
            agent.status = await _released_agent_status(
                session, quarantine=quarantine, agent=agent
            )
            agent.screening_reason = payload.reason
            agent.screening_reason_code = resolution_reason_code("release")
            await _apply_dataset(session, agent, new_dataset)
            quarantine.status = "resolved"
            quarantine.resolved_at = now
            quarantine.resolved_by = x_admin_actor
            quarantine.resolution = "release"
            quarantine.resolution_reason = payload.reason
            resolution_id = uuid4()
            session.add(
                ScreeningQuarantineResolution(
                    resolution_id=resolution_id,
                    quarantine_id=quarantine.quarantine_id,
                    resolution="release",
                    reason=payload.reason,
                    actor=x_admin_actor,
                    created_at=now,
                )
            )
            await append_manual_review_event(
                session,
                agent=agent,
                quarantine=quarantine,
                resolution_id=resolution_id,
                resolution="release",
                reason=payload.reason,
                actor=x_admin_actor,
                prior_agent_status=prior_agent_status,
                next_agent_status=agent.status,
                created_at=now,
                verified_court_clear=verified,
            )

    logger.info(
        "admin_actor=%s released verified v13 court clear quarantine_id=%s "
        "agent_id=%s adjudication_digest=%s idempotent=%s",
        x_admin_actor,
        quarantine_id,
        agent.agent_id,
        verified["adjudication_digest"],
        already_released,
    )
    history = await _resolution_history(session, [quarantine.quarantine_id])
    coldkey = await get_miner_coldkey_for_agent(session, agent_id=agent.agent_id)
    return AdminVerifiedV13ClearReleaseResponse(
        quarantine=_item(quarantine, agent, history[quarantine.quarantine_id], coldkey),
        agent_status=agent.status,
        adjudication_digest=str(verified["adjudication_digest"]),
        idempotent=already_released,
    )


@router.get("/screening-disputes", response_model=AdminScreeningDisputeList)
async def list_screening_disputes(
    _admin: AdminDep,
    session: SessionDep,
    status: Annotated[Literal["pending", "resolved", "all"], Query()] = "pending",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminScreeningDisputeList:
    stmt = (
        select(ScreeningDispute, Agent, ScreeningQuarantine)
        .join(Agent, Agent.agent_id == ScreeningDispute.agent_id)
        # Outer: a gate-notes dispute has no quarantine and must still list.
        .outerjoin(
            ScreeningQuarantine,
            ScreeningQuarantine.quarantine_id == ScreeningDispute.quarantine_id,
        )
        .order_by(ScreeningDispute.created_at, ScreeningDispute.dispute_id)
        .offset(offset)
        .limit(limit)
    )
    count_stmt = select(func.count()).select_from(ScreeningDispute)
    if status != "all":
        stmt = stmt.where(ScreeningDispute.status == status)
        count_stmt = count_stmt.where(ScreeningDispute.status == status)
    rows = (await session.execute(stmt)).all()
    history = await _resolution_history(
        session,
        [
            dispute.quarantine_id
            for dispute, _agent, _quarantine in rows
            if dispute.quarantine_id is not None
        ],
    )
    return AdminScreeningDisputeList(
        items=[
            _dispute_item(
                dispute,
                agent,
                quarantine,
                history[dispute.quarantine_id] if dispute.quarantine_id else [],
            )
            for dispute, agent, quarantine in rows
        ],
        count=int((await session.scalar(count_stmt)) or 0),
    )


@router.post(
    "/screening-disputes/{dispute_id}/resolve",
    response_model=AdminScreeningDisputeResolveResponse,
)
async def resolve_screening_dispute(
    dispute_id: UUID,
    payload: AdminScreeningDisputeResolveRequest,
    _admin: AdminDep,
    session: SessionDep,
    chain: ChainDep,
    generator: GeneratorDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminScreeningDisputeResolveResponse:
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")

    new_dataset: DatasetPin | None = None
    existing = await session.get(ScreeningDispute, dispute_id)
    existing_kind = existing.kind if existing is not None else None
    existing_quarantine_id = existing.quarantine_id if existing is not None else None
    existing_agent_status = (
        await session.scalar(
            select(Agent.status).where(Agent.agent_id == existing.agent_id)
        )
        if existing is not None
        else None
    )
    await session.rollback()
    if existing is None:
        raise HTTPException(status_code=404, detail="dispute not found")
    if (
        payload.resolution == "release"
        and existing_kind == "screening"
        and existing_agent_status == AgentStatus.REJECTED
    ):
        if existing_quarantine_id is None:
            raise HTTPException(status_code=404, detail="dispute not found")
        new_dataset = await _prepare_release_dataset(
            session, chain, generator, existing_quarantine_id
        )

    async with session.begin():
        dispute = await session.scalar(
            select(ScreeningDispute)
            .where(ScreeningDispute.dispute_id == dispute_id)
            .with_for_update()
        )
        if dispute is None:
            raise HTTPException(status_code=404, detail="dispute not found")
        quarantine: ScreeningQuarantine | None = None
        if dispute.quarantine_id is not None:
            quarantine = await session.scalar(
                select(ScreeningQuarantine)
                .where(ScreeningQuarantine.quarantine_id == dispute.quarantine_id)
                .with_for_update()
            )
        agent = await session.scalar(
            select(Agent).where(Agent.agent_id == dispute.agent_id).with_for_update()
        )
        if agent is None or (dispute.kind == "screening" and quarantine is None):
            raise HTTPException(status_code=404, detail="disputed submission not found")
        if dispute.status != "pending":
            raise HTTPException(status_code=409, detail="dispute is already resolved")
        if dispute.kind == "screening" and (
            quarantine is None
            or quarantine.status != "resolved"
            or quarantine.resolution != "reject"
        ):
            raise HTTPException(
                status_code=409,
                detail="the disputed rejection is no longer current",
            )
        already_restored = False
        if dispute.kind == "screening" and agent.status != AgentStatus.REJECTED:
            # A later, exact-artifact pass can restore the submission while its
            # earlier rejection appeal remains pending. Record the appeal's
            # release verdict without changing that scored submission or the
            # original quarantine history.
            latest_attempt = await session.scalar(
                select(ScreeningAttempt)
                .where(ScreeningAttempt.agent_id == agent.agent_id)
                .order_by(
                    ScreeningAttempt.started_at.desc(),
                    ScreeningAttempt.attempt_id.desc(),
                )
                .limit(1)
            )
            already_restored = (
                payload.resolution == "release"
                and agent.status == AgentStatus.SCORED
                and latest_attempt is not None
                and latest_attempt.status == "passed"
                and latest_attempt.finished_at is not None
                and quarantine is not None
                and quarantine.resolved_at is not None
                and latest_attempt.finished_at > quarantine.resolved_at
                and latest_attempt.artifact_sha256 is not None
                and latest_attempt.artifact_sha256.lower() == agent.sha256.lower()
            )
            if not already_restored:
                raise HTTPException(
                    status_code=409,
                    detail="the disputed rejection is no longer current",
                )
        if (
            dispute.kind == "screening"
            and agent.status == AgentStatus.REJECTED
            and existing_agent_status != AgentStatus.REJECTED
        ):
            raise HTTPException(
                status_code=409, detail="submission changed during resolution"
            )

        now = datetime.now(UTC)
        # A gate-notes dispute appeals shadow evidence on a scored submission:
        # either resolution records the operator's verdict on the cited notes
        # and NEVER releases, re-evaluates or re-scores the agent. Only a
        # screening release moves the agent.
        if (
            payload.resolution == "release"
            and dispute.kind == "screening"
            and not already_restored
        ):
            assert quarantine is not None
            prior_agent_status = agent.status
            agent.status = await _released_agent_status(
                session, quarantine=quarantine, agent=agent
            )
            agent.screening_reason = payload.reason
            agent.screening_reason_code = resolution_reason_code("release")
            await _apply_dataset(session, agent, new_dataset)
            quarantine.resolved_at = now
            quarantine.resolved_by = x_admin_actor
            quarantine.resolution = "release"
            quarantine.resolution_reason = payload.reason
            resolution_id = uuid4()
            session.add(
                ScreeningQuarantineResolution(
                    resolution_id=resolution_id,
                    quarantine_id=quarantine.quarantine_id,
                    resolution="release",
                    reason=payload.reason,
                    actor=x_admin_actor,
                    created_at=now,
                )
            )
            await append_manual_review_event(
                session,
                agent=agent,
                quarantine=quarantine,
                resolution_id=resolution_id,
                resolution="release",
                reason=payload.reason,
                actor=x_admin_actor,
                prior_agent_status=prior_agent_status,
                next_agent_status=agent.status,
                created_at=now,
            )
        dispute.status = "resolved"
        dispute.resolved_at = now
        dispute.resolved_by = x_admin_actor
        dispute.resolution = payload.resolution
        dispute.resolution_reason = payload.reason

    history = await _resolution_history(
        session, [dispute.quarantine_id] if dispute.quarantine_id else []
    )
    return AdminScreeningDisputeResolveResponse(
        dispute=_dispute_item(
            dispute,
            agent,
            quarantine,
            history[dispute.quarantine_id] if dispute.quarantine_id else [],
        ),
        agent_status=agent.status,
    )


async def _screening_attempts_by_agent(
    session: AsyncSession, agent_ids: list[UUID]
) -> dict[UUID, list[AdminScreeningAttempt]]:
    attempts_by_agent: dict[UUID, list[AdminScreeningAttempt]] = defaultdict(list)
    if not agent_ids:
        return attempts_by_agent
    attempts = (
        (
            await session.execute(
                select(ScreeningAttempt)
                .where(ScreeningAttempt.agent_id.in_(agent_ids))
                .order_by(
                    ScreeningAttempt.started_at.desc(),
                    ScreeningAttempt.attempt_id.desc(),
                )
            )
        )
        .scalars()
        .all()
    )
    duplicate_ids = {
        attempt.duplicate_of for attempt in attempts if attempt.duplicate_of is not None
    }
    duplicate_agents = {
        duplicate.agent_id: duplicate
        for duplicate in await session.scalars(
            select(Agent).where(Agent.agent_id.in_(duplicate_ids))
        )
    }
    for attempt in attempts:
        duplicate = (
            duplicate_agents.get(attempt.duplicate_of)
            if attempt.duplicate_of is not None
            else None
        )
        attempts_by_agent[attempt.agent_id].append(
            AdminScreeningAttempt(
                attempt_id=attempt.attempt_id,
                policy_version=attempt.policy_version,
                status=attempt.status,  # type: ignore[arg-type]
                screener_hotkey=attempt.screener_hotkey,
                started_at=attempt.started_at,
                deadline=attempt.deadline,
                finished_at=attempt.finished_at,
                reason=attempt.public_reason,
                reason_code=attempt.reason_code,
                duplicate_of=attempt.duplicate_of,
                lineage_parent_agent_id=attempt.lineage_parent_agent_id,
                lineage_scope=attempt.lineage_scope,  # type: ignore[arg-type]
                lineage_packet_sha256=attempt.lineage_packet_sha256,
                lineage_full_review_reasons=attempt.lineage_full_review_reasons,
                lineage_reference_kind=attempt.lineage_reference_kind,  # type: ignore[arg-type]
                duplicate_name=duplicate.name if duplicate is not None else None,
                duplicate_version=duplicate.version if duplicate is not None else None,
            )
        )
    return attempts_by_agent


def _screening_submission(
    agent: Agent,
    attempts: list[AdminScreeningAttempt],
    miner_coldkey: str | None = None,
    image_builds: list[AdminScreeningImageBuild] | None = None,
    public_status: str | None = None,
) -> AdminScreeningSubmission:
    return AdminScreeningSubmission(
        agent_id=agent.agent_id,
        miner_hotkey=agent.miner_hotkey,
        miner_coldkey=miner_coldkey,
        agent_name=agent.name,
        agent_version=agent.version,
        artifact_sha256=agent.sha256,
        agent_status=agent.status,
        public_status=public_status,
        screening_policy_version=agent.screening_policy_version,
        screening_reason=agent.screening_reason,
        screening_reason_code=agent.screening_reason_code,
        submitted_at=agent.created_at,
        attempts=attempts,
        image_builds=image_builds or [],
    )


# Operator search bounds for ``GET /screening-submissions``. Upload caps agent
# names at 64 characters and SS58 keys are 48 alphanumerics, so these reject
# only input that could never match; the repeatable filters are capped so a
# query string cannot expand into an unbounded ``IN`` list.
_SubmissionAgentName = Annotated[str, StringConstraints(min_length=1, max_length=64)]
_SubmissionSs58Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9]{1,64}$")]
_SubmissionSha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-fA-F]{64}$")]
_SubmissionReasonCode = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
]
_MAX_SUBMISSION_REASON_CODES = 20


def _like_prefix(value: str) -> str:
    """Escape LIKE metacharacters so a name prefix matches literally.

    Postgres treats backslash as the default LIKE escape, so escaping it first
    and then ``%``/``_`` keeps ``moon_v1`` from matching ``moonXv1``; the
    constant prefix before the trailing ``%`` still lets the planner use the
    ``text_pattern_ops`` index on ``agents.name``.
    """
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"{escaped}%"


@router.get("/screening-submissions", response_model=AdminScreeningSubmissionList)
async def list_screening_submissions(
    _admin: AdminDep,
    session: SessionDep,
    generation: Annotated[Literal["active", "all"], Query()] = "active",
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    agent_name: Annotated[_SubmissionAgentName | None, Query()] = None,
    agent_name_prefix: Annotated[_SubmissionAgentName | None, Query()] = None,
    miner_hotkey: Annotated[_SubmissionSs58Key | None, Query()] = None,
    miner_coldkey: Annotated[_SubmissionSs58Key | None, Query()] = None,
    artifact_sha256: Annotated[_SubmissionSha256 | None, Query()] = None,
    agent_status: Annotated[
        list[AgentStatus] | None, Query(max_length=len(AgentStatus))
    ] = None,
    screening_reason_code: Annotated[
        list[_SubmissionReasonCode] | None,
        Query(max_length=_MAX_SUBMISSION_REASON_CODES),
    ] = None,
    submitted_after: Annotated[AwareDatetime | None, Query()] = None,
    submitted_before: Annotated[AwareDatetime | None, Query()] = None,
) -> AdminScreeningSubmissionList:
    """Return current-benchmark screening rows unless history is requested.

    Every filter is optional and AND-combined with the generation boundary, and
    ``count`` is the filtered total so offsets page the match set. ``agent_name``
    is exact, ``agent_name_prefix`` is a literal prefix, ``miner_coldkey`` is the
    immutable payment-time owner, ``agent_status`` and ``screening_reason_code``
    are repeatable any-of lists, and ``submitted_after`` (inclusive) /
    ``submitted_before`` (exclusive) bound ``created_at``, the sort key.
    """
    if (
        submitted_after is not None
        and submitted_before is not None
        and submitted_after >= submitted_before
    ):
        raise HTTPException(
            status_code=422, detail="submitted_after must be before submitted_before"
        )
    active_version = await active_bench_version(session)
    where: list[ColumnElement[bool]] = []
    if agent_name is not None:
        where.append(Agent.name == agent_name)
    if agent_name_prefix is not None:
        where.append(Agent.name.like(_like_prefix(agent_name_prefix), escape="\\"))
    if miner_hotkey is not None:
        where.append(Agent.miner_hotkey == miner_hotkey)
    if miner_coldkey is not None:
        where.append(
            Agent.agent_id.in_(
                select(EvaluationPayment.agent_id).where(
                    EvaluationPayment.miner_coldkey == miner_coldkey,
                    EvaluationPayment.agent_id.is_not(None),
                )
            )
        )
    if artifact_sha256 is not None:
        where.append(Agent.sha256 == artifact_sha256.lower())
    if agent_status:
        where.append(Agent.status.in_(sorted(set(agent_status))))
    if screening_reason_code:
        where.append(
            Agent.screening_reason_code.in_(sorted(set(screening_reason_code)))
        )
    if submitted_after is not None:
        where.append(Agent.created_at >= submitted_after)
    if submitted_before is not None:
        where.append(Agent.created_at < submitted_before)
    if generation == "active":
        rollout = await admission_rollout_for_active_version(
            session, bench_version=active_version
        )
        if rollout is not None:
            where.append(
                benchmark_admission_predicate(
                    rollout=rollout, bench_version=active_version
                )
            )
    total = int(
        (await session.scalar(select(func.count()).select_from(Agent).where(*where)))
        or 0
    )
    statement = (
        select(Agent)
        .where(*where)
        .order_by(Agent.created_at.desc(), Agent.agent_id.desc())
        .offset(offset)
        .limit(limit)
    )
    agents = (await session.execute(statement)).scalars().all()
    attempts_by_agent = await _screening_attempts_by_agent(
        session, [agent.agent_id for agent in agents]
    )
    coldkeys = await get_miner_coldkeys_for_agents(
        session, agent_ids={agent.agent_id for agent in agents}
    )
    # What each row's miner sees, bounded by this page (SN-483).
    miner_statuses = await public_statuses(
        session, agents=agents, active_version=active_version
    )
    return AdminScreeningSubmissionList(
        count=total,
        generation=generation,
        active_bench_version=active_version,
        items=[
            _screening_submission(
                agent,
                attempts_by_agent[agent.agent_id],
                coldkeys.get(agent.agent_id),
                public_status=miner_statuses.get(agent.agent_id),
            )
            for agent in agents
        ],
    )


@router.get("/screening-failures", response_model=AdminScreeningFailureSummary)
async def summarize_screening_failures(
    _admin: AdminDep,
    session: SessionDep,
    generation: Annotated[Literal["active", "all"], Query()] = "active",
    example_limit: Annotated[int, Query(ge=1, le=10)] = 3,
) -> AdminScreeningFailureSummary:
    """Group live screening failures in the current era unless history is requested."""
    active_version = await active_bench_version(session)
    where: list[ColumnElement[bool]] = [
        Agent.status.in_((AgentStatus.SCREENING, AgentStatus.SCREENING_FAILED))
    ]
    if generation == "active":
        rollout = await admission_rollout_for_active_version(
            session, bench_version=active_version
        )
        if rollout is not None:
            where.append(
                benchmark_admission_predicate(
                    rollout=rollout, bench_version=active_version
                )
            )
    agents = list(
        await session.scalars(
            select(Agent)
            .where(*where)
            .order_by(Agent.created_at.desc(), Agent.agent_id.desc())
        )
    )
    grouped: dict[tuple[str, str | None], list[Agent]] = defaultdict(list)
    screening = 0
    screening_failed = 0
    for agent in agents:
        if agent.status == AgentStatus.SCREENING:
            screening += 1
        else:
            screening_failed += 1
        grouped[(agent.status, agent.screening_reason_code)].append(agent)
    groups = [
        AdminScreeningFailureGroup(
            agent_status=status,
            reason_code=reason_code,
            count=len(rows),
            examples=[
                AdminScreeningFailureExample(
                    agent_id=row.agent_id,
                    agent_name=row.name,
                    agent_version=row.version,
                    agent_status=row.status,
                    submitted_at=row.created_at,
                )
                for row in rows[:example_limit]
            ],
        )
        for (status, reason_code), rows in sorted(
            grouped.items(),
            key=lambda item: (-len(item[1]), item[0][0], item[0][1] or ""),
        )
    ]
    return AdminScreeningFailureSummary(
        generated_at=datetime.now(UTC),
        generation=generation,
        active_bench_version=active_version,
        screening=screening,
        screening_failed=screening_failed,
        groups=groups,
    )


@router.get(
    "/screening-submissions/{agent_id}", response_model=AdminScreeningSubmission
)
async def get_screening_submission(
    agent_id: UUID, _admin: AdminDep, session: SessionDep
) -> AdminScreeningSubmission:
    """Return one exact submission and its full history, without source access."""
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="screening submission not found")
    attempts_by_agent = await _screening_attempts_by_agent(session, [agent_id])
    coldkey = await get_miner_coldkey_for_agent(session, agent_id=agent_id)
    builds = (
        (
            await session.execute(
                select(SubmissionImageBuild)
                .where(SubmissionImageBuild.agent_id == agent_id)
                .order_by(
                    SubmissionImageBuild.created_at.desc(),
                    SubmissionImageBuild.build_id.desc(),
                )
            )
        )
        .scalars()
        .all()
    )
    image_builds = [
        AdminScreeningImageBuild(
            build_id=row.build_id,
            attempt_id=row.attempt_id,
            status=row.status,
            error_code=row.error_code,
            provider=row.provider,
            provider_resource_id=row.provider_resource_id,
            runtime_status=row.runtime_status,
            runtime_error_code=row.runtime_error_code,
            runtime_provider_resource_id=row.runtime_provider_resource_id,
            attempt_count=row.attempt_count,
            created_at=row.created_at,
            updated_at=row.updated_at,
            completed_at=row.completed_at,
        )
        for row in builds
    ]
    miner_statuses = await public_statuses(
        session,
        agents=[agent],
        active_version=await active_bench_version(session),
    )
    return _screening_submission(
        agent,
        attempts_by_agent[agent_id],
        coldkey,
        image_builds,
        public_status=miner_statuses.get(agent_id),
    )


@router.get(
    "/screening-submissions/{agent_id}/review-deadline",
    response_model=AdminScreeningReviewDeadlineDiagnostic,
)
async def get_screening_review_deadline(
    agent_id: UUID, _admin: AdminDep, session: SessionDep
) -> AdminScreeningReviewDeadlineDiagnostic:
    """Report only a persisted, exact-artifact v13 window proven by its binding.

    No current Platform writer activates a deadline or finalizes source holds.
    In particular, a screening-attempt lease deadline and policy's recommended
    24 hours are never substituted for an absent review window.
    """
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="screening submission not found")
    quarantine = await session.scalar(
        select(ScreeningQuarantine)
        .where(
            ScreeningQuarantine.agent_id == agent_id,
            ScreeningQuarantine.status == "active",
        )
        .order_by(
            ScreeningQuarantine.created_at.desc(),
            ScreeningQuarantine.quarantine_id.desc(),
        )
        .limit(1)
    )
    if quarantine is None:
        quarantine = await session.scalar(
            select(ScreeningQuarantine)
            .where(ScreeningQuarantine.agent_id == agent_id)
            .order_by(
                ScreeningQuarantine.created_at.desc(),
                ScreeningQuarantine.quarantine_id.desc(),
            )
            .limit(1)
        )
    quarantine_attempt = (
        await session.get(ScreeningAttempt, quarantine.attempt_id)
        if quarantine is not None
        else None
    )
    quarantine_artifact_matches = (
        (
            quarantine_attempt is not None
            and quarantine_attempt.agent_id == agent_id
            and quarantine_attempt.policy_version == quarantine.policy_version
            and quarantine_attempt.artifact_sha256 is not None
            and quarantine_attempt.artifact_sha256.lower() == agent.sha256.lower()
        )
        if quarantine is not None
        else None
    )
    policy_version = (
        quarantine.policy_version
        if quarantine_artifact_matches and quarantine is not None
        else agent.screening_policy_version
    )
    attempts = list(
        await session.scalars(
            select(ScreeningAttempt)
            .where(
                ScreeningAttempt.agent_id == agent_id,
                ScreeningAttempt.policy_version == policy_version,
                func.lower(ScreeningAttempt.artifact_sha256) == agent.sha256.lower(),
            )
            .order_by(
                ScreeningAttempt.started_at.asc(),
                ScreeningAttempt.attempt_id.asc(),
            )
        )
    )
    binding = (
        await review_deadline_binding(session, quarantine_id=quarantine.quarantine_id)
        if quarantine_artifact_matches
        and quarantine is not None
        and quarantine.policy_version == 13
        else None
    )
    activation = (
        await session.get(
            ScreeningReviewDeadlineActivation, binding.activation_revision
        )
        if binding is not None
        else None
    )
    return AdminScreeningReviewDeadlineDiagnostic(
        agent_id=agent_id,
        artifact_sha256=agent.sha256,
        agent_status=agent.status,
        policy_version=policy_version,
        quarantine_id=quarantine.quarantine_id if quarantine is not None else None,
        quarantine_status=quarantine.status if quarantine is not None else None,
        quarantine_resolution=quarantine.resolution if quarantine is not None else None,
        quarantine_attempt_id=quarantine.attempt_id if quarantine is not None else None,
        quarantine_artifact_matches=quarantine_artifact_matches,
        manifest_digest=(
            quarantine.manifest_digest
            if quarantine_artifact_matches and quarantine is not None
            else None
        ),
        deadline_state="bound" if binding is not None else "not_configured",
        activation_revision=binding.activation_revision
        if binding is not None
        else None,
        policy_document_digest=(
            binding.policy_document_digest if binding is not None else None
        ),
        activation_actor=activation.actor if activation is not None else None,
        activation_reason=activation.reason if activation is not None else None,
        activated_at=binding.activated_at if binding is not None else None,
        start_event=binding.start_event if binding is not None else None,
        window_started_at=binding.window_started_at if binding is not None else None,
        deadline_at=binding.deadline_at if binding is not None else None,
        recorded_attempts=[
            AdminScreeningReviewDeadlineAttempt(
                attempt_id=attempt.attempt_id,
                status=attempt.status,
                screener_hotkey=attempt.screener_hotkey,
                started_at=attempt.started_at,
                finished_at=attempt.finished_at,
                reason_code=attempt.reason_code,
            )
            for attempt in attempts
        ],
        observed_worker_hotkeys=sorted(
            {attempt.screener_hotkey for attempt in attempts}
        ),
    )


@router.get(
    "/screening-submissions/{agent_id}/attempts/{attempt_id}/verification-readiness",
    response_model=AdminScreeningVerificationReadiness,
)
async def get_screening_verification_readiness(
    agent_id: UUID,
    attempt_id: UUID,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminScreeningVerificationReadiness:
    """Read exact-artifact receipts with narrow mechanical verification status.

    Absence means no matching Platform receipt, not proof that an external
    check never ran. The two mechanically verified checks never imply full
    policy-v13 completion; runtime/private observations remain unverified.
    """
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    agent = await session.get(Agent, agent_id)
    attempt = await session.get(ScreeningAttempt, attempt_id)
    if agent is None or attempt is None or attempt.agent_id != agent_id:
        raise HTTPException(status_code=404, detail="screening attempt not found")
    if attempt.policy_version != 13:
        raise HTTPException(
            status_code=409,
            detail="this receipt profile applies only to policy v13",
        )
    binding = (
        ScreeningVerificationReceipt.agent_id == agent_id,
        ScreeningVerificationReceipt.attempt_id == attempt_id,
        ScreeningVerificationReceipt.artifact_sha256 == agent.sha256,
        ScreeningVerificationReceipt.policy_version == attempt.policy_version,
    )
    count_rows = await session.execute(
        select(
            ScreeningVerificationReceipt.check_code,
            func.count(ScreeningVerificationReceipt.receipt_id),
        )
        .where(*binding)
        .group_by(ScreeningVerificationReceipt.check_code)
    )
    counts: dict[str, int] = {}
    for code, count in count_rows.all():
        counts[code] = count
    rows = (
        await session.scalars(
            select(ScreeningVerificationReceipt)
            .where(*binding)
            .order_by(
                ScreeningVerificationReceipt.created_at.desc(),
                ScreeningVerificationReceipt.receipt_id.desc(),
            )
            .limit(128)
        )
    ).all()
    total = sum(counts.values())
    verified_images = set(
        (
            await session.execute(
                select(
                    ScreenedImageUpload.sha256,
                    ScreenedImageUpload.screener_hotkey,
                ).where(
                    ScreenedImageUpload.agent_id == agent_id,
                    ScreenedImageUpload.attempt_id == attempt_id,
                    ScreenedImageUpload.status == "verified",
                )
            )
        ).all()
    )
    exact_verified_image_sha256s = sorted(
        sha
        for sha, hotkey in verified_images
        if hotkey == attempt.screener_hotkey
        and len(sha) == 64
        and all(char in "0123456789abcdef" for char in sha)
    )
    mechanically_verified: set[str] = set()
    for row in rows:
        if (
            row.check_code not in {"archive_sha", "build_image_digest"}
            or attempt.artifact_sha256 is None
            or attempt.artifact_sha256.lower() != agent.sha256.lower()
            or row.profile_sha256 != MECHANICAL_PROFILE_SHA256
            or row.worker_hotkey != attempt.screener_hotkey
            or (
                row.check_code == "build_image_digest"
                and (row.image_sha256, row.worker_hotkey) not in verified_images
            )
        ):
            continue
        try:
            expected = mechanical_evidence_sha256(
                check_code=row.check_code,
                artifact_sha256=agent.sha256.lower(),
                image_sha256=row.image_sha256,
            )
        except ValueError:
            continue
        if row.evidence_sha256 == expected:
            mechanically_verified.add(row.check_code)
    registration = await session.get(ScreeningPrivatePackageRegistration, attempt_id)
    registration_matches = (
        registration is not None
        and registration.agent_id == agent_id
        and registration.artifact_sha256 == agent.sha256.lower()
        and attempt.artifact_sha256 is not None
        and registration.artifact_sha256 == attempt.artifact_sha256.lower()
        and registration.profile_sha256 == V13_PRIVATE_PROFILE_SHA256
    )
    target_image_bound = bool(
        registration_matches
        and registration is not None
        and (
            registration.image_sha256,
            attempt.screener_hotkey,
        )
        in verified_images
    )
    clean_image_bound = False
    if registration_matches and registration is not None:
        clean_attempt = await session.get(
            ScreeningAttempt, registration.clean_attempt_id
        )
        clean_agent = await session.get(Agent, registration.clean_agent_id)
        clean_image_bound = bool(
            clean_attempt is not None
            and clean_agent is not None
            and clean_agent.status in (AgentStatus.SCORED, AgentStatus.LIVE)
            and clean_attempt.agent_id == registration.clean_agent_id
            and clean_attempt.artifact_sha256 is not None
            and clean_attempt.artifact_sha256.lower()
            == registration.clean_artifact_sha256
            and clean_agent.sha256.lower() == registration.clean_artifact_sha256
            and await session.scalar(
                select(ScreenedImageUpload.image_upload_id).where(
                    ScreenedImageUpload.agent_id == registration.clean_agent_id,
                    ScreenedImageUpload.attempt_id == registration.clean_attempt_id,
                    ScreenedImageUpload.screener_hotkey
                    == clean_attempt.screener_hotkey,
                    ScreenedImageUpload.sha256 == registration.clean_image_sha256,
                    ScreenedImageUpload.status == "verified",
                )
            )
            is not None
        )
    private_prerequisites = (
        (
            "target_artifact_commitment",
            bool(
                attempt.artifact_sha256 is not None
                and attempt.artifact_sha256.lower() == agent.sha256.lower()
            ),
            True,
        ),
        ("target_verified_image", target_image_bound, True),
        ("sealed_manifest_registration", registration_matches, False),
        ("clean_image_candidate", clean_image_bound, False),
        ("known_benign_control_provenance", False, False),
        ("protected_blueprint_bank", False, False),
        ("sealed_store_reachable", False, False),
        ("runner_hotkey_registration", registration_matches, False),
        ("trusted_runner_key", False, False),
        ("fresh_isolated_paired_execution", False, False),
        ("powered_statistical_plan", False, False),
        ("all_19_checks_verified", False, False),
    )
    logger.info(
        "admin_actor=%s read screening verification readiness agent_id=%s "
        "attempt_id=%s receipt_count=%d",
        x_admin_actor,
        agent_id,
        attempt_id,
        total,
    )
    return AdminScreeningVerificationReadiness(
        agent_id=agent_id,
        artifact_sha256=agent.sha256,
        attempt_id=attempt_id,
        policy_version=attempt.policy_version,
        attempt_status=attempt.status,
        source_review=await stored_source_review_evidence(
            session, agent=agent, attempt=attempt
        ),
        verified_image_sha256s=exact_verified_image_sha256s[:16],
        verified_image_count=len(exact_verified_image_sha256s),
        verified_images_truncated=len(exact_verified_image_sha256s) > 16,
        checks=[
            AdminScreeningVerificationCheck(
                check_code=code,
                record_status=(
                    "mechanically_verified"
                    if code in mechanically_verified
                    else "recorded_unverified"
                    if counts.get(code, 0)
                    else "not_recorded"
                ),
                receipt_count=counts.get(code, 0),
            )
            for code in MANDATORY_V13_VERIFICATION_CHECKS
        ],
        private_package=AdminV13PrivatePackageReadiness(
            registration_status=(
                "registered_unverified" if registration_matches else "not_registered"
            ),
            prerequisites=[
                AdminV13PrivatePrerequisite(
                    code=code,
                    status=(
                        "mechanically_verified"
                        if present and mechanical
                        else "recorded_unverified"
                        if present
                        else "not_observed"
                    ),
                )
                for code, present, mechanical in private_prerequisites
            ],
        ),
        receipts=[
            AdminScreeningVerificationReceipt(
                receipt_id=row.receipt_id,
                check_code=row.check_code,
                evidence_sha256=row.evidence_sha256,
                image_sha256=row.image_sha256,
                profile_sha256=row.profile_sha256,
                challenge_manifest_sha256=row.challenge_manifest_sha256,
                worker_hotkey=row.worker_hotkey,
                created_at=row.created_at,
            )
            for row in rows
        ],
        receipt_count=total,
        receipts_truncated=total > len(rows),
    )


@router.get(
    "/screening-submissions/{agent_id}/attempts/{attempt_id}/failure-diagnostic",
    response_model=AdminScreeningFailureDiagnostic,
)
async def get_screening_failure_diagnostic(
    agent_id: UUID,
    attempt_id: UUID,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminScreeningFailureDiagnostic:
    """Return the sanitized private failure and court trace for one attempt.

    The public submission history deliberately omits these fields. Backroom
    exposes this route only through its separately scoped artifact-read tool.
    ``court_diagnostic`` is structured court metadata. It is null for attempts
    screened before the trace existed and for failures that were not an
    automated-court run. Reading it does not clear, reject, or rescreen.
    """
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="screening submission not found")
    attempt = await session.get(ScreeningAttempt, attempt_id)
    if attempt is None or attempt.agent_id != agent_id:
        raise HTTPException(
            status_code=404,
            detail="screening attempt not found for submission",
        )
    logger.info(
        "admin_actor=%s read screening failure diagnostic agent_id=%s "
        "attempt_id=%s reason_code=%s",
        x_admin_actor,
        agent_id,
        attempt_id,
        attempt.reason_code,
    )
    return AdminScreeningFailureDiagnostic(
        agent_id=agent_id,
        artifact_sha256=agent.sha256,
        agent_status=agent.status,
        attempt_id=attempt.attempt_id,
        policy_version=attempt.policy_version,
        attempt_status=attempt.status,  # type: ignore[arg-type]
        started_at=attempt.started_at,
        deadline=attempt.deadline,
        finished_at=attempt.finished_at,
        reason=attempt.public_reason,
        reason_code=attempt.reason_code,
        private_failure_detail=attempt.private_failure_detail,
        private_failure_log_tail=attempt.private_failure_log_tail,
        l2_review_diagnostic=await _l2_review_diagnostic(session, agent_id, attempt_id),
        court_diagnostic=await _court_diagnostic(session, attempt_id),
        court_completion_receipt=await _court_completion_receipt(session, attempt_id),
    )


async def _l2_review_diagnostic(
    session: AsyncSession, agent_id: UUID, attempt_id: UUID
) -> ScreenReviewAudit | None:
    """Return only an exact-attempt, digest-verified L2 audit."""
    quarantine = await session.scalar(
        select(ScreeningQuarantine).where(
            ScreeningQuarantine.attempt_id == attempt_id,
            ScreeningQuarantine.agent_id == agent_id,
        )
    )
    if (
        quarantine is None
        or not isinstance(quarantine.review_audit, dict)
        or quarantine.review_audit_digest is None
    ):
        return None
    try:
        audit = ScreenReviewAudit.model_validate(quarantine.review_audit)
    except ValidationError:
        logger.warning("screening L2 diagnostic rejected attempt_id=%s", attempt_id)
        return None
    if (
        audit.stage != "l2"
        or audit.canonical_digest() != quarantine.review_audit_digest
    ):
        return None
    return audit


async def _court_diagnostic(
    session: AsyncSession, attempt_id: UUID
) -> AdjudicationRunDiagnostic | None:
    """Load the sanitized court trace, dropping a row that no longer validates."""
    quarantine = await session.scalar(
        select(ScreeningQuarantine).where(ScreeningQuarantine.attempt_id == attempt_id)
    )
    if quarantine is None or quarantine.court_diagnostic is None:
        return None
    try:
        return AdjudicationRunDiagnostic.model_validate(quarantine.court_diagnostic)
    except ValidationError:
        logger.warning("screening court diagnostic rejected attempt_id=%s", attempt_id)
        return None


@router.get(
    "/screening-adjudication-attempts",
    response_model=AdminAdjudicationAttemptTelemetryList,
)
async def list_screening_adjudication_attempts(
    _admin: AdminDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
    lookback_hours: Annotated[int, Query(ge=1, le=720)] = 72,
) -> AdminAdjudicationAttemptTelemetryList:
    """Compare bounded, persisted L4 outcomes without source or model text.

    Success timing and upstream were not historically recorded. New success
    receipts expose final-request bytes/events and first tool-call signal;
    failures retain aggregate request trace counts. A null means no receipt,
    not a zero-latency or provider-independent completion.
    Pinned settings describe configuration, not necessarily the served model.
    """
    cutoff = datetime.now(UTC) - timedelta(hours=lookback_hours)
    rows = (
        await session.execute(
            select(
                ScreeningQuarantine,
                ScreeningAttempt,
                ScreenerReviewSettingsRevision,
            )
            .join(
                ScreeningAttempt,
                ScreeningAttempt.attempt_id == ScreeningQuarantine.attempt_id,
            )
            .outerjoin(
                ScreenerReviewSettingsRevision,
                ScreenerReviewSettingsRevision.revision
                == ScreeningAttempt.review_settings_revision,
            )
            .where(
                ScreeningQuarantine.created_at >= cutoff,
                ScreeningQuarantine.reason_code.like("adjudicated-source-review-%"),
            )
            .order_by(
                ScreeningQuarantine.created_at.desc(),
                ScreeningQuarantine.quarantine_id.desc(),
            )
            .offset(offset)
            .limit(limit)
        )
    ).all()
    items: list[AdminAdjudicationAttemptTelemetry] = []
    for quarantine, attempt, revision in rows:
        decision = quarantine.reason_code.removeprefix("adjudicated-source-review-")
        if decision not in {"clear", "reject", "escalate"}:
            continue
        settings: ScreenerReviewSettings | None = None
        if (
            revision is not None
            and revision.checksum == attempt.review_settings_checksum
            and revision.scope == attempt.review_settings_scope
        ):
            try:
                settings = ScreenerReviewSettings.model_validate(revision.settings)
            except ValueError:
                logger.warning(
                    "invalid pinned screener settings attempt_id=%s", attempt.attempt_id
                )
        diagnostic: AdjudicationRunDiagnostic | None = None
        if quarantine.court_diagnostic is not None:
            try:
                diagnostic = AdjudicationRunDiagnostic.model_validate(
                    quarantine.court_diagnostic
                )
            except ValidationError:
                logger.warning(
                    "invalid court telemetry attempt_id=%s", attempt.attempt_id
                )
        completion: AdjudicationCompletionReceipt | None = None
        if quarantine.court_completion_receipt is not None:
            try:
                completion = AdjudicationCompletionReceipt.model_validate(
                    quarantine.court_completion_receipt
                )
            except ValidationError:
                logger.warning(
                    "invalid completion telemetry attempt_id=%s", attempt.attempt_id
                )
        requests = diagnostic.request_attempts if diagnostic is not None else None
        items.append(
            AdminAdjudicationAttemptTelemetry(
                agent_id=attempt.agent_id,
                attempt_id=attempt.attempt_id,
                artifact_sha256=attempt.artifact_sha256,
                policy_version=attempt.policy_version,
                manifest_digest=quarantine.manifest_digest,
                started_at=attempt.started_at,
                finished_at=attempt.finished_at,
                attempt_status=attempt.status,
                adjudication_decision=decision,
                review_settings_revision=attempt.review_settings_revision,
                review_settings_checksum=attempt.review_settings_checksum,
                configured_model=settings.adjudicator_model if settings else None,
                configured_timeout_seconds=(
                    settings.adjudicator_timeout_seconds if settings else None
                ),
                configured_completion_ceiling=(
                    settings.adjudicator_max_completion_tokens
                    or settings.max_completion_tokens
                    if settings
                    else None
                ),
                observed_model=(
                    completion.observed_model
                    if completion
                    else diagnostic.model
                    if diagnostic
                    else None
                ),
                observed_provider=(
                    completion.gateway_provider
                    if completion
                    else diagnostic.provider
                    if diagnostic
                    else None
                ),
                observed_upstream=(
                    completion.observed_upstream
                    if completion
                    else diagnostic.upstream
                    if diagnostic
                    else None
                ),
                failure_code=diagnostic.failure_code if diagnostic else None,
                elapsed_ms=completion.elapsed_ms
                if completion
                else diagnostic.elapsed_ms
                if diagnostic
                else None,
                first_tool_call_ms=completion.first_tool_call_ms
                if completion
                else None,
                first_tool_observation=completion.first_tool_observation
                if completion
                else None,
                request_count=completion.request_count
                if completion
                else diagnostic.request_count
                if diagnostic
                else None,
                request_prompt_bytes=(
                    completion.final_request_prompt_bytes
                    if completion
                    else sum(request.prompt_bytes for request in requests)
                    if requests is not None
                    else None
                ),
                request_wire_bytes=(
                    completion.final_request_wire_bytes
                    if completion
                    else sum(request.wire_bytes for request in requests)
                    if requests is not None
                    else None
                ),
                request_event_count=(
                    completion.final_request_event_count
                    if completion
                    else sum(request.event_count for request in requests)
                    if requests is not None
                    else None
                ),
                prompt_tokens=completion.prompt_tokens
                if completion
                else diagnostic.prompt_tokens
                if diagnostic
                else None,
                completion_tokens=(
                    completion.completion_tokens
                    if completion
                    else diagnostic.completion_tokens
                    if diagnostic
                    else None
                ),
            )
        )
    return AdminAdjudicationAttemptTelemetryList(
        items=items, limit=limit, offset=offset, lookback_hours=lookback_hours
    )


async def _court_completion_receipt(
    session: AsyncSession, attempt_id: UUID
) -> AdjudicationCompletionReceipt | None:
    """Load typed completion telemetry without promoting it into a verdict."""
    quarantine = await session.scalar(
        select(ScreeningQuarantine).where(ScreeningQuarantine.attempt_id == attempt_id)
    )
    if quarantine is None or quarantine.court_completion_receipt is None:
        return None
    try:
        return AdjudicationCompletionReceipt.model_validate(
            quarantine.court_completion_receipt
        )
    except ValidationError:
        logger.warning(
            "screening completion receipt rejected attempt_id=%s", attempt_id
        )
        return None


@router.post(
    "/screening-submissions/{agent_id}/rescreen",
    response_model=AdminScreeningRescreenResponse,
)
async def rescreen_rejected_submission(
    agent_id: UUID,
    payload: AdminScreeningRescreenRequest,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminScreeningRescreenResponse:
    """Return one rejected submission to the queue without rewriting history."""
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    async with session.begin():
        agent = await session.scalar(
            select(Agent).where(Agent.agent_id == agent_id).with_for_update()
        )
        if agent is None:
            raise HTTPException(status_code=404, detail="agent not found")
        if agent.sha256 != payload.expected_sha256:
            raise HTTPException(status_code=409, detail="artifact identity changed")
        score_count = int(
            await session.scalar(
                select(func.count())
                .select_from(Score)
                .where(Score.agent_id == agent_id)
            )
            or 0
        )
        if score_count != payload.expected_score_count:
            raise HTTPException(status_code=409, detail="score count changed")
        running_attempt = await session.scalar(
            select(ScreeningAttempt.attempt_id).where(
                ScreeningAttempt.agent_id == agent_id,
                ScreeningAttempt.status == "running",
            )
        )
        if running_attempt is not None:
            raise HTTPException(status_code=409, detail="screening attempt is active")
        if agent.status != AgentStatus.REJECTED:
            raise HTTPException(status_code=409, detail="submission is not rejected")
        latest_attempt_id = await session.scalar(
            select(ScreeningAttempt.attempt_id)
            .where(ScreeningAttempt.agent_id == agent_id)
            .order_by(
                ScreeningAttempt.started_at.desc(),
                ScreeningAttempt.attempt_id.desc(),
            )
            .limit(1)
        )
        if latest_attempt_id is None:
            raise HTTPException(status_code=409, detail="screening attempt is missing")
        prior_status = agent.status
        rescreen_at = datetime.now(UTC)
        agent.status = AgentStatus.SCREENING_FAILED
        agent.screening_reason = "Operator requested a screening retry"
        # The submission is going back to the screener, so no verdict describes
        # it right now. Leaving the previous attempt's code in place would pair
        # this operator prose with a screening code the retry has superseded --
        # the conflation #2260 is about. The code is repopulated when the new
        # attempt concludes, and the attempt row keeps the old lead verbatim.
        agent.screening_reason_code = None
        await _publish_moderation(
            session,
            action_type=ACTION_RESCREEN,
            agent=agent,
            previous_status=prior_status,
            resulting_status=agent.status,
            recorded_at=rescreen_at,
        )
        await _authorize_screening_retry(
            session,
            agent=agent,
            attempt_id=latest_attempt_id,
            expected_score_count=score_count,
            reason=payload.reason,
            actor=x_admin_actor,
            now=datetime.now(UTC),
        )
    logger.info(
        "admin_actor=%s requested rescreen agent_id=%s reason=%s",
        x_admin_actor,
        agent_id,
        payload.reason,
    )
    return AdminScreeningRescreenResponse(
        agent_id=agent_id, agent_status=AgentStatus.SCREENING_FAILED
    )


async def _authorize_screening_retry(
    session: AsyncSession,
    *,
    agent: Agent,
    attempt_id: UUID,
    expected_score_count: int,
    force_full_review: bool = False,
    review_settings_revision: int | None = None,
    reason: str,
    actor: str,
    now: datetime,
) -> ScreeningRetryOverride:
    """Append or replay the one manual authorization for an exact attempt."""
    existing = await session.scalar(
        select(ScreeningRetryOverride).where(
            ScreeningRetryOverride.attempt_id == attempt_id
        )
    )
    if existing is not None:
        return existing
    override = ScreeningRetryOverride(
        override_id=uuid4(),
        agent_id=agent.agent_id,
        attempt_id=attempt_id,
        artifact_sha256=agent.sha256,
        expected_score_count=expected_score_count,
        force_full_review=force_full_review,
        review_settings_revision=review_settings_revision,
        reason=reason,
        actor=actor,
        created_at=now,
    )
    session.add(override)
    await session.flush()
    return override


async def _validate_adjudicator_canary_revision(
    session: AsyncSession, revision: int | None
) -> None:
    """Refuse a retry canary unless its immutable posture invokes terminal L4."""
    if revision is None:
        return
    row = await session.get(ScreenerReviewSettingsRevision, revision)
    if row is None:
        raise HTTPException(status_code=409, detail="review settings revision changed")
    try:
        settings = ScreenerReviewSettings.model_validate(row.settings)
    except ValueError as error:
        raise HTTPException(
            status_code=409, detail="review settings revision is invalid"
        ) from error
    if (
        settings.mode != "enforce"
        or not settings.l3_enabled
        or settings.adjudicator_mode != "enforce"
    ):
        raise HTTPException(
            status_code=409,
            detail="review settings revision is not an enforcing adjudicator posture",
        )


@router.post(
    "/screening-submissions/{agent_id}/retry-now",
    response_model=AdminScreeningRetryNowResponse,
)
async def retry_failed_screening_now(
    agent_id: UUID,
    payload: AdminScreeningRetryNowRequest,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminScreeningRetryNowResponse:
    """Authorize one manual retry of the exact latest failed attempt."""
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    now = datetime.now(UTC)
    idempotent = False
    async with session.begin():
        agent = await session.scalar(
            select(Agent).where(Agent.agent_id == agent_id).with_for_update()
        )
        if agent is None:
            raise HTTPException(status_code=404, detail="agent not found")
        if agent.sha256 != payload.expected_sha256:
            raise HTTPException(status_code=409, detail="artifact identity changed")
        score_count = int(
            await session.scalar(
                select(func.count())
                .select_from(Score)
                .where(Score.agent_id == agent_id)
            )
            or 0
        )
        if score_count != payload.expected_score_count:
            raise HTTPException(status_code=409, detail="score count changed")
        attempt = await session.scalar(
            select(ScreeningAttempt)
            .where(
                ScreeningAttempt.attempt_id == payload.expected_attempt_id,
                ScreeningAttempt.agent_id == agent_id,
            )
            .with_for_update()
        )
        if attempt is None:
            raise HTTPException(status_code=409, detail="screening attempt changed")
        latest_attempt_id = await session.scalar(
            select(ScreeningAttempt.attempt_id)
            .where(ScreeningAttempt.agent_id == agent_id)
            .order_by(
                ScreeningAttempt.started_at.desc(),
                ScreeningAttempt.attempt_id.desc(),
            )
            .limit(1)
        )
        if latest_attempt_id != attempt.attempt_id:
            raise HTTPException(status_code=409, detail="screening attempt changed")
        await _validate_adjudicator_canary_revision(
            session, payload.review_settings_revision
        )
        override = await session.scalar(
            select(ScreeningRetryOverride).where(
                ScreeningRetryOverride.attempt_id == attempt.attempt_id
            )
        )
        if override is not None:
            if override.force_full_review != payload.force_full_review:
                raise HTTPException(
                    status_code=409, detail="screening retry mode changed"
                )
            if override.review_settings_revision != payload.review_settings_revision:
                raise HTTPException(
                    status_code=409, detail="screening retry review posture changed"
                )
            idempotent = True
        else:
            running_attempt = await session.scalar(
                select(ScreeningAttempt.attempt_id).where(
                    ScreeningAttempt.agent_id == agent_id,
                    ScreeningAttempt.status == "running",
                )
            )
            if running_attempt is not None:
                raise HTTPException(
                    status_code=409, detail="screening attempt is active"
                )
            if agent.status not in {
                AgentStatus.SCREENING_FAILED,
                AgentStatus.ATH_PENDING_REVIEW,
            }:
                raise HTTPException(
                    status_code=409,
                    detail="submission is not parked after a failed screening",
                )
            if attempt.status not in {"expired", "failed", "rejected", "quarantined"}:
                raise HTTPException(
                    status_code=409,
                    detail="screening attempt is not terminal",
                )
            override = await _authorize_screening_retry(
                session,
                agent=agent,
                attempt_id=attempt.attempt_id,
                expected_score_count=score_count,
                force_full_review=payload.force_full_review,
                review_settings_revision=payload.review_settings_revision,
                reason=payload.reason,
                actor=x_admin_actor,
                now=now,
            )
    logger.info(
        "admin_actor=%s authorized screening retry agent_id=%s attempt_id=%s "
        "override_id=%s idempotent=%s reason=%s",
        x_admin_actor,
        agent_id,
        attempt.attempt_id,
        override.override_id,
        idempotent,
        payload.reason,
    )
    return AdminScreeningRetryNowResponse(
        override_id=override.override_id,
        agent_id=agent_id,
        attempt_id=attempt.attempt_id,
        agent_status=agent.status,
        backoff_deadline=attempt.deadline,
        created_at=override.created_at,
        force_full_review=override.force_full_review,
        review_settings_revision=override.review_settings_revision,
        idempotent=idempotent,
    )


_REJECTABLE_SCREENING_STATUSES = frozenset(
    {
        AgentStatus.UPLOADED,
        AgentStatus.SCREENING,
        AgentStatus.SCREENING_FAILED,
        AgentStatus.SCREENING_PASSED,
    }
)
_OPERATOR_REJECT_REASON_CODE = "operator-rejected-screening"
_OPERATOR_REJECT_BUILD_ERROR = "OPERATOR_SCREENING_REJECTED"


async def _stop_inflight_screening_work(
    session: AsyncSession,
    *,
    attempt_id: UUID,
    error_code: str,
    now: datetime,
) -> list[UUID]:
    expired_build_ids: list[UUID] = []
    builds = list(
        await session.scalars(
            select(SubmissionImageBuild)
            .where(
                SubmissionImageBuild.attempt_id == attempt_id,
                SubmissionImageBuild.status.in_(("queued", "leased", "running")),
            )
            .with_for_update()
        )
    )
    for build in builds:
        build.status = "fallback_required"
        build.error_code = error_code
        build.completed_at = now
        build.updated_at = now
        build.lease_expires_at = None
        expired_build_ids.append(build.build_id)
    reviews = list(
        await session.scalars(
            select(SubmissionSourceReview)
            .where(
                SubmissionSourceReview.attempt_id == attempt_id,
                SubmissionSourceReview.status.in_(("queued", "leased", "running")),
            )
            .with_for_update()
        )
    )
    for review in reviews:
        review.status = "fallback_required"
        review.error_code = error_code
        review.completed_at = now
        review.updated_at = now
        review.lease_expires_at = None
    return expired_build_ids


@router.post(
    "/screening-submissions/{agent_id}/expire-running",
    response_model=AdminExpireRunningScreeningResponse,
)
async def expire_running_screening(
    agent_id: UUID,
    payload: AdminExpireRunningScreeningRequest,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminExpireRunningScreeningResponse:
    """Expire one live screening attempt so the queue can admit a replacement."""
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    now = datetime.now(UTC)
    expired_build_ids: list[UUID] = []
    async with session.begin():
        agent = await session.scalar(
            select(Agent).where(Agent.agent_id == agent_id).with_for_update()
        )
        if agent is None:
            raise HTTPException(status_code=404, detail="agent not found")
        if agent.sha256 != payload.expected_sha256:
            raise HTTPException(status_code=409, detail="artifact identity changed")
        score_count = int(
            await session.scalar(
                select(func.count())
                .select_from(Score)
                .where(Score.agent_id == agent_id)
            )
            or 0
        )
        if score_count != payload.expected_score_count:
            raise HTTPException(status_code=409, detail="score count changed")
        attempt = await session.scalar(
            select(ScreeningAttempt)
            .where(
                ScreeningAttempt.attempt_id == payload.expected_attempt_id,
                ScreeningAttempt.agent_id == agent_id,
            )
            .with_for_update()
        )
        if attempt is None:
            raise HTTPException(status_code=409, detail="screening attempt changed")
        if (
            attempt.status == "failed"
            and attempt.reason_code == "operator-expired-running-screening"
        ):
            return AdminExpireRunningScreeningResponse(
                agent_id=agent_id,
                attempt_id=attempt.attempt_id,
                agent_status=agent.status,
                expired_build_ids=[],
                idempotent=True,
            )
        if attempt.status != "running":
            raise HTTPException(
                status_code=409, detail="screening attempt is not running"
            )
        if agent.status != AgentStatus.SCREENING:
            raise HTTPException(status_code=409, detail="submission is not screening")
        attempt.status = "failed"
        attempt.finished_at = now
        attempt.public_reason = payload.reason
        attempt.reason_code = "operator-expired-running-screening"
        expired_build_ids = await _stop_inflight_screening_work(
            session,
            attempt_id=attempt.attempt_id,
            error_code="OPERATOR_SCREENING_EXPIRED",
            now=now,
        )
        agent.status = AgentStatus.SCREENING_FAILED
        agent.screening_reason = payload.reason
        agent.screening_reason_code = "operator-expired-running-screening"
    logger.info(
        "admin_actor=%s expired running screening agent_id=%s attempt_id=%s "
        "builds=%s reason=%s",
        x_admin_actor,
        agent_id,
        attempt.attempt_id,
        expired_build_ids,
        payload.reason,
    )
    return AdminExpireRunningScreeningResponse(
        agent_id=agent_id,
        attempt_id=attempt.attempt_id,
        agent_status=AgentStatus.SCREENING_FAILED,
        expired_build_ids=expired_build_ids,
        idempotent=False,
    )


@router.post(
    "/screening-quarantines/{quarantine_id}/amend-reason",
    response_model=AdminQuarantineReasonAmendResponse,
)
async def amend_quarantine_reject_reason(
    quarantine_id: UUID,
    payload: AdminQuarantineReasonAmendRequest,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminQuarantineReasonAmendResponse:
    """Correct the miner-visible reason on a resolved reject (SN-439).

    The reject stands: status, decision-maker, moderation record and evidence
    are untouched. The quarantine's resolution reason, the attempt's public
    reason and the agent's screening reason -- wherever they still carry the
    replaced text -- take the corrected text. The replaced text stays in the
    append-only resolution history, seeded with the original decision when
    the reject (an automated confirmed violation, say) wrote no history row.
    """
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    now = datetime.now(UTC)
    async with session.begin():
        quarantine = await session.scalar(
            select(ScreeningQuarantine)
            .where(ScreeningQuarantine.quarantine_id == quarantine_id)
            .with_for_update()
        )
        if quarantine is None:
            raise HTTPException(status_code=404, detail="quarantine not found")
        agent = await session.scalar(
            select(Agent).where(Agent.agent_id == quarantine.agent_id).with_for_update()
        )
        if agent is None:
            raise HTTPException(status_code=404, detail="agent not found")
        if (
            agent.agent_id != payload.expected_agent_id
            or agent.sha256 != payload.expected_artifact_sha256
        ):
            raise HTTPException(status_code=409, detail="submission identity changed")
        if quarantine.attempt_id != payload.expected_attempt_id:
            raise HTTPException(status_code=409, detail="screening attempt changed")
        if (
            quarantine.status != "resolved"
            or quarantine.resolution != "reject"
            or agent.status != AgentStatus.REJECTED
        ):
            raise HTTPException(
                status_code=409,
                detail="only a resolved reject on a rejected submission is amendable",
            )
        current = quarantine.resolution_reason or ""

        def _amended(
            previous: str, *, idempotent: bool
        ) -> AdminQuarantineReasonAmendResponse:
            return AdminQuarantineReasonAmendResponse(
                quarantine_id=quarantine.quarantine_id,
                agent_id=agent.agent_id,
                attempt_id=quarantine.attempt_id,
                previous_reason=previous,
                reason=payload.reason,
                resolved_by=quarantine.resolved_by,
                idempotent=idempotent,
            )

        if current == payload.reason:
            history = await _resolution_history(session, [quarantine.quarantine_id])
            reasons = [
                event.reason or ""
                for event in history.get(quarantine.quarantine_id, [])
                if event.resolution == "reject"
                and (
                    quarantine.resolved_at is None
                    or event.created_at >= quarantine.resolved_at
                )
            ]
            # The same reason may have been amended more than once. Confirm
            # this request's transition was recorded rather than attributing
            # an unrelated later transition to the replay.
            if payload.expected_reason != current and not any(
                previous == payload.expected_reason and amended == current
                for previous, amended in zip(reasons, reasons[1:], strict=False)
            ):
                raise HTTPException(status_code=409, detail="public reason changed")
            return _amended(payload.expected_reason, idempotent=True)
        if current != payload.expected_reason:
            raise HTTPException(status_code=409, detail="public reason changed")
        attempt = await session.scalar(
            select(ScreeningAttempt)
            .where(
                ScreeningAttempt.attempt_id == quarantine.attempt_id,
                ScreeningAttempt.agent_id == agent.agent_id,
            )
            .with_for_update()
        )
        if attempt is None:
            raise HTTPException(status_code=409, detail="screening attempt changed")
        recorded_query = select(ScreeningQuarantineResolution).where(
            ScreeningQuarantineResolution.quarantine_id == quarantine_id,
            ScreeningQuarantineResolution.resolution == "reject",
            ScreeningQuarantineResolution.reason == current,
        )
        # A prior screening decision with the same text is not evidence for
        # this decision. A later non-reject event does not erase evidence that
        # the current decision or an amendment was already recorded.
        if quarantine.resolved_at is not None:
            recorded_query = recorded_query.where(
                ScreeningQuarantineResolution.created_at >= quarantine.resolved_at
            )
        recorded = await session.scalar(recorded_query.limit(1))
        if recorded is None:
            session.add(
                ScreeningQuarantineResolution(
                    resolution_id=uuid4(),
                    quarantine_id=quarantine_id,
                    resolution="reject",
                    reason=current,
                    actor=quarantine.resolved_by or "unknown",
                    # Strictly before the amendment row, so history order never
                    # rests on random resolution ids.
                    created_at=quarantine.resolved_at or (now - timedelta(seconds=1)),
                )
            )
        session.add(
            ScreeningQuarantineResolution(
                resolution_id=uuid4(),
                quarantine_id=quarantine_id,
                resolution="reject",
                reason=payload.reason,
                actor=x_admin_actor,
                created_at=now,
            )
        )
        quarantine.resolution_reason = payload.reason
        if (attempt.public_reason or "") == current:
            attempt.public_reason = payload.reason
        if (agent.screening_reason or "") == current:
            agent.screening_reason = payload.reason
    logger.info(
        "admin_actor=%s amended reject reason quarantine_id=%s agent_id=%s "
        "attempt_id=%s",
        x_admin_actor,
        quarantine_id,
        agent.agent_id,
        quarantine.attempt_id,
    )
    return _amended(current, idempotent=False)


def _reject_screening_blocked_detail(status: AgentStatus) -> str:
    if status == AgentStatus.QUARANTINED:
        return "submission is quarantined; use resolve_screening_quarantine"
    if status in {
        AgentStatus.EVALUATING,
        AgentStatus.SCORED,
        AgentStatus.LIVE,
        AgentStatus.ATH_PENDING_REVIEW,
    }:
        return "submission is not in screening; use validator-queue or retirement tools"
    if status == AgentStatus.BANNED:
        return "submission is already banned"
    if status == AgentStatus.REJECTED:
        return "submission is already rejected"
    return "submission is not in screening"


@router.post(
    "/screening-submissions/{agent_id}/reject",
    response_model=AdminRejectScreeningResponse,
)
async def reject_screening_submission(
    agent_id: UUID,
    payload: AdminRejectScreeningRequest,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminRejectScreeningResponse:
    """Terminally reject one screening submission so it leaves the pipeline."""
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    now = datetime.now(UTC)
    expired_build_ids: list[UUID] = []
    async with session.begin():
        agent = await session.scalar(
            select(Agent).where(Agent.agent_id == agent_id).with_for_update()
        )
        if agent is None:
            raise HTTPException(status_code=404, detail="agent not found")
        if agent.sha256 != payload.expected_sha256:
            raise HTTPException(status_code=409, detail="artifact identity changed")
        score_count = int(
            await session.scalar(
                select(func.count())
                .select_from(Score)
                .where(Score.agent_id == agent_id)
            )
            or 0
        )
        if score_count != payload.expected_score_count:
            raise HTTPException(status_code=409, detail="score count changed")
        attempt = await session.scalar(
            select(ScreeningAttempt)
            .where(
                ScreeningAttempt.attempt_id == payload.expected_attempt_id,
                ScreeningAttempt.agent_id == agent_id,
            )
            .with_for_update()
        )
        if attempt is None:
            raise HTTPException(status_code=409, detail="screening attempt changed")
        if (
            agent.status == AgentStatus.REJECTED
            and agent.screening_reason_code == _OPERATOR_REJECT_REASON_CODE
        ):
            return AdminRejectScreeningResponse(
                agent_id=agent_id,
                attempt_id=attempt.attempt_id,
                agent_status=agent.status,
                expired_build_ids=[],
                idempotent=True,
            )
        if agent.status not in _REJECTABLE_SCREENING_STATUSES:
            raise HTTPException(
                status_code=409,
                detail=_reject_screening_blocked_detail(agent.status),
            )
        running_attempt = await session.scalar(
            select(ScreeningAttempt)
            .where(
                ScreeningAttempt.agent_id == agent_id,
                ScreeningAttempt.status == "running",
            )
            .with_for_update()
        )
        if (
            running_attempt is not None
            and running_attempt.attempt_id != attempt.attempt_id
        ):
            raise HTTPException(status_code=409, detail="screening attempt is active")
        if attempt.status == "running":
            expired_build_ids = await _stop_inflight_screening_work(
                session,
                attempt_id=attempt.attempt_id,
                error_code=_OPERATOR_REJECT_BUILD_ERROR,
                now=now,
            )
            attempt.status = "rejected"
            attempt.finished_at = now
            attempt.public_reason = payload.reason
            attempt.reason_code = _OPERATOR_REJECT_REASON_CODE
        prior_status = agent.status
        agent.status = AgentStatus.REJECTED
        await _publish_moderation(
            session,
            action_type=ACTION_REJECT,
            agent=agent,
            previous_status=prior_status,
            resulting_status=agent.status,
            recorded_at=now,
        )
        agent.screening_reason = payload.reason
        agent.screening_reason_code = _OPERATOR_REJECT_REASON_CODE
        agent.screening_policy_version = effective_screening_policy_version()
    logger.info(
        "admin_actor=%s rejected screening agent_id=%s attempt_id=%s "
        "builds=%s reason=%s",
        x_admin_actor,
        agent_id,
        attempt.attempt_id,
        expired_build_ids,
        payload.reason,
    )
    return AdminRejectScreeningResponse(
        agent_id=agent_id,
        attempt_id=attempt.attempt_id,
        agent_status=AgentStatus.REJECTED,
        expired_build_ids=expired_build_ids,
        idempotent=False,
    )


async def _screened_image_rebuild_detail(
    session: AsyncSession, *, agent_id: UUID
) -> AdminScreenedImageRebuildDetail:
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    bench_version = await active_bench_version(session)
    score_count = int(
        await session.scalar(
            select(func.count())
            .select_from(Score)
            .where(
                Score.agent_id == agent_id,
                Score.bench_version == bench_version,
            )
        )
        or 0
    )
    screening_attempt_active = (
        await session.scalar(
            select(ScreeningAttempt.attempt_id).where(
                ScreeningAttempt.agent_id == agent_id,
                ScreeningAttempt.status == "running",
            )
        )
        is not None
    )
    validator_ticket_active = (
        await session.scalar(
            select(ValidatorTicket.agent_id).where(
                ValidatorTicket.agent_id == agent_id,
                ValidatorTicket.bench_version == bench_version,
                ValidatorTicket.status == TicketStatus.ISSUED,
            )
        )
        is not None
    )
    blocking_reason: str | None = None
    if bench_version <= 2:
        blocking_reason = "active benchmark does not use screened images"
    elif agent.status != AgentStatus.EVALUATING:
        blocking_reason = "submission is not waiting for validator scores"
    elif score_count != 0:
        blocking_reason = "submission already has an accepted active-version score"
    elif screening_attempt_active:
        blocking_reason = "screening attempt is active"
    elif agent.screening_policy_version < lease_screening_policy_floor(bench_version):
        blocking_reason = "submission is not on the current screening policy"
    elif agent.screened_image_sha256 is None or agent.screened_image_upload_id is None:
        blocking_reason = "submission has no complete screened image to replace"
    return AdminScreenedImageRebuildDetail(
        agent_id=agent.agent_id,
        agent_name=agent.name,
        agent_status=agent.status.value,
        artifact_sha256=agent.sha256,
        bench_version=bench_version,
        score_count=score_count,
        screened_image_sha256=agent.screened_image_sha256,
        screened_image_upload_id=agent.screened_image_upload_id,
        screening_attempt_active=screening_attempt_active,
        validator_ticket_active=validator_ticket_active,
        rebuild_allowed=blocking_reason is None,
        blocking_reason=blocking_reason,
    )


@router.get(
    "/screening-submissions/{agent_id}/rebuild-screened-image",
    response_model=AdminScreenedImageRebuildDetail,
)
async def inspect_screened_image_rebuild(
    agent_id: UUID,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminScreenedImageRebuildDetail:
    """Return exact guards for a build-only screened-image repair."""
    return await _screened_image_rebuild_detail(session, agent_id=agent_id)


@router.post(
    "/screening-submissions/{agent_id}/rebuild-screened-image",
    response_model=AdminScreenedImageRebuildResponse,
)
async def rebuild_screened_image(
    agent_id: UUID,
    payload: AdminScreenedImageRebuildRequest,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminScreenedImageRebuildResponse:
    """Rebuild only an accepted submission's stale image transport.

    Clearing the atomic image identity makes the existing screening queue claim
    this current-policy EVALUATING submission in its fail-closed ``build_only``
    mode. Source review and the accepted screening verdict are preserved.
    """
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    now = datetime.now(UTC)
    async with session.begin():
        agent = await session.scalar(
            select(Agent).where(Agent.agent_id == agent_id).with_for_update()
        )
        if agent is None:
            raise HTTPException(status_code=404, detail="agent not found")
        detail = await _screened_image_rebuild_detail(session, agent_id=agent_id)
        if not detail.rebuild_allowed:
            raise HTTPException(status_code=409, detail=detail.blocking_reason)
        if agent.sha256 != payload.expected_sha256:
            raise HTTPException(status_code=409, detail="artifact identity changed")
        if detail.bench_version != payload.expected_bench_version:
            raise HTTPException(status_code=409, detail="active benchmark changed")
        if detail.score_count != payload.expected_score_count:
            raise HTTPException(status_code=409, detail="score count changed")
        if agent.screened_image_sha256 != payload.expected_image_sha256:
            raise HTTPException(status_code=409, detail="screened image changed")
        if agent.screened_image_upload_id != payload.expected_image_upload_id:
            raise HTTPException(status_code=409, detail="screened image upload changed")

        tickets = list(
            await session.scalars(
                select(ValidatorTicket)
                .where(
                    ValidatorTicket.agent_id == agent_id,
                    ValidatorTicket.bench_version == detail.bench_version,
                    ValidatorTicket.status != TicketStatus.SCORED,
                )
                .with_for_update()
            )
        )
        for ticket in tickets:
            ticket.status = TicketStatus.EXPIRED
            ticket.deadline = now
            ticket.retry_after = now
            ticket.manual_retry_grants += max(
                1, ticket.attempt_count - ticket_attempt_cap(ticket) + 1
            )

        old_image_sha256 = agent.screened_image_sha256
        old_upload_id = agent.screened_image_upload_id
        agent.screened_image_sha256 = None
        agent.screened_image_size_bytes = None
        agent.screened_image_id = None
        agent.screened_image_ref = None
        agent.screened_image_upload_id = None
        agent.screened_image_verified_at = None
        agent.screening_reason = "Operator requested screened image rebuild"
        agent.screening_reason_code = None
        await _publish_moderation(
            session,
            action_type=ACTION_PROVENANCE_REVOCATION,
            agent=agent,
            previous_status=agent.status,
            resulting_status=agent.status,
            recorded_at=now,
            screened_image_sha256=old_image_sha256,
        )
        await append_audit_entry(
            session,
            agent_id=agent_id,
            validator_hotkey=None,
            event=screened_image_rebuild_event(detail.bench_version),
            payload={
                "bench_version": detail.bench_version,
                "prior_image_sha256": old_image_sha256,
                "prior_image_upload_id": str(old_upload_id),
            },
            recorded_at=now,
        )

    logger.warning(
        "admin_actor=%s requested screened-image rebuild agent_id=%s "
        "bench_version=%s expired_tickets=%s reason=%s",
        x_admin_actor,
        agent_id,
        detail.bench_version,
        len(tickets),
        payload.reason,
    )
    return AdminScreenedImageRebuildResponse(
        agent_id=agent_id,
        agent_status=AgentStatus.EVALUATING.value,
        bench_version=detail.bench_version,
        expired_ticket_count=len(tickets),
    )


@router.post(
    "/screening-submissions/{agent_id}/refresh-benchmark-contract",
    response_model=AdminBenchmarkContractRefreshResponse,
)
async def refresh_benchmark_contract(
    agent_id: UUID,
    payload: AdminBenchmarkContractRefreshRequest,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminBenchmarkContractRefreshResponse:
    """Rebuild one stale v3+ dataset and screened image before ticketing again.

    This is an operator-only recovery path for a dataset-generator/scorer drift.
    It preserves submission and score history, but only permits the repair when
    the active benchmark has exactly the expected number of accepted scores.
    """
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")

    now = datetime.now(UTC)
    async with session.begin():
        agent = await session.scalar(
            select(Agent).where(Agent.agent_id == agent_id).with_for_update()
        )
        if agent is None:
            raise HTTPException(status_code=404, detail="agent not found")
        if agent.sha256 != payload.expected_sha256:
            raise HTTPException(status_code=409, detail="artifact identity changed")

        bench_version = await active_bench_version(session)
        if bench_version != payload.expected_bench_version:
            raise HTTPException(status_code=409, detail="active benchmark changed")
        dataset = await session.get(BenchmarkDataset, (agent_id, bench_version))
        if dataset is None:
            raise HTTPException(status_code=409, detail="benchmark dataset is missing")
        if dataset.sha256 != payload.expected_dataset_sha256:
            raise HTTPException(status_code=409, detail="benchmark dataset changed")

        score_count = int(
            await session.scalar(
                select(func.count())
                .select_from(Score)
                .where(
                    Score.agent_id == agent_id,
                    Score.bench_version == bench_version,
                )
            )
            or 0
        )
        if score_count != payload.expected_score_count:
            raise HTTPException(status_code=409, detail="score count changed")
        if score_count != 0:
            raise HTTPException(
                status_code=409,
                detail="benchmark contract refresh requires zero accepted scores",
            )

        running_attempt = await session.scalar(
            select(ScreeningAttempt.attempt_id).where(
                ScreeningAttempt.agent_id == agent_id,
                ScreeningAttempt.status == "running",
            )
        )
        if running_attempt is not None:
            raise HTTPException(status_code=409, detail="screening attempt is active")

        tickets = list(
            await session.scalars(
                select(ValidatorTicket)
                .where(
                    ValidatorTicket.agent_id == agent_id,
                    ValidatorTicket.bench_version == bench_version,
                    ValidatorTicket.status != TicketStatus.SCORED,
                )
                .with_for_update()
            )
        )
        for ticket in tickets:
            ticket.status = TicketStatus.EXPIRED
            ticket.deadline = now
            ticket.retry_after = now
            # The replacement dataset is a new contract even though its public
            # benchmark version is unchanged. Grant one clean lease without
            # erasing the historical attempt counter.
            ticket.manual_retry_grants += max(
                1, ticket.attempt_count - ticket_attempt_cap(ticket) + 1
            )

        await append_audit_entry(
            session,
            agent_id=agent_id,
            validator_hotkey=None,
            event=benchmark_contract_refresh_event(bench_version),
            payload={"bench_version": bench_version},
            recorded_at=now,
        )

        await session.execute(
            delete(BenchmarkDataset).where(
                BenchmarkDataset.agent_id == agent_id,
                BenchmarkDataset.bench_version == bench_version,
            )
        )
        agent.screened_image_sha256 = None
        agent.screened_image_size_bytes = None
        agent.screened_image_id = None
        agent.screened_image_ref = None
        agent.screened_image_upload_id = None
        agent.screened_image_verified_at = None
        agent.status = AgentStatus.SCREENING_FAILED
        agent.screening_reason = "Operator requested benchmark contract rebuild"
        agent.screening_reason_code = None
        latest_attempt_id = await session.scalar(
            select(ScreeningAttempt.attempt_id)
            .where(ScreeningAttempt.agent_id == agent_id)
            .order_by(
                ScreeningAttempt.started_at.desc(),
                ScreeningAttempt.attempt_id.desc(),
            )
            .limit(1)
        )
        if latest_attempt_id is None:
            raise HTTPException(status_code=409, detail="screening attempt is missing")
        await _authorize_screening_retry(
            session,
            agent=agent,
            attempt_id=latest_attempt_id,
            expected_score_count=score_count,
            reason=payload.reason,
            actor=x_admin_actor,
            now=now,
        )

    logger.warning(
        "admin_actor=%s refreshed benchmark contract agent_id=%s "
        "bench_version=%s expired_tickets=%s reason=%s",
        x_admin_actor,
        agent_id,
        bench_version,
        len(tickets),
        payload.reason,
    )
    return AdminBenchmarkContractRefreshResponse(
        agent_id=agent_id,
        agent_status=AgentStatus.SCREENING_FAILED,
        bench_version=bench_version,
        expired_ticket_count=len(tickets),
    )


@router.get(
    "/screening-submissions/{agent_id}/refresh-benchmark-contract",
    response_model=AdminBenchmarkContractRefreshDetail,
)
async def inspect_benchmark_contract_refresh(
    agent_id: UUID,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminBenchmarkContractRefreshDetail:
    """Return the exact guarded inputs Backroom must confirm before repair."""
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")

    bench_version = await active_bench_version(session)
    dataset = await session.get(BenchmarkDataset, (agent_id, bench_version))
    score_count = int(
        await session.scalar(
            select(func.count())
            .select_from(Score)
            .where(
                Score.agent_id == agent_id,
                Score.bench_version == bench_version,
            )
        )
        or 0
    )
    screening_attempt_active = (
        await session.scalar(
            select(ScreeningAttempt.attempt_id).where(
                ScreeningAttempt.agent_id == agent_id,
                ScreeningAttempt.status == "running",
            )
        )
        is not None
    )
    blocking_reason: str | None = None
    if bench_version <= 2:
        blocking_reason = "active benchmark does not support contract refresh"
    elif dataset is None:
        blocking_reason = "benchmark dataset is missing"
    elif score_count != 0:
        blocking_reason = "submission already has an accepted active-version score"
    elif screening_attempt_active:
        blocking_reason = "screening attempt is active"

    return AdminBenchmarkContractRefreshDetail(
        agent_id=agent_id,
        agent_name=agent.name,
        agent_status=agent.status,
        artifact_sha256=agent.sha256,
        bench_version=bench_version,
        dataset_sha256=dataset.sha256 if dataset is not None else None,
        score_count=score_count,
        screening_attempt_active=screening_attempt_active,
        refresh_allowed=blocking_reason is None,
        blocking_reason=blocking_reason,
    )


async def _benchmark_contract_migration_state(
    session: AsyncSession, *, agent_id: UUID
) -> tuple[
    Agent,
    BenchmarkRollout | None,
    BenchmarkDataset | None,
    BenchmarkDataset | None,
    int,
    int,
    bool,
    bool,
]:
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    rollout = await open_rollout(session)
    target_version = rollout.desired_version if rollout is not None else None
    source = await session.get(BenchmarkDataset, (agent_id, 2))
    target = (
        await session.get(BenchmarkDataset, (agent_id, target_version))
        if target_version is not None
        else None
    )
    source_scores = int(
        await session.scalar(
            select(func.count())
            .select_from(Score)
            .where(Score.agent_id == agent_id, Score.bench_version == 2)
        )
        or 0
    )
    target_scores = int(
        await session.scalar(
            select(func.count())
            .select_from(Score)
            .where(
                Score.agent_id == agent_id,
                Score.bench_version == (target_version or -1),
            )
        )
        or 0
    )
    screening_active = (
        await session.scalar(
            select(ScreeningAttempt.attempt_id).where(
                ScreeningAttempt.agent_id == agent_id,
                ScreeningAttempt.status == "running",
            )
        )
        is not None
    )
    validator_active = (
        await session.scalar(
            select(ValidatorHeartbeat.validator_hotkey).where(
                ValidatorHeartbeat.active_agent_id == agent_id,
                ValidatorHeartbeat.state == "running_benchmark",
                ValidatorHeartbeat.seen_at >= datetime.now(UTC) - timedelta(minutes=5),
            )
        )
        is not None
    )
    return (
        agent,
        rollout,
        source,
        target,
        source_scores,
        target_scores,
        screening_active,
        validator_active,
    )


async def _benchmark_qualification_state(
    session: AsyncSession,
    *,
    agent_id: UUID,
    generator_run_size: str | None,
    for_update: bool = False,
) -> tuple[
    AdminBenchmarkQualificationDetail,
    PendingQualification | None,
]:
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    rollout = await open_rollout(session)
    source_version = rollout.from_version if rollout is not None else None
    target_version = rollout.desired_version if rollout is not None else None
    total_scores = int(
        await session.scalar(
            select(func.count()).select_from(Score).where(Score.agent_id == agent_id)
        )
        or 0
    )
    source_scores = (
        int(
            await session.scalar(
                select(func.count())
                .select_from(Score)
                .where(
                    Score.agent_id == agent_id,
                    Score.bench_version == source_version,
                )
            )
            or 0
        )
        if source_version is not None
        else 0
    )
    target_scores = (
        int(
            await session.scalar(
                select(func.count())
                .select_from(Score)
                .where(
                    Score.agent_id == agent_id,
                    Score.bench_version == target_version,
                )
            )
            or 0
        )
        if target_version is not None
        else 0
    )
    screening_active = (
        await session.scalar(
            select(ScreeningAttempt.attempt_id).where(
                ScreeningAttempt.agent_id == agent_id,
                ScreeningAttempt.status == "running",
            )
        )
        is not None
    )
    now = datetime.now(UTC)
    issued_ticket_statement = select(ValidatorTicket.agent_id).where(
        ValidatorTicket.agent_id == agent_id,
        ValidatorTicket.status == TicketStatus.ISSUED,
        ValidatorTicket.deadline > now,
    )
    if for_update:
        issued_ticket_statement = issued_ticket_statement.with_for_update()
    issued_ticket_active = (
        await session.scalar(issued_ticket_statement.limit(1)) is not None
    )
    heartbeat_active = (
        await session.scalar(
            select(ValidatorHeartbeat.validator_hotkey).where(
                ValidatorHeartbeat.active_agent_id == agent_id,
                ValidatorHeartbeat.state == "running_benchmark",
                ValidatorHeartbeat.seen_at >= now - timedelta(minutes=5),
            )
        )
        is not None
    )
    validator_active = issued_ticket_active or heartbeat_active
    top_five = (
        # The rollout's own frozen target, not the live policy: this answers
        # "would quarantining this agent disturb the open rollout's cohort?",
        # and that cohort is the size the rollout froze at start.
        await historical_rescore_cohort(
            session,
            source_version=rollout.from_version,
            limit=rollout.rescore_cohort_target,
        )
        if rollout is not None
        else []
    )
    top_member = next(
        (member for member in top_five if member.agent_id == agent_id), None
    )
    member = (
        await session.get(BenchmarkRolloutMember, (rollout.rollout_id, agent_id))
        if rollout is not None
        else None
    )
    target_dataset = (
        await session.get(BenchmarkDataset, (agent_id, target_version))
        if target_version is not None
        else None
    )
    candidate = None
    candidate_reason = None
    if rollout is not None and top_member is not None:
        candidate, candidate_reason = await qualification_candidate(
            session,
            source_bench_version=rollout.from_version,
            target_bench_version=rollout.desired_version,
            member=top_member,
            generator_run_size=generator_run_size,
        )
    blocking_reason: str | None = None
    if rollout is None:
        blocking_reason = "an open benchmark rollout is required"
    elif agent.status not in (AgentStatus.SCORED, AgentStatus.LIVE):
        blocking_reason = "submission must be scored or live"
    elif top_member is None:
        blocking_reason = "submission is not in the inherited top-ten cohort"
    elif member is not None:
        blocking_reason = "submission is already a rollout member"
    elif screening_active:
        blocking_reason = "screening attempt is active"
    elif validator_active:
        blocking_reason = "validator benchmark is active"
    elif candidate is None:
        blocking_reason = candidate_reason or "dataset input is unavailable"
    detail = AdminBenchmarkQualificationDetail(
        agent_id=agent_id,
        agent_name=agent.name,
        agent_status=agent.status,
        artifact_sha256=agent.sha256,
        rollout_id=rollout.rollout_id if rollout is not None else None,
        source_bench_version=source_version,
        target_bench_version=target_version,
        currently_top_five=top_member is not None,
        rollout_member=member is not None,
        target_dataset_sha256=(
            target_dataset.sha256 if target_dataset is not None else None
        ),
        total_score_count=total_scores,
        source_score_count=source_scores,
        target_score_count=target_scores,
        screening_attempt_active=screening_active,
        validator_run_active=validator_active,
        qualification_allowed=blocking_reason is None,
        blocking_reason=blocking_reason,
    )
    return detail, candidate


@router.get(
    "/screening-submissions/{agent_id}/qualify-benchmark-rollout",
    response_model=AdminBenchmarkQualificationDetail,
)
async def inspect_benchmark_qualification(
    agent_id: UUID,
    _admin: AdminDep,
    session: SessionDep,
    generator: GeneratorDep,
) -> AdminBenchmarkQualificationDetail:
    """Inspect the guarded scored/live rolling-qualification inputs."""
    detail, _candidate = await _benchmark_qualification_state(
        session,
        agent_id=agent_id,
        generator_run_size=generator.run_size,
    )
    return detail


@router.post(
    "/screening-submissions/{agent_id}/qualify-benchmark-rollout",
    response_model=AdminBenchmarkQualificationResponse,
)
async def qualify_benchmark_rollout(
    agent_id: UUID,
    payload: AdminBenchmarkQualificationRequest,
    _admin: AdminDep,
    session: SessionDep,
    generator: GeneratorDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
    request: Request = None,  # type: ignore[assignment]
) -> AdminBenchmarkQualificationResponse:
    """Append a guarded cohort member without touching its accepted scores."""
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")

    detail, candidate = await _benchmark_qualification_state(
        session,
        agent_id=agent_id,
        generator_run_size=generator.run_size,
    )
    if detail.rollout_id != payload.expected_rollout_id:
        raise HTTPException(status_code=409, detail="open benchmark rollout changed")
    if detail.artifact_sha256 != payload.expected_sha256:
        raise HTTPException(status_code=409, detail="artifact identity changed")
    if (
        detail.total_score_count != payload.expected_total_score_count
        or detail.source_score_count != payload.expected_source_score_count
        or detail.target_score_count != payload.expected_target_score_count
    ):
        raise HTTPException(status_code=409, detail="score count changed")
    if not detail.qualification_allowed or candidate is None:
        raise HTTPException(
            status_code=409,
            detail=detail.blocking_reason or "qualification is not allowed",
        )
    await session.rollback()
    target_version = detail.target_bench_version
    assert target_version is not None
    target_sha256 = candidate.existing_sha256 or await generator.generate(
        candidate.seed, bench_version=target_version
    )

    async with session.begin():
        locked_agent = await session.scalar(
            select(Agent).where(Agent.agent_id == agent_id).with_for_update()
        )
        if locked_agent is None:
            raise HTTPException(status_code=404, detail="agent not found")
        locked_rollout = await open_rollout(session, for_update=True)
        if (
            locked_rollout is None
            or locked_rollout.rollout_id != payload.expected_rollout_id
        ):
            raise HTTPException(
                status_code=409, detail="open benchmark rollout changed"
            )
        current, current_candidate = await _benchmark_qualification_state(
            session,
            agent_id=agent_id,
            generator_run_size=generator.run_size,
            for_update=True,
        )
        if current.artifact_sha256 != payload.expected_sha256:
            raise HTTPException(status_code=409, detail="artifact identity changed")
        if (
            current.total_score_count != payload.expected_total_score_count
            or current.source_score_count != payload.expected_source_score_count
            or current.target_score_count != payload.expected_target_score_count
        ):
            raise HTTPException(status_code=409, detail="score count changed")
        if not current.qualification_allowed or current_candidate is None:
            raise HTTPException(
                status_code=409,
                detail=current.blocking_reason or "qualification is not allowed",
            )
        if current_candidate != candidate:
            raise HTTPException(status_code=409, detail="dataset input changed")
        appended = await append_rollout_member(
            session,
            rollout=locked_rollout,
            member=current_candidate.member,
            dataset=RolloutDatasetPin(
                seed=current_candidate.seed,
                sha256=target_sha256,
                run_size=current_candidate.run_size,
                seed_block=current_candidate.seed_block,
                seed_block_hash=current_candidate.seed_block_hash,
            ),
            now=datetime.now(UTC),
            audit_context={
                "origin": "manual",
                "actor": x_admin_actor,
                "reason": payload.reason,
                "seed_source": current_candidate.seed_source,
            },
        )
        if not appended:
            raise HTTPException(status_code=409, detail="qualification changed")
        activation_now = datetime.now(UTC)
        await maybe_activate_rollout(
            session,
            locked_rollout,
            now=activation_now,
            inference_requirements=inference_activation_requirements(
                (
                    request.app.state.config.inference_proxy
                    if request is not None
                    else None
                ),
                bench_version=locked_rollout.desired_version,
            ),
        )
        screening_queued = (
            locked_agent.screening_policy_version
            < benchmark_contract(target_version).minimum_screening_policy_version
            or locked_agent.screened_image_sha256 is None
            or locked_agent.screened_image_size_bytes is None
            or locked_agent.screened_image_id is None
            or locked_agent.screened_image_ref is None
            or locked_agent.screened_image_upload_id is None
            or locked_agent.screened_image_verified_at is None
        )

    logger.warning(
        "admin_actor=%s qualified rolling contender agent_id=%s rollout_id=%s "
        "target_version=%s screening_queued=%s reason=%s",
        x_admin_actor,
        agent_id,
        payload.expected_rollout_id,
        target_version,
        screening_queued,
        payload.reason,
    )
    return AdminBenchmarkQualificationResponse(
        agent_id=agent_id,
        agent_status=locked_agent.status,
        rollout_id=payload.expected_rollout_id,
        target_bench_version=target_version,
        target_dataset_sha256=target_sha256,
        screening_queued=screening_queued,
    )


@router.get(
    "/screening-submissions/{agent_id}/migrate-benchmark-contract",
    response_model=AdminBenchmarkContractMigrationDetail,
)
async def inspect_benchmark_contract_migration(
    agent_id: UUID,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminBenchmarkContractMigrationDetail:
    """Inspect the guarded zero-score v2-to-v3 migration inputs."""
    (
        agent,
        rollout,
        source,
        target,
        source_scores,
        target_scores,
        screening_active,
        validator_active,
    ) = await _benchmark_contract_migration_state(session, agent_id=agent_id)
    blocking_reason: str | None = None
    if rollout is None or rollout.from_version != 2 or rollout.desired_version != 3:
        blocking_reason = "an open v2-to-v3 rollout is required"
    elif source is None:
        blocking_reason = "source v2 dataset is missing"
    elif target is not None:
        blocking_reason = "target v3 dataset already exists"
    elif source_scores != 0 or target_scores != 0:
        blocking_reason = "migration requires zero accepted v2 and v3 scores"
    elif screening_active:
        blocking_reason = "screening attempt is active"
    elif validator_active:
        blocking_reason = "validator benchmark is active"
    return AdminBenchmarkContractMigrationDetail(
        agent_id=agent_id,
        agent_name=agent.name,
        agent_status=agent.status,
        artifact_sha256=agent.sha256,
        source_bench_version=2,
        target_bench_version=rollout.desired_version if rollout is not None else None,
        source_dataset_sha256=source.sha256 if source is not None else None,
        target_dataset_sha256=target.sha256 if target is not None else None,
        source_score_count=source_scores,
        target_score_count=target_scores,
        screening_attempt_active=screening_active,
        validator_run_active=validator_active,
        migration_allowed=blocking_reason is None,
        blocking_reason=blocking_reason,
    )


@router.post(
    "/screening-submissions/{agent_id}/migrate-benchmark-contract",
    response_model=AdminBenchmarkContractMigrationResponse,
)
async def migrate_benchmark_contract(
    agent_id: UUID,
    payload: AdminBenchmarkContractMigrationRequest,
    _admin: AdminDep,
    session: SessionDep,
    generator: GeneratorDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminBenchmarkContractMigrationResponse:
    """Preserve a zero-score v2 submission while rebuilding it for v3."""
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")

    async with session.begin():
        state = await _benchmark_contract_migration_state(session, agent_id=agent_id)
        (
            agent,
            rollout,
            source,
            target,
            source_scores,
            target_scores,
            screening_active,
            validator_active,
        ) = state
        if rollout is None or rollout.from_version != 2 or rollout.desired_version != 3:
            raise HTTPException(status_code=409, detail="open v2-to-v3 rollout changed")
        if source is None:
            raise HTTPException(status_code=409, detail="source v2 dataset is missing")
        if source.sha256 != payload.expected_source_dataset_sha256:
            raise HTTPException(status_code=409, detail="source v2 dataset changed")
        if agent.sha256 != payload.expected_sha256:
            raise HTTPException(status_code=409, detail="artifact identity changed")
        if target is not None:
            raise HTTPException(
                status_code=409, detail="target v3 dataset already exists"
            )
        if source_scores != 0 or target_scores != 0:
            raise HTTPException(status_code=409, detail="score count changed")
        if screening_active:
            raise HTTPException(status_code=409, detail="screening attempt is active")
        if validator_active:
            raise HTTPException(status_code=409, detail="validator benchmark is active")
        source_pin = (
            source.seed,
            source.run_size,
            source.seed_block,
            source.seed_block_hash,
        )

    target_sha256 = await generator.generate(source_pin[0], bench_version=3)
    now = datetime.now(UTC)
    async with session.begin():
        # Fresh name: `agent` above is the (non-Optional) pre-check read; this is
        # the locked re-read that the mutation below must go through.
        locked_agent = await session.scalar(
            select(Agent).where(Agent.agent_id == agent_id).with_for_update()
        )
        if locked_agent is None:
            raise HTTPException(status_code=404, detail="agent not found")
        if locked_agent.sha256 != payload.expected_sha256:
            raise HTTPException(status_code=409, detail="artifact identity changed")
        rollout = await open_rollout(session, for_update=True)
        if rollout is None or rollout.from_version != 2 or rollout.desired_version != 3:
            raise HTTPException(status_code=409, detail="open v2-to-v3 rollout changed")
        source = await session.get(
            BenchmarkDataset, (agent_id, 2), with_for_update=True
        )
        if source is None or source.sha256 != payload.expected_source_dataset_sha256:
            raise HTTPException(status_code=409, detail="source v2 dataset changed")
        if source_pin != (
            source.seed,
            source.run_size,
            source.seed_block,
            source.seed_block_hash,
        ):
            raise HTTPException(status_code=409, detail="source v2 dataset changed")
        if await session.get(BenchmarkDataset, (agent_id, 3)) is not None:
            raise HTTPException(
                status_code=409, detail="target v3 dataset already exists"
            )
        score_count = int(
            await session.scalar(
                select(func.count())
                .select_from(Score)
                .where(Score.agent_id == agent_id, Score.bench_version.in_((2, 3)))
            )
            or 0
        )
        if score_count != 0:
            raise HTTPException(status_code=409, detail="score count changed")
        if (
            await session.scalar(
                select(ScreeningAttempt.attempt_id).where(
                    ScreeningAttempt.agent_id == agent_id,
                    ScreeningAttempt.status == "running",
                )
            )
            is not None
        ):
            raise HTTPException(status_code=409, detail="screening attempt is active")
        if (
            await session.scalar(
                select(ValidatorHeartbeat.validator_hotkey).where(
                    ValidatorHeartbeat.active_agent_id == agent_id,
                    ValidatorHeartbeat.state == "running_benchmark",
                    ValidatorHeartbeat.seen_at >= now - timedelta(minutes=5),
                )
            )
            is not None
        ):
            raise HTTPException(status_code=409, detail="validator benchmark is active")

        tickets = list(
            await session.scalars(
                select(ValidatorTicket)
                .where(
                    ValidatorTicket.agent_id == agent_id,
                    ValidatorTicket.bench_version.in_((2, 3)),
                    ValidatorTicket.status != TicketStatus.SCORED,
                )
                .with_for_update()
            )
        )
        for ticket in tickets:
            ticket.status = TicketStatus.EXPIRED
            ticket.deadline = now
            ticket.retry_after = now
        session.add(
            BenchmarkDataset(
                agent_id=agent_id,
                bench_version=3,
                seed=source.seed,
                sha256=target_sha256,
                run_size=source.run_size,
                seed_block=source.seed_block,
                seed_block_hash=source.seed_block_hash,
                created_at=now,
            )
        )
        locked_agent.screened_image_sha256 = None
        locked_agent.screened_image_size_bytes = None
        locked_agent.screened_image_id = None
        locked_agent.screened_image_ref = None
        locked_agent.screened_image_upload_id = None
        locked_agent.screened_image_verified_at = None
        locked_agent.status = AgentStatus.SCREENING_FAILED
        locked_agent.screening_reason = (
            "Operator migrated zero-score benchmark contract from v2 to v3"
        )
        locked_agent.screening_reason_code = None
        latest_attempt_id = await session.scalar(
            select(ScreeningAttempt.attempt_id)
            .where(ScreeningAttempt.agent_id == agent_id)
            .order_by(
                ScreeningAttempt.started_at.desc(),
                ScreeningAttempt.attempt_id.desc(),
            )
            .limit(1)
        )
        if latest_attempt_id is None:
            raise HTTPException(status_code=409, detail="screening attempt is missing")
        await _authorize_screening_retry(
            session,
            agent=locked_agent,
            attempt_id=latest_attempt_id,
            expected_score_count=score_count,
            reason=payload.reason,
            actor=x_admin_actor,
            now=now,
        )

    logger.warning(
        "admin_actor=%s migrated zero-score benchmark contract agent_id=%s "
        "source_version=2 target_version=3 expired_tickets=%s reason=%s",
        x_admin_actor,
        agent_id,
        len(tickets),
        payload.reason,
    )
    return AdminBenchmarkContractMigrationResponse(
        agent_id=agent_id,
        agent_status=AgentStatus.SCREENING_FAILED,
        source_bench_version=2,
        target_bench_version=3,
        target_dataset_sha256=target_sha256,
        expired_ticket_count=len(tickets),
    )


@router.get(
    "/screening-submissions/{agent_id}/artifact",
    response_model=ArtifactResponse,
)
async def get_screening_artifact(
    agent_id: UUID,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    storage: StorageDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> ArtifactResponse:
    """Issue an audited five-minute artifact URL to an authenticated operator."""
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    expires_in = 300
    url = await storage.presigned_get_url(
        key=f"{agent_id}/agent.tar.gz", expires_in=expires_in
    )
    logger.info(
        "admin_actor=%s issued screening artifact url for agent_id=%s",
        x_admin_actor,
        agent_id,
    )
    # X-Admin-Actor is unauthenticated free text behind a shared bearer token,
    # so this attributes to a claimed operator, not a proven one. Recorded as
    # the best identity the route has; the peer address corroborates it.
    await record_artifact_fetch(
        session,
        agent_id=agent_id,
        endpoint=ENDPOINT_ADMIN_SCREENING_ARTIFACT,
        requester_kind="admin",
        requester_id=x_admin_actor,
        artifact_sha256=agent.sha256,
        source_ip=client_ip(request),
        detail=request_detail(request),
    )
    return ArtifactResponse(
        agent_id=agent_id,
        sha256=agent.sha256,
        download_url=url,
        expires_at=datetime.now(UTC) + timedelta(seconds=expires_in),
    )


@router.get(
    "/screening-submissions/{agent_id}/artifact-bytes",
    response_model=AdminArchiveChunk,
)
async def download_screening_artifact(
    agent_id: UUID,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    storage: StorageDep,
    offset: Annotated[int, Query(ge=0)] = 0,
    max_bytes: Annotated[
        int, Query(ge=1, le=MAX_ARCHIVE_CHUNK_BYTES)
    ] = DEFAULT_ARCHIVE_CHUNK_BYTES,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminArchiveChunk:
    """Audited, digest-verified bytes of one agent's stored tarball.

    Any status. Unlike the presigned URL, the bytes come back through the
    operator connection itself, so a client without object-store egress can
    still save and audit the exact artifact. Every chunk is cut from the whole
    stored tarball after it matched ``Agent.sha256`` (verified on first read
    and held briefly in a bounded cache keyed on that digest), and every chunk
    leaves one audit row.
    """
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    # Paging reuses the bytes verified on the first chunk instead of
    # re-reading the whole object from storage for every range.
    tar_bytes = VERIFIED_TARBALLS.get(str(agent_id), agent.sha256)
    if tar_bytes is None:
        try:
            fetched = await storage.get_object(
                key=f"{agent_id}/agent.tar.gz", max_bytes=MAX_TARBALL_BYTES
            )
        except ObjectNotFoundError as error:
            # Not a subclass of ObjectDownloadFailedError: a bounded read of a
            # missing key raises it directly.
            raise HTTPException(
                status_code=404, detail="artifact is missing from storage"
            ) from error
        except ObjectDownloadFailedError as error:
            raise HTTPException(
                status_code=502, detail="artifact is unavailable in storage"
            ) from error
        await asyncio.to_thread(verify_archive, fetched, expected_sha256=agent.sha256)
        VERIFIED_TARBALLS.put(str(agent_id), agent.sha256, fetched)
        tar_bytes = fetched
    chunk = await asyncio.to_thread(
        cut_chunk, tar_bytes, offset=offset, max_bytes=max_bytes
    )
    await record_artifact_fetch(
        session,
        agent_id=agent_id,
        endpoint=ENDPOINT_ADMIN_SCREENING_ARTIFACT_DOWNLOAD,
        requester_kind="admin",
        requester_id=x_admin_actor,
        artifact_sha256=agent.sha256,
        source_ip=client_ip(request),
        detail=request_detail(
            request,
            offset=chunk.offset,
            chunk_bytes=chunk.chunk_bytes,
            size_bytes=chunk.size_bytes,
        ),
    )
    return AdminArchiveChunk(
        kind="agent_tarball",
        submission_id=agent_id,
        miner_hotkey=agent.miner_hotkey,
        status=agent.status.value,
        filename=f"ditto-agent-{agent_id}.tar.gz",
        sha256=agent.sha256,
        size_bytes=chunk.size_bytes,
        offset=chunk.offset,
        chunk_bytes=chunk.chunk_bytes,
        chunk_sha256=chunk.chunk_sha256,
        data_base64=chunk.data_base64,
        next_offset=chunk.next_offset,
    )


async def _load_inspector(
    agent_id: UUID, session: AsyncSession, storage: S3StorageClient
) -> tuple[Agent, TarSourceInspector]:
    """Fetch the stored tarball, verify its digest, and open a bounded reader."""
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    try:
        tar_bytes = await storage.get_object(
            key=f"{agent_id}/agent.tar.gz", max_bytes=MAX_TARBALL_BYTES
        )
    except ObjectDownloadFailedError as error:
        raise HTTPException(
            status_code=502, detail="artifact is unavailable in storage"
        ) from error

    def _verify_and_open() -> TarSourceInspector:
        # Digest verification and archive characterization are CPU-bound over
        # attacker-supplied bytes; keep them off the event loop.
        if hashlib.sha256(tar_bytes).hexdigest() != agent.sha256:
            raise HTTPException(
                status_code=502, detail="stored artifact does not match its digest"
            )
        return TarSourceInspector(tar_bytes)

    try:
        return agent, await asyncio.to_thread(_verify_and_open)
    except SourceInspectError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get(
    "/screening-submissions/{agent_id}/source-files",
    response_model=AdminSourceListing,
)
async def list_screening_source_files(
    agent_id: UUID,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    storage: StorageDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminSourceListing:
    """Audited, bounded file inventory of one submission tarball."""
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    agent, inspector = await _load_inspector(agent_id, session, storage)
    logger.info(
        "admin_actor=%s listed screening source for agent_id=%s",
        x_admin_actor,
        agent_id,
    )
    await record_artifact_fetch(
        session,
        agent_id=agent_id,
        endpoint=ENDPOINT_ADMIN_SOURCE_FILES,
        requester_kind="admin",
        requester_id=x_admin_actor,
        artifact_sha256=agent.sha256,
        source_ip=client_ip(request),
        detail=request_detail(request),
    )
    listing = await asyncio.to_thread(inspector.listing)
    return AdminSourceListing(
        agent_id=agent_id,
        artifact_sha256=agent.sha256,
        **listing,  # type: ignore[arg-type]
    )


@router.get(
    "/screening-submissions/{agent_id}/source-file",
    response_model=AdminSourceExcerpt,
)
async def read_screening_source_file(
    agent_id: UUID,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    storage: StorageDep,
    path: Annotated[str, Query(min_length=1, max_length=240)],
    start_line: Annotated[int, Query(ge=1)] = 1,
    end_line: Annotated[int, Query(ge=1)] = MAX_READ_LINES,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminSourceExcerpt:
    """Audited, bounded line excerpt from one submission source file.

    Pairs with the source-review finding's ``path:line`` evidence so the
    operator can see exactly the flagged code without a full download.
    """
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    agent, inspector = await _load_inspector(agent_id, session, storage)
    try:
        excerpt = await asyncio.to_thread(inspector.read, path, start_line, end_line)
    except SourceInspectError as error:
        status = 404 if error.code == "file-not-found" else 422
        raise HTTPException(status_code=status, detail=str(error)) from error
    logger.info(
        "admin_actor=%s read screening source agent_id=%s path=%s lines=%s-%s",
        x_admin_actor,
        agent_id,
        path,
        excerpt["start_line"],
        excerpt["end_line"],
    )
    await record_artifact_fetch(
        session,
        agent_id=agent_id,
        endpoint=ENDPOINT_ADMIN_SOURCE_FILE,
        requester_kind="admin",
        requester_id=x_admin_actor,
        artifact_sha256=agent.sha256,
        source_ip=client_ip(request),
        detail=request_detail(
            request,
            path=path,
            start_line=excerpt["start_line"],
            end_line=excerpt["end_line"],
        ),
    )
    return AdminSourceExcerpt(agent_id=agent_id, **excerpt)  # type: ignore[arg-type]


@router.get(
    "/screening-submissions/{agent_id}/source-search",
    response_model=AdminSourceSearchResult,
)
async def search_screening_source(
    agent_id: UUID,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    storage: StorageDep,
    pattern: Annotated[str, Query(min_length=1, max_length=MAX_SEARCH_PATTERN_CHARS)],
    mode: Literal["regex", "literal"] = "regex",
    ignore_case: bool = False,
    path_glob: Annotated[str | None, Query(max_length=240)] = None,
    context: Annotated[int, Query(ge=0, le=MAX_SEARCH_CONTEXT)] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_SEARCH_MATCHES)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminSourceSearchResult:
    """Audited grep across one submission's readable source, in one request.

    The source-review question is almost always *where* — where the agent
    constructs its graded ``RunResponse``, where a flagged import is used,
    where a hardcoded answer table lives. The manifest cannot answer it and
    :func:`read_screening_source_file` is capped at 400 lines, so on the
    10,000-line ``baseline.rs`` a real submission ships, locating the code
    meant bisecting with six to eight blind reads. This returns
    ``path:line:text`` for the whole artifact in one call, and the operator
    then reads only the region it names.

    Read-only and bounded on every axis: opaque members are skipped and
    counted, the scan stops at its match cap, lines are clipped, and the page
    reports ``has_more``.
    """
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    agent, inspector = await _load_inspector(agent_id, session, storage)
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
    logger.info(
        "admin_actor=%s searched screening source agent_id=%s mode=%s matches=%s",
        x_admin_actor,
        agent_id,
        mode,
        found["match_count"],
    )
    await record_artifact_fetch(
        session,
        agent_id=agent_id,
        endpoint=ENDPOINT_ADMIN_SOURCE_SEARCH,
        requester_kind="admin",
        requester_id=x_admin_actor,
        artifact_sha256=agent.sha256,
        source_ip=client_ip(request),
        # The pattern is recorded: the audit trail's job is to show what an
        # operator went looking for in miner source, not merely that they did.
        detail=request_detail(
            request,
            pattern=pattern,
            mode=mode,
            path_glob=path_glob,
            match_count=found["match_count"],
        ),
    )
    return AdminSourceSearchResult(
        agent_id=agent_id,
        artifact_sha256=agent.sha256,
        **found,  # type: ignore[arg-type]
    )


@dataclass(frozen=True)
class _BaselinePair:
    agent: Agent
    inspector: TarSourceInspector
    candidate: dict[str, str]
    baseline: dict[str, str]
    path_aligned: bool
    # Aligned path -> inspector path for every readable text file the bounded
    # snapshot skipped. Those files were not compared; they are reported as
    # omitted, never diffed as if the submission did not have them.
    omitted: dict[str, str]


async def _baseline_pair(
    agent_id: UUID, session: AsyncSession, storage: S3StorageClient
) -> _BaselinePair:
    """Load one submission's text map aligned against the starter-kit baseline."""
    agent, inspector = await _load_inspector(agent_id, session, storage)
    snapshot = await asyncio.to_thread(inspector.read_text_snapshot)
    # Align on EVERY readable path, skipped ones included, so a skipped file is
    # named by the same path its loaded siblings are.
    root = await asyncio.to_thread(
        wrapping_root, [*snapshot.texts, *snapshot.omitted_paths]
    )
    return _BaselinePair(
        agent=agent,
        inspector=inspector,
        candidate={
            strip_wrapping_root(path, root): text
            for path, text in snapshot.texts.items()
        },
        baseline=starter_kit_head_text(),
        path_aligned=root is not None,
        omitted={
            strip_wrapping_root(path, root): path for path in snapshot.omitted_paths
        },
    )


@router.get(
    "/screening-submissions/{agent_id}/baseline-diff",
    response_model=AdminBaselineDiffManifest,
)
async def get_screening_baseline_diff(
    agent_id: UUID,
    _admin: AdminDep,
    session: SessionDep,
    storage: StorageDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminBaselineDiffManifest:
    """Per-file diff between one submission and the starter kit it derives from.

    Every submission descends from the official starter kit, so reviewing a
    quarantine cold means reading a whole crate to find the few files the miner
    actually wrote. This classifies each path against the pinned baseline and
    marks stock kit code — including files that match an older kit revision
    rather than the tip — so the operator can go straight to the custom surface.

    Totals cover every compared file. Readable files the bounded source read
    skipped are listed in ``omitted_paths`` rather than diffed; when any exist,
    ``custom_added_lines_complete`` is false and the total is a lower bound.

    Unified-diff bodies come from the per-file endpoint.
    """
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    pair = await _baseline_pair(agent_id, session, storage)
    manifest = await asyncio.to_thread(
        build_baseline_diff_manifest,
        pair.candidate,
        pair.baseline,
        is_stock_kit_text,
        omitted=list(pair.omitted),
    )
    provenance = starter_kit_provenance()
    logger.info(
        "admin_actor=%s viewed baseline diff agent_id=%s custom_lines=%s "
        "omitted_files=%s revision=%s",
        x_admin_actor,
        agent_id,
        manifest["custom_added_lines"],
        manifest["omitted_file_count"],
        provenance["revision"],
    )
    return AdminBaselineDiffManifest(
        agent_id=agent_id,
        artifact_sha256=pair.agent.sha256,
        baseline=AdminStarterKitProvenance(
            source=provenance["source"],
            revision=provenance["revision"],
            commit_set_sha256=provenance["commit_set_sha256"],
            commit_count=int(provenance["commit_count"]),
        ),
        path_aligned=pair.path_aligned,
        **manifest,  # type: ignore[arg-type]
    )


@router.get(
    "/screening-submissions/{agent_id}/baseline-diff/file",
    response_model=AdminBaselineDiffFileDetail,
)
async def read_screening_baseline_diff_file(
    agent_id: UUID,
    _admin: AdminDep,
    session: SessionDep,
    storage: StorageDep,
    path: Annotated[str, Query(min_length=1, max_length=240)],
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminBaselineDiffFileDetail:
    """Bounded unified diff (starter kit -> submission) for one file."""
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    normalized = path.removeprefix("./")
    pair = await _baseline_pair(agent_id, session, storage)
    candidate = pair.candidate
    skipped_source = pair.omitted.get(normalized)
    if skipped_source is not None:
        # The combined snapshot budget skipped this file; one file on its own is
        # within the per-file text bound, so read it rather than diff it as if
        # the submission did not contain it.
        try:
            skipped_text = await asyncio.to_thread(
                pair.inspector.read_full_text, skipped_source
            )
        except SourceInspectError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        candidate = {**candidate, normalized: skipped_text}
    try:
        detail = await asyncio.to_thread(
            unified_diff_for_file,
            normalized,
            candidate,
            pair.baseline,
            pair_renames=False,
        )
    except KeyError as error:
        raise HTTPException(
            status_code=404,
            detail=f"no file at {normalized!r} in the submission or the baseline",
        ) from error
    text = candidate.get(normalized)
    logger.info(
        "admin_actor=%s viewed baseline file diff agent_id=%s path=%s",
        x_admin_actor,
        agent_id,
        normalized,
    )
    return AdminBaselineDiffFileDetail(
        agent_id=agent_id,
        stock_kit=text is not None and is_stock_kit_text(text),
        **detail,  # type: ignore[arg-type]
    )


__all__ = ["router"]
