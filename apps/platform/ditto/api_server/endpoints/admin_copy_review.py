"""Durable admin review surface for ``ath_pending_review`` holds."""

import asyncio
import hashlib
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import Boolean, String, case, exists, false, func, or_, select
from sqlalchemy import cast as sa_cast
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Load, defer, undefer_group
from sqlalchemy.sql.elements import ColumnElement

from ditto.api_models.admin_copy_review import (
    AdminCopyReviewAction,
    AdminCopyReviewAudit,
    AdminCopyReviewComparisonUnavailable,
    AdminCopyReviewCurrentComparison,
    AdminCopyReviewEvidence,
    AdminCopyReviewItem,
    AdminCopyReviewList,
    AdminCopyReviewOpenRequest,
    AdminCopyReviewOpenResponse,
    AdminCopyReviewPrecedent,
    AdminCopyReviewPrecedentList,
    AdminCopyReviewReferenceRelease,
    AdminCopyReviewResolveRequest,
    AdminCopyReviewResolveResponse,
    AdminDeferredReviewEvidence,
    AdminSeasonRetestOutcome,
    AdminSourceDiffFileDetail,
    AdminSourceDiffManifest,
)
from ditto.api_models.artifact_fetch_audit import (
    ArtifactFetchAudit as ArtifactFetchAuditView,
)
from ditto.api_models.artifact_fetch_audit import (
    ArtifactFetchAuditRow,
    ArtifactFetchRequesterSummary,
    ValidatorArtifactFetchEndpointCount,
    ValidatorArtifactFetchSummary,
    ValidatorArtifactFetchValidatorCount,
)
from ditto.api_models.source_release_evidence import SourceReleaseEvidence
from ditto.api_models.ticket_status import TicketStatus
from ditto.api_server.anti_copy_comparison import compare_anti_copy_pair
from ditto.api_server.artifact_audit import client_ip, request_detail
from ditto.api_server.ath_review_state import (
    derive_ath_review_lifecycle,
    load_reopened_review_actions,
)
from ditto.api_server.dependencies import get_session, get_storage_client
from ditto.api_server.dueling_seasons import queue_cleared_hold_retest
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.review_lineage import (
    ReviewLineageUnavailableError,
    build_review_lineage_packet,
)
from ditto.api_server.source_diff import (
    build_source_diff_manifest,
    unified_diff_for_file,
    without_omitted,
)
from ditto.api_server.source_inspect import (
    MAX_TARBALL_BYTES,
    SourceInspectError,
    TarSourceInspector,
    TextSnapshot,
)
from ditto.api_server.storage import ObjectDownloadFailedError, S3StorageClient
from ditto.db.models import (
    Agent,
    AgentStatus,
    ArtifactFetchAudit,
    ArtifactReleaseSettingsRevision,
    AthReview,
    AthReviewAction,
    Score,
    ScreeningAttempt,
    ValidatorTicket,
)
from ditto.db.queries.artifact_fetch_audit import (
    ENDPOINT_ADMIN_COPY_REVIEW_DIFF,
    ENDPOINT_ADMIN_COPY_REVIEW_DIFF_FILE,
    ENDPOINT_ADMIN_LINEAGE_DIFF,
    ENDPOINT_ADMIN_LINEAGE_DIFF_FILE,
    ENDPOINT_ADMIN_REVIEW_LINEAGE,
    ENDPOINT_PUBLIC_ARTIFACT,
    record_artifact_fetch,
)
from ditto.db.queries.artifact_release import list_eligible_source_releases
from ditto.db.queries.artifact_release_settings import artifact_release_policy_as_of
from ditto.db.queries.benchmark_rollout import (
    active_bench_version,
    open_rollout,
    preserve_desired_authority,
)
from ditto.db.queries.clean_board import is_automated_clear_actor
from ditto.db.queries.copy_hold_reference import (
    ReferencePublicRelease,
    ReferenceReleaseQuery,
    derive_reference_public_releases,
    reference_release_from_provenance,
)
from ditto.db.queries.king_reign import get_king_reveal
from ditto.db.queries.lease_liveness import (
    ACTION_FORCE_EXPIRED,
    expire_issued_tickets,
)
from ditto.db.queries.payments import (
    get_miner_coldkey_for_agent,
    get_miner_coldkeys_for_agents,
)
from ditto.db.queries.scores import (
    MIN_ELIGIBLE_CASES,
    SCORING_QUORUM,
    LedgerRow,
    list_scores_for_agent,
)
from ditto.db.queries.terminal_quarantine_reconciliation import (
    TerminalRuling,
    close_quarantines_for_terminal_ruling,
    lock_active_quarantines,
)
from ditto_screening_protocol import ReviewLineagePacket

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
StorageDep = Annotated[S3StorageClient, Depends(get_storage_client)]
AdminDep = Annotated[None, Depends(require_admin)]


@router.get(
    "/agents/{agent_id}/source-release-evidence",
    response_model=SourceReleaseEvidence,
)
async def get_agent_source_release_evidence(
    agent_id: UUID,
    _admin: AdminDep,
    session: SessionDep,
    candidate_agent_id: UUID | None = None,
) -> SourceReleaseEvidence:
    """Read publication proof without source URLs or fetcher information."""
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    reference_time = datetime.now(UTC)
    if candidate_agent_id is not None:
        candidate = await session.get(Agent, candidate_agent_id)
        if candidate is None:
            raise HTTPException(status_code=404, detail="candidate agent not found")
        reference_time = candidate.created_at
    policy = await artifact_release_policy_as_of(session, at=reference_time)
    revision = await session.scalar(
        select(ArtifactReleaseSettingsRevision.revision)
        .where(ArtifactReleaseSettingsRevision.created_at <= reference_time)
        .order_by(ArtifactReleaseSettingsRevision.revision.desc())
        .limit(1)
    )
    eligibility = await list_eligible_source_releases(
        session, agent_ids=[agent_id], quorum=SCORING_QUORUM, policy=policy
    )
    count, earliest = (
        await session.execute(
            select(func.count(), func.min(ArtifactFetchAudit.fetched_at)).where(
                ArtifactFetchAudit.agent_id == agent_id,
                ArtifactFetchAudit.artifact_sha256 == agent.sha256,
                ArtifactFetchAudit.endpoint == ENDPOINT_PUBLIC_ARTIFACT,
                ArtifactFetchAudit.requester_kind == "public",
                ArtifactFetchAudit.requester_id.is_(None),
            )
        )
    ).one()
    reveals = await get_king_reveal(session, agent_ids=[agent_id])
    reveal = reveals.get(agent_id)
    return SourceReleaseEvidence(
        agent_id=agent_id,
        artifact_sha256=agent.sha256,
        candidate_agent_id=candidate_agent_id,
        reference_time=reference_time,
        policy_revision=revision or 0,
        disclosure=policy.disclosure,
        embargo_hours=policy.embargo_hours,
        emission_confirmed_at=(reveal.emission_confirmed_at if reveal else None),
        derived_eligibility_at=eligibility.get(agent_id),
        publication_evidence_at=earliest,
        publication_proven_by_reference_time=(
            earliest is not None and earliest <= reference_time
        ),
        exact_sha_public_handoff_count=count,
        earliest_exact_sha_public_handoff_at=earliest,
    )


_FETCH_AUDIT_IP_DOMAIN = b"ditto-artifact-fetch-audit-ip:v1:"
_FETCH_AUDIT_VALIDATOR_DOMAIN = b"ditto-artifact-fetch-audit-validator:v1:"
_VALIDATOR_SUMMARY_MAX_VALIDATORS = 200
_VALIDATOR_HOTKEY_PREFIX_LEN = 8
_SHA256_HEX = r"^[0-9a-f]{64}$"


def _hashed_ip(address: str | None) -> str | None:
    if not address:
        return None
    return hashlib.sha256(_FETCH_AUDIT_IP_DOMAIN + address.encode()).hexdigest()[:16]


def _validator_hotkey_digest(hotkey: str) -> tuple[str, str]:
    prefix = hotkey[:_VALIDATOR_HOTKEY_PREFIX_LEN]
    digest = hashlib.sha256(
        _FETCH_AUDIT_VALIDATOR_DOMAIN + hotkey.encode()
    ).hexdigest()[:12]
    return prefix, digest


@router.get("/artifact-fetch-audit", response_model=ArtifactFetchAuditView)
async def get_artifact_fetch_audit(
    _admin: AdminDep,
    session: SessionDep,
    agent_id: UUID | None = None,
    artifact_sha256: Annotated[str | None, Query(pattern=_SHA256_HEX)] = None,
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> ArtifactFetchAuditView:
    """List who was served an artifact's source or image before ``before``.

    Exactly one of ``agent_id`` or ``artifact_sha256`` selects the artifact; a
    SHA covers every agent row that uploaded those exact bytes. Network
    addresses are returned only as a truncated hash, and the forwarding claim
    is reduced to a presence flag.
    """
    if (agent_id is None) == (artifact_sha256 is None):
        raise HTTPException(
            status_code=422, detail="supply exactly one of agent_id or artifact_sha256"
        )
    reference = before or datetime.now(UTC)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=UTC)
    sha: str | None
    scope: tuple[ColumnElement[bool], ...]
    if agent_id is not None:
        agent = await session.get(Agent, agent_id)
        agent_ids = [agent_id]
        if agent is not None:
            sha = agent.sha256
        else:
            from ditto.db.models import GeneratorSubmission

            gen = await session.scalar(
                select(GeneratorSubmission)
                .options(defer(GeneratorSubmission.source_bytes))
                .where(GeneratorSubmission.submission_id == agent_id)
            )
            sha = gen.source_sha256 if gen is not None else None
        scope = (
            ArtifactFetchAudit.agent_id.in_(agent_ids),
            ArtifactFetchAudit.fetched_at < reference,
        )
    else:
        from ditto.db.models import GeneratorSubmission

        sha = artifact_sha256
        agent_matches = list(
            await session.scalars(
                select(Agent.agent_id)
                .where(Agent.sha256 == artifact_sha256)
                .order_by(Agent.created_at)
            )
        )
        gen_matches = list(
            await session.scalars(
                select(GeneratorSubmission.submission_id)
                .where(GeneratorSubmission.source_sha256 == artifact_sha256)
                .order_by(GeneratorSubmission.submitted_at)
            )
        )
        agent_ids = list(dict.fromkeys([*agent_matches, *gen_matches]))
        sha_filter: ColumnElement[bool] = (
            or_(
                ArtifactFetchAudit.artifact_sha256 == artifact_sha256,
                ArtifactFetchAudit.agent_id.in_(agent_ids),
            )
            if agent_ids
            else (ArtifactFetchAudit.artifact_sha256 == artifact_sha256)
        )
        scope = (
            sha_filter,
            ArtifactFetchAudit.fetched_at < reference,
        )
    total = int(
        await session.scalar(
            select(func.count()).select_from(ArtifactFetchAudit).where(*scope)
        )
        or 0
    )
    records = list(
        await session.scalars(
            select(ArtifactFetchAudit)
            .where(*scope)
            .order_by(ArtifactFetchAudit.fetched_at, ArtifactFetchAudit.seq)
            .limit(limit)
        )
    )
    if agent_id is None and records:
        agent_ids = list(
            dict.fromkeys([*agent_ids, *(record.agent_id for record in records)])
        )
    rows: list[ArtifactFetchAuditRow] = []
    summaries: dict[tuple[str, str | None], ArtifactFetchRequesterSummary] = {}
    for record in records:
        detail = record.detail if isinstance(record.detail, dict) else {}
        served_source = detail.get("served_source", True) is not False
        image = detail.get("served_screened_image")
        fetched_at = record.fetched_at
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=UTC)
        rows.append(
            ArtifactFetchAuditRow(
                fetched_at=fetched_at,
                agent_id=record.agent_id,
                artifact_sha256=record.artifact_sha256,
                endpoint=record.endpoint,
                requester_kind=record.requester_kind,
                requester_id=record.requester_id,
                requester_instance_id=record.requester_instance_id,
                lease_id=record.lease_id,
                bench_version=record.bench_version,
                served_source=served_source,
                served_screened_image=image if isinstance(image, bool) else None,
                source_ip_hash=_hashed_ip(record.source_ip),
                forwarded_claim_present=bool(detail.get("claimed_forwarded_for")),
            )
        )
        key = (record.requester_kind, record.requester_id)
        summary = summaries.get(key)
        if summary is None:
            summaries[key] = ArtifactFetchRequesterSummary(
                requester_kind=record.requester_kind,
                requester_id=record.requester_id,
                fetch_count=1,
                source_fetch_count=int(served_source),
                first_fetched_at=fetched_at,
                last_fetched_at=fetched_at,
            )
        else:
            summary.fetch_count += 1
            summary.source_fetch_count += int(served_source)
            summary.last_fetched_at = fetched_at
    return ArtifactFetchAuditView(
        agent_ids=agent_ids,
        artifact_sha256=sha,
        before=reference,
        total=total,
        truncated=total > len(rows),
        requesters=sorted(summaries.values(), key=lambda s: s.first_fetched_at),
        rows=rows,
    )


@router.get(
    "/artifact-fetch-audit/validator-summary",
    response_model=ValidatorArtifactFetchSummary,
)
async def get_validator_artifact_fetch_summary(
    _admin: AdminDep,
    session: SessionDep,
    window_days: Annotated[int, Query(ge=1, le=90)] = 30,
    before: datetime | None = None,
) -> ValidatorArtifactFetchSummary:
    """Fleet-wide validator artifact fetch counts over a bounded window.

    Aggregates ``artifact_fetch_audit`` rows where ``requester_kind = 'validator'``
    and ``fetched_at`` falls inside ``[before - window_days, before)``, grouped by
    endpoint, ``served_source``, ``served_screened_image``, and truncated
    validator hotkey prefix/hash. Uses the partial index
    ``artifact_fetch_audit_validator_fetched_idx`` so the read stays bounded.
    """
    window_end = before or datetime.now(UTC)
    if window_end.tzinfo is None:
        window_end = window_end.replace(tzinfo=UTC)
    window_start = window_end - timedelta(days=window_days)

    served_source_raw = ArtifactFetchAudit.detail.op("->>")("served_source")
    served_source_expr = sa_cast(
        case((served_source_raw == "false", False), else_=True),
        Boolean,
    )
    served_image_raw = ArtifactFetchAudit.detail.op("->>")("served_screened_image")
    served_image_expr = sa_cast(
        case(
            (served_image_raw == "true", True),
            (served_image_raw == "false", False),
            else_=None,
        ),
        Boolean,
    )

    scope = (
        ArtifactFetchAudit.requester_kind == "validator",
        ArtifactFetchAudit.fetched_at >= window_start,
        ArtifactFetchAudit.fetched_at < window_end,
    )

    endpoint_rows = (
        await session.execute(
            select(
                ArtifactFetchAudit.endpoint,
                served_source_expr.label("served_source"),
                served_image_expr.label("served_screened_image"),
                func.count().label("fetch_count"),
            )
            .where(*scope)
            .group_by(
                ArtifactFetchAudit.endpoint,
                served_source_expr,
                served_image_expr,
            )
            .order_by(
                ArtifactFetchAudit.endpoint,
                served_source_expr.desc(),
                served_image_expr.desc().nullslast(),
            )
        )
    ).all()

    total_fetches = 0
    served_source_true_count = 0
    served_source_false_count = 0
    served_screened_image_true_count = 0
    served_screened_image_false_count = 0
    served_screened_image_unknown_count = 0
    by_endpoint: list[ValidatorArtifactFetchEndpointCount] = []
    for row in endpoint_rows:
        count = int(row.fetch_count)
        served_source = bool(row.served_source)
        served_image = (
            None
            if row.served_screened_image is None
            else bool(row.served_screened_image)
        )
        total_fetches += count
        if served_source:
            served_source_true_count += count
        else:
            served_source_false_count += count
        if served_image is True:
            served_screened_image_true_count += count
        elif served_image is False:
            served_screened_image_false_count += count
        else:
            served_screened_image_unknown_count += count
        by_endpoint.append(
            ValidatorArtifactFetchEndpointCount(
                endpoint=str(row.endpoint),
                served_source=served_source,
                served_screened_image=served_image,
                fetch_count=count,
            )
        )

    validator_rows = (
        await session.execute(
            select(
                ArtifactFetchAudit.requester_id,
                served_source_expr.label("served_source"),
                served_image_expr.label("served_screened_image"),
                func.count().label("fetch_count"),
                func.min(ArtifactFetchAudit.fetched_at).label("first_fetched_at"),
                func.max(ArtifactFetchAudit.fetched_at).label("last_fetched_at"),
            )
            .where(*scope, ArtifactFetchAudit.requester_id.is_not(None))
            .group_by(
                ArtifactFetchAudit.requester_id,
                served_source_expr,
                served_image_expr,
            )
        )
    ).all()

    by_validator_map: dict[tuple[str, str], ValidatorArtifactFetchValidatorCount] = {}
    for vrow in validator_rows:
        requester_id = str(vrow.requester_id)
        prefix, digest = _validator_hotkey_digest(requester_id)
        count = int(vrow.fetch_count)
        served_source = bool(vrow.served_source)
        served_image = (
            None
            if vrow.served_screened_image is None
            else bool(vrow.served_screened_image)
        )
        first_at = cast(datetime, vrow.first_fetched_at)
        last_at = cast(datetime, vrow.last_fetched_at)
        if first_at.tzinfo is None:
            first_at = first_at.replace(tzinfo=UTC)
        if last_at.tzinfo is None:
            last_at = last_at.replace(tzinfo=UTC)
        key = (prefix, digest)
        entry = by_validator_map.get(key)
        if entry is None:
            by_validator_map[key] = ValidatorArtifactFetchValidatorCount(
                validator_hotkey_prefix=prefix,
                validator_hotkey_hash=digest,
                total_fetches=count,
                served_source_true_count=count if served_source else 0,
                served_source_false_count=0 if served_source else count,
                served_screened_image_true_count=count if served_image is True else 0,
                served_screened_image_false_count=count if served_image is False else 0,
                served_screened_image_unknown_count=count
                if served_image is None
                else 0,
                first_fetched_at=first_at,
                last_fetched_at=last_at,
            )
        else:
            entry.total_fetches += count
            if served_source:
                entry.served_source_true_count += count
            else:
                entry.served_source_false_count += count
            if served_image is True:
                entry.served_screened_image_true_count += count
            elif served_image is False:
                entry.served_screened_image_false_count += count
            else:
                entry.served_screened_image_unknown_count += count
            if first_at < entry.first_fetched_at:
                entry.first_fetched_at = first_at
            if last_at > entry.last_fetched_at:
                entry.last_fetched_at = last_at

    sorted_validators = sorted(
        by_validator_map.values(),
        key=lambda item: (
            -item.served_source_true_count,
            -item.total_fetches,
            item.validator_hotkey_hash,
        ),
    )
    distinct_validator_count = len(sorted_validators)
    validators_truncated = distinct_validator_count > _VALIDATOR_SUMMARY_MAX_VALIDATORS
    return ValidatorArtifactFetchSummary(
        requester_kind="validator",
        window_days=window_days,
        window_start=window_start,
        window_end=window_end,
        total_fetches=total_fetches,
        served_source_true_count=served_source_true_count,
        served_source_false_count=served_source_false_count,
        served_screened_image_true_count=served_screened_image_true_count,
        served_screened_image_false_count=served_screened_image_false_count,
        served_screened_image_unknown_count=served_screened_image_unknown_count,
        distinct_validator_count=distinct_validator_count,
        validators_truncated=validators_truncated,
        by_endpoint=by_endpoint,
        by_validator=sorted_validators[:_VALIDATOR_SUMMARY_MAX_VALIDATORS],
    )


def _fingerprint_versions(evidence: dict) -> dict[str, int | str | None]:
    return {
        "lexical": evidence.get("content_fingerprint_version"),
        "structural": evidence.get("structural_fingerprint_version"),
        "prompt": evidence.get("prompt_fingerprint_version"),
    }


async def _review_coldkeys(
    session: AsyncSession, agent: Agent, matched: Agent | None
) -> tuple[str | None, str | None]:
    """Payment-time coldkeys for a held agent and the agent it was matched to.

    Both are single-row lookups on ``evaluation_payments.agent_id`` (unique).
    Surfacing them lets a reviewer see at a glance whether a copy came from the
    same payer without a manual database query — the question that repeatedly
    stalled duplicate adjudication. It stays one signal: see
    :mod:`ditto.db.queries.ownership`.
    """
    coldkeys = await get_miner_coldkeys_for_agents(
        session,
        agent_ids={agent.agent_id}
        | ({matched.agent_id} if matched is not None else set()),
    )
    return (
        coldkeys.get(agent.agent_id),
        coldkeys.get(matched.agent_id) if matched is not None else None,
    )


def _item(
    review: AthReview,
    agent: Agent,
    matched: Agent | None = None,
    comparison: (
        AdminCopyReviewCurrentComparison | AdminCopyReviewComparisonUnavailable | None
    ) = None,
    *,
    miner_coldkey: str | None = None,
    duplicate_of_coldkey: str | None = None,
    actions: list[AthReviewAction] | None = None,
    reference_release: ReferencePublicRelease | None = None,
) -> AdminCopyReviewItem:
    provenance = review.algorithm_provenance
    review_kind = provenance.get("review_kind")
    if review_kind not in _KNOWN_REVIEW_KINDS:
        review_kind = "copy"
    deferred_raw = review.original_evidence.get("deferred_review")
    deferred_review = (
        AdminDeferredReviewEvidence.model_validate(deferred_raw)
        if isinstance(deferred_raw, dict)
        else None
    )
    # The operator queue reads the same durable ledger the public projection
    # does, so a reopened hold stops presenting the decision it withdrew as its
    # live reason. ``actions`` is loaded only for rows that carry a
    # ``reopened_at``; without it a reopened row still reports the
    # reconsideration reason, just not what it superseded.
    lifecycle = derive_ath_review_lifecycle(
        review,
        latest_action=actions[-1] if actions else None,
        actions=actions,
    )
    return AdminCopyReviewItem(
        review_id=review.review_id,
        agent_id=agent.agent_id,
        miner_hotkey=agent.miner_hotkey,
        miner_coldkey=miner_coldkey,
        agent_name=agent.name,
        agent_version=agent.version,
        submitted_at=agent.created_at,
        status=cast(Literal["pending", "resolved"], review.status),
        agent_status=agent.status.value,
        opened_at=review.reopened_at or review.opened_at,
        resolved_at=review.resolved_at,
        resolved_by=review.resolved_by,
        resolution=cast(Literal["clear", "reject"] | None, review.resolution),
        resolution_reason=review.resolution_reason,
        original=AdminCopyReviewEvidence(
            review_kind=cast(
                Literal[
                    "copy",
                    "benchmark_overfit",
                    "deferred_source_review",
                    "anomalous_score",
                ],
                review_kind,
            ),
            duplicate_of=review.original_duplicate_of,
            reason=(
                lifecycle.reason
                if lifecycle.reason_source == "reconsideration"
                else review.original_reason
            ),
            reason_source=lifecycle.reason_source,
            superseded_reason=lifecycle.superseded_reason,
            superseded_resolution=lifecycle.superseded_resolution,
            superseded_resolution_reason=lifecycle.superseded_resolution_reason,
            superseded_at=lifecycle.superseded_at,
            policy_version=review.original_policy_version,
            fingerprint_versions=_fingerprint_versions(review.original_evidence),
            reference_provenance=str(
                provenance.get("reference_corpus_id")
                or provenance.get("reference_provenance", "unknown")
            ),
            backfilled=bool(provenance.get("backfilled", False)),
            duplicate_of_name=matched.name if matched else None,
            duplicate_of_version=matched.version if matched else None,
            duplicate_of_hotkey=matched.miner_hotkey if matched else None,
            duplicate_of_coldkey=duplicate_of_coldkey if matched else None,
            duplicate_of_submitted_at=matched.created_at if matched else None,
            deferred_review=deferred_review,
            reference_public_release=(
                AdminCopyReviewReferenceRelease(
                    reference_agent_id=reference_release.reference_agent_id,
                    published_at=reference_release.published_at,
                    public_before_upload=reference_release.public_before_upload,
                    source=reference_release.source,
                )
                if reference_release is not None
                else None
            ),
        ),
        current_comparison=comparison,
    )


async def _reference_releases(
    session: AsyncSession, row_pairs: list[tuple[AthReview, Agent]]
) -> dict[UUID, ReferencePublicRelease]:
    """Each hold's reference publication, keyed by ``review_id`` (SN-499).

    A hold opened since SN-499 recorded it at open. Older holds derive it from
    the release ledger under the policy in force at their upload, in one
    batched read for the whole set rather than one per hold. Rows without a
    reference are absent.
    """
    releases: dict[UUID, ReferencePublicRelease] = {}
    pending: list[ReferenceReleaseQuery] = []
    for review, agent in row_pairs:
        reference = review.original_duplicate_of
        if reference is None:
            continue
        recorded = reference_release_from_provenance(review.algorithm_provenance)
        if recorded is not None and recorded.reference_agent_id == reference:
            releases[review.review_id] = recorded
            continue
        pending.append(
            ReferenceReleaseQuery(
                key=review.review_id,
                reference_agent_id=reference,
                held_uploaded_at=agent.created_at,
            )
        )
    derived = await derive_reference_public_releases(session, pending)
    for query in pending:
        releases[cast(UUID, query.key)] = derived[query.key]
    return releases


def _audit(
    review: AthReview,
    agent: Agent,
    matched: Agent | None = None,
    actions: list[AthReviewAction] | None = None,
    *,
    miner_coldkey: str | None = None,
    duplicate_of_coldkey: str | None = None,
    reference_release: ReferencePublicRelease | None = None,
) -> AdminCopyReviewAudit:
    evidence = review.original_evidence
    provenance = review.algorithm_provenance
    held_artifact_sha256 = evidence.get("sha256")
    if not isinstance(held_artifact_sha256, str):
        held_artifact_sha256 = None
    held_score_count = evidence.get("score_count")
    if (
        not isinstance(held_score_count, int)
        or isinstance(held_score_count, bool)
        or held_score_count < 0
    ):
        held_score_count = None
    previous_status = evidence.get("previous_status")
    if not isinstance(previous_status, str):
        previous_status = None
    opened_by = provenance.get("opened_by")
    if not isinstance(opened_by, str):
        opened_by = None
    return AdminCopyReviewAudit(
        review=_item(
            review,
            agent,
            matched,
            miner_coldkey=miner_coldkey,
            duplicate_of_coldkey=duplicate_of_coldkey,
            actions=list(actions or []),
            reference_release=reference_release,
        ),
        agent_status=agent.status.value,
        held_artifact_sha256=held_artifact_sha256,
        held_score_count=held_score_count,
        previous_status=previous_status,
        opened_by=opened_by,
        action_history=[
            AdminCopyReviewAction(
                action=cast(Literal["reopen", "clear", "reject"], action.action),
                reason=action.reason,
                actor=action.actor,
                created_at=action.created_at,
                previous_status=action.evidence.get("previous_status"),
                artifact_sha256=action.evidence.get("sha256"),
                score_count=action.evidence.get("score_count"),
                reconciled_quarantine_ids=action.evidence.get(
                    "reconciled_quarantine_ids", []
                ),
            )
            for action in actions or []
        ],
    )


async def _review_actions(
    session: AsyncSession, review_id: UUID
) -> list[AthReviewAction]:
    return list(
        await session.scalars(
            select(AthReviewAction)
            .where(AthReviewAction.review_id == review_id)
            .order_by(AthReviewAction.created_at, AthReviewAction.action_id)
        )
    )


async def _matched_agents(
    session: AsyncSession, reviews: list[AthReview], *, with_anticopy: bool = False
) -> dict[UUID, Agent]:
    """Batch-load the originally matched agents for a page of reviews.

    ``with_anticopy=True`` also loads the deferred sketch columns — needed
    only when the matched agents serve as comparison references.
    """
    ids = {r.original_duplicate_of for r in reviews if r.original_duplicate_of}
    if not ids:
        return {}
    stmt = select(Agent).where(Agent.agent_id.in_(ids))
    if with_anticopy:
        stmt = stmt.options(undefer_group("anticopy"))
    rows = (await session.execute(stmt)).scalars().all()
    return {row.agent_id: row for row in rows}


_UNAVAILABLE = "current comparison unavailable"


async def _batch_comparisons(
    session: AsyncSession,
    rows: list[tuple[AthReview, Agent]],
    matched: dict[UUID, Agent],
) -> dict[
    UUID, AdminCopyReviewCurrentComparison | AdminCopyReviewComparisonUnavailable
]:
    """Recompute the pair comparison for a whole page of reviews.

    Consumers previously fanned out one ``/current-comparison`` request per
    row (~4 queries each). This loads every involved agent's scores with ONE
    ``IN`` query and runs the pure per-pair compares in a worker thread so
    the event loop stays responsive. Rows the dedicated endpoint would 409
    embed the same fail-closed unavailable state instead.
    """
    involved: set[UUID] = set()
    for review, agent in rows:
        if (
            review.status == "pending"
            and agent.status == AgentStatus.ATH_PENDING_REVIEW
            and review.original_duplicate_of is not None
            and review.original_duplicate_of in matched
        ):
            involved.add(agent.agent_id)
            involved.add(review.original_duplicate_of)
    scores_by_agent: defaultdict[UUID, list[Score]] = defaultdict(list)
    coldkeys_by_agent = await get_miner_coldkeys_for_agents(session, agent_ids=involved)
    if involved:
        score_rows = (
            (await session.execute(select(Score).where(Score.agent_id.in_(involved))))
            .scalars()
            .all()
        )
        for score in score_rows:
            scores_by_agent[score.agent_id].append(score)

    pairs: list[tuple[UUID, LedgerRow, LedgerRow]] = []
    out: dict[
        UUID, AdminCopyReviewCurrentComparison | AdminCopyReviewComparisonUnavailable
    ] = {}
    for review, agent in rows:
        reference = (
            matched.get(review.original_duplicate_of)
            if review.original_duplicate_of
            else None
        )
        if (
            review.status != "pending"
            or agent.status != AgentStatus.ATH_PENDING_REVIEW
            or reference is None
        ):
            out[review.review_id] = AdminCopyReviewComparisonUnavailable(
                reason=_UNAVAILABLE
            )
            continue
        candidate = _canonical_ledger_row(
            agent,
            scores_by_agent.get(agent.agent_id, []),
            miner_coldkey=coldkeys_by_agent.get(agent.agent_id),
        )
        reference_row = _canonical_ledger_row(
            reference,
            scores_by_agent.get(reference.agent_id, []),
            miner_coldkey=coldkeys_by_agent.get(reference.agent_id),
        )
        if candidate is None or reference_row is None:
            out[review.review_id] = AdminCopyReviewComparisonUnavailable(
                reason=_UNAVAILABLE
            )
            continue
        pairs.append((review.review_id, candidate, reference_row))

    def _compute() -> dict[UUID, dict[str, object]]:
        return {
            review_id: compare_anti_copy_pair(
                candidate=candidate, reference=reference_row
            ).to_wire()
            for review_id, candidate, reference_row in pairs
        }

    for review_id, wire in (await asyncio.to_thread(_compute)).items():
        out[review_id] = AdminCopyReviewCurrentComparison.model_validate(wire)
    return out


async def _get_review(
    session: AsyncSession,
    agent_id: UUID,
    *,
    lock: bool = False,
    with_anticopy: bool = False,
) -> tuple[AthReview, Agent] | None:
    """``with_anticopy=True`` also loads the agent's deferred sketch columns —
    needed only when the row feeds a pair comparison."""
    stmt = (
        select(AthReview, Agent)
        .join(Agent, Agent.agent_id == AthReview.agent_id)
        .where(AthReview.agent_id == agent_id)
    )
    if with_anticopy:
        stmt = stmt.options(Load(Agent).undefer_group("anticopy"))
    if lock:
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).one_or_none()
    return None if row is None else (row[0], row[1])


def _canonical_ledger_row(
    agent: Agent,
    scores: list[Score],
    *,
    miner_coldkey: str | None = None,
) -> LedgerRow | None:
    """Build the same median-score value object used by the anti-copy gate."""
    if not scores:
        return None
    ordered = sorted(
        scores, key=lambda score: (score.composite, score.validator_hotkey)
    )
    canonical = ordered[(len(ordered) - 1) // 2]
    return LedgerRow(
        miner_hotkey=agent.miner_hotkey,
        agent_id=agent.agent_id,
        composite=canonical.composite,
        tool_mean=canonical.tool_mean,
        memory_mean=canonical.memory_mean,
        first_seen=agent.created_at,
        sha256=agent.sha256,
        size_bytes=agent.size_bytes,
        run_id=canonical.run_id,
        seed=canonical.seed,
        validator_hotkey=canonical.validator_hotkey,
        signature=canonical.signature,
        status=agent.status,
        miner_coldkey=miner_coldkey,
        content_fingerprint=agent.content_fingerprint,
        structural_fingerprint=agent.structural_fingerprint,
        normalized_source_hash=agent.normalized_source_hash,
        prompt_fingerprint=agent.prompt_fingerprint,
        code_embedding=agent.code_embedding,
        code_embed_model=agent.code_embed_model,
        median_ms=canonical.median_ms,
        n=canonical.n,
        eligible=canonical.n >= MIN_ELIGIBLE_CASES and canonical.composite > 0.0,
        details=canonical.details,
    )


_KNOWN_REVIEW_KINDS = (
    "copy",
    "benchmark_overfit",
    "deferred_source_review",
    "anomalous_score",
)


def _review_kind_filter(review_kind: str) -> ColumnElement[bool]:
    """SQL for ``review_kind``, matching :func:`_item`'s fallback exactly.

    ``review_kind`` lives in ``algorithm_provenance`` and predates the column
    it describes, so older rows carry no key at all and :func:`_item` renders
    them as ``copy``. The filter has to agree: if it matched only rows that
    literally say ``copy``, a ``review_kind=copy`` query would silently drop
    every hold opened before the key existed while the rows it *did* return
    all claimed the kind the caller asked for -- an omission with nothing on
    its face to reveal it.
    """
    stored = AthReview.algorithm_provenance["review_kind"].as_string()
    if review_kind != "copy":
        return stored == review_kind
    return or_(stored.is_(None), stored.not_in(_KNOWN_REVIEW_KINDS), stored == "copy")


def _ilike_contains(column: Any, query: str) -> Any:
    """Case-insensitive substring match that treats ``%`` and ``_`` as literals."""
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return column.ilike(f"%{escaped}%", escape="\\")


def _precedent_item(review: AthReview, agent: Agent) -> AdminCopyReviewPrecedent:
    provenance = review.algorithm_provenance
    review_kind = provenance.get("review_kind")
    if review_kind not in _KNOWN_REVIEW_KINDS:
        review_kind = "copy"
    return AdminCopyReviewPrecedent(
        review_id=review.review_id,
        agent_id=agent.agent_id,
        agent_name=agent.name,
        agent_version=agent.version,
        miner_hotkey=agent.miner_hotkey,
        status=cast(Literal["pending", "resolved"], review.status),
        resolution=cast(Literal["clear", "reject"] | None, review.resolution),
        resolution_reason=review.resolution_reason,
        original_reason=review.original_reason,
        review_kind=cast(
            Literal["copy", "benchmark_overfit", "deferred_source_review"],
            review_kind,
        ),
        opened_at=review.reopened_at or review.opened_at,
        resolved_at=review.resolved_at,
        resolved_by=review.resolved_by,
    )


@router.get("/copy-reviews", response_model=AdminCopyReviewList)
async def list_copy_reviews(
    _admin: AdminDep,
    session: SessionDep,
    status: Literal["pending", "resolved", "all"] = "pending",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    include: Literal["current_comparison"] | None = None,
    generation: Literal["active", "rollout", "history", "all"] = "active",
    review_kind: Literal[
        "copy", "benchmark_overfit", "deferred_source_review", "anomalous_score"
    ]
    | None = None,
    order: Literal["oldest", "public_reference_first"] = "oldest",
) -> AdminCopyReviewList:
    if order == "public_reference_first" and status != "pending":
        # The priority tier is a queue order. Resolved history has no queue,
        # and sorting all of it in Python would be unbounded.
        raise HTTPException(
            status_code=400,
            detail="order=public_reference_first applies to status=pending only",
        )
    active_version = await active_bench_version(session)
    rollout = await open_rollout(session)
    rollout_version = (
        int(rollout.desired_version)
        if rollout is not None and rollout.desired_version != active_version
        else None
    )
    has_active_score = exists(
        select(Score.agent_id).where(
            Score.agent_id == AthReview.agent_id,
            Score.bench_version == active_version,
        )
    )
    where: list[ColumnElement[bool]] = (
        [] if status == "all" else [AthReview.status == status]
    )
    if review_kind is not None:
        where.append(_review_kind_filter(review_kind))
    if generation == "active":
        where.append(has_active_score)
    elif generation == "rollout":
        if rollout_version is None:
            where.append(false())
        else:
            where.append(
                exists(
                    select(Score.agent_id).where(
                        Score.agent_id == AthReview.agent_id,
                        Score.bench_version == rollout_version,
                    )
                )
            )
    elif generation == "history":
        where.append(~has_active_score)
        if rollout_version is not None:
            where.append(
                ~exists(
                    select(Score.agent_id).where(
                        Score.agent_id == AthReview.agent_id,
                        Score.bench_version == rollout_version,
                    )
                )
            )
    count = await session.scalar(
        select(func.count()).select_from(AthReview).where(*where)
    )
    with_comparisons = include == "current_comparison"
    stmt = (
        select(AthReview, Agent)
        .join(Agent, Agent.agent_id == AthReview.agent_id)
        .where(*where)
        .order_by(
            func.coalesce(AthReview.reopened_at, AthReview.opened_at).asc(),
            AthReview.review_id.asc(),
        )
    )
    if order == "public_reference_first":
        # SN-499: forks of a public release are usually the fastest ruling
        # and the most disputed wait. The pending queue is at most one row
        # per held agent, so it is ranked whole and then paged. The sort is
        # stable, so each tier stays oldest first. The ranking scan never
        # loads the comparison-only fingerprint columns; they are reloaded
        # below for just the rows the page returns.
        every_pending = [
            (review, agent) for review, agent in (await session.execute(stmt)).all()
        ]
        references = await _reference_releases(session, every_pending)
        every_pending.sort(
            key=lambda pair: (
                not (
                    (release := references.get(pair[0].review_id)) is not None
                    and release.public_before_upload
                )
            )
        )
        row_pairs = every_pending[offset : offset + limit]
        if with_comparisons and row_pairs:
            page_ids = [review.review_id for review, _agent in row_pairs]
            loaded = {
                review.review_id: (review, agent)
                for review, agent in (
                    await session.execute(
                        stmt.where(AthReview.review_id.in_(page_ids))
                        .options(Load(Agent).undefer_group("anticopy"))
                        .execution_options(populate_existing=True)
                    )
                ).all()
            }
            # A review resolved between the scan and this reload no longer
            # matches the pending filter; drop it rather than fail the page.
            row_pairs = [
                loaded[review_id] for review_id in page_ids if review_id in loaded
            ]
    else:
        page_stmt = stmt.limit(limit).offset(offset)
        if with_comparisons:
            page_stmt = page_stmt.options(Load(Agent).undefer_group("anticopy"))
        rows = (await session.execute(page_stmt)).all()
        row_pairs = [(review, agent) for review, agent in rows]
        references = await _reference_releases(session, row_pairs)
    matched = await _matched_agents(
        session,
        [review for review, _ in row_pairs],
        with_anticopy=with_comparisons,
    )
    comparisons: dict[
        UUID, AdminCopyReviewCurrentComparison | AdminCopyReviewComparisonUnavailable
    ] = {}
    if with_comparisons:
        comparisons = await _batch_comparisons(session, row_pairs, matched)
    # One batched lookup for the whole page: the held agents and every agent
    # they were matched against.
    coldkeys = await get_miner_coldkeys_for_agents(
        session,
        agent_ids={agent.agent_id for _review, agent in row_pairs} | set(matched),
    )
    # A reopened hold's active reason lives in the action ledger, not on the
    # review row. Without this the queue keeps publishing the reason of a
    # decision that has since been withdrawn.
    reopen_actions = await load_reopened_review_actions(
        session, [review for review, _agent in row_pairs]
    )
    return AdminCopyReviewList(
        items=[
            _item(
                review,
                agent,
                matched.get(review.original_duplicate_of),
                comparison=comparisons.get(review.review_id),
                miner_coldkey=coldkeys.get(agent.agent_id),
                duplicate_of_coldkey=(
                    coldkeys.get(review.original_duplicate_of)
                    if review.original_duplicate_of is not None
                    else None
                ),
                actions=reopen_actions.get(review.review_id),
                reference_release=references.get(review.review_id),
            )
            for review, agent in row_pairs
        ],
        count=count or 0,
        limit=limit,
        offset=offset,
        review_kind=review_kind,
        order=order,
        generation=generation,
        active_bench_version=active_version,
        rollout_bench_version=rollout_version,
    )


@router.get("/copy-reviews/precedents", response_model=AdminCopyReviewPrecedentList)
async def search_copy_review_precedents(
    _admin: AdminDep,
    session: SessionDep,
    q: Annotated[str | None, Query(min_length=2, max_length=200)] = None,
    resolution: Literal["clear", "reject", "all"] = "all",
    status: Literal["resolved", "all"] = "resolved",
    limit: Annotated[int, Query(ge=1, le=200)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    review_kind: Literal["copy", "benchmark_overfit", "deferred_source_review"]
    | None = None,
) -> AdminCopyReviewPrecedentList:
    """Search decided ATH reviews as case law.

    Courts cite holdings. The operator queue lists *open* work; this lists
    *resolved* reasons so a later review can match a phrase table, family
    compiler, or zero-token bypass to a prior clear or reject. Declared
    before ``/copy-reviews/{agent_id}`` so ``precedents`` is never parsed
    as a UUID.
    """
    where: list[ColumnElement[bool]] = []
    if status != "all":
        where.append(AthReview.status == status)
    if resolution != "all":
        where.append(AthReview.resolution == resolution)
    if review_kind is not None:
        where.append(_review_kind_filter(review_kind))
    if q is not None:
        needle = q.strip()
        if needle:
            where.append(
                or_(
                    _ilike_contains(AthReview.original_reason, needle),
                    _ilike_contains(AthReview.resolution_reason, needle),
                    _ilike_contains(Agent.name, needle),
                    _ilike_contains(Agent.miner_hotkey, needle),
                    _ilike_contains(sa_cast(Agent.version, String()), needle),
                )
            )
    count = await session.scalar(
        select(func.count())
        .select_from(AthReview)
        .join(Agent, Agent.agent_id == AthReview.agent_id)
        .where(*where)
    )
    rows = (
        await session.execute(
            select(AthReview, Agent)
            .join(Agent, Agent.agent_id == AthReview.agent_id)
            .where(*where)
            .order_by(
                AthReview.resolved_at.desc().nulls_last(),
                func.coalesce(AthReview.reopened_at, AthReview.opened_at).desc(),
                AthReview.review_id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return AdminCopyReviewPrecedentList(
        items=[_precedent_item(review, agent) for review, agent in rows],
        count=count or 0,
        limit=limit,
        offset=offset,
        q=q,
        resolution=resolution,
        review_kind=review_kind,
        status=status,
    )


@router.get("/copy-reviews/{agent_id}", response_model=AdminCopyReviewItem)
async def get_copy_review(
    agent_id: UUID, _admin: AdminDep, session: SessionDep
) -> AdminCopyReviewItem:
    row = await _get_review(session, agent_id)
    if row is None:
        raise HTTPException(status_code=404, detail="copy review not found")
    review, agent = row
    matched = (
        await session.get(Agent, review.original_duplicate_of)
        if review.original_duplicate_of
        else None
    )
    candidate_coldkey, reference_coldkey = await _review_coldkeys(
        session, agent, matched
    )
    return _item(
        review,
        agent,
        matched,
        miner_coldkey=candidate_coldkey,
        duplicate_of_coldkey=reference_coldkey,
        actions=(await load_reopened_review_actions(session, [review])).get(
            review.review_id
        ),
        reference_release=(await _reference_releases(session, [(review, agent)])).get(
            review.review_id
        ),
    )


@router.get("/copy-reviews/{agent_id}/audit", response_model=AdminCopyReviewAudit)
async def get_copy_review_audit(
    agent_id: UUID, _admin: AdminDep, session: SessionDep
) -> AdminCopyReviewAudit:
    """Return the durable reason and attribution needed to explain an ATH hold."""
    row = await _get_review(session, agent_id)
    if row is None:
        raise HTTPException(status_code=404, detail="copy review not found")
    review, agent = row
    matched = (
        await session.get(Agent, review.original_duplicate_of)
        if review.original_duplicate_of
        else None
    )
    actions = await _review_actions(session, review.review_id)
    candidate_coldkey, reference_coldkey = await _review_coldkeys(
        session, agent, matched
    )
    return _audit(
        review,
        agent,
        matched,
        actions,
        miner_coldkey=candidate_coldkey,
        duplicate_of_coldkey=reference_coldkey,
        reference_release=(await _reference_releases(session, [(review, agent)])).get(
            review.review_id
        ),
    )


@router.get(
    "/copy-reviews/{agent_id}/current-comparison",
    response_model=AdminCopyReviewCurrentComparison,
)
async def get_copy_review_current_comparison(
    agent_id: UUID, _admin: AdminDep, session: SessionDep
) -> dict[str, object]:
    row = await _get_review(session, agent_id, with_anticopy=True)
    if row is None:
        raise HTTPException(status_code=404, detail="copy review not found")
    review, candidate_agent = row
    if (
        review.status != "pending"
        or candidate_agent.status != AgentStatus.ATH_PENDING_REVIEW
        or review.original_duplicate_of is None
    ):
        raise HTTPException(status_code=409, detail="current comparison unavailable")
    reference_agent = await session.get(
        Agent, review.original_duplicate_of, options=[undefer_group("anticopy")]
    )
    if reference_agent is None:
        raise HTTPException(status_code=409, detail="current comparison unavailable")
    candidate_scores = await list_scores_for_agent(
        session, agent_id=candidate_agent.agent_id
    )
    reference_scores = await list_scores_for_agent(
        session, agent_id=reference_agent.agent_id
    )
    candidate_coldkey = await get_miner_coldkey_for_agent(
        session, agent_id=candidate_agent.agent_id
    )
    reference_coldkey = await get_miner_coldkey_for_agent(
        session, agent_id=reference_agent.agent_id
    )
    candidate = _canonical_ledger_row(
        candidate_agent, candidate_scores, miner_coldkey=candidate_coldkey
    )
    reference = _canonical_ledger_row(
        reference_agent, reference_scores, miner_coldkey=reference_coldkey
    )
    if candidate is None or reference is None:
        raise HTTPException(status_code=409, detail="current comparison unavailable")
    comparison = compare_anti_copy_pair(candidate=candidate, reference=reference)
    return comparison.to_wire()


@router.post(
    "/copy-reviews/{agent_id}/open",
    response_model=AdminCopyReviewOpenResponse,
)
async def open_copy_review(
    agent_id: UUID,
    payload: AdminCopyReviewOpenRequest,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminCopyReviewOpenResponse:
    """Manually hold one exact scored artifact for benchmark-overfit review.

    The identity guards keep a stale Backroom tab from holding a replacement
    artifact or a submission whose score set changed after the operator's
    review. Scores remain durable; changing the agent status removes it from
    the emission-eligible ledger until an operator resolves the review.
    """
    return await open_review(agent_id, payload, session, x_admin_actor=x_admin_actor)


def _openable_statuses(*, allow_evaluating: bool) -> tuple[AgentStatus, ...]:
    if allow_evaluating:
        return (AgentStatus.SCORED, AgentStatus.LIVE, AgentStatus.EVALUATING)
    return (AgentStatus.SCORED, AgentStatus.LIVE)


async def open_review(
    agent_id: UUID,
    payload: AdminCopyReviewOpenRequest,
    session: AsyncSession,
    *,
    x_admin_actor: str | None,
    allow_evaluating: bool = False,
) -> AdminCopyReviewOpenResponse:
    """Open (or reopen) the ATH review behind :func:`open_copy_review`.

    ``allow_evaluating`` admits an agent still below scoring quorum. Only the
    batch rulings court passes it, and only for a reject that resolves in the
    same item, so a proven violation stops the remaining validator runs
    instead of waiting for them. A standalone hold stays scored/live only.
    """
    actor = x_admin_actor.strip() if x_admin_actor is not None else ""
    if not 1 <= len(actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    openable = _openable_statuses(allow_evaluating=allow_evaluating)

    async with session.begin():
        agent = await session.scalar(
            select(Agent)
            .options(undefer_group("anticopy"))
            .where(Agent.agent_id == agent_id)
            .with_for_update()
        )
        if agent is None:
            raise HTTPException(status_code=404, detail="agent not found")
        score_count = await session.scalar(
            select(func.count()).select_from(Score).where(Score.agent_id == agent_id)
        )
        score_count = int(score_count or 0)
        if agent.sha256 != payload.expected_sha256:
            raise HTTPException(status_code=409, detail="artifact sha256 changed")
        if score_count != payload.expected_score_count:
            raise HTTPException(status_code=409, detail="score count changed")

        existing = await session.scalar(
            select(AthReview).where(AthReview.agent_id == agent_id).with_for_update()
        )
        if existing is not None:
            evidence = existing.original_evidence
            provenance = existing.algorithm_provenance
            latest_reopen = await session.scalar(
                select(AthReviewAction)
                .where(
                    AthReviewAction.review_id == existing.review_id,
                    AthReviewAction.action == "reopen",
                )
                .order_by(
                    AthReviewAction.created_at.desc(),
                    AthReviewAction.action_id.desc(),
                )
                .limit(1)
            )
            reopened_hold = (
                latest_reopen is not None
                and latest_reopen.reason == payload.reason
                and latest_reopen.evidence.get("sha256") == payload.expected_sha256
                and latest_reopen.evidence.get("score_count")
                == payload.expected_score_count
            )
            same_hold = (
                existing.status == "pending"
                and agent.status == AgentStatus.ATH_PENDING_REVIEW
                and (
                    (
                        existing.original_reason == payload.reason
                        and evidence.get("sha256") == payload.expected_sha256
                        and evidence.get("score_count") == payload.expected_score_count
                        and provenance.get("review_kind") == "benchmark_overfit"
                    )
                    or reopened_hold
                )
            )
            if same_hold:
                return AdminCopyReviewOpenResponse(
                    review=_item(
                        existing,
                        agent,
                        actions=await _review_actions(session, existing.review_id),
                    ),
                    agent_status=agent.status.value,
                    idempotent=True,
                    reopened=latest_reopen is not None,
                )
            if existing.status != "resolved":
                raise HTTPException(status_code=409, detail="ATH review already exists")
            # A stranded review closed behind a terminal agent (SN-434) did
            # not ban it, so it is not a reject this path can withdraw.
            reconsidering_rejection = (
                existing.resolution == "reject"
                and agent.status == AgentStatus.BANNED
                and "terminal_close" not in (existing.algorithm_provenance or {})
            )
            if agent.status not in openable and not reconsidering_rejection:
                raise HTTPException(
                    status_code=409,
                    detail=f"agent is {agent.status.value}, not scored or live",
                )

            reopened_at = datetime.now(UTC)
            await preserve_desired_authority(session, now=reopened_at)
            previous_status = agent.status.value
            if reconsidering_rejection:
                # A rejected ATH review is the operation that put this exact
                # submission in BANNED. Reopening that same guarded review must
                # retain the status that a later clear should restore, rather
                # than recording BANNED as though it predated the review.
                previous_status = (
                    latest_reopen.evidence.get("previous_status")
                    if latest_reopen is not None
                    else existing.original_evidence.get("previous_status")
                )
                if previous_status not in {
                    AgentStatus.SCORED.value,
                    AgentStatus.LIVE.value,
                    AgentStatus.EVALUATING.value,
                }:
                    # Score-finalization copy holds never recorded
                    # previous_status: they fire instead of evaluating→scored.
                    # Default conservatively to scored so a rejected auto-copy
                    # hold can be reopened and cleared. Never invent live.
                    previous_status = AgentStatus.SCORED.value
            existing.status = "pending"
            existing.reopened_at = reopened_at
            existing.resolved_at = None
            existing.resolved_by = None
            existing.resolution = None
            existing.resolution_reason = None
            agent.status = AgentStatus.ATH_PENDING_REVIEW
            agent.duplicate_of = existing.original_duplicate_of
            agent.review_reason = existing.original_reason
            session.add(
                AthReviewAction(
                    action_id=uuid4(),
                    review_id=existing.review_id,
                    action="reopen",
                    reason=payload.reason,
                    actor=actor,
                    evidence={
                        "sha256": payload.expected_sha256,
                        "score_count": payload.expected_score_count,
                        "previous_status": previous_status,
                    },
                    created_at=reopened_at,
                )
            )
            await session.flush()
            return AdminCopyReviewOpenResponse(
                review=_item(
                    existing,
                    agent,
                    actions=await _review_actions(session, existing.review_id),
                ),
                agent_status=agent.status.value,
                idempotent=False,
                reopened=True,
            )

        if agent.status not in openable:
            raise HTTPException(
                status_code=409,
                detail=f"agent is {agent.status.value}, not scored or live",
            )

        opened_at = datetime.now(UTC)
        await preserve_desired_authority(session, now=opened_at)
        review = AthReview(
            review_id=uuid4(),
            agent_id=agent.agent_id,
            status="pending",
            opened_at=opened_at,
            original_duplicate_of=None,
            original_reason=payload.reason,
            original_policy_version=agent.screening_policy_version,
            original_evidence={
                "sha256": agent.sha256,
                "score_count": score_count,
                "previous_status": agent.status.value,
                "content_fingerprint_version": (agent.content_fingerprint or {}).get(
                    "v"
                ),
                "structural_fingerprint_version": (
                    agent.structural_fingerprint or {}
                ).get("v"),
                "prompt_fingerprint_version": (agent.prompt_fingerprint or {}).get("v"),
            },
            algorithm_provenance={
                "snapshot": "manual-admin-hold",
                "review_kind": "benchmark_overfit",
                "algorithm_version": "manual-ath-review-v1",
                "opened_by": actor,
                "backfilled": False,
                "opened_at_source": "admin-request",
            },
        )
        agent.status = AgentStatus.ATH_PENDING_REVIEW
        agent.duplicate_of = None
        agent.review_reason = payload.reason
        session.add(review)
        await session.flush()

    candidate_coldkey, _reference_coldkey = await _review_coldkeys(session, agent, None)
    return AdminCopyReviewOpenResponse(
        review=_item(review, agent, miner_coldkey=candidate_coldkey),
        agent_status=agent.status.value,
        idempotent=False,
        reopened=False,
    )


@router.post(
    "/copy-reviews/{agent_id}/resolve",
    response_model=AdminCopyReviewResolveResponse,
)
async def resolve_copy_review(
    agent_id: UUID,
    payload: AdminCopyReviewResolveRequest,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminCopyReviewResolveResponse:
    actor = x_admin_actor.strip() if x_admin_actor is not None else ""
    if not 1 <= len(actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    canonical = {"release": "clear", "ban": "reject"}.get(
        payload.resolution, payload.resolution
    )
    reconciled_quarantine_ids: list[UUID] = []
    async with session.begin():
        if canonical == "reject":
            # Take the screening resolvers' lock order (quarantine, then agent)
            # so a terminal ruling and a concurrent screening resolution of the
            # same agent serialize instead of deadlocking (ditto-subnet#2038).
            await lock_active_quarantines(session, agent_id=agent_id)
        row = await _get_review(session, agent_id, lock=True)
        if row is None:
            raise HTTPException(status_code=404, detail="copy review not found")
        review, agent = row
        matched = (
            await session.get(Agent, review.original_duplicate_of)
            if review.original_duplicate_of
            else None
        )
        if review.status == "resolved":
            if review.resolution != canonical:
                raise HTTPException(status_code=409, detail="review already resolved")
            candidate_coldkey, reference_coldkey = await _review_coldkeys(
                session, agent, matched
            )
            return AdminCopyReviewResolveResponse(
                review=_item(
                    review,
                    agent,
                    matched,
                    miner_coldkey=candidate_coldkey,
                    duplicate_of_coldkey=reference_coldkey,
                ),
                agent_status=agent.status.value,
                idempotent=True,
            )
        if agent.status != AgentStatus.ATH_PENDING_REVIEW:
            raise HTTPException(status_code=409, detail="agent is no longer held")
        if agent.duplicate_of != review.original_duplicate_of:
            raise HTTPException(
                status_code=409, detail="agent hold evidence no longer matches review"
            )
        if agent.review_reason != review.original_reason:
            raise HTTPException(
                status_code=409, detail="agent hold reason no longer matches review"
            )
        latest_reopen = await session.scalar(
            select(AthReviewAction)
            .where(
                AthReviewAction.review_id == review.review_id,
                AthReviewAction.action == "reopen",
            )
            .order_by(
                AthReviewAction.created_at.desc(), AthReviewAction.action_id.desc()
            )
            .limit(1)
        )
        previous_status = (
            latest_reopen.evidence.get("previous_status")
            if latest_reopen is not None
            else review.original_evidence.get("previous_status")
        )
        if canonical != "clear":
            await preserve_desired_authority(session, now=datetime.now(UTC))
        now = datetime.now(UTC)
        if canonical != "clear":
            agent.status = AgentStatus.BANNED
        elif previous_status == AgentStatus.LIVE.value:
            agent.status = AgentStatus.LIVE
        elif previous_status == AgentStatus.EVALUATING.value:
            # Rejected below quorum, then cleared: back to the validator queue,
            # never to a scored status its score set has not earned.
            agent.status = AgentStatus.EVALUATING
        else:
            agent.status = AgentStatus.SCORED
        if canonical == "reject":
            live_tickets = list(
                (
                    await session.scalars(
                        select(ValidatorTicket)
                        .where(
                            ValidatorTicket.agent_id == agent.agent_id,
                            ValidatorTicket.status == TicketStatus.ISSUED,
                            ValidatorTicket.deadline > now,
                        )
                        .with_for_update()
                    )
                ).all()
            )
            await expire_issued_tickets(
                session,
                tickets=live_tickets,
                now=now,
                context="ath_reject",
                action=ACTION_FORCE_EXPIRED,
                actor=actor,
                reason=payload.reason,
                request_id=review.review_id,
                compensate=False,
            )
        review.status = "resolved"
        review.resolved_at = now
        review.resolved_by = actor
        review.resolution = canonical
        review.resolution_reason = payload.reason
        action_id = uuid4()
        if canonical == "reject":
            # A terminal ruling must not leave an actionable-looking screening
            # quarantine behind: no guarded resolver could close it afterwards.
            # The closure cites this exact review and the reject action below.
            reconciled_quarantine_ids = await close_quarantines_for_terminal_ruling(
                session,
                agent=agent,
                ruling=TerminalRuling(
                    agent_status=agent.status.value,
                    artifact_sha256=agent.sha256,
                    ath_review_id=review.review_id,
                    ath_action_id=action_id,
                    ath_resolved_at=now,
                ),
                source="ath_ruling",
                actor=actor,
                reason=f"Closed by terminal ATH ruling: {payload.reason}",
                now=now,
            )
        action_evidence: dict[str, Any] = {"previous_status": previous_status}
        if reconciled_quarantine_ids:
            action_evidence["reconciled_quarantine_ids"] = [
                str(quarantine_id) for quarantine_id in reconciled_quarantine_ids
            ]
        session.add(
            AthReviewAction(
                action_id=action_id,
                review_id=review.review_id,
                action=canonical,
                reason=payload.reason,
                actor=actor,
                evidence=action_evidence,
                created_at=review.resolved_at,
            )
        )
        await session.flush()
    season_retest: AdminSeasonRetestOutcome | None = None
    if canonical == "clear":
        # Its own transaction, after the clear commits: the audit chain lock
        # is never taken while the agent row lock is held, and a failed
        # re-test write can never undo the ruling. A clear whose re-test did
        # not land is still caught by the next boundary's off-board catch-up.
        async with session.begin():
            season_retest = AdminSeasonRetestOutcome.model_validate(
                await queue_cleared_hold_retest(
                    session,
                    agent_id=agent_id,
                    review_id=review.review_id,
                    now=datetime.now(UTC),
                )
            )
        logger.info(
            "ATH clear %s by %s: season re-test %s",
            agent_id,
            actor,
            season_retest.model_dump(exclude_none=True),
        )
    candidate_coldkey, reference_coldkey = await _review_coldkeys(
        session, agent, matched
    )
    return AdminCopyReviewResolveResponse(
        review=_item(
            review,
            agent,
            matched,
            miner_coldkey=candidate_coldkey,
            duplicate_of_coldkey=reference_coldkey,
        ),
        agent_status=agent.status.value,
        idempotent=False,
        reconciled_quarantine_ids=reconciled_quarantine_ids,
        season_retest=season_retest,
    )


@router.post(
    "/copy-reviews/{agent_id}/attest",
    response_model=AdminCopyReviewResolveResponse,
)
async def attest_copy_review(
    agent_id: UUID,
    payload: AdminCopyReviewOpenRequest,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminCopyReviewResolveResponse:
    """Record a board-review CLEAR on an unheld scored or live agent.

    A board review that finds no violation used to have no write path short
    of holding the agent first (``open``) and clearing it afterwards, which
    takes a paid row -- and for the champion, the crown -- off the board
    between the two calls. This records the same terminal ``clear`` directly.
    """
    return await attest_review(agent_id, payload, session, x_admin_actor=x_admin_actor)


async def attest_review(
    agent_id: UUID,
    payload: AdminCopyReviewOpenRequest,
    session: AsyncSession,
    *,
    x_admin_actor: str | None,
) -> AdminCopyReviewResolveResponse:
    """Write a resolved-``clear`` review for an exact scored/live artifact.

    The agent's status, score set and board position are untouched, so the
    crown cannot move. Only an agent with no ATH review row is attested: an
    existing clear answers idempotently, and a pending or rejected review is
    refused so this never resolves a hold (use ``resolve``) or overrides a
    ban. A later ``open`` reopens this row like any other resolved clear, so a
    subsequent hold or reject still lands and supersedes the attestation.
    """
    actor = x_admin_actor.strip() if x_admin_actor is not None else ""
    if not 1 <= len(actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")

    async with session.begin():
        agent = await session.scalar(
            select(Agent)
            .options(undefer_group("anticopy"))
            .where(Agent.agent_id == agent_id)
            .with_for_update()
        )
        if agent is None:
            raise HTTPException(status_code=404, detail="agent not found")
        score_count = int(
            await session.scalar(
                select(func.count())
                .select_from(Score)
                .where(Score.agent_id == agent_id)
            )
            or 0
        )
        if agent.sha256 != payload.expected_sha256:
            raise HTTPException(status_code=409, detail="artifact sha256 changed")
        if score_count != payload.expected_score_count:
            raise HTTPException(status_code=409, detail="score count changed")

        existing = await session.scalar(
            select(AthReview).where(AthReview.agent_id == agent_id).with_for_update()
        )
        scored_or_live = agent.status in (AgentStatus.SCORED, AgentStatus.LIVE)
        if (
            existing is not None
            and existing.status == "resolved"
            and existing.resolution == "clear"
            and scored_or_live
            and is_automated_clear_actor(existing.resolved_by)
        ):
            # An owner-link or platform auto-clear is not a board review
            # (#2911). Promote it in place to this operator's attestation:
            # the row stays resolved clear and the agent never leaves the
            # board, and the action log keeps what it was promoted from.
            now = datetime.now(UTC)
            promoted_from = {
                "promoted_from_actor": existing.resolved_by,
                "promoted_from_resolved_at": (
                    existing.resolved_at.isoformat()
                    if existing.resolved_at is not None
                    else None
                ),
                "promoted_from_reason": existing.resolution_reason,
            }
            existing.resolved_by = actor
            existing.resolved_at = now
            existing.resolution_reason = payload.reason
            session.add(
                AthReviewAction(
                    action_id=uuid4(),
                    review_id=existing.review_id,
                    action="clear",
                    reason=payload.reason,
                    actor=actor,
                    evidence={
                        "sha256": agent.sha256,
                        "score_count": score_count,
                        "previous_status": agent.status.value,
                        "hold_free": True,
                        "board_attestation": True,
                        **promoted_from,
                    },
                    created_at=now,
                )
            )
            await session.flush()
            promoted_actions = await _review_actions(session, existing.review_id)
            candidate_coldkey, _reference_coldkey = await _review_coldkeys(
                session, agent, None
            )
            return AdminCopyReviewResolveResponse(
                review=_item(
                    existing,
                    agent,
                    actions=promoted_actions,
                    miner_coldkey=candidate_coldkey,
                ),
                agent_status=agent.status.value,
                idempotent=False,
            )
        if existing is not None:
            if (
                existing.status == "resolved"
                and existing.resolution == "clear"
                and scored_or_live
            ):
                # A replay answers exactly what the first write answered,
                # including the payment-time coldkey.
                candidate_coldkey, _reference_coldkey = await _review_coldkeys(
                    session, agent, None
                )
                return AdminCopyReviewResolveResponse(
                    review=_item(
                        existing,
                        agent,
                        actions=await _review_actions(session, existing.review_id),
                        miner_coldkey=candidate_coldkey,
                    ),
                    agent_status=agent.status.value,
                    idempotent=True,
                )
            if existing.status == "pending":
                raise HTTPException(
                    status_code=409,
                    detail="ATH review is pending; resolve the hold instead",
                )
            raise HTTPException(
                status_code=409,
                detail=f"review already resolved {existing.resolution}",
            )
        if not scored_or_live:
            raise HTTPException(
                status_code=409,
                detail=f"agent is {agent.status.value}, not scored or live",
            )

        now = datetime.now(UTC)
        evidence = {
            "sha256": agent.sha256,
            "score_count": score_count,
            "previous_status": agent.status.value,
            "hold_free": True,
        }
        review = AthReview(
            review_id=uuid4(),
            agent_id=agent.agent_id,
            status="resolved",
            opened_at=now,
            resolved_at=now,
            resolved_by=actor,
            resolution="clear",
            resolution_reason=payload.reason,
            original_duplicate_of=None,
            original_reason=payload.reason,
            original_policy_version=agent.screening_policy_version,
            original_evidence={
                **evidence,
                "content_fingerprint_version": (agent.content_fingerprint or {}).get(
                    "v"
                ),
                "structural_fingerprint_version": (
                    agent.structural_fingerprint or {}
                ).get("v"),
                "prompt_fingerprint_version": (agent.prompt_fingerprint or {}).get("v"),
            },
            algorithm_provenance={
                "snapshot": "board-review-attestation",
                "review_kind": "benchmark_overfit",
                "algorithm_version": "board-attestation-v1",
                "opened_by": actor,
                "backfilled": False,
                "opened_at_source": "admin-request",
                "hold_free": True,
            },
        )
        session.add(review)
        # Flush the review before its action: the action's review_id foreign
        # key needs the parent row, and both share this one transaction.
        await session.flush()
        session.add(
            AthReviewAction(
                action_id=uuid4(),
                review_id=review.review_id,
                action="clear",
                reason=payload.reason,
                actor=actor,
                evidence=evidence,
                created_at=now,
            )
        )
        await session.flush()
        actions = await _review_actions(session, review.review_id)

    candidate_coldkey, _reference_coldkey = await _review_coldkeys(session, agent, None)
    return AdminCopyReviewResolveResponse(
        review=_item(review, agent, actions=actions, miner_coldkey=candidate_coldkey),
        agent_status=agent.status.value,
        idempotent=False,
    )


async def _open_inspector(agent: Agent, storage: S3StorageClient) -> TarSourceInspector:
    """Fetch one agent's stored tarball, verify its digest, open a bounded reader."""
    try:
        tar_bytes = await storage.get_object(
            key=f"{agent.agent_id}/agent.tar.gz", max_bytes=MAX_TARBALL_BYTES
        )
    except ObjectDownloadFailedError as error:
        raise HTTPException(
            status_code=502, detail="artifact is unavailable in storage"
        ) from error

    def _verify_and_open() -> TarSourceInspector:
        if hashlib.sha256(tar_bytes).hexdigest() != agent.sha256:
            raise HTTPException(
                status_code=502, detail="stored artifact does not match its digest"
            )
        return TarSourceInspector(tar_bytes)

    try:
        return await asyncio.to_thread(_verify_and_open)
    except SourceInspectError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@dataclass(frozen=True)
class _DiffPair:
    candidate: Agent
    reference: Agent
    candidate_inspector: TarSourceInspector
    reference_inspector: TarSourceInspector
    candidate_snapshot: TextSnapshot
    reference_snapshot: TextSnapshot

    @property
    def omitted(self) -> set[str]:
        """Paths the bounded read skipped in EITHER artifact: not compared."""
        return {
            *self.candidate_snapshot.omitted_paths,
            *self.reference_snapshot.omitted_paths,
        }


async def _read_skipped(inspector: TarSourceInspector, path: str) -> str:
    """Read one file the combined snapshot budget skipped, on its own."""
    try:
        return await asyncio.to_thread(inspector.read_full_text, path)
    except SourceInspectError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


async def _load_diff_pair(
    candidate: Agent, reference: Agent, storage: S3StorageClient
) -> _DiffPair:
    """Fetch, digest-verify, and snapshot both artifacts of one diff pair.

    Both tarballs are fetched, digest-verified, and read in one pass each; the
    per-file text maps feed either the manifest or a single-file unified diff,
    and each snapshot names the files its bounded read skipped.
    """
    candidate_inspector = await _open_inspector(candidate, storage)
    reference_inspector = await _open_inspector(reference, storage)
    candidate_snapshot, reference_snapshot = await asyncio.gather(
        asyncio.to_thread(candidate_inspector.read_text_snapshot),
        asyncio.to_thread(reference_inspector.read_text_snapshot),
    )
    return _DiffPair(
        candidate=candidate,
        reference=reference,
        candidate_inspector=candidate_inspector,
        reference_inspector=reference_inspector,
        candidate_snapshot=candidate_snapshot,
        reference_snapshot=reference_snapshot,
    )


async def _diff_pair(
    agent_id: UUID, session: AsyncSession, storage: S3StorageClient
) -> _DiffPair:
    """Load the held agent, its matched reference, and both text snapshots."""
    row = await _get_review(session, agent_id)
    if row is None:
        raise HTTPException(status_code=404, detail="copy review not found")
    review, candidate_agent = row
    if review.original_duplicate_of is None:
        raise HTTPException(
            status_code=409, detail="review has no matched reference to diff against"
        )
    reference_agent = await session.get(Agent, review.original_duplicate_of)
    if reference_agent is None:
        raise HTTPException(
            status_code=409, detail="matched reference agent no longer exists"
        )
    return await _load_diff_pair(candidate_agent, reference_agent, storage)


async def _lineage_diff_pair(
    agent_id: UUID,
    reference_agent_id: UUID,
    session: AsyncSession,
    storage: S3StorageClient,
) -> _DiffPair:
    """Load any two distinct agents and both text snapshots, no review needed.

    Artifact scope: the pair is exactly the two stored submissions named by id,
    whatever their status or review history. A missing agent row is a 404; a
    stored artifact that cannot be fetched or verified keeps the copy-review
    diff's 502/422 semantics from :func:`_open_inspector`.
    """
    if agent_id == reference_agent_id:
        raise HTTPException(
            status_code=400, detail="reference_agent_id must differ from agent_id"
        )
    candidate_agent = await session.get(Agent, agent_id)
    if candidate_agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    reference_agent = await session.get(Agent, reference_agent_id)
    if reference_agent is None:
        raise HTTPException(status_code=404, detail="reference agent not found")
    return await _load_diff_pair(candidate_agent, reference_agent, storage)


async def _audit_diff_pair(
    session: AsyncSession,
    *,
    request: Request,
    actor: str,
    endpoint: str,
    candidate: Agent,
    reference: Agent,
    path: str | None = None,
) -> None:
    """Record one audit row per agent whose source this diff exposed.

    Both sides of a source diff are real miner source. Writing a row for
    each -- tagged with the role it played -- is what lets the agent-scoped
    index answer "who read this submission's source" for the *reference* agent,
    who never asked to be part of anyone else's review.
    """
    for role, agent, counterpart in (
        ("candidate", candidate, reference),
        ("reference", reference, candidate),
    ):
        await record_artifact_fetch(
            session,
            agent_id=agent.agent_id,
            endpoint=endpoint,
            requester_kind="admin",
            requester_id=actor,
            artifact_sha256=agent.sha256,
            source_ip=client_ip(request),
            detail=request_detail(
                request,
                role=role,
                counterpart_agent_id=str(counterpart.agent_id),
                path=path,
            ),
        )


def _require_actor(x_admin_actor: str | None) -> str:
    if x_admin_actor is None or not 1 <= len(x_admin_actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    return x_admin_actor


async def _source_diff_manifest(pair: _DiffPair) -> AdminSourceDiffManifest:
    """Classify every compared path in the pair (reference -> candidate)."""
    manifest = await asyncio.to_thread(
        build_source_diff_manifest,
        pair.candidate_snapshot.texts,
        pair.reference_snapshot.texts,
        omitted=sorted(pair.omitted),
    )
    return AdminSourceDiffManifest(
        agent_id=pair.candidate.agent_id,
        reference_agent_id=pair.reference.agent_id,
        candidate_sha256=pair.candidate.sha256,
        reference_sha256=pair.reference.sha256,
        **manifest,  # type: ignore[arg-type]
    )


async def _source_diff_file_detail(
    pair: _DiffPair, normalized: str
) -> AdminSourceDiffFileDetail:
    """Bounded unified diff (reference -> candidate) for one normalized path."""
    # Match the manifest: files skipped on either side are out of the pairing.
    candidate_text, reference_text, _ = without_omitted(
        pair.candidate_snapshot.texts, pair.reference_snapshot.texts, pair.omitted
    )
    if normalized in pair.omitted:
        # The requested file itself was skipped by the combined budget. Read it
        # on its own from each side that has it, so the diff compares the real
        # bodies instead of reporting a one-sided add or delete.
        for inspector, snapshot, texts in (
            (pair.candidate_inspector, pair.candidate_snapshot, candidate_text),
            (pair.reference_inspector, pair.reference_snapshot, reference_text),
        ):
            if normalized in snapshot.texts:
                texts[normalized] = snapshot.texts[normalized]
            elif normalized in snapshot.omitted_paths:
                texts[normalized] = await _read_skipped(inspector, normalized)
    try:
        detail = await asyncio.to_thread(
            unified_diff_for_file, normalized, candidate_text, reference_text
        )
    except KeyError as error:
        raise HTTPException(
            status_code=404, detail=f"no file at {normalized!r} in either artifact"
        ) from error
    return AdminSourceDiffFileDetail(
        agent_id=pair.candidate.agent_id,
        reference_agent_id=pair.reference.agent_id,
        **detail,  # type: ignore[arg-type]
    )


@router.get(
    "/copy-reviews/{agent_id}/source-diff",
    response_model=AdminSourceDiffManifest,
)
async def get_copy_review_source_diff(
    agent_id: UUID,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    storage: StorageDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminSourceDiffManifest:
    """Per-file diff manifest between a held agent and the agent it copied.

    Classifies every path as added / removed / modified / identical / renamed
    with change stats so an operator can see at a glance which files were copied
    verbatim, which were altered, and which were only moved. Unified-diff
    bodies come from the per-file endpoint. Readable files the bounded source
    read skipped in either artifact are listed in ``omitted_paths``, never
    classified as added or removed.
    """
    actor = _require_actor(x_admin_actor)
    pair = await _diff_pair(agent_id, session, storage)
    response = await _source_diff_manifest(pair)
    logger.info(
        "admin_actor=%s viewed copy-review source diff agent_id=%s reference_id=%s",
        actor,
        agent_id,
        pair.reference.agent_id,
    )
    # This route reads BOTH artifacts, so it writes one row per agent. A later
    # "who read this agent's source" query must find the fetch whether the agent
    # was the held candidate or the reference it was diffed against.
    await _audit_diff_pair(
        session,
        request=request,
        actor=actor,
        endpoint=ENDPOINT_ADMIN_COPY_REVIEW_DIFF,
        candidate=pair.candidate,
        reference=pair.reference,
    )
    return response


@router.get(
    "/copy-reviews/{agent_id}/source-diff/file",
    response_model=AdminSourceDiffFileDetail,
)
async def get_copy_review_source_diff_file(
    agent_id: UUID,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    storage: StorageDep,
    path: Annotated[str, Query(min_length=1, max_length=240)],
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminSourceDiffFileDetail:
    """Bounded unified diff (reference -> candidate) for one file in the pair."""
    actor = _require_actor(x_admin_actor)
    normalized = path.removeprefix("./")
    pair = await _diff_pair(agent_id, session, storage)
    response = await _source_diff_file_detail(pair, normalized)
    logger.info(
        "admin_actor=%s viewed copy-review file diff agent_id=%s path=%s",
        actor,
        agent_id,
        normalized,
    )
    await _audit_diff_pair(
        session,
        request=request,
        actor=actor,
        endpoint=ENDPOINT_ADMIN_COPY_REVIEW_DIFF_FILE,
        candidate=pair.candidate,
        reference=pair.reference,
        path=normalized,
    )
    return response


@router.get(
    "/agents/{agent_id}/lineage-source-diff",
    response_model=AdminSourceDiffManifest,
)
async def get_lineage_source_diff(
    agent_id: UUID,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    storage: StorageDep,
    reference_agent_id: Annotated[UUID, Query()],
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminSourceDiffManifest:
    """Per-file diff manifest between any two stored agents (reference -> agent).

    The copy-review diff only pairs a held agent with its matched reference.
    Lineage review needs any pair -- typically a resubmission against the
    rejected ancestor it claims to have fixed -- so this route takes both ids
    explicitly and needs no review row. Same manifest shape, rename handling,
    size bounds, and omitted-path reporting as the copy-review diff, and the
    same two-row artifact-fetch audit under its own endpoint name.
    """
    actor = _require_actor(x_admin_actor)
    pair = await _lineage_diff_pair(agent_id, reference_agent_id, session, storage)
    response = await _source_diff_manifest(pair)
    logger.info(
        "admin_actor=%s viewed lineage source diff agent_id=%s reference_id=%s",
        actor,
        agent_id,
        reference_agent_id,
    )
    await _audit_diff_pair(
        session,
        request=request,
        actor=actor,
        endpoint=ENDPOINT_ADMIN_LINEAGE_DIFF,
        candidate=pair.candidate,
        reference=pair.reference,
    )
    return response


@router.get(
    "/agents/{agent_id}/lineage-source-diff/file",
    response_model=AdminSourceDiffFileDetail,
)
async def get_lineage_source_diff_file(
    agent_id: UUID,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    storage: StorageDep,
    reference_agent_id: Annotated[UUID, Query()],
    path: Annotated[str, Query(min_length=1, max_length=240)],
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminSourceDiffFileDetail:
    """Bounded unified diff (reference -> agent) for one file of any agent pair."""
    actor = _require_actor(x_admin_actor)
    normalized = path.removeprefix("./")
    pair = await _lineage_diff_pair(agent_id, reference_agent_id, session, storage)
    response = await _source_diff_file_detail(pair, normalized)
    logger.info(
        "admin_actor=%s viewed lineage file diff agent_id=%s reference_id=%s path=%s",
        actor,
        agent_id,
        reference_agent_id,
        normalized,
    )
    await _audit_diff_pair(
        session,
        request=request,
        actor=actor,
        endpoint=ENDPOINT_ADMIN_LINEAGE_DIFF_FILE,
        candidate=pair.candidate,
        reference=pair.reference,
        path=normalized,
    )
    return response


@router.get(
    "/screening-attempts/{attempt_id}/review-lineage",
    response_model=ReviewLineagePacket,
    responses={
        404: {"description": "No attempt with this id."},
        409: {
            "description": (
                "The attempt has no lineage parent or bound packet, or the "
                "packet can no longer be rebuilt identically."
            )
        },
    },
)
async def get_screening_review_lineage(
    attempt_id: UUID,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    storage: StorageDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> ReviewLineagePacket:
    """Rebuild the lineage packet one screening attempt was reviewed with.

    Returns the same packet the worker fetched: parent, history, rulings,
    prior findings and the bounded source diff. When the attempt bound a
    digest and the rebuilt packet differs (a ruling landed since), the route
    answers 409 rather than show a packet the reviewer never saw.
    """
    actor = _require_actor(x_admin_actor)
    attempt = await session.get(ScreeningAttempt, attempt_id)
    if attempt is None:
        raise HTTPException(status_code=404, detail="screening attempt not found")
    if attempt.lineage_parent_agent_id is None:
        raise HTTPException(status_code=409, detail="attempt has no lineage parent")
    agent = await session.get(Agent, attempt.agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    try:
        packet = await build_review_lineage_packet(
            session, storage, agent=agent, attempt=attempt
        )
    except ReviewLineageUnavailableError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    if attempt.lineage_packet_sha256 is None:
        # The worker binds the digest only once it holds a packet; without one
        # the reviewer saw no lineage context, so a rebuilt packet is not what
        # was reviewed.
        raise HTTPException(
            status_code=409, detail="the attempt never bound a lineage packet"
        )
    if attempt.lineage_packet_sha256 != packet.packet_sha256:
        raise HTTPException(
            status_code=409,
            detail="the bound packet changed after review; history has moved",
        )
    parent = await session.get(Agent, attempt.lineage_parent_agent_id)
    logger.info("admin_actor=%s viewed review lineage attempt_id=%s", actor, attempt_id)
    if parent is not None:
        await _audit_diff_pair(
            session,
            request=request,
            actor=actor,
            endpoint=ENDPOINT_ADMIN_REVIEW_LINEAGE,
            candidate=agent,
            reference=parent,
        )
    return packet
