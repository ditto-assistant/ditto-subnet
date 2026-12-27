"""Screener-facing endpoints — the cheap pre-evaluation gate.

The worker in the private ``ditto-screener`` repository drains freshly uploaded agents,
does a lint + compile + build check on each tarball, and reports a verdict.
A pass promotes the agent ``uploaded -> evaluating`` so the validator queue
picks it up. A deterministic submission failure becomes ``rejected``; a
    infrastructure failure becomes parked ``screening_failed`` work.

The platform stays thin: it owns the state machine + the queue only. The build
check lives in the worker. These endpoints mirror ``/validator/*`` so the two
workers look identical to an operator.

Lifecycle + scope decisions (documented so they're easy to revisit):

- **Queue = new uploads and explicitly authorized manual retries.**
  Two-score provisional contenders drain by score so likely winners can reach
  quorum; other submissions drain by fewest accepted scores, then arrival order.
- **Verdict is a direct promotion.** A pass sets ``evaluating`` (not
  ``screening_passed``). A deterministic fail sets ``rejected``; an
  infrastructure fail parks as ``screening_failed``. Re-reporting the same
  verdict is idempotent; a conflicting or late verdict is a 409.
- **Dedicated auth.** Every request carries a bearer token and the configured
  screener hotkey. Result POSTs additionally verify the hotkey's sr25519
  signature over the verdict and its policy version.
- **Every verdict names the caller's claimed attempt.** A result without an
  ``attempt_id``, or naming an attempt that is not this caller's claim for this
  agent and policy version, is a 409 with no state change.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import functools
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
)
from sqlalchemy import exists, func, or_, select, true, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models import (
    ArtifactResponse,
    EffectiveScreenerNodeChannelSettings,
    EffectiveScreenerProviderSettings,
    ScreenedImageAbortRequest,
    ScreenedImageAbortResponse,
    ScreenedImageCompleteRequest,
    ScreenedImageCompleteResponse,
    ScreenedImagePartRequest,
    ScreenedImagePartResponse,
    ScreenedImageUploadRequest,
    ScreenedImageUploadResponse,
    ScreenerBootstrapGrantRequest,
    ScreenerBootstrapGrantResponse,
    ScreenerCapacitySnapshotRequest,
    ScreenerCapacitySnapshotResponse,
    ScreenerControllerFenceRequest,
    ScreenerControllerNodesResponse,
    ScreenerControllerNodeState,
    ScreenerHeartbeatRequest,
    ScreenerHeartbeatResponse,
    ScreenerNodeCredentialResponse,
    ScreenerNodeJobClaimRequest,
    ScreenerNodeJobUpdateRequest,
    ScreenerNodeRefreshRequest,
    ScreenerNodeRegistrationRequest,
    ScreenerNodeRuntimeResultRequest,
    ScreenerNodeStatusRequest,
    ScreenerQueueItem,
    ScreenerQueueResponse,
    ScreenerReviewSettingsOverride,
    ScreenResultRequest,
    ScreenResultResponse,
)
from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.screener import (
    ProbeBatteryObservationRequest,
    ScreeningVerificationReceiptRequest,
    ShadowReviewObservationRequest,
    ShadowReviewObservationResponse,
)
from ditto.api_models.screener_fanout_shadow import (
    FanoutShadowCompleteRequest,
    FanoutShadowCompleteResponse,
    FanoutShadowSourceResponse,
)
from ditto.api_models.screener_nodes import (
    SubmissionImageBuildClaimResponse,
    SubmissionImageBuildClaimView,
    SubmissionImageBuildControllerStatusResponse,
    SubmissionRuntimeArtifactClaimResponse,
    SubmissionRuntimeArtifactResponse,
    SubmissionSourceReviewClaimResponse,
    SubmissionSourceReviewClaimView,
    SubmissionSourceReviewCompleteRequest,
    SubmissionSourceReviewCompleteResponse,
    SubmissionSourceReviewControllerStatusResponse,
    SubmissionSourceReviewSourceResponse,
    TrustedImageBuildCreateRequest,
    TrustedImageBuildStatus,
    TrustedImageBuildUpdateRequest,
    TrustedImageBuildView,
)
from ditto.api_models.screener_provider_settings import ScreenerProviderSettings
from ditto.api_models.screener_review_settings import (
    INTEGRITY_DOUBLE_CHECK_SCOPE,
    EffectiveScreenerReviewSettings,
    ScreenerReviewSettings,
    is_l2_report_canary_scope,
    policy_manifest_digest,
    review_settings_checksum,
)
from ditto.api_models.system_health import (
    fleet_release_signing_token,
    host_specs_signing_token,
    system_metrics_signing_token,
)
from ditto.api_server.artifact_audit import client_ip, request_detail
from ditto.api_server.attestation import expected_netuid
from ditto.api_server.benchmark_rollout import refresh_rolling_qualification
from ditto.api_server.datapipeline import DatasetGenerator
from ditto.api_server.deferred_source_review import (
    DEFERRED_MECHANICAL_REASON,
    DEFERRED_REVIEW_KIND,
    INCONCLUSIVE_REASON_CODE,
)
from ditto.api_server.dependencies import (
    get_dataset_generator,
    get_session,
    get_storage_client,
)
from ditto.api_server.endpoints.retrieval import AgentNotFoundError
from ditto.api_server.endpoints.validator import (
    ChainDep,
    _verify_signature,
)
from ditto.api_server.onchain_seed import derive_seed
from ditto.api_server.queue_policy_settings import resolve_queue_policy_settings
from ditto.api_server.review_lineage import (
    ReviewLineageContext,
    ReviewLineageUnavailableError,
    assemble_review_lineage_packet,
    choose_reference_packet,
    load_review_lineage,
    read_declared_references,
)
from ditto.api_server.scored_runtime_evidence import scored_runtime_evidence_for_lease
from ditto.api_server.screener_node_identity import is_enrolled_node_heartbeat_instance
from ditto.api_server.screener_policy_activation import (
    EffectiveScreenerPolicy,
    resolve_screener_policy_activation,
)
from ditto.api_server.screening_inconclusive import (
    INCONCLUSIVE_OPERATOR_REVIEW_PUBLIC_REASON,
    INCONCLUSIVE_RETRY_PUBLIC_REASON,
    inconclusive_requires_operator_review,
)
from ditto.api_server.storage import (
    ObjectDownloadFailedError,
    ObjectNotFoundError,
    ObjectUploadFailedError,
    S3StorageClient,
)
from ditto.chain import ChainError
from ditto.db.models import (
    Agent,
    AthReview,
    AthReviewAction,
    BenchmarkDataset,
    BenchmarkRollout,
    BenchmarkRolloutMember,
    ProviderOutageCircuit,
    ScoredPolicyRescreenRelease,
    ScreenedImageUpload,
    ScreenerCapacityEvent,
    ScreenerCapacitySnapshot,
    ScreenerFanoutShadowReview,
    ScreenerHeartbeat,
    ScreenerNode,
    ScreenerNodeBootstrapGrant,
    ScreenerPolicyActivation,
    ScreenerProbeBattery,
    ScreenerReviewSettingsRevision,
    ScreenerShadowReview,
    ScreeningAttempt,
    ScreeningQuarantine,
    ScreeningReviewUsage,
    ScreeningVerificationReceipt,
    SubmissionImageBuild,
    SubmissionSourceReview,
    TrustedImageBuild,
)
from ditto.db.queries.agents import get_agent_by_id
from ditto.db.queries.artifact_fetch_audit import (
    ENDPOINT_SCREENER_ARTIFACT,
    ENDPOINT_SCREENER_FANOUT_SHADOW,
    ENDPOINT_SCREENER_REVIEW_LINEAGE,
    ENDPOINT_SCREENER_RUNTIME_SMOKE,
    ENDPOINT_SCREENER_SOURCE_REVIEW,
    record_artifact_fetch,
)
from ditto.db.queries.benchmark_rollout import arrival_bench_version
from ditto.db.queries.heartbeats import (
    prune_stale_screener_heartbeats,
    upsert_screener_heartbeat,
)
from ditto.db.queries.moderation_audit import (
    ACTION_ARTIFACT_SUPERSESSION,
    record_moderation_audit_if_enabled,
)
from ditto.db.queries.review_lineage import resolve_declared_references
from ditto.db.queries.screener_capacity import (
    screener_fallback_active,
    screener_gcp_fallback_allowed,
)
from ditto.db.queries.screener_node_settings import (
    resolve_screener_node_channel_settings,
)
from ditto.db.queries.screener_provider_settings import (
    resolve_screener_provider_settings,
)
from ditto.db.queries.screening import (
    POLICY_ONLY_RESCREEN_REASON,
    claim_screening_attempts,
    get_screening_attempt,
    infra_retry_agent_admitted,
    prerequisite_screening_predicates,
    screening_priority_order,
    screening_score_aggregates,
    sweep_screening_leases,
    try_acquire_screening_claim_lock,
)
from ditto.db.queries.screening_infra_retry import INFRA_AUTO_RETRY_REASON_CODES
from ditto.db.queries.screening_review_events import append_automated_review_event
from ditto.db.queries.validator_auth import (
    ValidatorRequestReplayError,
    consume_validator_nonce,
    nonce_expires_at,
)
from ditto_screening_protocol import (
    SCREENING_POLICY_VERSION,
    AdjudicationCompletionReceipt,
    ReviewLineagePacket,
    ScoredRuntimeEvidenceLease,
    ScreeningReviewUsageRequest,
    ScreeningReviewUsageResponse,
    ScreenResultOutcome,
    SourceReviewFinding,
    completion_receipt_signing_message,
    verdict_signing_message,
)
from ditto_screening_protocol.mechanical_verification import (
    MECHANICAL_PROFILE_SHA256,
    mechanical_evidence_sha256,
)
from ditto_screening_protocol.models import source_review_invariants_for_policy
from ditto_screening_protocol.private_failure import (
    PRIVATE_FAILURE_DETAIL_LIMIT,
    PRIVATE_FAILURE_LOG_TAIL_LIMIT,
    private_failure_text,
)
from ditto_screening_protocol.reason_codes import (
    DOCKER_BUILD_INFRASTRUCTURE,
    EXECUTOR_ISOLATION_UNAVAILABLE,
    IMAGE_UPLOAD_PLATFORM_UNAVAILABLE,
    L2_LATE_RESULT,
    L2_RUNTIME_EVIDENCE_UNAVAILABLE,
    SOURCE_REVIEW_ADJUDICATOR_KEY_UNAVAILABLE,
    SOURCE_REVIEW_CONFIRMED_VIOLATION,
    STATIC_MALICIOUS_SOURCE,
    TOOL_CATALOG_CONTEXT_OVERFLOW,
    WORKER_CLAIM_NOT_STARTED,
)

if TYPE_CHECKING:
    from ditto.chain import ChainClient


logger = logging.getLogger(__name__)

# Public text for a legacy mechanical-admission pass. Source review is retired
# (owner decision, 2026-11-07): build and safety checks are the whole screen,
# so nothing is deferred and no later review can hold the submission.
MECHANICAL_ADMISSION_PUBLIC_REASON = (
    "Build and safety checks passed; admitted for scoring"
)

router = APIRouter(prefix="/screener", tags=["screener"])


async def _required_policy(
    session: AsyncSession,
) -> EffectiveScreenerPolicy:
    """The screening-policy version the queue requires right now.

    The deployed build implements every version up to its built-in constant,
    but the required version rises only when a scheduled activation is due
    (``/admin/screener-policy-activation``): miners get equal notice that the
    rules changed, and workers screen under — and stamp outcomes with — the
    required version, not merely the newest one they ship.
    """
    caller_transaction = session.in_transaction()
    policy = await resolve_screener_policy_activation(session)
    if not caller_transaction:
        # The read auto-began a transaction; end it so a caller that follows up
        # with its own explicit ``session.begin()`` is valid. Never roll back a
        # caller-owned transaction.
        await session.rollback()
    return policy


async def _legacy_gcp_claim_is_authorized(
    session: AsyncSession, *, now: datetime
) -> bool:
    """Route authenticated legacy GCP workers through the watchdog safety net.

    A missing, stale or unready controller permits GCP overflow only while
    current operator policy allows it. Fresh, ready controllers still own the
    bounded target and must match the current provider revision. Registered
    nodes retain their separate per-node admission limits below.
    """
    revision, settings = await resolve_screener_provider_settings(
        session, environment="prod"
    )
    if not await screener_gcp_fallback_allowed(
        session, environment="prod", settings=settings
    ):
        return False
    snapshot = await session.scalar(
        select(ScreenerCapacitySnapshot)
        .where(ScreenerCapacitySnapshot.environment == "prod")
        .with_for_update()
    )
    fallback_active, _ = screener_fallback_active(snapshot, now)
    if fallback_active:
        return True
    assert snapshot is not None
    return snapshot.provider_settings_revision == revision and snapshot.gce_target > 0


# How long a pre-signed artifact URL stays valid (mirrors the validator's).
_ARTIFACT_URL_TTL = timedelta(minutes=5)
_SCREENED_IMAGE_UPLOAD_TTL = timedelta(minutes=15)
_SCREENED_IMAGE_PART_SIZE = 64 * 1024**2
# One screening attempt: download + Docker build + serve/health + bounded source
# review + image export + multipart upload. Renewable workers carry only a short
# liveness window; every accepted signed heartbeat from the job holding the
# attempt keeps that window ahead of active work, even while one long stage
# (build, L2, the court) does not advance. Renewal never extends an attempt past
# a hard lifetime derived from its bound review budgets, so a live but stuck
# worker still expires instead of holding the agent forever.
# Legacy workers derive a fixed local deadline and cannot consume renewals.
# Keep their old lease until the fleet rolls, while new workers explicitly opt
# into a short lease extended by accepted signed progress heartbeats.
_LEGACY_SCREENING_LEASE_TTL = timedelta(minutes=70)
_RENEWABLE_SCREENING_LEASE_TTL = timedelta(minutes=10)
# Hard attempt lifetime = source review + L2 (+ court when enabled) budgets plus
# this allowance for build, runtime, image export, and upload.
_SCREENING_NON_REVIEW_ALLOWANCE = timedelta(minutes=45)
_UNBOUND_SCREENING_LIFETIME_CAP = timedelta(minutes=150)
_SCREENER_PROGRESS_RANK = {
    stage: rank
    for rank, stage in enumerate(
        (
            "preparing",
            "downloading",
            "validating",
            "building",
            "starting",
            "health_check",
            "source_review_0",
            "source_review_10",
            "source_review_20",
            "source_review_30",
            "source_review_40",
            "source_review_50",
            "source_review_60",
            "source_review_70",
            "source_review_80",
            "source_review_90",
            "source_review_100",
            "submitting",
        )
    )
}
_SOURCE_REVIEW_PROGRESS_STAGES = frozenset(
    stage for stage in _SCREENER_PROGRESS_RANK if stage.startswith("source_review_")
)
# A static preflight lead is reviewed before the build, so these stages may
# legitimately follow a source-review stage within one job.
_POST_PREFLIGHT_PROGRESS_STAGES = frozenset({"building", "starting", "health_check"})
_HEARTBEAT_MAX_SKEW_SECONDS = 300
HEARTBEAT_MAX_BYTES = 4096
_INSTANCE_ID_PATTERN = r"^[a-zA-Z0-9._-]{1,63}$"
# Declared released bases diffed per lineage packet, at most.
_MAX_DECLARED_BASES = 3


def _effective_provider_settings(
    *, environment: str, revision: int, settings: ScreenerProviderSettings
) -> EffectiveScreenerProviderSettings:
    return EffectiveScreenerProviderSettings(
        environment=environment,
        revision=revision,
        settings=settings,
    )


# instance_id stored for pre-v3 (no per-instance identity) heartbeats. Distinct
# from any real GCE instance name, so upgraded workers never collide with it.
_LEGACY_INSTANCE_ID = "legacy"
# Drop heartbeat rows unseen this long so scaled-in fleet instances (each has a
# unique name) don't accumulate dead rows. Far beyond the online/stale windows,
# so a briefly-offline worker is never pruned out from under the dashboard.
_HEARTBEAT_RETENTION = timedelta(days=1)
_CLAIM_FALLBACK_LOCK = asyncio.Lock()
_ClaimEmptyReason = Literal[
    "claim_lock_busy",
    "legacy_gcp_held",
    "admission_closed",
    "admission_full",
    "scorer_cohort_unavailable",
]
_CLAIM_EMPTY_REASON_HEADER = "X-Ditto-Claim-Empty-Reason"
_ADMISSION_CLOSED_LOG_INTERVAL_SECONDS = 60.0
# Monotonic time of the last closed-admission log line per enrolled node.
_admission_closed_logged_at: dict[str, float] = {}


def _artifact_key(agent_id: UUID) -> str:
    return f"{agent_id}/agent.tar.gz"


def _screened_image_key(agent_id: UUID, image_upload_id: UUID) -> str:
    """Return an immutable object key unique to one platform-minted upload."""
    return f"{agent_id}/screened-images/{image_upload_id}.tar"


# Agents a verdict may act on. ``screening`` is included for forward-compat with
# a future claim step; the terminal targets are handled separately (idempotency).
_SCREENABLE_STATUSES = (AgentStatus.UPLOADED, AgentStatus.SCREENING)
_INVARIANT_LABELS = {
    "i1_model_invocation": "I1 model invocation",
    "i2_evidence_retention": "I2 evidence retention",
    "i3_model_dissent": "I3 model dissent",
    "i4_derived_value_authority": "I4 derived-value authority",
    "i5_production_engine": "I5 production engine",
    "i6_tool_execution_fidelity": "I6 tool execution fidelity",
    "i7_model_tool_planning": "I7 model tool planning",
    "i8_evaluation_independence": "I8 evaluation independence",
}


def _confirmed_violation_reason(
    payload: ScreenResultRequest, *, artifact_sha256: str
) -> str | None:
    """Miner-visible reject reason for an L3-confirmed v13 breach, else None.

    The finding is digest-bound to the signed verdict at parse time; this also
    binds it to the exact artifact and requires a named invariant breach, so a
    copied or breach-free finding can never reject. Every confirmed breach is
    named so the miner sees the whole finding.
    """
    finding = payload.finding
    if (
        payload.outcome != ScreenResultOutcome.QUARANTINE
        or payload.policy_version < 13
        or payload.reason_code != SOURCE_REVIEW_CONFIRMED_VIOLATION
        or finding is None
        or finding.artifact_sha256 != artifact_sha256.lower()
        or finding.invariant_assessment is None
        # An opposing court clear wins; a confirmed breach never overrides it.
        or (
            payload.adjudication is not None
            and payload.adjudication.decision != "reject"
        )
    ):
        return None
    breaches = [
        decision
        for decision in finding.invariant_assessment.decisions
        if decision.disposition.value == "breach"
    ]
    if not breaches:
        return None
    parts = []
    for decision in breaches:
        locations = sorted(
            {
                f"{finding.evidence[index].path}:{finding.evidence[index].line}"
                for index in decision.evidence_indices
                if index < len(finding.evidence)
            }
        )[:3]
        label = _INVARIANT_LABELS.get(decision.invariant.value, decision.invariant)
        cited = f" ({', '.join(locations)})" if locations else ""
        parts.append(f"{label}: {decision.summary.rstrip('.')}{cited}.")
    return (
        "Rejected under screening policy v13: independent L2 and L3 source "
        "review confirmed an invariant breach. " + " ".join(parts)
    )


def _appends_automated_review_event(
    *,
    records_review_evidence: bool,
    deferred_deep_hold: bool,
    outcome_value: str | None,
    build_only: bool,
) -> bool:
    """Whether an accepted verdict appends its immutable automated review event.

    Outcomes that carry review evidence and deferred deep reviews that keep the
    reward hold always record one. A clean ``pass`` records one whenever its
    attempt ran source review. That includes a policy-only rescreen, which
    reuses the retained image but reruns L1/L2 source review under the new
    policy. Without its event, a scored agent cleared by a v13 rescreen and
    later rejected on the ATH board left no trace of which review passed it
    (#2672). Only the mechanical build-only lane skips the event: it runs no
    source review, so there is nothing to snapshot.
    """
    return (
        records_review_evidence
        or deferred_deep_hold
        or (outcome_value == "pass" and not build_only)
    )


def _fresh_dataset_seed() -> int:
    """Fallback local-CSPRNG seed, used only when chain derivation is unavailable.

    Cryptographically random so a miner cannot anticipate their dataset; bounded
    to the signed 64-bit range the ``scores.seed`` / ``agents.dataset_seed``
    columns store (``[0, 2**63)``). Mirrors dittobench-api's ``FreshSeed``. The
    preferred path is :func:`_derive_dataset_seed` (verifiable on-chain); a seed
    from here is flagged by null ``dataset_seed_block`` columns so an observer can
    see it was not chain-derived.
    """
    return secrets.randbits(63)


async def _derive_dataset_seed(
    chain: ChainClient, agent_id: UUID
) -> tuple[int, int | None, str | None]:
    """Derive the dataset seed from the latest on-chain block (verifiable).

    Returns ``(seed, block_number, block_hash)``. On a chain-read failure it falls
    back to a local CSPRNG seed with ``(None, None)`` block reference, so a chain
    blip never halts submissions but the (non-verifiable) provenance is explicit.
    The block is read at job-ready, which is causally after the miner committed
    their submission, so they could not have anticipated the seed.
    """
    try:
        block = await chain.get_latest_block()
    except ChainError as e:
        logger.warning(
            "on-chain seed derivation unavailable (%s); falling back to a local "
            "CSPRNG seed for agent %s (block provenance will be null)",
            e,
            agent_id,
        )
        return _fresh_dataset_seed(), None, None
    return derive_seed(block.hash, agent_id), block.number, block.hash


class ScreenerAuthError(Exception):
    """Raised when a screener request fails authentication/authorization.

    Covers a missing/invalid bearer token, a hotkey other than the configured
    dedicated screener, and a verdict whose signature does not verify. The
    envelope handler maps these to HTTP 401 + code 5000.
    """


class AgentNotScreenableError(Exception):
    """Raised when a verdict targets an agent past the screening stage.

    A verdict only applies to a pre-evaluation agent (``uploaded`` /
    ``screening``), or is an idempotent no-op when the agent already holds the
    verdict's target status. Reporting against an already-``evaluating`` /
    ``scored`` / ``live`` / ``banned`` agent (or flipping a decided verdict) is
    a conflict the worker should not retry: HTTP 409 (code 5001).
    """


class ScreenResultConstraintError(Exception):
    """Raised when applying a verified verdict violates a database constraint.

    The verdict transaction rolled back, so nothing was applied and the attempt
    stays ``running``. The envelope handler maps this to HTTP 409 (code 5002,
    ``result-constraint-violation``): a definitive not-applied signal, unlike a
    bare 5xx that may have landed.
    """


@asynccontextmanager
async def _verdict_constraint_guard(
    *,
    agent_id: UUID,
    attempt_id: UUID,
    reason_code: str | None,
    outcome: str | None,
) -> AsyncIterator[None]:
    """Turn an ``IntegrityError`` from the verdict transaction into a 409.

    Enter it outside ``session.begin()``, which has already rolled back by the
    time the error reaches here. The rejected row can hold the signed review
    audit, so only the violated constraint's name is logged, never the driver
    detail.
    """
    try:
        yield
    except IntegrityError as error:
        # SA's asyncpg dialect carries ``constraint_name`` on ``orig.__cause__``.
        cause = error.orig.__cause__ if error.orig is not None else None
        logger.error(
            "screen verdict not applied agent_id=%s attempt_id=%s reason_code=%s "
            "outcome=%s constraint=%s",
            agent_id,
            attempt_id,
            reason_code,
            outcome,
            getattr(cause, "constraint_name", None),
        )
        raise ScreenResultConstraintError(
            "verdict violated a database constraint"
        ) from error


SessionDep = Annotated[AsyncSession, Depends(get_session)]
StorageDep = Annotated[S3StorageClient, Depends(get_storage_client)]
GeneratorDep = Annotated[DatasetGenerator, Depends(get_dataset_generator)]


async def require_screener(
    request: Request,
    session: SessionDep,
    x_screener_hotkey: Annotated[str | None, Header()] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> str:
    """Authenticate a legacy fleet principal or a rotating per-node principal."""
    auth = request.app.state.config.screener_auth
    prefix = "Bearer "
    if authorization is None or not authorization.startswith(prefix):
        raise ScreenerAuthError("missing screener bearer token")
    presented_token = authorization[len(prefix) :]
    if (
        auth.legacy_bearer_enabled
        and auth.hotkey is not None
        and auth.api_token is not None
        and x_screener_hotkey == auth.hotkey
        and secrets.compare_digest(presented_token, auth.api_token)
    ):
        request.state.screener_node_id = None
        request.state.screener_provider = "gcp"
        request.state.screener_node_status = "active"
        return auth.hotkey
    if x_screener_hotkey is None:
        raise ScreenerAuthError("X-Screener-Hotkey is not authorized")
    node = await session.scalar(
        select(ScreenerNode).where(ScreenerNode.screener_hotkey == x_screener_hotkey)
    )
    if (
        node is None
        and not auth.legacy_bearer_enabled
        and x_screener_hotkey == auth.hotkey
    ):
        raise ScreenerAuthError(
            "legacy shared screener bearer is disabled "
            "(SCREENER_LEGACY_BEARER_ENABLED=false); use a per-node credential"
        )
    if node is None or node.status == "revoked":
        raise ScreenerAuthError("X-Screener-Hotkey is not authorized")
    expected_hash = hashlib.sha256(presented_token.encode()).hexdigest()
    if not secrets.compare_digest(expected_hash, node.token_hash):
        raise ScreenerAuthError("invalid screener bearer token")
    expires_at = node.token_expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if datetime.now(UTC) >= expires_at:
        raise ScreenerAuthError("screener bearer token has expired")
    node_id = node.node_id
    provider = node.provider
    status = node.status
    hotkey = node.screener_hotkey
    # The dependency shares the request-scoped session with the endpoint. End
    # its read-only autobegin so handlers can open their explicit transaction.
    await session.rollback()
    request.state.screener_node_id = node_id
    request.state.screener_provider = provider
    request.state.screener_node_status = status
    return hotkey


ScreenerDep = Annotated[str, Depends(require_screener)]

SCREENER_CAPABILITY_SCOPES: Final[tuple[str, ...]] = (
    "queue",
    "download",
    "verdict",
    "image_upload",
    "heartbeat",
)
SCREENER_CAPABILITY_TOKEN_PREFIX: Final[str] = "ditto-scr-cap-v1."
_UNSCOPED_BEARER_WARN_INTERVAL_SECONDS: Final[float] = 60.0
_UNSCOPED_BEARER_WARN_LAST_SEEN: dict[tuple[str, str], float] = {}


def _warn_unscoped_screener_bearer(
    *,
    node_id: str | None,
    hotkey: str,
    required_capability: str,
    path: str,
) -> None:
    principal = node_id or f"hotkey:{hotkey}"
    key = (principal, required_capability)
    now = time.monotonic()
    last = _UNSCOPED_BEARER_WARN_LAST_SEEN.get(key)
    if last is not None and now - last < _UNSCOPED_BEARER_WARN_INTERVAL_SECONDS:
        return
    if len(_UNSCOPED_BEARER_WARN_LAST_SEEN) >= 1024:
        _UNSCOPED_BEARER_WARN_LAST_SEEN.clear()
    _UNSCOPED_BEARER_WARN_LAST_SEEN[key] = now
    logger.warning(
        "unscoped screener bearer used in compat mode "
        "principal=%s capability=%s path=%s",
        principal,
        required_capability,
        path,
    )


def _mint_screener_capability_tokens(
    *,
    signing_key: str,
    node_id: str,
    screener_hotkey: str,
    token_hash: str,
    expires_at: datetime,
) -> dict[str, str]:
    """Mint short-lived HMAC-SHA256 capability tokens bound to an enrolled node."""
    aware_exp = (
        expires_at if expires_at.tzinfo is not None else expires_at.replace(tzinfo=UTC)
    )
    exp_ts = int(aware_exp.timestamp())
    th_prefix = token_hash[:16]
    tokens: dict[str, str] = {}
    for capability in SCREENER_CAPABILITY_SCOPES:
        payload = {
            "v": 1,
            "nid": node_id,
            "hk": screener_hotkey,
            "cap": capability,
            "th": th_prefix,
            "exp": exp_ts,
        }
        payload_bytes = json.dumps(
            payload, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        payload_b64 = (
            base64.urlsafe_b64encode(payload_bytes).rstrip(b"=").decode("ascii")
        )
        signing_input = f"{SCREENER_CAPABILITY_TOKEN_PREFIX}{payload_b64}".encode(
            "ascii"
        )
        mac = hmac.new(
            signing_key.encode("utf-8"), signing_input, hashlib.sha256
        ).digest()
        mac_b64 = base64.urlsafe_b64encode(mac).rstrip(b"=").decode("ascii")
        tokens[capability] = (
            f"{SCREENER_CAPABILITY_TOKEN_PREFIX}{payload_b64}.{mac_b64}"
        )
    return tokens


@functools.cache
def require_screener_capability(
    required_capability: str,
) -> Callable[..., Coroutine[Any, Any, str]]:
    """Build a FastAPI dependency enforcing a specific screener capability scope."""
    if required_capability not in SCREENER_CAPABILITY_SCOPES:
        raise ValueError(f"unknown screener capability: {required_capability!r}")

    async def _require_capability(
        request: Request,
        session: SessionDep,
        x_screener_hotkey: Annotated[str | None, Header()] = None,
        authorization: Annotated[str | None, Header()] = None,
    ) -> str:
        auth = request.app.state.config.screener_auth
        prefix = "Bearer "
        if authorization is None or not authorization.startswith(prefix):
            raise ScreenerAuthError("missing screener bearer token")
        presented_token = authorization[len(prefix) :]
        if presented_token.startswith(SCREENER_CAPABILITY_TOKEN_PREFIX):
            if x_screener_hotkey is None:
                raise ScreenerAuthError("X-Screener-Hotkey is not authorized")
            signing_key = auth.effective_capability_signing_key
            if signing_key is None:
                raise ScreenerAuthError(
                    "screener capability signing key is not configured"
                )
            rest = presented_token[len(SCREENER_CAPABILITY_TOKEN_PREFIX) :]
            parts = rest.split(".")
            if len(parts) != 2 or not parts[0] or not parts[1]:
                raise ScreenerAuthError("invalid screener capability token")
            payload_b64, mac_b64 = parts
            try:
                signing_input = (
                    f"{SCREENER_CAPABILITY_TOKEN_PREFIX}{payload_b64}".encode("ascii")
                )
                mac_bytes = mac_b64.encode("ascii")
            except UnicodeEncodeError as error:
                raise ScreenerAuthError("invalid screener capability token") from error
            expected_mac = hmac.new(
                signing_key.encode("utf-8"), signing_input, hashlib.sha256
            ).digest()
            expected_mac_b64 = (
                base64.urlsafe_b64encode(expected_mac).rstrip(b"=").decode("ascii")
            )
            if not secrets.compare_digest(mac_bytes, expected_mac_b64.encode("ascii")):
                raise ScreenerAuthError("invalid screener capability token")
            try:
                padded = payload_b64 + "=" * (-len(payload_b64) % 4)
                payload = json.loads(
                    base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
                )
            except (ValueError, binascii.Error, UnicodeDecodeError) as error:
                raise ScreenerAuthError("invalid screener capability token") from error
            if not isinstance(payload, dict):
                raise ScreenerAuthError("invalid screener capability token")
            version = payload.get("v")
            nid = payload.get("nid")
            hk = payload.get("hk")
            cap = payload.get("cap")
            th = payload.get("th")
            exp = payload.get("exp")
            if (
                type(version) is not int
                or version != 1
                or not isinstance(nid, str)
                or not nid
                or not isinstance(hk, str)
                or not isinstance(cap, str)
                or cap not in SCREENER_CAPABILITY_SCOPES
                or not isinstance(th, str)
                or len(th) != 16
                or type(exp) is not int
            ):
                raise ScreenerAuthError("invalid screener capability token")
            if not secrets.compare_digest(
                hk.encode("utf-8"), x_screener_hotkey.encode("utf-8")
            ):
                raise ScreenerAuthError("X-Screener-Hotkey is not authorized")
            now = datetime.now(UTC)
            if now.timestamp() >= exp:
                raise ScreenerAuthError("screener capability token has expired")
            node = await session.scalar(
                select(ScreenerNode).where(
                    ScreenerNode.node_id == nid,
                    ScreenerNode.screener_hotkey == x_screener_hotkey,
                )
            )
            if node is None or node.status == "revoked":
                await session.rollback()
                raise ScreenerAuthError("X-Screener-Hotkey is not authorized")
            node_expires_at = node.token_expires_at
            if node_expires_at.tzinfo is None:
                node_expires_at = node_expires_at.replace(tzinfo=UTC)
            if now >= node_expires_at:
                await session.rollback()
                raise ScreenerAuthError("screener bearer token has expired")
            if not secrets.compare_digest(node.token_hash[:16], th):
                await session.rollback()
                raise ScreenerAuthError("screener capability token has been superseded")
            if cap != required_capability:
                await session.rollback()
                raise HTTPException(
                    status_code=403,
                    detail=f"screener token lacks {required_capability} capability",
                )
            node_id = node.node_id
            provider = node.provider
            status = node.status
            hotkey = node.screener_hotkey
            await session.rollback()
            request.state.screener_node_id = node_id
            request.state.screener_provider = provider
            request.state.screener_node_status = status
            request.state.screener_capability = required_capability
            return hotkey
        if auth.capability_auth_mode == "enforce":
            raise ScreenerAuthError("capability-scoped screener token is required")
        hotkey = await require_screener(
            request,
            session,
            x_screener_hotkey=x_screener_hotkey,
            authorization=authorization,
        )
        request.state.screener_capability = None
        _warn_unscoped_screener_bearer(
            node_id=getattr(request.state, "screener_node_id", None),
            hotkey=hotkey,
            required_capability=required_capability,
            path=request.url.path,
        )
        return hotkey

    _require_capability.__name__ = f"require_screener_capability_{required_capability}"
    return _require_capability


ScreenerQueueDep = Annotated[str, Depends(require_screener_capability("queue"))]
ScreenerDownloadDep = Annotated[str, Depends(require_screener_capability("download"))]
ScreenerVerdictDep = Annotated[str, Depends(require_screener_capability("verdict"))]
ScreenerImageUploadDep = Annotated[
    str, Depends(require_screener_capability("image_upload"))
]
ScreenerHeartbeatDep = Annotated[str, Depends(require_screener_capability("heartbeat"))]


@router.post(
    "/agent/{agent_id}/verification-receipts",
    response_model=None,
    status_code=204,
)
async def record_screening_verification_receipt(
    agent_id: UUID,
    payload: ScreeningVerificationReceiptRequest,
    screener_hotkey: ScreenerVerdictDep,
    session: SessionDep,
) -> None:
    """Append one check digest under the active v13 lease.

    Only the authenticated owner of a running, unexpired attempt may write.
    Platform recomputes mechanical digests from the committed artifact and
    verified image upload. Runtime rows remain observation-only. Neither kind
    is a complete policy-v13 check pass or CLEAR authorization.
    A deterministic receipt ID makes an uncertain HTTP retry idempotent.
    """
    async with session.begin():
        agent = await get_agent_by_id(session, agent_id=agent_id, for_update=True)
        attempt = await get_screening_attempt(
            session, attempt_id=payload.attempt_id, for_update=True
        )
        if agent is None or attempt is None or attempt.agent_id != agent_id:
            raise HTTPException(status_code=404, detail="screening attempt not found")
        # Re-read time after acquiring both row locks. An in-flight request
        # waiting on a competing settlement must not backdate a receipt past
        # the lease deadline.
        now = datetime.now(UTC)
        deadline = attempt.deadline
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        mechanical = payload.check_code in {"archive_sha", "build_image_digest"}
        if (
            attempt.screener_hotkey != screener_hotkey
            or attempt.policy_version != payload.policy_version
            or attempt.status != "running"
            or now >= deadline
            or agent.sha256.lower() != payload.artifact_sha256
            or (
                (mechanical or attempt.artifact_sha256 is not None)
                and (
                    attempt.artifact_sha256 is None
                    or attempt.artifact_sha256.lower() != payload.artifact_sha256
                )
            )
        ):
            raise HTTPException(
                status_code=409, detail="verification receipt lease is stale"
            )
        if mechanical and payload.evidence_sha256 != mechanical_evidence_sha256(
            check_code=payload.check_code,
            artifact_sha256=agent.sha256.lower(),
            image_sha256=payload.image_sha256,
        ):
            raise HTTPException(
                status_code=409, detail="mechanical receipt evidence digest mismatch"
            )
        if payload.check_code == "build_image_digest":
            verified_image = await session.scalar(
                select(ScreenedImageUpload.image_upload_id).where(
                    ScreenedImageUpload.agent_id == agent_id,
                    ScreenedImageUpload.attempt_id == payload.attempt_id,
                    ScreenedImageUpload.screener_hotkey == screener_hotkey,
                    ScreenedImageUpload.sha256 == payload.image_sha256,
                    ScreenedImageUpload.status == "verified",
                )
            )
            if verified_image is None:
                raise HTTPException(
                    status_code=409,
                    detail="build image receipt lacks verified image upload",
                )
        receipt_id = uuid5(
            NAMESPACE_URL,
            f"v13:{agent_id}:{payload.attempt_id}:{payload.check_code}",
        )
        existing = await session.get(ScreeningVerificationReceipt, receipt_id)
        if existing is not None and (
            existing.evidence_sha256 != payload.evidence_sha256
            or existing.image_sha256 != payload.image_sha256
        ):
            raise HTTPException(
                status_code=409,
                detail="verification receipt conflicts with prior evidence",
            )
        if existing is None:
            session.add(
                ScreeningVerificationReceipt(
                    receipt_id=receipt_id,
                    agent_id=agent_id,
                    attempt_id=payload.attempt_id,
                    artifact_sha256=payload.artifact_sha256,
                    policy_version=payload.policy_version,
                    check_code=payload.check_code,
                    evidence_sha256=payload.evidence_sha256,
                    image_sha256=payload.image_sha256,
                    profile_sha256=MECHANICAL_PROFILE_SHA256 if mechanical else None,
                    challenge_manifest_sha256=None,
                    worker_hotkey=screener_hotkey,
                    created_at=now,
                )
            )


def _is_enrolled_node_heartbeat_instance(
    *, node_id: str, instance_id: str | None
) -> bool:
    """Return whether one signed heartbeat is attributable to an enrolled node.

    A persistent fleet has one enrolled node credential and can run multiple
    local worker processes. Keep the credential scoped to its exact node,
    while allowing the narrowly-defined telemetry suffix emitted by those
    processes. This does not authorize another node or an arbitrary logical
    instance to report through the node's bearer token.
    """
    return is_enrolled_node_heartbeat_instance(node_id=node_id, instance_id=instance_id)


async def require_screener_controller(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    expected = request.app.state.config.screener_auth.controller_api_token
    if expected is None:
        raise HTTPException(status_code=503, detail="screener controller is disabled")
    prefix = "Bearer "
    if authorization is None or not authorization.startswith(prefix):
        raise HTTPException(status_code=401, detail="missing controller bearer token")
    if not secrets.compare_digest(authorization[len(prefix) :], expected):
        raise HTTPException(status_code=401, detail="invalid controller bearer token")


ControllerDep = Annotated[None, Depends(require_screener_controller)]
_CONTROLLER_HEARTBEAT_READY_SECONDS = 180
_NODE_TOKEN_ROTATION_GRACE_SECONDS = 120
# On-demand providers power their node off between bursts, often for longer
# than one bearer lifetime. Their expired bearer still proves possession of
# node.json, so with a fresh hotkey signature it may rotate within the
# configured dormancy bound. Always-on providers keep the strict expiry.
_ON_DEMAND_NODE_PROVIDERS = frozenset({"aws"})
_TRUSTED_BUILD_LEASE_TTL = timedelta(minutes=45)
_SUBMISSION_BUILD_LEASE_TTL = timedelta(minutes=50)
_SUBMISSION_BUILD_JOB_TTL = timedelta(minutes=45)
_SUBMISSION_BUILD_URL_TTL = timedelta(minutes=15)
_SUBMISSION_BUILD_MAX_BYTES = 4 * 1024**3
_SOURCE_REVIEW_LEASE_TTL = timedelta(minutes=35)
_SOURCE_REVIEW_JOB_TTL = timedelta(minutes=30)
_SOURCE_REVIEW_URL_TTL = timedelta(minutes=10)
_TRUSTED_SOURCE_REPOSITORY = "https://github.com/ditto-assistant/ditto-subnet.git"
_TRUSTED_RUNTIME_REGISTRY = (
    "us-central1-docker.pkg.dev/ditto-app-dev/ditto-public-runtime"
)
_CANDIDATE_RUNTIME_REGISTRY = (
    "us-central1-docker.pkg.dev/ditto-app-dev/ditto-screening-candidates/miner"
)
_FLEET_SUBMISSION_FAILURE_RE = re.compile(
    r"^FLEET_SUBMISSION_([A-Z][A-Z0-9_]{0,47})_FAILED$"
)
_FLEET_PRIVATE_BUILD_FAILURE_DETAILS = {
    "BUILDKIT_LOCAL_CARGO_DEPENDENCY_MISSING": (
        "A local Cargo dependency is declared but absent from the Docker image "
        "build context. Copy the dependency directory into the build stage "
        "before running cargo build (for example, COPY vendor ./vendor)."
    ),
}


def _trusted_build_view(row: TrustedImageBuild) -> TrustedImageBuildView:
    def aware(value: datetime | None) -> datetime | None:
        if value is None or value.tzinfo is not None:
            return value
        return value.replace(tzinfo=UTC)

    return TrustedImageBuildView(
        build_id=row.build_id,
        environment=row.environment,
        component=cast(Literal["screener"], row.component),
        source_repository=row.source_repository,
        source_sha=row.source_sha,
        context_path=row.context_path,
        dockerfile_path=row.dockerfile_path,
        destination=row.destination,
        status=cast(TrustedImageBuildStatus, row.status),
        provider=cast(Literal["targon", "gcp", "hetzner", "aws"] | None, row.provider),
        provider_resource_id=row.provider_resource_id,
        image_digest=row.image_digest,
        error_code=row.error_code,
        attempt_count=row.attempt_count,
        controller_epoch=row.controller_epoch,
        lease_expires_at=aware(row.lease_expires_at),
        created_by=row.created_by,
        reason=row.reason,
        created_at=cast(datetime, aware(row.created_at)),
        started_at=aware(row.started_at),
        completed_at=aware(row.completed_at),
        updated_at=cast(datetime, aware(row.updated_at)),
    )


def _submission_build_token(authorization: str | None) -> str:
    prefix = "Bearer "
    if authorization is None or not authorization.startswith(prefix):
        raise HTTPException(status_code=401, detail="missing build job token")
    return authorization[len(prefix) :]


async def _locked_source_review_for_job(
    session: AsyncSession,
    *,
    review_id: UUID,
    authorization: str | None,
) -> SubmissionSourceReview:
    token = _submission_build_token(authorization)
    row = await session.scalar(
        select(SubmissionSourceReview)
        .where(SubmissionSourceReview.review_id == review_id)
        .with_for_update()
    )
    if row is None or row.job_token_hash is None:
        raise HTTPException(status_code=401, detail="invalid source-review job token")
    presented_hash = hashlib.sha256(token.encode()).hexdigest()
    if not secrets.compare_digest(presented_hash, row.job_token_hash):
        raise HTTPException(status_code=401, detail="invalid source-review job token")
    expiry = row.job_token_expires_at
    if expiry is None:
        raise HTTPException(status_code=401, detail="source-review job token expired")
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=UTC)
    if datetime.now(UTC) >= expiry:
        raise HTTPException(status_code=401, detail="source-review job token expired")
    if row.status not in {"leased", "running"}:
        raise HTTPException(status_code=409, detail="source-review job is not active")
    return row


async def _locked_fanout_shadow_for_job(
    session: AsyncSession,
    *,
    shadow_id: UUID,
    authorization: str | None,
) -> ScreenerFanoutShadowReview:
    token = _submission_build_token(authorization)
    row = await session.scalar(
        select(ScreenerFanoutShadowReview)
        .where(ScreenerFanoutShadowReview.shadow_id == shadow_id)
        .with_for_update()
    )
    if row is None or row.job_token_hash is None:
        raise HTTPException(status_code=401, detail="invalid fanout shadow job token")
    if not secrets.compare_digest(
        hashlib.sha256(token.encode()).hexdigest(), row.job_token_hash
    ):
        raise HTTPException(status_code=401, detail="invalid fanout shadow job token")
    expiry = row.job_token_expires_at
    if expiry is None:
        raise HTTPException(status_code=401, detail="fanout shadow job token expired")
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=UTC)
    if datetime.now(UTC) >= expiry:
        raise HTTPException(status_code=401, detail="fanout shadow job token expired")
    if row.status not in {"leased", "running"}:
        raise HTTPException(status_code=409, detail="fanout shadow job is not active")
    return row


def _node_registration_message(payload: ScreenerNodeRegistrationRequest) -> bytes:
    return (
        "ditto-screener-node-register:v1:"
        f"{payload.environment}:{payload.node_id}:{payload.provider}:"
        f"{payload.provider_resource_id}:"
        f"{payload.screener_hotkey}:{payload.timestamp}:{payload.registration_id}"
    ).encode()


def _node_refresh_message(payload: ScreenerNodeRefreshRequest) -> bytes:
    return (
        "ditto-screener-node-refresh:v1:"
        f"{payload.node_id}:{payload.screener_hotkey}:{payload.timestamp}:"
        f"{payload.refresh_id}"
    ).encode()


def _fresh_node_token() -> str:
    return secrets.token_urlsafe(48)


def _idempotent_node_token(*, secret: str, node_id: str, request_id: UUID) -> str:
    """Derive a retry-stable bearer without persisting recoverable plaintext."""
    digest = hmac.new(
        secret.encode(),
        f"ditto-screener-node-token:v1:{node_id}:{request_id}".encode(),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


async def _require_controller_epoch(
    session: AsyncSession, *, environment: str, epoch: str, now: datetime
) -> ScreenerCapacitySnapshot:
    """Lock and validate the lease held by the current normal writer."""
    snapshot = await session.scalar(
        select(ScreenerCapacitySnapshot)
        .where(ScreenerCapacitySnapshot.environment == environment)
        .with_for_update()
    )
    if snapshot is None or snapshot.controller_epoch != epoch:
        raise HTTPException(status_code=409, detail="controller epoch is not current")
    lease_expiry = snapshot.controller_lease_expires_at
    if lease_expiry.tzinfo is None:
        lease_expiry = lease_expiry.replace(tzinfo=UTC)
    if now >= lease_expiry:
        raise HTTPException(status_code=409, detail="controller lease has expired")
    return snapshot


@router.post(
    "/controller/bootstrap-grants",
    response_model=ScreenerBootstrapGrantResponse,
)
async def create_bootstrap_grant(
    payload: ScreenerBootstrapGrantRequest,
    _controller: ControllerDep,
    session: SessionDep,
    request: Request,
) -> ScreenerBootstrapGrantResponse:
    """Mint one node-bound, single-use registration capability."""
    if payload.provider == "targon":
        raise HTTPException(status_code=422, detail="Targon screening is retired")
    now = datetime.now(UTC)
    expires_at = now + timedelta(
        seconds=request.app.state.config.screener_auth.bootstrap_ttl_seconds
    )
    token = _fresh_node_token()
    grant = ScreenerNodeBootstrapGrant(
        grant_id=uuid4(),
        environment=payload.environment,
        node_id=payload.node_id,
        provider=payload.provider,
        provider_resource_id=payload.provider_resource_id,
        controller_epoch=payload.controller_epoch,
        image_reference=payload.image_reference,
        token_hash=hashlib.sha256(token.encode()).hexdigest(),
        expires_at=expires_at,
    )
    async with session.begin():
        await _require_controller_epoch(
            session,
            environment=payload.environment,
            epoch=payload.controller_epoch,
            now=now,
        )
        session.add(grant)
    return ScreenerBootstrapGrantResponse(
        grant_id=grant.grant_id,
        registration_token=token,
        expires_at=expires_at,
    )


@router.post("/nodes/register", response_model=ScreenerNodeCredentialResponse)
async def register_screener_node(
    payload: ScreenerNodeRegistrationRequest,
    request: Request,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
) -> ScreenerNodeCredentialResponse:
    """Exchange a one-time capability and hotkey proof for short-lived authority."""
    if payload.provider == "targon":
        raise HTTPException(status_code=422, detail="Targon screening is retired")
    prefix = "Bootstrap "
    if authorization is None or not authorization.startswith(prefix):
        raise ScreenerAuthError("missing screener bootstrap token")
    now = datetime.now(UTC)
    if abs(int(now.timestamp()) - payload.timestamp) > _HEARTBEAT_MAX_SKEW_SECONDS:
        raise ScreenerAuthError("node registration timestamp is stale")
    if not _verify_signature(
        payload.screener_hotkey,
        _node_registration_message(payload),
        payload.signature,
    ):
        raise ScreenerAuthError("node registration signature verification failed")
    token_hash = hashlib.sha256(authorization[len(prefix) :].encode()).hexdigest()
    controller_secret = request.app.state.config.screener_auth.controller_api_token
    if controller_secret is None:
        raise HTTPException(status_code=503, detail="screener controller is disabled")
    api_token = _idempotent_node_token(
        secret=controller_secret,
        node_id=payload.node_id,
        request_id=payload.registration_id,
    )
    expires_at = now + timedelta(
        seconds=request.app.state.config.screener_auth.node_token_ttl_seconds
    )
    async with session.begin():
        grant = await session.scalar(
            select(ScreenerNodeBootstrapGrant)
            .where(ScreenerNodeBootstrapGrant.token_hash == token_hash)
            .with_for_update()
        )
        if grant is None:
            raise ScreenerAuthError("invalid screener bootstrap token")
        if grant.consumed_at is not None:
            existing = await session.get(ScreenerNode, payload.node_id)
            if (
                grant.registration_id != payload.registration_id
                or existing is None
                or existing.environment != payload.environment
                or existing.provider != payload.provider
                or existing.provider_resource_id != payload.provider_resource_id
                or existing.screener_hotkey != payload.screener_hotkey
                or not secrets.compare_digest(
                    existing.token_hash,
                    hashlib.sha256(api_token.encode()).hexdigest(),
                )
            ):
                raise ScreenerAuthError("invalid or consumed screener bootstrap token")
            expires_at = existing.token_expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if now >= expires_at:
                raise ScreenerAuthError("registered screener bearer token has expired")
        else:
            grant_expiry = grant.expires_at
            if grant_expiry.tzinfo is None:
                grant_expiry = grant_expiry.replace(tzinfo=UTC)
            if now >= grant_expiry:
                raise ScreenerAuthError("screener bootstrap token has expired")
            if (
                grant.environment != payload.environment
                or grant.node_id != payload.node_id
                or grant.provider != payload.provider
                or grant.provider_resource_id != payload.provider_resource_id
            ):
                raise ScreenerAuthError("screener bootstrap identity mismatch")
            await _require_controller_epoch(
                session,
                environment=grant.environment,
                epoch=grant.controller_epoch,
                now=now,
            )
            existing = await session.get(ScreenerNode, payload.node_id)
            hotkey_owner = await session.scalar(
                select(ScreenerNode).where(
                    ScreenerNode.screener_hotkey == payload.screener_hotkey
                )
            )
            if existing is not None or hotkey_owner is not None:
                raise ScreenerAuthError("screener node identity is already registered")
            grant.consumed_at = now
            grant.registration_id = payload.registration_id
            session.add(
                ScreenerNode(
                    environment=grant.environment,
                    node_id=payload.node_id,
                    provider=payload.provider,
                    provider_resource_id=payload.provider_resource_id,
                    screener_hotkey=payload.screener_hotkey,
                    token_hash=hashlib.sha256(api_token.encode()).hexdigest(),
                    token_expires_at=expires_at,
                    status="active",
                    capacity=1,
                    image_reference=grant.image_reference,
                    registered_at=now,
                    rotated_at=now,
                )
            )
    api_token_hash = hashlib.sha256(api_token.encode()).hexdigest()
    signing_key = (
        request.app.state.config.screener_auth.effective_capability_signing_key
    )
    assert signing_key is not None  # controller_secret above is non-None
    capability_tokens = _mint_screener_capability_tokens(
        signing_key=signing_key,
        node_id=payload.node_id,
        screener_hotkey=payload.screener_hotkey,
        token_hash=api_token_hash,
        expires_at=expires_at,
    )
    return ScreenerNodeCredentialResponse(
        environment=payload.environment,
        node_id=payload.node_id,
        screener_hotkey=payload.screener_hotkey,
        api_token=api_token,
        expires_at=expires_at,
        capability_tokens=capability_tokens,
    )


@router.post("/nodes/refresh", response_model=ScreenerNodeCredentialResponse)
async def refresh_screener_node(
    payload: ScreenerNodeRefreshRequest,
    request: Request,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
) -> ScreenerNodeCredentialResponse:
    """Rotate a node bearer while it still owns valid signed authority.

    An on-demand (AWS) node may also rotate an expired bearer after a bounded
    dormancy; every other node must rotate before expiry or re-enroll.
    """
    prefix = "Bearer "
    if authorization is None or not authorization.startswith(prefix):
        raise ScreenerAuthError("missing screener bearer token")
    now = datetime.now(UTC)
    if abs(int(now.timestamp()) - payload.timestamp) > _HEARTBEAT_MAX_SKEW_SECONDS:
        raise ScreenerAuthError("node refresh timestamp is stale")
    if not _verify_signature(
        payload.screener_hotkey,
        _node_refresh_message(payload),
        payload.signature,
    ):
        raise ScreenerAuthError("node refresh signature verification failed")
    presented_hash = hashlib.sha256(authorization[len(prefix) :].encode()).hexdigest()
    controller_secret = request.app.state.config.screener_auth.controller_api_token
    if controller_secret is None:
        raise HTTPException(status_code=503, detail="screener controller is disabled")
    api_token = _idempotent_node_token(
        secret=controller_secret,
        node_id=payload.node_id,
        request_id=payload.refresh_id,
    )
    expires_at = now + timedelta(
        seconds=request.app.state.config.screener_auth.node_token_ttl_seconds
    )
    async with session.begin():
        node = await session.scalar(
            select(ScreenerNode)
            .where(ScreenerNode.node_id == payload.node_id)
            .with_for_update()
        )
        if node is None or node.screener_hotkey != payload.screener_hotkey:
            raise ScreenerAuthError("invalid screener node authority")
        current_matches = secrets.compare_digest(node.token_hash, presented_hash)
        previous_expiry = node.previous_token_expires_at
        if previous_expiry is not None and previous_expiry.tzinfo is None:
            previous_expiry = previous_expiry.replace(tzinfo=UTC)
        previous_matches = bool(
            node.previous_token_hash is not None
            and previous_expiry is not None
            and now < previous_expiry
            and secrets.compare_digest(node.previous_token_hash, presented_hash)
        )
        same_request = node.last_refresh_id == payload.refresh_id
        prior_expiry = node.token_expires_at
        if prior_expiry.tzinfo is None:
            prior_expiry = prior_expiry.replace(tzinfo=UTC)
        dormant = now >= prior_expiry
        if dormant:
            # A woken on-demand node presents the bearer it held when it
            # stopped. That is the current one, or, when the stop interrupted a
            # rotation whose response was lost, the previous one for the same
            # request even though its short overlap grace has lapsed.
            max_dormancy = timedelta(
                seconds=request.app.state.config.screener_auth.node_reauth_max_dormancy_seconds
            )
            previous_held = bool(
                same_request
                and node.previous_token_hash is not None
                and secrets.compare_digest(node.previous_token_hash, presented_hash)
            )
            if (
                node.provider not in _ON_DEMAND_NODE_PROVIDERS
                or node.status not in ("active", "draining")
                or not (current_matches or previous_held)
                # Zero disables dormant rotation, even at the expiry instant.
                or max_dormancy <= timedelta(0)
                or now - prior_expiry > max_dormancy
            ):
                raise ScreenerAuthError("screener bearer token has expired")
        elif node.status == "revoked" or not (
            current_matches or (same_request and previous_matches)
        ):
            raise ScreenerAuthError("invalid screener node authority")
        derived_hash = hashlib.sha256(api_token.encode()).hexdigest()
        if same_request:
            if not secrets.compare_digest(node.token_hash, derived_hash):
                raise ScreenerAuthError("refresh request identity is inconsistent")
            if dormant:
                # The derived bearer is retry-stable; only its lifetime renews.
                node.token_expires_at = expires_at
                if current_matches:
                    # The node already holds the rotated bearer: retire the old.
                    node.previous_token_hash = None
                    node.previous_token_expires_at = None
                else:
                    # It woke with the old bearer. Keep that one usable for this
                    # same request, as an ordinary rotation does, so a lost
                    # response can be retried instead of forcing re-enrollment.
                    node.previous_token_expires_at = now + timedelta(
                        seconds=_NODE_TOKEN_ROTATION_GRACE_SECONDS
                    )
                node.rotated_at = now
            else:
                expires_at = node.token_expires_at
        else:
            # Keep the prior bearer usable only for an identical request. This
            # closes the response-loss window without granting general overlap.
            node.previous_token_hash = node.token_hash
            node.previous_token_expires_at = now + timedelta(
                seconds=_NODE_TOKEN_ROTATION_GRACE_SECONDS
            )
            node.token_hash = derived_hash
            node.token_expires_at = expires_at
            node.last_refresh_id = payload.refresh_id
            node.rotated_at = now
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    signing_key = (
        request.app.state.config.screener_auth.effective_capability_signing_key
    )
    assert signing_key is not None  # controller_secret above is non-None
    capability_tokens = _mint_screener_capability_tokens(
        signing_key=signing_key,
        node_id=payload.node_id,
        screener_hotkey=payload.screener_hotkey,
        token_hash=derived_hash,
        expires_at=expires_at,
    )
    return ScreenerNodeCredentialResponse(
        environment=node.environment,
        node_id=payload.node_id,
        screener_hotkey=payload.screener_hotkey,
        api_token=api_token,
        expires_at=expires_at,
        capability_tokens=capability_tokens,
    )


async def _sweep_screening_leases(
    session: AsyncSession,
    *,
    now: datetime,
    source: str,
    screener_hotkey: str | None = None,
) -> None:
    orphaned, expired = await sweep_screening_leases(
        session, now=now, screener_hotkey=screener_hotkey
    )
    if orphaned or expired:
        logger.info(
            "screening lease sweep source=%s orphaned=%d expired=%d",
            source,
            orphaned,
            expired,
        )


@router.put(
    "/controller/capacity",
    response_model=ScreenerCapacitySnapshotResponse,
)
async def update_screener_capacity(
    payload: ScreenerCapacitySnapshotRequest,
    _controller: ControllerDep,
    session: SessionDep,
    request: Request,
) -> ScreenerCapacitySnapshotResponse:
    """Persist the controller heartbeat and a bounded append-only event batch."""
    now = datetime.now(UTC)
    values = payload.model_dump(mode="python", exclude={"events"})
    values["controller_heartbeat_at"] = now
    lease_expires_at = now + timedelta(
        seconds=request.app.state.config.screener_auth.controller_lease_seconds
    )
    values["controller_lease_expires_at"] = lease_expires_at
    values["updated_at"] = now
    async with session.begin():
        row = await session.scalar(
            select(ScreenerCapacitySnapshot)
            .where(ScreenerCapacitySnapshot.environment == payload.environment)
            .with_for_update()
        )
        if row is None:
            row = ScreenerCapacitySnapshot(**values)
            session.add(row)
        else:
            current_expiry = row.controller_lease_expires_at
            if current_expiry.tzinfo is None:
                current_expiry = current_expiry.replace(tzinfo=UTC)
            if (
                row.controller_epoch != payload.controller_epoch
                and now < current_expiry
            ):
                raise HTTPException(
                    status_code=409, detail="another controller holds the lease"
                )
            for key, value in values.items():
                setattr(row, key, value)
        for event in payload.events[:50]:
            session.add(
                ScreenerCapacityEvent(
                    event_id=uuid4(),
                    environment=payload.environment,
                    event_type=event.event_type,
                    provider=event.provider,
                    node_id=event.node_id,
                    detail=event.detail,
                    controller_epoch=payload.controller_epoch,
                    created_at=now,
                )
            )
    # Backstop for a fleet that is not polling claim at all. The heartbeat
    # above is fenced lease state, so a sweep failure must not fail it.
    try:
        async with session.begin():
            await _sweep_screening_leases(session, now=now, source="controller")
    except Exception:
        logger.exception("screening lease sweep source=controller failed")
    return ScreenerCapacitySnapshotResponse(
        **payload.model_dump(mode="python"),
        controller_heartbeat_at=now,
        controller_lease_expires_at=lease_expires_at,
        updated_at=now,
    )


@router.post("/controller/fence", response_model=None, status_code=204)
async def fence_screener_controller(
    payload: ScreenerControllerFenceRequest,
    _controller: ControllerDep,
    session: SessionDep,
) -> None:
    """Recheck writer ownership without extending its watchdog lease."""
    async with session.begin():
        await _require_controller_epoch(
            session,
            environment=payload.environment,
            epoch=payload.controller_epoch,
            now=datetime.now(UTC),
        )


@router.post("/controller/release", response_model=None, status_code=204)
async def release_screener_controller(
    payload: ScreenerControllerFenceRequest,
    _controller: ControllerDep,
    session: SessionDep,
) -> None:
    """Relinquish the exact current writer lease during a graceful deploy."""
    now = datetime.now(UTC)
    async with session.begin():
        snapshot = await _require_controller_epoch(
            session,
            environment=payload.environment,
            epoch=payload.controller_epoch,
            now=now,
        )
        snapshot.controller_lease_expires_at = now


@router.get(
    "/controller/provider-settings",
    response_model=EffectiveScreenerProviderSettings,
)
async def get_controller_provider_settings(
    _controller: ControllerDep,
    session: SessionDep,
    environment: Annotated[str, Query(pattern=r"^[a-z][a-z0-9-]{0,31}$")] = "prod",
) -> EffectiveScreenerProviderSettings:
    """Return the routing revision every provider mutator must obey."""
    revision, settings = await resolve_screener_provider_settings(
        session, environment=environment
    )
    return _effective_provider_settings(
        environment=environment, revision=revision, settings=settings
    )


@router.post(
    "/controller/trusted-image-builds",
    response_model=TrustedImageBuildView,
)
async def queue_release_image_build(
    payload: TrustedImageBuildCreateRequest,
    _controller: ControllerDep,
    session: SessionDep,
) -> TrustedImageBuildView:
    """Register the fixed release image contract for a trusted runner build."""
    async with session.begin():
        values = {
            "build_id": uuid4(),
            "environment": "prod",
            "component": "screener",
            "source_repository": _TRUSTED_SOURCE_REPOSITORY,
            "source_sha": payload.source_sha,
            "context_path": ".",
            "dockerfile_path": "workers/screener/Dockerfile",
            "destination": (
                f"{_TRUSTED_RUNTIME_REGISTRY}/screener:sha-{payload.source_sha}"
            ),
            "status": "fallback_required",
            "provider": "gcp",
            "controller_epoch": f"github-release:{payload.source_sha}",
            "error_code": None,
            "completed_at": None,
            "created_by": f"github-release:{payload.source_sha}",
            "reason": payload.reason,
        }
        await session.execute(
            pg_insert(TrustedImageBuild)
            .values(**values)
            .on_conflict_do_nothing(constraint="trusted_image_builds_source_key")
        )
        row = await session.scalar(
            select(TrustedImageBuild).where(
                TrustedImageBuild.environment == "prod",
                TrustedImageBuild.component == payload.component,
                TrustedImageBuild.source_sha == payload.source_sha,
            )
        )
        if row is None:  # pragma: no cover - INSERT/SELECT share one transaction
            raise HTTPException(
                status_code=503, detail="trusted build queue unavailable"
            )
    return _trusted_build_view(row)


@router.get(
    "/controller/trusted-image-builds/latest",
    response_model=TrustedImageBuildView,
)
async def get_latest_release_image_build(
    _controller: ControllerDep,
    session: SessionDep,
    environment: Annotated[str, Query(pattern=r"^[a-z][a-z0-9-]{0,31}$")] = "prod",
) -> TrustedImageBuildView:
    """Return the newest successfully published immutable screener image."""
    row = await session.scalar(
        select(TrustedImageBuild)
        .where(
            TrustedImageBuild.environment == environment,
            TrustedImageBuild.component == "screener",
            TrustedImageBuild.status == "succeeded",
            TrustedImageBuild.image_digest.is_not(None),
        )
        .order_by(
            TrustedImageBuild.completed_at.desc(), TrustedImageBuild.created_at.desc()
        )
        .limit(1)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="no successful screener image")
    return _trusted_build_view(row)


@router.get(
    "/controller/trusted-image-builds/{build_id}",
    response_model=TrustedImageBuildView,
)
async def get_release_image_build(
    build_id: UUID,
    _controller: ControllerDep,
    session: SessionDep,
) -> TrustedImageBuildView:
    row = await session.get(TrustedImageBuild, build_id)
    if row is None:
        raise HTTPException(status_code=404, detail="trusted image build not found")
    return _trusted_build_view(row)


@router.put(
    "/controller/trusted-image-builds/{build_id}",
    response_model=TrustedImageBuildView,
)
async def update_trusted_image_build(
    build_id: UUID,
    payload: TrustedImageBuildUpdateRequest,
    _controller: ControllerDep,
    session: SessionDep,
) -> TrustedImageBuildView:
    """Record the immutable image digest from the trusted release runner."""
    now = datetime.now(UTC)
    async with session.begin():
        row = await session.scalar(
            select(TrustedImageBuild)
            .where(TrustedImageBuild.build_id == build_id)
            .with_for_update()
        )
        if row is None:
            raise HTTPException(status_code=404, detail="trusted image build not found")
        if row.controller_epoch != payload.controller_epoch:
            raise HTTPException(status_code=409, detail="build lease epoch is stale")
        if row.status in {"succeeded", "failed", "canceled"}:
            raise HTTPException(status_code=409, detail="trusted build is terminal")
        if row.status != "fallback_required":
            raise HTTPException(
                status_code=409, detail="build is not awaiting a result"
            )
        if payload.status != "succeeded" or payload.provider != "gcp":
            raise HTTPException(
                status_code=409,
                detail="release build accepts only a successful trusted runner result",
            )
        if payload.status == "succeeded" and payload.image_digest is None:
            raise HTTPException(
                status_code=422, detail="successful build requires digest"
            )
        if payload.status != "succeeded" and payload.image_digest is not None:
            raise HTTPException(
                status_code=422, detail="only a successful build carries digest"
            )
        if (
            payload.status in {"failed", "fallback_required"}
            and payload.error_code is None
        ):
            raise HTTPException(
                status_code=422, detail="failed build requires error code"
            )
        row.status = payload.status
        row.provider = payload.provider
        row.provider_resource_id = payload.provider_resource_id
        row.image_digest = payload.image_digest
        row.error_code = payload.error_code
        row.started_at = row.started_at or now
        row.updated_at = now
        if payload.status in {"succeeded", "failed", "fallback_required"}:
            row.completed_at = now
            row.lease_expires_at = None
    return _trusted_build_view(row)


async def _authorized_node(
    request: Request,
    session: AsyncSession,
    *,
    environment: str,
    require_active: bool = True,
    lock: bool,
) -> ScreenerNode:
    """Load the caller's enrolled node, optionally taking its row lock.

    The row lock serializes capacity accounting for one node, so only the
    claim endpoints take it, and only around the count-then-claim section.
    Job status updates lock their own job row instead: on 2026-09-07 the
    shared node row was the single hottest lock in production (23,501 waits
    over 500 ms, up to 12 s) because every update and every claim on
    subnet-screener-1 queued behind whichever transaction held it.
    """
    node_id = getattr(request.state, "screener_node_id", None)
    if node_id is None:
        raise ScreenerAuthError("node-scoped job claims require enrolled-node auth")
    if lock:
        # ``populate_existing`` matters: the claim endpoints first read the
        # node unlocked, so it is already in the identity map, and without it
        # SQLAlchemy takes the lock but hands back that pre-lock snapshot. A
        # node drained, disabled or re-scoped in between would still claim.
        node = await session.scalar(
            select(ScreenerNode)
            .where(ScreenerNode.node_id == node_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    else:
        node = await session.get(ScreenerNode, node_id)
    if node is None or node.environment != environment:
        raise ScreenerAuthError("screener node is not authorized for this environment")
    if require_active and node.status != "active":
        raise HTTPException(status_code=409, detail="screener node is not active")
    if not require_active and node.status not in {"active", "draining"}:
        raise HTTPException(status_code=409, detail="screener node cannot update jobs")
    return node


async def _locked_active_node(
    request: Request,
    session: AsyncSession,
    *,
    environment: str,
    require_active: bool = True,
) -> ScreenerNode:
    """Row-locked variant for the claim critical section."""
    return await _authorized_node(
        request,
        session,
        environment=environment,
        require_active=require_active,
        lock=True,
    )


async def _active_node(
    request: Request,
    session: AsyncSession,
    *,
    environment: str,
    require_active: bool = True,
) -> ScreenerNode:
    """Unlocked variant for reads and for job-row updates."""
    return await _authorized_node(
        request,
        session,
        environment=environment,
        require_active=require_active,
        lock=False,
    )


async def _node_sandbox_usage(session: AsyncSession, *, node_id: str) -> int:
    builds = await session.scalar(
        select(func.count())
        .select_from(SubmissionImageBuild)
        .where(
            SubmissionImageBuild.node_id == node_id,
            SubmissionImageBuild.status.in_(("leased", "running")),
        )
    )
    runtime = await session.scalar(
        select(func.count())
        .select_from(SubmissionImageBuild)
        .where(
            SubmissionImageBuild.runtime_node_id == node_id,
            SubmissionImageBuild.runtime_status == "running",
        )
    )
    return int(builds or 0) + int(runtime or 0)


@router.get(
    "/nodes/channel-settings",
    response_model=EffectiveScreenerNodeChannelSettings,
)
async def get_effective_node_channel_settings(
    request: Request,
    _screener: ScreenerQueueDep,
    session: SessionDep,
) -> EffectiveScreenerNodeChannelSettings:
    node_id = getattr(request.state, "screener_node_id", None)
    if node_id is None:
        raise ScreenerAuthError("node settings require enrolled-node auth")
    node = await session.get(ScreenerNode, node_id)
    if node is None:
        raise ScreenerAuthError("screener node is not authorized")
    revision, settings = await resolve_screener_node_channel_settings(
        session, node_id=node.node_id
    )
    return EffectiveScreenerNodeChannelSettings(
        environment=node.environment,
        node_id=node.node_id,
        revision=revision,
        settings=settings,
    )


@router.post(
    "/nodes/jobs/submission-image-builds/claim",
    response_model=SubmissionImageBuildClaimResponse,
)
async def claim_node_submission_image_build(
    payload: ScreenerNodeJobClaimRequest,
    request: Request,
    _screener: ScreenerQueueDep,
    session: SessionDep,
) -> SubmissionImageBuildClaimResponse:
    """Atomically enforce node and shared-VM limits before minting a job token."""
    now = datetime.now(UTC)
    async with session.begin():
        node = await _active_node(request, session, environment=payload.environment)
        _, provider_settings = await resolve_screener_provider_settings(
            session, environment=payload.environment
        )
        if not provider_settings.build_provider_priority or (
            provider_settings.build_provider_priority[0] != node.provider
        ):
            return SubmissionImageBuildClaimResponse(build=None)
        _, limits = await resolve_screener_node_channel_settings(
            session, node_id=node.node_id
        )
        # Re-read under the row lock: capacity accounting for this node must be
        # serialized, but the settings reads above need no lock.
        node = await _locked_active_node(
            request, session, environment=payload.environment
        )
        active_builds = await session.scalar(
            select(func.count())
            .select_from(SubmissionImageBuild)
            .where(
                SubmissionImageBuild.node_id == node.node_id,
                SubmissionImageBuild.status.in_(("leased", "running")),
            )
        )
        if int(active_builds or 0) >= limits.build_concurrency or (
            await _node_sandbox_usage(session, node_id=node.node_id)
            >= limits.sandbox_slots
        ):
            return SubmissionImageBuildClaimResponse(build=None)
        await session.execute(
            update(SubmissionImageBuild)
            .where(
                SubmissionImageBuild.node_id == node.node_id,
                SubmissionImageBuild.status.in_(("leased", "running")),
                SubmissionImageBuild.lease_expires_at < now,
            )
            .values(
                status="fallback_required",
                error_code="FLEET_SUBMISSION_BUILD_LEASE_EXHAUSTED",
                runtime_status="skipped",
                runtime_error_code="FLEET_RUNTIME_SKIPPED_BUILD_UNAVAILABLE",
                runtime_completed_at=now,
                completed_at=now,
                lease_expires_at=None,
                job_token_hash=None,
                job_token_expires_at=None,
                updated_at=now,
            )
        )
        row = await session.scalar(
            select(SubmissionImageBuild)
            .join(
                ScreeningAttempt,
                ScreeningAttempt.attempt_id == SubmissionImageBuild.attempt_id,
            )
            .where(
                SubmissionImageBuild.environment == payload.environment,
                ScreeningAttempt.status == "running",
                ScreeningAttempt.deadline > now,
                SubmissionImageBuild.status == "queued",
            )
            .order_by(SubmissionImageBuild.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if row is None:
            return SubmissionImageBuildClaimResponse(build=None)
        token = _fresh_node_token()
        token_expires_at = now + _SUBMISSION_BUILD_JOB_TTL
        row.status = "leased"
        row.provider = node.provider
        row.node_id = node.node_id
        row.controller_epoch = f"node:{node.node_id}:{uuid4().hex[:16]}"
        row.lease_expires_at = now + _SUBMISSION_BUILD_LEASE_TTL
        row.attempt_count += 1
        row.job_token_hash = hashlib.sha256(token.encode()).hexdigest()
        row.job_token_expires_at = token_expires_at
        row.updated_at = now
    return SubmissionImageBuildClaimResponse(
        build=SubmissionImageBuildClaimView(
            build_id=row.build_id,
            agent_id=row.agent_id,
            attempt_id=row.attempt_id,
            artifact_sha256=row.artifact_sha256,
            image_ref=row.image_ref,
            job_token=token,
            job_token_expires_at=token_expires_at,
        )
    )


@router.put(
    "/nodes/jobs/submission-image-builds/{build_id}",
    response_model=None,
    status_code=204,
)
async def update_node_submission_image_build(
    build_id: UUID,
    payload: ScreenerNodeJobUpdateRequest,
    request: Request,
    _screener: ScreenerQueueDep,
    session: SessionDep,
) -> None:
    now = datetime.now(UTC)
    async with session.begin():
        node = await _active_node(
            request, session, environment="prod", require_active=False
        )
        row = await session.scalar(
            select(SubmissionImageBuild)
            .where(SubmissionImageBuild.build_id == build_id)
            .with_for_update()
        )
        if row is None or row.node_id != node.node_id:
            raise HTTPException(
                status_code=404, detail="submission image build not found"
            )
        if row.status not in {"leased", "running"}:
            raise HTTPException(status_code=409, detail="submission build is terminal")
        row.status = payload.status
        row.provider = node.provider
        row.provider_resource_id = payload.provider_resource_id
        row.error_code = payload.error_code
        row.started_at = row.started_at or now
        row.updated_at = now
        if payload.status == "fallback_required":
            attempt = await session.get(
                ScreeningAttempt, row.attempt_id, with_for_update=True
            )
            marker = _FLEET_SUBMISSION_FAILURE_RE.fullmatch(payload.error_code or "")
            if attempt is not None and marker is not None:
                attempt.failure_provider = node.provider
                stage = marker.group(1)
                attempt.failure_lane = (
                    "buildkit" if stage.startswith("BUILDKIT") else "build"
                )
                attempt.private_failure_detail = (
                    _FLEET_PRIVATE_BUILD_FAILURE_DETAILS.get(
                        stage, f"DITTO_SUBMISSION_BUILD_FAILED={stage}"
                    )
                )
                attempt.failure_captured_at = now
            if row.runtime_status in {"pending", "running"}:
                row.runtime_status = "skipped"
                row.runtime_error_code = "FLEET_RUNTIME_SKIPPED_BUILD_UNAVAILABLE"
                row.runtime_completed_at = now
            row.completed_at = now
            row.lease_expires_at = None
            row.job_token_hash = None
            row.job_token_expires_at = None


@router.get(
    "/nodes/jobs/submission-image-builds/{build_id}",
    response_model=SubmissionImageBuildControllerStatusResponse,
)
async def get_node_submission_image_build(
    build_id: UUID,
    request: Request,
    _screener: ScreenerQueueDep,
    session: SessionDep,
) -> SubmissionImageBuildControllerStatusResponse:
    node_id = getattr(request.state, "screener_node_id", None)
    row = await session.get(SubmissionImageBuild, build_id)
    if row is None or row.node_id != node_id:
        raise HTTPException(status_code=404, detail="submission image build not found")
    return SubmissionImageBuildControllerStatusResponse(
        build_id=row.build_id, status=cast(Any, row.status)
    )


@router.post(
    "/nodes/jobs/submission-runtime-smokes/claim",
    response_model=SubmissionRuntimeArtifactClaimResponse,
)
async def claim_node_submission_runtime_smoke(
    payload: ScreenerNodeJobClaimRequest,
    request: Request,
    _screener: ScreenerDownloadDep,
    session: SessionDep,
    storage: StorageDep,
) -> SubmissionRuntimeArtifactClaimResponse:
    now = datetime.now(UTC)
    async with session.begin():
        node = await _active_node(request, session, environment=payload.environment)
        _, provider_settings = await resolve_screener_provider_settings(
            session, environment=payload.environment
        )
        if not provider_settings.runtime_provider_priority or (
            provider_settings.runtime_provider_priority[0] != node.provider
        ):
            return SubmissionRuntimeArtifactClaimResponse(artifact=None)
        _, limits = await resolve_screener_node_channel_settings(
            session, node_id=node.node_id
        )
        # Re-read under the row lock: capacity accounting for this node must be
        # serialized, but the settings reads above need no lock.
        node = await _locked_active_node(
            request, session, environment=payload.environment
        )
        active_runtime = await session.scalar(
            select(func.count())
            .select_from(SubmissionImageBuild)
            .where(
                SubmissionImageBuild.runtime_node_id == node.node_id,
                SubmissionImageBuild.runtime_status == "running",
            )
        )
        if int(active_runtime or 0) >= limits.runtime_concurrency or (
            await _node_sandbox_usage(session, node_id=node.node_id)
            >= limits.sandbox_slots
        ):
            return SubmissionRuntimeArtifactClaimResponse(artifact=None)
        row = await session.scalar(
            select(SubmissionImageBuild)
            .where(
                SubmissionImageBuild.environment == payload.environment,
                SubmissionImageBuild.status.in_(("succeeded", "consumed")),
                SubmissionImageBuild.runtime_status == "pending",
                SubmissionImageBuild.output_sha256.is_not(None),
                SubmissionImageBuild.output_size_bytes.is_not(None),
            )
            .order_by(SubmissionImageBuild.completed_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if row is None:
            return SubmissionRuntimeArtifactClaimResponse(artifact=None)
        row.runtime_status = "running"
        row.runtime_node_id = node.node_id
        row.controller_epoch = f"node:{node.node_id}:{uuid4().hex[:16]}"
        row.updated_at = now
        output_sha256 = cast(str, row.output_sha256)
        output_size_bytes = cast(int, row.output_size_bytes)
        output_key = row.output_key
        build_id = row.build_id
        agent_id = row.agent_id
        attempt_id = row.attempt_id
        node_id = node.node_id
    url = await storage.presigned_get_url(
        key=output_key,
        expires_in=int(_SUBMISSION_BUILD_URL_TTL.total_seconds()),
    )
    await record_artifact_fetch(
        session,
        agent_id=agent_id,
        endpoint=ENDPOINT_SCREENER_RUNTIME_SMOKE,
        requester_kind="screener",
        requester_id=node_id,
        lease_id=attempt_id,
        source_ip=client_ip(request),
        detail=request_detail(
            request,
            served_source=False,
            served_screened_image=True,
            build_id=str(build_id),
            image_sha256=output_sha256,
        ),
    )
    return SubmissionRuntimeArtifactClaimResponse(
        artifact=SubmissionRuntimeArtifactResponse(
            build_id=build_id,
            archive_url_b64=base64.b64encode(url.encode()).decode(),
            output_sha256=output_sha256,
            output_size_bytes=output_size_bytes,
            destination=f"{_CANDIDATE_RUNTIME_REGISTRY}:build-{build_id.hex}",
        )
    )


@router.post(
    "/nodes/jobs/submission-runtime-smokes/{build_id}/result",
    response_model=None,
    status_code=204,
)
async def complete_node_submission_runtime_smoke(
    build_id: UUID,
    payload: ScreenerNodeRuntimeResultRequest,
    request: Request,
    _screener: ScreenerVerdictDep,
    session: SessionDep,
    storage: StorageDep,
) -> None:
    async with session.begin():
        node = await _active_node(
            request, session, environment="prod", require_active=False
        )
        row = await session.scalar(
            select(SubmissionImageBuild)
            .where(SubmissionImageBuild.build_id == build_id)
            .with_for_update()
        )
        if row is None or row.runtime_node_id != node.node_id:
            raise HTTPException(status_code=404, detail="runtime smoke not found")
        epoch = row.controller_epoch
        image_reference = payload.image_reference
        if (
            payload.status == "succeeded"
            and image_reference is None
            and row.output_image_id is not None
        ):
            image_reference = (
                f"fleet.local/{node.node_id}/candidate@{row.output_image_id}"
            )
    if epoch is None:
        raise HTTPException(status_code=409, detail="runtime smoke fence is stale")
    output_key: str | None = None
    async with session.begin():
        row = await session.scalar(
            select(SubmissionImageBuild)
            .where(SubmissionImageBuild.build_id == build_id)
            .with_for_update()
        )
        if row is None or row.controller_epoch != epoch:
            raise HTTPException(status_code=409, detail="runtime smoke fence is stale")
        if row.status not in {"succeeded", "consumed"} or row.runtime_status not in {
            "pending",
            "running",
        }:
            raise HTTPException(status_code=409, detail="runtime smoke is terminal")
        row.runtime_status = payload.status
        row.runtime_provider_resource_id = payload.provider_resource_id
        row.runtime_image_reference = image_reference
        row.runtime_error_code = payload.error_code
        row.updated_at = datetime.now(UTC)
        if payload.status in {"succeeded", "fallback_required"}:
            row.runtime_completed_at = row.updated_at
            if row.consumed_at is not None:
                output_key = row.output_key
    if (
        output_key is not None
        and payload.status != "succeeded"
        and await storage.object_exists(key=output_key)
    ):
        await storage.delete_object(key=output_key)


@router.post(
    "/nodes/jobs/submission-source-reviews/claim",
    response_model=SubmissionSourceReviewClaimResponse,
)
async def claim_node_submission_source_review(
    payload: ScreenerNodeJobClaimRequest,
    request: Request,
    _screener: ScreenerQueueDep,
    session: SessionDep,
) -> SubmissionSourceReviewClaimResponse:
    now = datetime.now(UTC)
    async with session.begin():
        node = await _active_node(request, session, environment=payload.environment)
        _, provider_settings = await resolve_screener_provider_settings(
            session, environment=payload.environment
        )
        if not provider_settings.source_review_provider_priority or (
            provider_settings.source_review_provider_priority[0] != node.provider
        ):
            return SubmissionSourceReviewClaimResponse(review=None)
        _, limits = await resolve_screener_node_channel_settings(
            session, node_id=node.node_id
        )
        # Re-read under the row lock: capacity accounting for this node must be
        # serialized, but the settings reads above need no lock.
        node = await _locked_active_node(
            request, session, environment=payload.environment
        )
        active_reviews = await session.scalar(
            select(func.count())
            .select_from(SubmissionSourceReview)
            .where(
                SubmissionSourceReview.node_id == node.node_id,
                SubmissionSourceReview.status.in_(("leased", "running")),
            )
        )
        if int(active_reviews or 0) >= limits.source_review_concurrency:
            return SubmissionSourceReviewClaimResponse(review=None)
        row = await session.scalar(
            select(SubmissionSourceReview)
            .join(
                ScreeningAttempt,
                ScreeningAttempt.attempt_id == SubmissionSourceReview.attempt_id,
            )
            .where(
                SubmissionSourceReview.environment == payload.environment,
                ScreeningAttempt.status == "running",
                ScreeningAttempt.deadline > now,
                SubmissionSourceReview.status == "queued",
                exists().where(
                    (
                        SubmissionImageBuild.attempt_id
                        == SubmissionSourceReview.attempt_id
                    )
                    & (SubmissionImageBuild.status.in_(("succeeded", "consumed")))
                    & (SubmissionImageBuild.runtime_status == "succeeded")
                ),
            )
            .order_by(SubmissionSourceReview.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if row is None:
            return SubmissionSourceReviewClaimResponse(review=None)
        attempt = await session.get(ScreeningAttempt, row.attempt_id)
        review_settings: ScreenerReviewSettings | None = None
        review_settings_revision: int | None = None
        review_settings_checksum: str | None = None
        if attempt is not None and attempt.review_settings_revision is not None:
            revision = await session.get(
                ScreenerReviewSettingsRevision, attempt.review_settings_revision
            )
            if (
                revision is None
                or revision.checksum != attempt.review_settings_checksum
                or revision.scope != attempt.review_settings_scope
            ):
                raise HTTPException(
                    status_code=409,
                    detail="source review settings binding is unavailable",
                )
            review_settings = ScreenerReviewSettings.model_validate(revision.settings)
            review_settings_revision = revision.revision
            review_settings_checksum = revision.checksum
        image_build = await session.scalar(
            select(TrustedImageBuild)
            .where(
                TrustedImageBuild.environment == payload.environment,
                TrustedImageBuild.component == "screener",
                TrustedImageBuild.status == "succeeded",
                TrustedImageBuild.image_digest.is_not(None),
            )
            .order_by(TrustedImageBuild.completed_at.desc())
            .limit(1)
        )
        if image_build is None or image_build.image_digest is None:
            return SubmissionSourceReviewClaimResponse(review=None)
        token = _fresh_node_token()
        token_expires_at = now + _SOURCE_REVIEW_JOB_TTL
        row.status = "leased"
        row.provider = node.provider
        row.node_id = node.node_id
        row.controller_epoch = f"node:{node.node_id}:{uuid4().hex[:16]}"
        row.lease_expires_at = now + _SOURCE_REVIEW_LEASE_TTL
        row.attempt_count += 1
        row.job_token_hash = hashlib.sha256(token.encode()).hexdigest()
        row.job_token_expires_at = token_expires_at
        row.updated_at = now
        image_repository = image_build.destination.rsplit(":", 1)[0]
        image_reference = f"{image_repository}@{image_build.image_digest}"
    return SubmissionSourceReviewClaimResponse(
        review=SubmissionSourceReviewClaimView(
            review_id=row.review_id,
            agent_id=row.agent_id,
            attempt_id=row.attempt_id,
            artifact_sha256=row.artifact_sha256,
            image_reference=image_reference,
            job_token=token,
            job_token_expires_at=token_expires_at,
            review_settings_revision=review_settings_revision,
            review_settings_checksum=review_settings_checksum,
            review_settings=review_settings,
        )
    )


@router.put(
    "/nodes/jobs/submission-source-reviews/{review_id}",
    response_model=None,
    status_code=204,
)
async def update_node_submission_source_review(
    review_id: UUID,
    payload: ScreenerNodeJobUpdateRequest,
    request: Request,
    _screener: ScreenerQueueDep,
    session: SessionDep,
) -> None:
    now = datetime.now(UTC)
    async with session.begin():
        node = await _active_node(
            request, session, environment="prod", require_active=False
        )
        row = await session.scalar(
            select(SubmissionSourceReview)
            .where(SubmissionSourceReview.review_id == review_id)
            .with_for_update()
        )
        if row is None or row.node_id != node.node_id:
            raise HTTPException(status_code=404, detail="source review not found")
        if row.status not in {"leased", "running"}:
            raise HTTPException(status_code=409, detail="source review is terminal")
        row.status = payload.status
        row.provider = node.provider
        row.provider_resource_id = payload.provider_resource_id
        row.error_code = payload.error_code
        row.started_at = row.started_at or now
        row.updated_at = now
        if payload.status == "fallback_required":
            row.completed_at = now
            row.lease_expires_at = None
            row.job_token_hash = None
            row.job_token_expires_at = None


@router.get(
    "/nodes/jobs/submission-source-reviews/{review_id}",
    response_model=SubmissionSourceReviewControllerStatusResponse,
)
async def get_node_submission_source_review(
    review_id: UUID,
    request: Request,
    _screener: ScreenerQueueDep,
    session: SessionDep,
) -> SubmissionSourceReviewControllerStatusResponse:
    node_id = getattr(request.state, "screener_node_id", None)
    row = await session.get(SubmissionSourceReview, review_id)
    if row is None or row.node_id != node_id:
        raise HTTPException(status_code=404, detail="source review not found")
    return SubmissionSourceReviewControllerStatusResponse(
        review_id=row.review_id, status=cast(Any, row.status)
    )


@router.get(
    "/submission-source-reviews/{review_id}/source",
    response_model=SubmissionSourceReviewSourceResponse,
)
async def get_submission_source_review_source(
    review_id: UUID,
    request: Request,
    session: SessionDep,
    storage: StorageDep,
    authorization: Annotated[str | None, Header()] = None,
) -> SubmissionSourceReviewSourceResponse:
    async with session.begin():
        row = await _locked_source_review_for_job(
            session, review_id=review_id, authorization=authorization
        )
        attempt = await session.get(ScreeningAttempt, row.attempt_id)
        if attempt is None:
            raise HTTPException(
                status_code=409, detail="source-review attempt is unavailable"
            )
        agent_id = row.agent_id
        artifact_sha256 = row.artifact_sha256
        policy_version = attempt.policy_version
        requester_id = row.node_id or row.provider or "source-review-job"
        requester_instance_id = row.provider_resource_id
        attempt_id = row.attempt_id
        agent = await session.get(Agent, agent_id)
        if agent is None:
            raise HTTPException(
                status_code=409, detail="source-review agent is unavailable"
            )
        bench_version = await arrival_bench_version(session, agent=agent)
        scored_runtime_evidence = await scored_runtime_evidence_for_lease(
            session,
            attempt_id=attempt.attempt_id,
            artifact_sha256=artifact_sha256,
            policy_version=policy_version,
            bench_version=bench_version,
        )
    url = await storage.presigned_get_url(
        key=_artifact_key(agent_id),
        expires_in=int(_SOURCE_REVIEW_URL_TTL.total_seconds()),
    )
    await record_artifact_fetch(
        session,
        agent_id=agent_id,
        endpoint=ENDPOINT_SCREENER_SOURCE_REVIEW,
        requester_kind="screener",
        requester_id=requester_id,
        requester_instance_id=requester_instance_id,
        lease_id=attempt_id,
        bench_version=bench_version,
        artifact_sha256=artifact_sha256,
        source_ip=client_ip(request),
        detail=request_detail(request, served_source=True, review_id=str(review_id)),
    )
    return SubmissionSourceReviewSourceResponse(
        source_url_b64=base64.b64encode(url.encode()).decode(),
        artifact_sha256=artifact_sha256,
        policy_version=policy_version,
        scored_runtime_evidence=scored_runtime_evidence,
    )


@router.post(
    "/submission-source-reviews/{review_id}/complete",
    response_model=SubmissionSourceReviewCompleteResponse,
)
async def complete_submission_source_review(
    review_id: UUID,
    payload: SubmissionSourceReviewCompleteRequest,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
) -> SubmissionSourceReviewCompleteResponse:
    now = datetime.now(UTC)
    parked = False
    async with session.begin():
        circuit = await session.scalar(
            select(ProviderOutageCircuit)
            .where(ProviderOutageCircuit.provider == "openrouter")
            .with_for_update()
        )
        row = await _locked_source_review_for_job(
            session, review_id=review_id, authorization=authorization
        )
        attempt = await session.get(ScreeningAttempt, row.attempt_id)
        if attempt is None:
            raise HTTPException(
                status_code=409, detail="source-review attempt is unavailable"
            )
        expected_policy_suffix = f"-policy-v{attempt.policy_version}"
        finding = payload.observation.finding
        if finding is not None and finding.artifact_sha256 != row.artifact_sha256:
            raise HTTPException(
                status_code=409, detail="source-review artifact mismatch"
            )
        if finding is not None and not finding.prompt_revision.endswith(
            expected_policy_suffix
        ):
            raise HTTPException(
                status_code=409, detail="source-review finding policy mismatch"
            )
        if finding is not None:
            expected_assessment_schema = 2 if attempt.policy_version >= 13 else 1
            assessment = finding.invariant_assessment
            if (
                assessment is None
                or assessment.schema_version != expected_assessment_schema
            ):
                raise HTTPException(
                    status_code=409,
                    detail="source-review invariant policy mismatch",
                )
        review_audit = payload.observation.review_audit
        if review_audit is not None and not review_audit.prompt_revision.endswith(
            expected_policy_suffix
        ):
            raise HTTPException(
                status_code=409, detail="source-review audit policy mismatch"
            )
        adjudication = payload.observation.adjudication
        if adjudication is not None and (
            adjudication.policy_version != attempt.policy_version
            or not adjudication.prompt_revision.endswith(expected_policy_suffix)
        ):
            raise HTTPException(
                status_code=409, detail="source-review adjudication policy mismatch"
            )
        row.observation = payload.observation.model_dump(mode="json")
        parked = bool(
            circuit is not None
            and circuit.state == "open"
            and payload.observation.error_code == "source-review-http-429"
        )
        row.status = "queued" if parked else "succeeded"
        if parked:
            assert circuit is not None
            row.provider_outage_epoch = (
                circuit.epoch
                if row.provider_outage_attempted_epoch != circuit.epoch
                else None
            )
        else:
            row.provider_outage_epoch = None
        row.completed_at = None if parked else now
        row.updated_at = now
        row.lease_expires_at = None
        row.job_token_hash = None
        row.job_token_expires_at = None
        if parked:
            row.controller_epoch = None
    return SubmissionSourceReviewCompleteResponse(verified=True)


@router.put("/controller/nodes/{node_id}", response_model=None, status_code=204)
async def update_screener_node_status(
    node_id: str,
    payload: ScreenerNodeStatusRequest,
    _controller: ControllerDep,
    session: SessionDep,
) -> None:
    """Drain, quarantine, reactivate, or revoke one enrolled node."""
    now = datetime.now(UTC)
    async with session.begin():
        await _require_controller_epoch(
            session,
            environment=payload.environment,
            epoch=payload.controller_epoch,
            now=now,
        )
        node = await session.scalar(
            select(ScreenerNode)
            .where(ScreenerNode.node_id == node_id)
            .with_for_update()
        )
        if node is None:
            raise HTTPException(status_code=404, detail="screener node not found")
        if node.status == "revoked" and payload.status != "revoked":
            raise HTTPException(status_code=409, detail="revoked node is terminal")
        node.status = payload.status
        node.status_reason = payload.reason
        if payload.status == "revoked":
            node.revoked_at = node.revoked_at or now
            node.previous_token_hash = None
            node.previous_token_expires_at = None
            node.verification_replay_capacity = 0
        else:
            node.revoked_at = None


@router.get("/controller/nodes", response_model=ScreenerControllerNodesResponse)
async def list_controller_nodes(
    request: Request,
    _controller: ControllerDep,
    session: SessionDep,
    environment: Annotated[str, Query(pattern=r"^[a-z][a-z0-9-]{0,31}$")] = "prod",
) -> ScreenerControllerNodesResponse:
    """Return redacted enrollment readiness for provider reconciliation."""
    now = datetime.now(UTC)
    required_policy = (await _required_policy(session)).required_policy_version
    nodes = list(
        await session.scalars(
            select(ScreenerNode)
            .where(ScreenerNode.environment == environment)
            .order_by(ScreenerNode.node_id)
        )
    )
    heartbeats: dict[tuple[str, str], ScreenerHeartbeat] = {}
    for row in await session.scalars(
        select(ScreenerHeartbeat).order_by(ScreenerHeartbeat.seen_at.desc())
    ):
        heartbeats.setdefault((row.screener_hotkey, row.instance_id), row)
    running_hotkeys = list(
        await session.scalars(
            select(ScreeningAttempt.screener_hotkey).where(
                ScreeningAttempt.status == "running",
                ScreeningAttempt.deadline > now,
            )
        )
    )
    active_hotkeys = set(running_hotkeys)
    legacy_gcp_running_attempts = running_hotkeys.count(
        request.app.state.config.screener_auth.hotkey
    )
    response: list[ScreenerControllerNodeState] = []
    enrolled_instance_ids = {node.node_id for node in nodes}
    for node in nodes:
        _, channel_settings = await resolve_screener_node_channel_settings(
            session, node_id=node.node_id
        )
        node_heartbeats = [
            heartbeat
            for (hotkey, instance_id), heartbeat in heartbeats.items()
            if hotkey == node.screener_hotkey
            and _is_enrolled_node_heartbeat_instance(
                node_id=node.node_id, instance_id=instance_id
            )
        ]
        heartbeat = max(node_heartbeats, key=lambda row: row.seen_at, default=None)
        seen_at = heartbeat.seen_at if heartbeat is not None else None
        if seen_at is not None and seen_at.tzinfo is None:
            seen_at = seen_at.replace(tzinfo=UTC)
        ready = bool(
            node.status == "active"
            and heartbeat is not None
            and seen_at is not None
            and now - seen_at <= timedelta(seconds=_CONTROLLER_HEARTBEAT_READY_SECONDS)
            and heartbeat.policy_version == required_policy
        )
        response.append(
            ScreenerControllerNodeState.model_validate(
                {
                    "node_id": node.node_id,
                    "provider_resource_id": node.provider_resource_id,
                    "provider": node.provider,
                    "status": node.status,
                    "ready": ready,
                    "active_lease": node.screener_hotkey in active_hotkeys,
                    "screening_concurrency": (channel_settings.screening_concurrency),
                    "admission_open": channel_settings.screening_concurrency > 0,
                    "image_reference": node.image_reference,
                    "heartbeat_seen_at": seen_at,
                }
            )
        )
    for heartbeat in heartbeats.values():
        if (
            not heartbeat.instance_id.startswith("ditto-screener-fleet-")
            or heartbeat.instance_id in enrolled_instance_ids
        ):
            continue
        seen_at = heartbeat.seen_at
        if seen_at.tzinfo is None:
            seen_at = seen_at.replace(tzinfo=UTC)
        ready = bool(
            now - seen_at <= timedelta(seconds=_CONTROLLER_HEARTBEAT_READY_SECONDS)
            and heartbeat.policy_version == required_policy
        )
        response.append(
            ScreenerControllerNodeState(
                node_id=heartbeat.instance_id,
                provider_resource_id=heartbeat.instance_id,
                provider="gcp",
                status="active",
                ready=ready,
                active_lease=heartbeat.screener_hotkey in active_hotkeys,
                screening_concurrency=1,
                heartbeat_seen_at=seen_at,
                instance_busy=(
                    heartbeat.state == "screening"
                    or heartbeat.active_agent_id is not None
                ),
            )
        )
    return ScreenerControllerNodesResponse(
        nodes=tuple(response),
        legacy_gcp_running_attempts=legacy_gcp_running_attempts,
    )


def _review_settings_checksum(settings: ScreenerReviewSettings) -> str:
    return review_settings_checksum(settings)


async def _resolve_effective_review_settings(
    session: AsyncSession,
    *,
    instance_id: str,
    enrolled_node_id: str | None = None,
) -> EffectiveScreenerReviewSettings:
    """Resolve one immutable settings snapshot for fetch and claim binding.

    A persistent node can have multiple local heartbeat identities while
    keeping its credential and operator canary scope on the node. A worker's
    own override remains most specific, followed by its enrolled node scope,
    then the global posture. ``l2-report-canary*`` scopes are never a worker's
    posture, even for a node or legacy instance named inside that namespace:
    they exist only to be pinned to one report-only canary.
    """
    scopes = [instance_id]
    if (
        enrolled_node_id is not None
        and instance_id != enrolled_node_id
        and _is_enrolled_node_heartbeat_instance(
            node_id=enrolled_node_id, instance_id=instance_id
        )
    ):
        scopes.append(enrolled_node_id)
    scopes = [scope for scope in scopes if not is_l2_report_canary_scope(scope)]
    scopes.append("*")
    # Only each scope's newest revision is used. Workers resolve this on every
    # claim, so read one row per scope rather than the whole append-only
    # history (192 KB a call on prod in 2026-11).
    latest_by_scope: dict[str, ScreenerReviewSettingsRevision] = {
        revision.scope: revision
        for revision in await session.scalars(
            select(ScreenerReviewSettingsRevision)
            .where(ScreenerReviewSettingsRevision.scope.in_(scopes))
            .distinct(ScreenerReviewSettingsRevision.scope)
            .order_by(
                ScreenerReviewSettingsRevision.scope,
                ScreenerReviewSettingsRevision.revision.desc(),
            )
        )
    }
    row: ScreenerReviewSettingsRevision | None = None
    for scope in scopes:
        scoped_revision = latest_by_scope.get(scope)
        if (
            scoped_revision is not None
            and scoped_revision.settings.get("mode") != "inherit"
        ):
            row = scoped_revision
            break
    if row is None:
        settings = ScreenerReviewSettings()
        return EffectiveScreenerReviewSettings(
            revision=0,
            scope="builtin-default",
            settings=settings,
            checksum=_review_settings_checksum(settings),
        )
    return EffectiveScreenerReviewSettings(
        revision=row.revision,
        scope=row.scope,
        settings=ScreenerReviewSettings.model_validate_json(json.dumps(row.settings)),
        checksum=row.checksum,
    )


@router.get("/review-settings", response_model=EffectiveScreenerReviewSettings)
async def effective_review_settings(
    request: Request,
    response: Response,
    _screener_hotkey: ScreenerQueueDep,
    session: SessionDep,
    instance_id: Annotated[str, Query(pattern=_INSTANCE_ID_PATTERN)],
) -> EffectiveScreenerReviewSettings:
    """Return a worker, node, or global settings revision in that order."""
    enrolled_node_id = getattr(request.state, "screener_node_id", None)
    if enrolled_node_id is not None and not _is_enrolled_node_heartbeat_instance(
        node_id=enrolled_node_id, instance_id=instance_id
    ):
        raise ScreenerAuthError("review settings instance does not match enrolled node")
    result = await _resolve_effective_review_settings(
        session,
        instance_id=instance_id,
        enrolled_node_id=enrolled_node_id,
    )
    response.headers["Cache-Control"] = "private, no-cache"
    response.headers["ETag"] = f'"{result.revision}-{result.checksum}"'
    return result


@router.get(
    "/review-settings/revisions/{revision}",
    response_model=EffectiveScreenerReviewSettings,
)
async def review_settings_revision(
    revision: Annotated[int, Path(ge=1)],
    response: Response,
    _screener_hotkey: ScreenerQueueDep,
    session: SessionDep,
) -> EffectiveScreenerReviewSettings:
    """Return one immutable review posture bound into a claimed canary."""
    row = await session.get(ScreenerReviewSettingsRevision, revision)
    if row is None:
        raise HTTPException(
            status_code=404, detail="review settings revision not found"
        )
    response.headers["Cache-Control"] = "private, immutable"
    response.headers["ETag"] = f'"{row.revision}-{row.checksum}"'
    return EffectiveScreenerReviewSettings(
        revision=row.revision,
        scope=row.scope,
        settings=ScreenerReviewSettings.model_validate(row.settings),
        checksum=row.checksum,
    )


@router.post(
    "/agent/{agent_id}/probe-battery",
    response_model=ShadowReviewObservationResponse,
)
async def submit_probe_battery(
    agent_id: UUID,
    payload: ProbeBatteryObservationRequest,
    screener_hotkey: ScreenerVerdictDep,
    session: SessionDep,
) -> ShadowReviewObservationResponse:
    """Persist report-only probe battery leads without mutating submission state.

    A lead is an unverified black-box observation from dictated model replies;
    it never participates in the signed decision or any queue transition.
    """
    async with session.begin():
        attempt = await get_screening_attempt(
            session, attempt_id=payload.attempt_id, for_update=True
        )
        if (
            attempt is None
            or attempt.agent_id != agent_id
            or attempt.screener_hotkey != screener_hotkey
            or attempt.status != "running"
            or attempt.build_only
        ):
            raise AgentNotScreenableError(
                "probe battery does not match an active screening attempt"
            )
        if (
            attempt.review_settings_revision != payload.settings_revision
            or attempt.review_settings_scope != payload.settings_scope
            or attempt.review_settings_checksum != payload.settings_checksum
        ):
            raise AgentNotScreenableError(
                "probe battery settings differ from the attempt's claimed revision"
            )
        deadline = attempt.deadline
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        if datetime.now(UTC) > deadline:
            raise AgentNotScreenableError("probe battery arrived after lease expiry")
        agent = await get_agent_by_id(session, agent_id=agent_id, for_update=True)
        if agent is None:
            raise AgentNotFoundError(f"no agent with id={agent_id}")
        if agent.sha256.lower() != payload.artifact_sha256:
            raise AgentNotScreenableError(
                "probe battery artifact does not match the claimed submission"
            )
        settings = await session.get(
            ScreenerReviewSettingsRevision, payload.settings_revision
        )
        if (
            settings is None
            or settings.scope != payload.settings_scope
            or settings.checksum != payload.settings_checksum
            or settings.settings.get("probe_battery_mode") != "shadow"
        ):
            raise AgentNotScreenableError(
                "probe battery does not match a revision that enables it"
            )
        review: dict[str, Any] | None = (
            payload.review.model_dump(mode="json")
            if payload.review is not None
            else None
        )
        values = {
            "agent_id": agent_id,
            "screener_hotkey": screener_hotkey,
            "artifact_sha256": payload.artifact_sha256,
            "settings_revision": payload.settings_revision,
            "settings_scope": payload.settings_scope,
            "settings_checksum": payload.settings_checksum,
            "status": payload.status,
            "encoding": payload.encoding,
            "seed_first": payload.seed_first,
            "items_run": payload.items_run,
            "probe_count": payload.probe_count,
            "leads": [lead.model_dump(mode="json") for lead in payload.leads],
            "battery_ms": payload.battery_ms,
            "review": review,
        }
        existing = await session.get(ScreenerProbeBattery, payload.attempt_id)
        if existing is not None:
            battery_values = {k: v for k, v in values.items() if k != "review"}
            if any(
                getattr(existing, key) != value for key, value in battery_values.items()
            ):
                raise AgentNotScreenableError(
                    "probe battery conflicts with the stored attempt observation"
                )
            if existing.review is None and review is not None:
                # A retry may attach the report-only review to its battery.
                existing.review = review
            elif review is not None and existing.review != review:
                raise AgentNotScreenableError(
                    "probe review conflicts with the stored attempt observation"
                )
            return ShadowReviewObservationResponse(accepted=True)
        session.add(ScreenerProbeBattery(attempt_id=payload.attempt_id, **values))
    return ShadowReviewObservationResponse(accepted=True)


@router.post(
    "/agent/{agent_id}/shadow-review",
    response_model=ShadowReviewObservationResponse,
)
async def submit_shadow_review(
    agent_id: UUID,
    payload: ShadowReviewObservationRequest,
    screener_hotkey: ScreenerVerdictDep,
    session: SessionDep,
) -> ShadowReviewObservationResponse:
    """Persist attempt-owned telemetry without mutating submission state."""
    async with session.begin():
        attempt = await get_screening_attempt(
            session, attempt_id=payload.attempt_id, for_update=True
        )
        if (
            attempt is None
            or attempt.agent_id != agent_id
            or attempt.screener_hotkey != screener_hotkey
            or attempt.status != "running"
            or attempt.build_only
        ):
            raise AgentNotScreenableError(
                "shadow review does not match an active screening attempt"
            )
        deadline = attempt.deadline
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        if datetime.now(UTC) > deadline:
            raise AgentNotScreenableError("shadow review arrived after lease expiry")
        agent = await get_agent_by_id(session, agent_id=agent_id, for_update=True)
        if agent is None:
            raise AgentNotFoundError(f"no agent with id={agent_id}")
        if agent.sha256.lower() != payload.artifact_sha256:
            raise AgentNotScreenableError(
                "shadow review artifact does not match the claimed submission"
            )
        settings = await session.get(
            ScreenerReviewSettingsRevision, payload.settings_revision
        )
        if (
            settings is None
            or settings.scope != payload.settings_scope
            or settings.checksum != payload.settings_checksum
            or settings.settings.get("mode") != "shadow"
        ):
            raise AgentNotScreenableError(
                "shadow review does not match an applied shadow revision"
            )
        values = {
            "agent_id": agent_id,
            "screener_hotkey": screener_hotkey,
            "artifact_sha256": payload.artifact_sha256,
            "settings_revision": payload.settings_revision,
            "settings_scope": payload.settings_scope,
            "settings_checksum": payload.settings_checksum,
            "disposition": payload.disposition,
            "risk_level": payload.risk_level,
            "categories": list(payload.categories),
            "finding_digest": payload.finding_digest,
            "resolution_basis": payload.resolution_basis,
            "clearance_path": payload.clearance_path,
            "critic_disposition": payload.critic_disposition,
            "adjudicator_disposition": payload.adjudicator_disposition,
            "response_models": list(payload.response_models),
            "response_providers": list(payload.response_providers),
            "usage": payload.usage.model_dump(mode="json"),
        }
        existing = await session.get(ScreenerShadowReview, payload.attempt_id)
        if existing is not None:
            if any(getattr(existing, key) != value for key, value in values.items()):
                raise AgentNotScreenableError(
                    "shadow review conflicts with the stored attempt observation"
                )
            return ShadowReviewObservationResponse(accepted=True)
        session.add(ScreenerShadowReview(attempt_id=payload.attempt_id, **values))
    return ShadowReviewObservationResponse(accepted=True)


@router.post(
    "/agent/{agent_id}/review-usage",
    response_model=ScreeningReviewUsageResponse,
)
async def submit_review_usage(
    agent_id: UUID,
    payload: ScreeningReviewUsageRequest,
    screener_hotkey: ScreenerVerdictDep,
    session: SessionDep,
) -> ScreeningReviewUsageResponse:
    """Persist one attempt's review model usage without mutating its state.

    Same ownership rules as the shadow-review telemetry: the caller must hold
    the running, non-build-only attempt for this exact artifact, inside its
    lease. A retry with identical content is accepted; a different second
    report for the same attempt is refused rather than overwriting the first.
    """
    async with session.begin():
        attempt = await get_screening_attempt(
            session, attempt_id=payload.attempt_id, for_update=True
        )
        if (
            attempt is None
            or attempt.agent_id != agent_id
            or attempt.screener_hotkey != screener_hotkey
            or attempt.status != "running"
            or attempt.build_only
        ):
            raise AgentNotScreenableError(
                "review usage does not match an active screening attempt"
            )
        deadline = attempt.deadline
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        if datetime.now(UTC) > deadline:
            raise AgentNotScreenableError("review usage arrived after lease expiry")
        agent = await get_agent_by_id(session, agent_id=agent_id)
        if agent is None:
            raise AgentNotFoundError(f"no agent with id={agent_id}")
        if agent.sha256.lower() != payload.artifact_sha256 or (
            attempt.artifact_sha256 is not None
            and attempt.artifact_sha256.lower() != payload.artifact_sha256
        ):
            raise AgentNotScreenableError(
                "review usage artifact does not match the claimed submission"
            )
        values = {
            "agent_id": agent_id,
            "screener_hotkey": screener_hotkey,
            "artifact_sha256": payload.artifact_sha256,
            "stages": [entry.model_dump(mode="json") for entry in payload.stages],
            "total_input_tokens": payload.total_input_tokens,
            "total_output_tokens": payload.total_output_tokens,
            "total_cost_usd": Decimal(str(round(payload.total_cost_usd, 6))),
            "elapsed_ms": payload.elapsed_ms,
            "lineage_scope": payload.lineage_scope,
            "budget_stop": (
                payload.budget_stop.model_dump(mode="json")
                if payload.budget_stop is not None
                else None
            ),
        }
        existing = await session.get(ScreeningReviewUsage, payload.attempt_id)
        if existing is not None:
            if any(getattr(existing, key) != value for key, value in values.items()):
                raise AgentNotScreenableError(
                    "review usage conflicts with the stored attempt telemetry"
                )
            return ScreeningReviewUsageResponse(accepted=True)
        session.add(ScreeningReviewUsage(attempt_id=payload.attempt_id, **values))
    return ScreeningReviewUsageResponse(accepted=True)


@router.get(
    "/fanout-shadow-reviews/{shadow_id}/source",
    response_model=FanoutShadowSourceResponse,
)
async def get_fanout_shadow_source(
    shadow_id: UUID,
    request: Request,
    session: SessionDep,
    storage: StorageDep,
    authorization: Annotated[str | None, Header()] = None,
) -> FanoutShadowSourceResponse:
    """Mint one digest-bound source URL for an admitted shadow-only job."""
    async with session.begin():
        row = await _locked_fanout_shadow_for_job(
            session, shadow_id=shadow_id, authorization=authorization
        )
        agent_id = row.agent_id
        artifact_sha256 = row.artifact_sha256
        policy_version = row.policy_version
        policy_manifest_profile = row.policy_manifest_profile
        policy_manifest_rotation_id = row.policy_manifest_rotation_id
        policy_manifest_digest_value = row.policy_manifest_digest
        requester_id = row.provider or "fanout-shadow-job"
        requester_instance_id = row.provider_resource_id
        attempt_id = row.attempt_id
    url = await storage.presigned_get_url(
        key=_artifact_key(agent_id),
        expires_in=int(_SOURCE_REVIEW_URL_TTL.total_seconds()),
    )
    await record_artifact_fetch(
        session,
        agent_id=agent_id,
        endpoint=ENDPOINT_SCREENER_FANOUT_SHADOW,
        requester_kind="screener",
        requester_id=requester_id,
        requester_instance_id=requester_instance_id,
        lease_id=attempt_id,
        artifact_sha256=artifact_sha256,
        source_ip=client_ip(request),
        detail=request_detail(request, served_source=True, shadow_id=str(shadow_id)),
    )
    return FanoutShadowSourceResponse(
        source_url_b64=base64.b64encode(url.encode()).decode(),
        artifact_sha256=artifact_sha256,
        policy_version=policy_version,
        policy_manifest_profile=cast(
            Literal["core", "l1", "l1_l2"], policy_manifest_profile
        ),
        policy_manifest_rotation_id=policy_manifest_rotation_id,
        policy_manifest_digest=policy_manifest_digest_value,
    )


@router.post(
    "/fanout-shadow-reviews/{shadow_id}/complete",
    response_model=FanoutShadowCompleteResponse,
)
async def complete_fanout_shadow_review(
    shadow_id: UUID,
    payload: FanoutShadowCompleteRequest,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
) -> FanoutShadowCompleteResponse:
    """Persist comparison evidence without touching screening authority."""
    now = datetime.now(UTC)
    async with session.begin():
        row = await _locked_fanout_shadow_for_job(
            session, shadow_id=shadow_id, authorization=authorization
        )
        if payload.report.get("artifact_sha256") != row.artifact_sha256:
            raise HTTPException(status_code=409, detail="fanout artifact mismatch")
        if payload.report.get("policy_version") != row.policy_version:
            raise HTTPException(status_code=409, detail="fanout policy mismatch")
        if (
            payload.report.get("policy_manifest_profile") != row.policy_manifest_profile
            or payload.report.get("policy_manifest_rotation_id")
            != row.policy_manifest_rotation_id
            or payload.report.get("policy_manifest_digest")
            != row.policy_manifest_digest
        ):
            raise HTTPException(
                status_code=409, detail="fanout policy manifest mismatch"
            )
        usage = payload.report["usage"]
        reported = usage.get("reported_cost_usd")
        reported_microusd = (
            round(float(reported) * 1_000_000) if reported is not None else None
        )
        unmetered = bool(
            usage.get("unmetered_requests", 0) or usage.get("unmetered_responses", 0)
        )
        settings_revision = await session.get(
            ScreenerReviewSettingsRevision, row.settings_revision
        )
        expected_model = (
            ScreenerReviewSettings.model_validate(
                settings_revision.settings
            ).fanout_shadow_model
            if settings_revision is not None
            else None
        )
        passes = payload.report.get("passes")
        response_models: list[str] = []
        if isinstance(passes, list):
            response_models.extend(
                model
                for item in passes
                if isinstance(item, dict)
                for model in item.get("response_models", [])
                if isinstance(model, str)
            )
        critic = payload.report.get("critic")
        if isinstance(critic, dict):
            response_models.extend(
                model
                for model in critic.get("response_models", [])
                if isinstance(model, str)
            )
        model_binding_invalid = bool(
            expected_model is None
            or payload.report.get("requested_model") != expected_model
            or usage.get("model_mismatch")
            or (payload.status == "succeeded" and not response_models)
            or any(
                not _fanout_response_model_matches(expected_model, model)
                for model in response_models
            )
        )
        exceeded = bool(
            reported_microusd is not None
            and reported_microusd > row.reserved_cost_microusd
        )
        baseline_outcome = row.baseline.get("outcome")
        baseline_candidate = (
            baseline_outcome
            in {
                "quarantine",
                "deterministic_reject",
            }
            or row.baseline.get("finding") is not None
        )
        fanout_candidate = payload.outcome in {
            "candidate",
            "unresolved_candidate",
            "critic_also_flagged",
        }
        coverage_complete = _fanout_protocol_complete(payload.report, payload.outcome)
        row.report = payload.report
        protocol_invalid = payload.status == "succeeded" and not coverage_complete
        invalid_result = (
            exceeded or model_binding_invalid or unmetered or protocol_invalid
        )
        row.coverage_complete = coverage_complete and not invalid_result
        row.disagrees_with_baseline = (
            baseline_candidate != fanout_candidate
            if row.coverage_complete and payload.status == "succeeded"
            else None
        )
        row.status = "incomplete" if invalid_result else payload.status
        row.outcome = "incomplete" if invalid_result else payload.outcome
        row.error_code = (
            "reported-cost-exceeded-reservation"
            if exceeded
            else "fanout-response-model-mismatch"
            if model_binding_invalid
            else "fanout-response-metering-incomplete"
            if unmetered
            else "fanout-review-protocol-incomplete"
            if protocol_invalid
            else payload.error_code
        )
        row.reported_cost_microusd = reported_microusd
        row.unmetered = unmetered
        row.completed_at = now
        row.updated_at = now
        row.lease_expires_at = None
        row.job_token_hash = None
        row.job_token_expires_at = None
    return FanoutShadowCompleteResponse(accepted=True)


def _fanout_protocol_complete(report: dict, outcome: str) -> bool:
    """Require five provisional reviews and one source-verified final decision."""
    expected_passes = {
        "generalist",
        "answer_authority",
        "benchmark_engine",
        "tool_fidelity",
        "evasion_scope",
    }
    if (
        outcome
        not in {
            "no_findings",
            "candidate",
            "critic_also_flagged",
            "unresolved_candidate",
        }
        or report.get("outcome") != outcome
        or report.get("revision")
        not in (
            "fanout-source-review-v4",
            "fanout-source-review-v5",
            "fanout-source-review-v6",
        )
        or report.get("mode") != "shadow_report_only"
        or report.get("partition") != "specialists"
        or report.get("coverage_protocol") != "five-specialists-adjudicator-v2"
        or report.get("coverage_scope") != "source_review"
        or report.get("exhaustive_file_audit") is not False
    ):
        return False
    passes = report.get("passes")
    if (
        not isinstance(passes, list)
        or len(passes) != len(expected_passes)
        or not all(
            isinstance(item, dict)
            and isinstance(item.get("name"), str)
            and item.get("outcome") == "provisional"
            and isinstance(item.get("raw_review"), dict)
            and isinstance(item.get("notes"), list)
            and item.get("error_code") is None
            and _fanout_models_complete(
                item.get("response_models"), report.get("requested_model")
            )
            for item in passes
        )
        or {item["name"] for item in passes} != expected_passes
    ):
        return False
    # Specialist contradictions are intentionally allowed above. Only the fresh
    # adjudicator produces a canonical policy verdict; a majority is not a verdict.
    critic = report.get("critic")
    if (
        not isinstance(critic, dict)
        or critic.get("name") != "adjudicator"
        or (report.get("revision"), critic.get("revision"))
        not in (
            ("fanout-source-review-v4", "fanout-adjudicator-v2"),
            ("fanout-source-review-v5", "fanout-adjudicator-v3"),
            ("fanout-source-review-v6", "fanout-adjudicator-v4"),
        )
        or critic.get("error_code") is not None
        or critic.get("outcome") != outcome
        or critic.get("pass_context_count") != len(passes)
        or not _fanout_models_complete(
            critic.get("response_models"), report.get("requested_model")
        )
        or critic.get("evidence_verified") is not True
        or not isinstance(critic.get("final_review"), dict)
    ):
        return False
    policy_version = report.get("policy_version")
    if (
        type(policy_version) is not int
        or not 10 <= policy_version <= SCREENING_POLICY_VERSION
    ):
        return False
    try:
        finding = SourceReviewFinding.model_validate(critic["final_review"])
        finding.require_policy_v10_invariants()
    except ValueError:
        return False
    if (
        finding.artifact_sha256 != report.get("artifact_sha256")
        or re.fullmatch(
            rf"source-review-v[0-9]+-policy-v{policy_version}", finding.prompt_revision
        )
        is None
        or finding.invariant_assessment is None
        or {item.invariant for item in finding.invariant_assessment.decisions}
        != set(source_review_invariants_for_policy(policy_version))
    ):
        return False
    risk = finding.risk_level
    if risk == "low" and critic.get("clearance_certified") is not True:
        return False
    if report.get(
        "revision"
    ) == "fanout-source-review-v6" and not _fanout_obligations_complete(report, risk):
        return False
    candidates = report.get("candidates")
    assessments = critic.get("candidate_assessments")
    if (
        not isinstance(candidates, list)
        or not isinstance(assessments, list)
        or len(assessments) != len(candidates)
        or not all(
            isinstance(item, dict)
            and item.get("candidate_id") == f"candidate-{index:03d}"
            and isinstance(item.get("source_pass"), str)
            and item["source_pass"] in expected_passes
            and isinstance(item.get("finding"), dict)
            and isinstance(item.get("basis"), list)
            and bool(item["basis"])
            for index, item in enumerate(candidates, start=1)
        )
        or not all(
            isinstance(item, dict)
            and isinstance(item.get("candidate_id"), str)
            and isinstance(item.get("disposition"), str)
            and item["disposition"] in {"supported", "refuted", "unresolved"}
            for item in assessments
        )
    ):
        return False
    by_id = {item["candidate_id"]: item for item in assessments}
    if set(by_id) != {item["candidate_id"] for item in candidates} or any(
        by_id[item["candidate_id"]].get("source_pass") != item["source_pass"]
        for item in candidates
    ):
        return False
    supported = any(item["disposition"] == "supported" for item in assessments)
    unresolved = any(item["disposition"] == "unresolved" for item in assessments)
    if supported and risk == "low":
        return False
    expected_outcome = (
        "critic_also_flagged"
        if supported
        else "candidate"
        if risk in {"medium", "high"}
        else "unresolved_candidate"
        if unresolved
        else "no_findings"
    )
    return outcome == expected_outcome


def _fanout_obligations_complete(report: dict, risk: str) -> bool:
    """Do not let a v6 report omit structured specialist uncertainty."""
    if report.get("policy_version") == 13 and risk == "low":
        required = set(source_review_invariants_for_policy(13))
        for source in report["passes"]:
            decisions = source["raw_review"].get("invariants")
            if (
                not isinstance(decisions, list)
                or len(decisions) != len(required)
                or any(
                    not isinstance(item, dict)
                    or not isinstance(item.get("invariant"), str)
                    or item.get("disposition") not in ("pass", "breach", "inconclusive")
                    for item in decisions
                )
                or {item["invariant"] for item in decisions} != required
            ):
                return False
    expected = []
    for source in report["passes"]:
        decisions = source["raw_review"].get("invariants")
        for decision in decisions if isinstance(decisions, list) else []:
            if (
                isinstance(decision, dict)
                and decision.get("disposition") == "inconclusive"
            ):
                expected.append(
                    (
                        source["name"],
                        "inconclusive_invariant",
                        decision.get("invariant"),
                        decision.get("summary"),
                    )
                )
        for note in source["notes"]:
            if isinstance(note, dict) and note.get("kind") == "concern":
                expected.append(
                    (source["name"], "concern_note", None, note.get("summary"))
                )
    obligations = report.get("review_obligations")
    critic = report["critic"]
    resolutions = critic.get("obligation_resolutions")
    if (
        len(expected) > 64
        or not isinstance(obligations, list)
        or len(obligations) != len(expected)
        or not isinstance(resolutions, list)
        or len(resolutions) != len(expected)
        or critic.get("obligation_evidence_verified") is not True
    ):
        return False
    by_id = {}
    for item in resolutions:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("obligation_id"), str)
            or item["obligation_id"] in by_id
        ):
            return False
        by_id[item["obligation_id"]] = item
    for index, (obligation, identity) in enumerate(
        zip(obligations, expected, strict=True), start=1
    ):
        oid = f"obligation-{index:03d}"
        if (
            not isinstance(obligation, dict)
            or obligation.get("obligation_id") != oid
            or tuple(
                obligation.get(key)
                for key in ("source_pass", "kind", "invariant", "summary")
            )
            != identity
        ):
            return False
        resolution = by_id.get(oid)
        if not isinstance(resolution, dict) or resolution.get("disposition") not in (
            "resolved",
            "unresolved",
        ):
            return False
        if risk == "low" and resolution["disposition"] != "resolved":
            return False
        summary = resolution.get("summary")
        if not isinstance(summary, str) or not 1 <= len(summary) <= 240:
            return False
        anchors = obligation.get("locations")
        evidence = resolution.get("source_evidence")
        if (
            not isinstance(anchors, list)
            or not isinstance(evidence, list)
            or len(evidence) > 16
        ):
            return False
        for item in anchors + evidence:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("path"), str)
                or not item["path"]
                or type(item.get("line")) is not int
                or item["line"] < 1
            ):
                return False
        locations = {
            (item["path"].removeprefix("./"), item["line"]) for item in evidence
        }
        anchor_locations = {
            (item["path"].removeprefix("./"), item["line"]) for item in anchors
        }
        if resolution["disposition"] == "resolved" and not (
            bool(locations & anchor_locations)
            if anchor_locations
            else len(locations) >= 2
        ):
            return False
    return True


def _fanout_models_complete(models: object, expected_model: object) -> bool:
    return (
        expected_model == "z-ai/glm-5.3-flash"
        and isinstance(models, list)
        and bool(models)
        and all(
            isinstance(model, str)
            and _fanout_response_model_matches("z-ai/glm-5.3-flash", model)
            for model in models
        )
    )


def _fanout_response_model_matches(
    expected_model: str | None, response_model: object
) -> bool:
    """Accept only the verified request/native IDs for the bounded pilot model."""
    return expected_model == "z-ai/glm-5.3-flash" and response_model in {
        "z-ai/glm-5.3-flash",
        "glm-5.3-flash",
    }


def _heartbeat_signing_message(
    payload: ScreenerHeartbeatRequest,
    *,
    nonce: UUID | None = None,
) -> bytes:
    """Canonical versioned heartbeat bytes mirrored by ``ditto-screener``."""
    base = _heartbeat_signing_message_base(payload)
    effective_nonce = nonce if nonce is not None else payload.nonce
    if effective_nonce is not None:
        return base + f":nonce={effective_nonce}".encode()
    return base


def _heartbeat_signing_message_base(payload: ScreenerHeartbeatRequest) -> bytes:
    if payload.protocol_version == 1:
        return (
            "ditto-screener-heartbeat:v1:"
            f"{payload.screener_hotkey}:{payload.software_version}:"
            f"{payload.protocol_version}:{payload.policy_version}:{payload.state}:"
            f"{payload.active_agent_id or ''}:"
            f"{system_metrics_signing_token(payload.system_metrics)}:{payload.timestamp}"
        ).encode()
    progress = (
        f"{payload.progress.stage},{payload.progress.started_at}"
        if payload.progress is not None
        else "-"
    )
    if payload.protocol_version >= 4:
        assert payload.review_settings is not None
        review = payload.review_settings
        review_fields = [
            str(review.revision),
            review.scope,
            review.mode,
            review.checksum,
            review.source,
        ]
        if payload.protocol_version >= 5:
            review_fields.extend(
                (
                    review.policy_manifest_profile,
                    review.policy_manifest_rotation_id,
                    review.policy_manifest_digest,
                )
            )
        review_token = ",".join(review_fields)
        # v5 and v6 extend the v4 field list rather than opening a new prefix:
        # protocol_version is itself signed, so appending a field can never make
        # an older message re-read as a newer one.
        fields = [
            payload.screener_hotkey,
            payload.software_version,
            str(payload.protocol_version),
            str(payload.policy_version),
            payload.state,
            str(payload.active_agent_id or ""),
            str(payload.instance_id),
            progress,
            system_metrics_signing_token(payload.system_metrics),
            review_token,
        ]
        if payload.protocol_version >= 6:
            fields.append(host_specs_signing_token(payload.host_specs))
        if payload.protocol_version >= 7:
            fields.append(
                fleet_release_signing_token(
                    payload.release, protocol_version=payload.protocol_version
                )
            )
        fields.append(str(payload.timestamp))
        return ("ditto-screener-heartbeat:v4:" + ":".join(fields)).encode()
    if payload.protocol_version >= 3:
        # v3 signs the per-instance identity (the fleet shares one hotkey).
        # instance_id is required for v3 (validated on the request model).
        return (
            "ditto-screener-heartbeat:v3:"
            f"{payload.screener_hotkey}:{payload.software_version}:"
            f"{payload.protocol_version}:{payload.policy_version}:{payload.state}:"
            f"{payload.active_agent_id or ''}:{payload.instance_id}:"
            f"{progress}:"
            f"{system_metrics_signing_token(payload.system_metrics)}:{payload.timestamp}"
        ).encode()
    return (
        "ditto-screener-heartbeat:v2:"
        f"{payload.screener_hotkey}:{payload.software_version}:"
        f"{payload.protocol_version}:{payload.policy_version}:{payload.state}:"
        f"{payload.active_agent_id or ''}:"
        f"{progress}:"
        f"{system_metrics_signing_token(payload.system_metrics)}:{payload.timestamp}"
    ).encode()


async def _screening_attempt_lifetime_cap(
    session: AsyncSession, attempt: ScreeningAttempt
) -> timedelta:
    """Return how long renewals may keep one attempt alive after its claim."""
    if attempt.review_settings_revision is None:
        return _UNBOUND_SCREENING_LIFETIME_CAP
    revision = await session.get(
        ScreenerReviewSettingsRevision, attempt.review_settings_revision
    )
    if revision is None:
        return _UNBOUND_SCREENING_LIFETIME_CAP
    settings = ScreenerReviewSettings.model_validate(revision.settings)
    review_seconds = settings.source_review_timeout_seconds + settings.timeout_seconds
    if settings.adjudicator_mode != "off":
        review_seconds += settings.adjudicator_timeout_seconds
    return timedelta(seconds=review_seconds) + _SCREENING_NON_REVIEW_ALLOWANCE


@router.post(
    "/heartbeat",
    response_model=ScreenerHeartbeatResponse,
    responses={
        401: {"description": "Invalid screener credentials, signature, or timestamp."},
        409: {"description": "Heartbeat nonce has already been used."},
        413: {"description": "Heartbeat payload exceeds the bounded contract."},
    },
)
async def heartbeat(
    request: Request,
    request_body: ScreenerHeartbeatRequest,
    screener_hotkey: ScreenerHeartbeatDep,
    session: SessionDep,
) -> ScreenerHeartbeatResponse:
    """Record a fresh report signed by the dedicated screener identity."""
    content_length = request.headers.get("content-length")
    try:
        claimed_bytes = int(content_length) if content_length is not None else 0
    except ValueError as error:
        raise HTTPException(status_code=400, detail="invalid Content-Length") from error
    if (
        claimed_bytes > HEARTBEAT_MAX_BYTES
        or len(await request.body()) > HEARTBEAT_MAX_BYTES
    ):
        raise HTTPException(status_code=413, detail="heartbeat payload too large")
    if request_body.screener_hotkey != screener_hotkey:
        raise ScreenerAuthError("heartbeat body hotkey does not match header")
    if request.app.state.config.heartbeat_require_nonce and request_body.nonce is None:
        raise ScreenerAuthError("heartbeat nonce is required")
    enrolled_node_id = getattr(request.state, "screener_node_id", None)
    if enrolled_node_id is not None and not _is_enrolled_node_heartbeat_instance(
        node_id=enrolled_node_id, instance_id=request_body.instance_id
    ):
        raise ScreenerAuthError("heartbeat instance does not match enrolled node")
    now = datetime.now(UTC)
    if abs(int(now.timestamp()) - request_body.timestamp) > _HEARTBEAT_MAX_SKEW_SECONDS:
        raise ScreenerAuthError("heartbeat timestamp is stale or too far in the future")
    if (
        request_body.system_metrics is not None
        and abs(request_body.timestamp - request_body.system_metrics.collected_at)
        > _HEARTBEAT_MAX_SKEW_SECONDS
    ):
        raise ScreenerAuthError(
            "system metrics timestamp is outside the heartbeat window"
        )
    if request_body.active_agent_id is not None and request_body.state != "screening":
        raise ScreenerAuthError("active agent requires screening state")
    if not _verify_signature(
        screener_hotkey,
        _heartbeat_signing_message(request_body),
        request_body.signature,
    ):
        raise ScreenerAuthError("heartbeat signature verification failed")

    reported_at = datetime.fromtimestamp(request_body.timestamp, tz=UTC)
    instance_id = request_body.instance_id or _LEGACY_INSTANCE_ID
    renewed_lease_deadline: datetime | None = None
    async with session.begin():
        if request_body.nonce is not None:
            try:
                await consume_validator_nonce(
                    session,
                    nonce=request_body.nonce,
                    validator_hotkey=screener_hotkey,
                    now=now,
                    expires_at=nonce_expires_at(
                        now=now,
                        requested_at=reported_at,
                        max_age=timedelta(seconds=_HEARTBEAT_MAX_SKEW_SECONDS),
                    ),
                )
            except ValidatorRequestReplayError as exc:
                raise HTTPException(
                    status_code=409, detail="heartbeat nonce has already been used"
                ) from exc
        replay_process: dict | None = None
        if enrolled_node_id == "subnet-screener-2" and request.headers.get(
            "x-replay-process-proof"
        ):
            from ditto.api_server.endpoints.verification_replay import (
                verify_replay_process_request,
            )

            node = await session.get(ScreenerNode, enrolled_node_id)
            if node is None:
                raise ScreenerAuthError("replay process node unavailable")
            key_sha256 = await verify_replay_process_request(
                request,
                session,
                node=node,
                instance_id=instance_id,
                purpose="heartbeat",
            )
            replay_process = {"key_sha256": key_sha256}
        previous_heartbeat = await session.get(
            ScreenerHeartbeat,
            (screener_hotkey, instance_id),
            with_for_update=True,
        )
        previous_active_agent_id = (
            previous_heartbeat.active_agent_id
            if previous_heartbeat is not None
            else None
        )
        previous_progress = None
        if previous_heartbeat is not None and isinstance(
            previous_heartbeat.system_metrics, dict
        ):
            previous_progress = previous_heartbeat.system_metrics.get(
                "screening_progress"
            )
        current_progress = (
            request_body.progress.model_dump(mode="json")
            if request_body.progress is not None
            else None
        )
        previous_started_at = (
            previous_progress.get("started_at")
            if isinstance(previous_progress, dict)
            else None
        )
        current_started_at = (
            current_progress.get("started_at")
            if isinstance(current_progress, dict)
            else None
        )
        previous_stage = (
            previous_progress.get("stage")
            if isinstance(previous_progress, dict)
            else None
        )
        current_stage = (
            current_progress.get("stage")
            if isinstance(current_progress, dict)
            else None
        )
        previous_stage_rank = (
            _SCREENER_PROGRESS_RANK.get(previous_stage)
            if isinstance(previous_stage, str)
            else None
        )
        current_stage_rank = (
            _SCREENER_PROGRESS_RANK.get(current_stage)
            if isinstance(current_stage, str)
            else None
        )
        # A job continues the previous row only while it screens the same
        # agent; the first heartbeat after a claim starts a new job.
        same_job = (
            previous_heartbeat is not None
            and previous_active_agent_id == request_body.active_agent_id
        )
        stage_regressed = (
            previous_stage_rank is not None
            and current_stage_rank is not None
            and current_stage_rank < previous_stage_rank
            and not (
                previous_stage in _SOURCE_REVIEW_PROGRESS_STAGES
                and current_stage in _POST_PREFLIGHT_PROGRESS_STAGES
            )
        )
        row, accepted = await upsert_screener_heartbeat(
            session,
            screener_hotkey=screener_hotkey,
            instance_id=instance_id,
            software_version=request_body.software_version,
            protocol_version=request_body.protocol_version,
            policy_version=request_body.policy_version,
            state=request_body.state,
            active_agent_id=request_body.active_agent_id,
            screening_progress=current_progress,
            system_metrics=(
                request_body.system_metrics.model_dump(mode="json")
                if request_body.system_metrics is not None
                else None
            ),
            review_settings=(
                request_body.review_settings.model_dump(
                    mode="json",
                    exclude=(
                        {
                            "policy_manifest_profile",
                            "policy_manifest_rotation_id",
                            "policy_manifest_digest",
                        }
                        if request_body.protocol_version < 5
                        else None
                    ),
                )
                if request_body.review_settings is not None
                else None
            ),
            host_specs=(
                request_body.host_specs.model_dump(mode="json")
                if request_body.host_specs is not None
                else None
            ),
            release=(
                request_body.release.model_dump(mode="json", exclude_defaults=True)
                if request_body.release is not None
                else None
            ),
            replay_process=replay_process,
            reported_at=reported_at,
            seen_at=now,
            signature=request_body.signature,
        )
        if (
            accepted
            and request_body.state == "screening"
            and request_body.active_agent_id is not None
            and request_body.progress is not None
        ):
            attempt = await session.scalar(
                select(ScreeningAttempt)
                .where(
                    ScreeningAttempt.agent_id == request_body.active_agent_id,
                    ScreeningAttempt.screener_hotkey == screener_hotkey,
                    ScreeningAttempt.status == "running",
                    ScreeningAttempt.deadline > now,
                )
                .order_by(ScreeningAttempt.started_at.desc())
                .with_for_update()
                .limit(1)
            )
            refusal: str | None = None
            if attempt is None:
                refusal = "no-running-attempt"
            elif attempt.review_settings_instance_id not in (None, instance_id):
                refusal = "instance-mismatch"
            elif same_job and previous_started_at != current_started_at:
                refusal = "started-at-changed"
            elif same_job and stage_regressed:
                refusal = "stage-regressed"
            else:
                attempt_started_at = attempt.started_at
                if attempt_started_at.tzinfo is None:
                    attempt_started_at = attempt_started_at.replace(tzinfo=UTC)
                current_deadline = attempt.deadline
                if current_deadline.tzinfo is None:
                    current_deadline = current_deadline.replace(tzinfo=UTC)
                cap_deadline = attempt_started_at + (
                    await _screening_attempt_lifetime_cap(session, attempt)
                )
                new_deadline = min(now + _RENEWABLE_SCREENING_LEASE_TTL, cap_deadline)
                # Never shorten a lease: a legacy claim already runs further
                # ahead than one renewal would.
                if cap_deadline <= current_deadline:
                    refusal = "capped"
                elif new_deadline > current_deadline:
                    renewed_lease_deadline = new_deadline
                    attempt.deadline = new_deadline
                    logger.info(
                        "renewed screening lease agent_id=%s attempt_id=%s "
                        "instance_id=%s stage=%s deadline=%s",
                        request_body.active_agent_id,
                        attempt.attempt_id,
                        instance_id,
                        current_stage,
                        new_deadline.isoformat(),
                    )
            if refusal is not None:
                logger.warning(
                    "refused screening lease renewal reason=%s agent_id=%s "
                    "attempt_id=%s instance_id=%s stage=%s deadline=%s",
                    refusal,
                    request_body.active_agent_id,
                    attempt.attempt_id if attempt is not None else None,
                    instance_id,
                    current_stage,
                    attempt.deadline.isoformat() if attempt is not None else None,
                )
        # Reap heartbeats from long-gone instances (scaled-in fleet workers)
        # so the per-instance list stays bounded. Cheap indexed delete.
        await prune_stale_screener_heartbeats(
            session, before=now - _HEARTBEAT_RETENTION
        )
    seen_at = row.seen_at
    if seen_at.tzinfo is None:
        seen_at = seen_at.replace(tzinfo=UTC)
    return ScreenerHeartbeatResponse(
        accepted=accepted,
        seen_at=seen_at,
        lease_deadline=renewed_lease_deadline,
        source_fixture_v1_heartbeat_supported=True,
    )


@router.get(
    "/queue",
    response_model=ScreenerQueueResponse,
    responses={
        401: {"description": "Missing/invalid screener auth."},
        409: {"description": "Worker screening policy does not match platform."},
        422: {"description": "Malformed query parameter."},
    },
)
async def queue(
    response: Response,
    screener_hotkey: ScreenerQueueDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    policy_only: Annotated[bool, Query()] = False,
) -> ScreenerQueueResponse:
    """List completion-lane contenders, then least-scored pending agents.

    ``policy_only=true`` answers just ``required_policy_version`` with no items.
    Workers read the policy before every claim, and running the full priority
    query (with its per-agent score aggregates) only to discard the rows was a
    standing load on the API at a two-second poll interval.
    """
    response.headers["Cache-Control"] = "no-store"
    screener_policy = await _required_policy(session)
    required_policy = screener_policy.required_policy_version
    if policy_only:
        return ScreenerQueueResponse(
            items=[], count=0, required_policy_version=required_policy
        )
    rolling_qualified = exists(
        select(BenchmarkRolloutMember.agent_id)
        .join(BenchmarkRollout)
        .where(
            BenchmarkRolloutMember.agent_id == Agent.agent_id,
            BenchmarkRollout.status.in_(("collecting", "blocked_ineligible")),
        )
    )
    missing_v3_screen = (
        (Agent.screening_policy_version < required_policy)
        | Agent.screened_image_sha256.is_(None)
        | Agent.screened_image_size_bytes.is_(None)
        | Agent.screened_image_id.is_(None)
        | Agent.screened_image_ref.is_(None)
        | Agent.screened_image_upload_id.is_(None)
        | Agent.screened_image_verified_at.is_(None)
    )
    missing_dataset, prerequisite_admitted = await prerequisite_screening_predicates(
        session
    )
    # A due activation re-queues only incomplete evaluation rows under a stale
    # policy.  A terminal rejection remains final until an operator uses the
    # exact rejected-submission rescreen control: a policy bump is not evidence
    # that a resolved quarantine or deterministic policy finding became valid.
    # Scored/live rows join only when the governing activation opted them in, so
    # a routine version bump cannot silently pull champions off the ledger.
    stale_scored_rescreen = (
        screener_policy.rescreen_stale_agents and screener_policy.rescreen_scored
    )
    # Precompute the per-agent score aggregates once per row: the LATERAL form
    # correlates each aggregate on the outer agent, so the planner probes one
    # agent's rows per candidate instead of aggregating the whole scores table.
    score_aggregates = screening_score_aggregates()
    agents = (
        await session.scalars(
            select(Agent)
            # LATERAL aggregates carry their own correlation; no ON clause.
            .outerjoin(score_aggregates[0], onclause=true())
            .outerjoin(score_aggregates[1], onclause=true())
            .where(
                or_(
                    Agent.status == AgentStatus.UPLOADED,
                    Agent.status == AgentStatus.SCREENING_FAILED,
                    (
                        (Agent.status == AgentStatus.EVALUATING)
                        & (Agent.screening_policy_version < required_policy)
                        & prerequisite_admitted
                    ),
                    (
                        Agent.status.in_((AgentStatus.SCORED, AgentStatus.LIVE))
                        & stale_scored_rescreen
                        & (Agent.screening_policy_version < required_policy)
                    ),
                    (
                        Agent.status.in_((AgentStatus.SCORED, AgentStatus.LIVE))
                        & rolling_qualified
                        & missing_v3_screen
                    ),
                    (
                        (Agent.status == AgentStatus.EVALUATING)
                        & prerequisite_admitted
                        & missing_dataset
                    ),
                )
            )
            .order_by(*screening_priority_order(score_aggregates))
            .limit(limit)
        )
    ).all()
    bench_versions = {
        agent.agent_id: await arrival_bench_version(session, agent=agent)
        for agent in agents
    }
    items = [
        ScreenerQueueItem(
            agent_id=a.agent_id,
            bench_version=bench_versions[a.agent_id],
            miner_hotkey=a.miner_hotkey,
            name=a.name,
            sha256=a.sha256,
            status=a.status,
            created_at=a.created_at,
        )
        for a in agents
    ]
    logger.info("screener=%s polled queue: %d item(s)", screener_hotkey, len(items))
    return ScreenerQueueResponse(
        items=items,
        count=len(items),
        required_policy_version=required_policy,
    )


def _empty_claim(
    response: Response, *, reason: _ClaimEmptyReason, required_policy: int
) -> ScreenerQueueResponse:
    """Return no work and name why, so an idle claim is never silent."""
    response.headers[_CLAIM_EMPTY_REASON_HEADER] = reason
    return ScreenerQueueResponse(
        items=[],
        count=0,
        required_policy_version=required_policy,
    )


class _ScorerCohortUnavailableError(Exception):
    """Roll back a claim whose attempt needs a signed lease Platform cannot issue."""


_ClaimedAttempt = tuple[Agent, ScreeningAttempt, UUID | None]


async def _bind_claim_runtime_leases(
    session: AsyncSession, claimed: list[_ClaimedAttempt]
) -> dict[UUID, tuple[int, ScoredRuntimeEvidenceLease | None]]:
    """Bind each claimed attempt's arrival bench version and signed runtime lease.

    Under policy 13 with L3 off and L2 not in shadow, the worker holds a source
    review that has no exact signed scorer-cohort lease. When a V13 arrival
    under policy 13 gets no lease, the only cause is the pinned cohort: it is
    not fully healthy, or an unpinned V13 ticket is live. That is fleet-wide
    and transient. For a one-item claim, this raises and the caller rolls the
    claim back: the agent stays queued and no attempt budget is spent. A batch
    containing other items must commit so an unavailable V13 item cannot starve
    unrelated arrivals; the worker settles that item as retryable infrastructure.

    Any other missing lease has a per-agent cause, such as a non-V13 arrival
    during an open rollout. Withholding it would stall every claim behind that
    one agent, so it is leased without a lease as before and the worker holds
    it inconclusive. The lease stays optional with L3 on, for the mechanical
    lane, and for a duplicate precheck; none of them run the source review.
    """
    bound: dict[UUID, tuple[int, ScoredRuntimeEvidenceLease | None]] = {}
    unavailable: list[tuple[Agent, ScreeningAttempt, int]] = []
    for agent, attempt, duplicate_of in claimed:
        bench_version = await arrival_bench_version(session, agent=agent)
        lease = await scored_runtime_evidence_for_lease(
            session,
            attempt_id=attempt.attempt_id,
            artifact_sha256=agent.sha256,
            policy_version=attempt.policy_version,
            bench_version=bench_version,
        )
        bound[attempt.attempt_id] = (bench_version, lease)
        if (
            lease is not None
            or attempt.policy_version != 13
            or bench_version != 13
            or attempt.build_only
            or duplicate_of is not None
            or attempt.review_settings_revision is None
        ):
            continue
        revision = await session.get(
            ScreenerReviewSettingsRevision, attempt.review_settings_revision
        )
        if revision is None:
            continue
        settings = ScreenerReviewSettings.model_validate(revision.settings)
        if settings.l3_enabled or settings.mode == "shadow":
            continue
        unavailable.append((agent, attempt, bench_version))
    if unavailable and len(claimed) == 1:
        agent, attempt, bench_version = unavailable[0]
        logger.warning(
            "scorer_cohort_unavailable agent_id=%s attempt_id=%s bench_version=%d "
            "reason=no_cohort_packet",
            agent.agent_id,
            attempt.attempt_id,
            bench_version,
        )
        raise _ScorerCohortUnavailableError
    return bound


async def _claim_admission(
    session: AsyncSession,
    *,
    node_id: str | None,
    screener_hotkey: str,
    now: datetime,
    limit: int,
) -> tuple[int, _ClaimEmptyReason | None]:
    """Bound a claim by its admission route and name any empty result."""
    if node_id is None:
        if await _legacy_gcp_claim_is_authorized(session, now=now):
            return limit, None
        logger.info(
            "legacy GCP screener=%s held behind primary capacity route",
            screener_hotkey,
        )
        return 0, "legacy_gcp_held"
    node = await session.get(ScreenerNode, node_id)
    if node is None:
        raise ScreenerAuthError("screener node is not authorized")
    _, limits = await resolve_screener_node_channel_settings(session, node_id=node_id)
    active = int(
        await session.scalar(
            select(func.count())
            .select_from(ScreeningAttempt)
            .where(
                ScreeningAttempt.screener_hotkey == screener_hotkey,
                ScreeningAttempt.status == "running",
                ScreeningAttempt.deadline > now,
            )
        )
        or 0
    )
    if limits.screening_concurrency == 0:
        logged_at = _admission_closed_logged_at.get(node_id)
        monotonic_now = time.monotonic()
        if (
            logged_at is None
            or monotonic_now - logged_at >= _ADMISSION_CLOSED_LOG_INTERVAL_SECONDS
        ):
            _admission_closed_logged_at[node_id] = monotonic_now
            logger.info(
                "screener node=%s admission closed: screening_concurrency=0 active=%d",
                node_id,
                active,
            )
        return 0, "admission_closed"
    if active >= limits.screening_concurrency:
        return 0, "admission_full"
    return min(limit, limits.screening_concurrency - active), None


@router.post(
    "/claim",
    response_model=ScreenerQueueResponse,
    responses={
        401: {"description": "Missing/invalid screener auth."},
        422: {"description": "Malformed query parameter."},
    },
)
async def claim(
    request: Request,
    response: Response,
    screener_hotkey: ScreenerQueueDep,
    session: SessionDep,
    policy_version: Annotated[int, Query(ge=1)],
    # Accepted for wire compatibility with workers that still send it. Policy
    # canaries and scored-policy rescreens are retired, so it selects nothing.
    canary_policy_version: Annotated[  # noqa: ARG001
        int | None, Query(ge=1, le=SCREENING_POLICY_VERSION)
    ] = None,
    limit: Annotated[int, Query(ge=1, le=20)] = 1,
    renewable_lease: Annotated[bool, Query()] = False,
    review_settings_revision: Annotated[int | None, Query(ge=0)] = None,
    review_settings_instance_id: Annotated[
        str | None, Query(pattern=_INSTANCE_ID_PATTERN)
    ] = None,
    review_settings_scope: Annotated[
        str | None, Query(min_length=1, max_length=63)
    ] = None,
    review_settings_checksum: Annotated[
        str | None, Query(pattern=r"^[0-9a-f]{64}$")
    ] = None,
) -> ScreenerQueueResponse:
    """Lease pending work and make its active screening state public."""
    response.headers["Cache-Control"] = "no-store"
    # Sweep in its own transaction before any refusal or early return below,
    # so draining, held and zero-admission claimers still retire dead leases.
    now = datetime.now(UTC)
    if session.get_bind().dialect.name == "postgresql":
        async with session.begin():
            await _sweep_screening_leases(
                session, now=now, source="claim", screener_hotkey=screener_hotkey
            )
    else:
        async with _CLAIM_FALLBACK_LOCK, session.begin():
            await _sweep_screening_leases(
                session, now=now, source="claim", screener_hotkey=screener_hotkey
            )
    node_status = getattr(request.state, "screener_node_status", "active")
    if node_status != "active":
        raise AgentNotScreenableError(
            f"screener node is {node_status}; no new work may be claimed"
        )
    required_policy = (await _required_policy(session)).required_policy_version
    if policy_version != required_policy:
        raise AgentNotScreenableError(
            "screening policy mismatch before claim: platform requires "
            f"{required_policy}, worker declared {policy_version}"
        )
    lease_ttl = (
        _RENEWABLE_SCREENING_LEASE_TTL
        if renewable_lease
        else _LEGACY_SCREENING_LEASE_TTL
    )
    supplied_binding = (
        review_settings_revision,
        review_settings_instance_id,
        review_settings_scope,
        review_settings_checksum,
    )
    if any(value is not None for value in supplied_binding) and any(
        value is None for value in supplied_binding
    ):
        raise AgentNotScreenableError("review settings claim binding must be complete")

    async def resolve_claim_binding() -> tuple[int, str, str, str] | None:
        if not all(value is not None for value in supplied_binding):
            return None
        assert review_settings_instance_id is not None
        enrolled_node_id = getattr(request.state, "screener_node_id", None)
        if enrolled_node_id is not None and not _is_enrolled_node_heartbeat_instance(
            node_id=enrolled_node_id,
            instance_id=review_settings_instance_id,
        ):
            raise AgentNotScreenableError(
                "review settings instance does not match enrolled node"
            )
        effective = await _resolve_effective_review_settings(
            session,
            instance_id=review_settings_instance_id,
            enrolled_node_id=enrolled_node_id,
        )
        expected = (
            effective.revision,
            review_settings_instance_id,
            effective.scope,
            effective.checksum,
        )
        if supplied_binding != expected:
            raise AgentNotScreenableError(
                "review settings changed before claim; refresh and retry"
            )
        # Revision zero is computed from built-in defaults and has no immutable row.
        return expected if effective.revision >= 1 else None

    try:
        if session.get_bind().dialect.name == "postgresql":
            async with session.begin():
                if not await try_acquire_screening_claim_lock(session):
                    return _empty_claim(
                        response,
                        reason="claim_lock_busy",
                        required_policy=required_policy,
                    )
                node_id = getattr(request.state, "screener_node_id", None)
                limit, empty_reason = await _claim_admission(
                    session,
                    node_id=node_id,
                    screener_hotkey=screener_hotkey,
                    now=now,
                    limit=limit,
                )
                if empty_reason is not None:
                    return _empty_claim(
                        response, reason=empty_reason, required_policy=required_policy
                    )
                binding = await resolve_claim_binding()
                claimed = await claim_screening_attempts(
                    session,
                    screener_hotkey=screener_hotkey,
                    now=now,
                    ttl=lease_ttl,
                    limit=limit,
                    netuid=expected_netuid(),
                    review_settings_binding=binding,
                    claim_lock_held=True,
                )
                bound = await _bind_claim_runtime_leases(session, claimed)
        else:
            # SQLite is used by local/test deployments and has no advisory locks.
            # Hold a process-local lock through commit so its behavior matches the
            # Postgres transaction-scoped lock used in production.
            async with _CLAIM_FALLBACK_LOCK, session.begin():
                node_id = getattr(request.state, "screener_node_id", None)
                limit, empty_reason = await _claim_admission(
                    session,
                    node_id=node_id,
                    screener_hotkey=screener_hotkey,
                    now=now,
                    limit=limit,
                )
                if empty_reason is not None:
                    return _empty_claim(
                        response, reason=empty_reason, required_policy=required_policy
                    )
                binding = await resolve_claim_binding()
                claimed = await claim_screening_attempts(
                    session,
                    screener_hotkey=screener_hotkey,
                    now=now,
                    ttl=lease_ttl,
                    limit=limit,
                    netuid=expected_netuid(),
                    review_settings_binding=binding,
                )
                bound = await _bind_claim_runtime_leases(session, claimed)
    except _ScorerCohortUnavailableError:
        # Rolled back above: the attempt was never leased and the agent stays
        # queued until the pinned scorer cohort can certify it.
        return _empty_claim(
            response,
            reason="scorer_cohort_unavailable",
            required_policy=required_policy,
        )
    # The runtime probe must run at the harness cap scored leases carry, read
    # from the same live board, so a screening OOM and a scored OOM mean the
    # same thing (docs/RUNTIME-ENVELOPE.md).
    sandbox_memory_limit_mib = (
        await request.app.state.inference_concurrency_settings.resolve(
            getattr(request.app.state, "session_maker", None)
        )
    ).benchmark_runtime.sandbox_memory_limit_mib
    items = [
        ScreenerQueueItem(
            agent_id=agent.agent_id,
            bench_version=bound[attempt.attempt_id][0],
            miner_hotkey=agent.miner_hotkey,
            name=agent.name,
            sha256=agent.sha256,
            status=agent.status,
            created_at=agent.created_at,
            attempt_id=attempt.attempt_id,
            lease_deadline=attempt.deadline,
            policy_version=attempt.policy_version,
            scored_runtime_evidence=bound[attempt.attempt_id][1],
            # ``precheck_reason_code`` is the exact-duplicate channel and the
            # signed queue contract requires it to be paired with
            # ``duplicate_of``. Mechanical deferred admission has its own
            # explicit flags below; leaking its internal attempt reason into
            # the duplicate channel makes response validation fail after the
            # lease transaction commits.
            precheck_reason_code=(
                attempt.reason_code if duplicate_of is not None else None
            ),
            duplicate_of=duplicate_of,
            build_only=attempt.build_only,
            policy_only=attempt.reason_code == POLICY_ONLY_RESCREEN_REASON,
            deferred_source_review=(
                attempt.build_only and attempt.reason_code == DEFERRED_MECHANICAL_REASON
            ),
            review_settings_override=(
                ScreenerReviewSettingsOverride(
                    revision=attempt.review_settings_revision,
                    scope=attempt.review_settings_scope,
                    checksum=attempt.review_settings_checksum,
                )
                if all(
                    value is not None
                    for value in (
                        attempt.review_settings_revision,
                        attempt.review_settings_scope,
                        attempt.review_settings_checksum,
                    )
                )
                and (
                    binding is None
                    or (
                        attempt.review_settings_revision,
                        attempt.review_settings_scope,
                        attempt.review_settings_checksum,
                    )
                    != (binding[0], binding[2], binding[3])
                )
                else None
            ),
            lineage_parent_agent_id=attempt.lineage_parent_agent_id,
            sandbox_memory_limit_mib=sandbox_memory_limit_mib,
        )
        for agent, attempt, duplicate_of in claimed
    ]
    logger.info("screener=%s claimed %d item(s)", screener_hotkey, len(items))
    return ScreenerQueueResponse(
        items=items,
        count=len(items),
        required_policy_version=required_policy,
    )


@router.get(
    "/agent/{agent_id}/artifact",
    response_model=ArtifactResponse,
    responses={
        401: {"description": "Missing/invalid screener auth."},
        404: {"description": "No agent with the given id."},
        409: {"description": "No active screening attempt for this screener/agent."},
        422: {"description": "Malformed UUID path or query parameter."},
    },
)
async def agent_artifact(
    agent_id: UUID,
    request: Request,
    response: Response,
    screener_hotkey: ScreenerDownloadDep,
    session: SessionDep,
    storage: StorageDep,
    attempt_id: Annotated[UUID | None, Query()] = None,
    instance_id: Annotated[str | None, Query(pattern=_INSTANCE_ID_PATTERN)] = None,
) -> ArtifactResponse:
    """Return a short-lived pre-signed download URL for the agent's tarball.

    Download is bound to an active screening lease for this screener. Callers
    should pass the claim ``attempt_id``; without it the platform still requires
    a unique running attempt for ``(screener_hotkey, agent_id)``.

    ``instance_id`` is optional and records *which* worker in the shared-hotkey
    fleet took the source, for the artifact audit trail. It is accepted here so
    the platform is ready for it; a screener that does not send it is still
    served normally and simply audits without per-instance attribution.
    """
    response.headers["Cache-Control"] = "no-store"
    now = datetime.now(UTC)
    async with session.begin():
        agent = await get_agent_by_id(session, agent_id=agent_id)
        if agent is None:
            raise AgentNotFoundError(f"no agent with id={agent_id}")
        if attempt_id is not None:
            attempt = await get_screening_attempt(
                session, attempt_id=attempt_id, for_update=True
            )
        else:
            attempt = await session.scalar(
                select(ScreeningAttempt)
                .where(
                    ScreeningAttempt.agent_id == agent_id,
                    ScreeningAttempt.screener_hotkey == screener_hotkey,
                    ScreeningAttempt.status == "running",
                )
                .with_for_update()
            )
        if (
            attempt is None
            or attempt.agent_id != agent_id
            or attempt.screener_hotkey != screener_hotkey
            or attempt.status != "running"
        ):
            raise AgentNotScreenableError(
                "artifact download does not match an active screening attempt"
            )
        deadline = attempt.deadline
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        if now > deadline:
            raise AgentNotScreenableError("screening attempt lease has expired")
    url = await storage.presigned_get_url(
        key=_artifact_key(agent_id),
        expires_in=int(_ARTIFACT_URL_TTL.total_seconds()),
    )
    logger.info(
        "screener=%s fetched artifact url for agent_id=%s attempt_id=%s",
        screener_hotkey,
        agent_id,
        attempt.attempt_id,
    )
    # SCREENER_HOTKEY is one shared string across an autoscaled fleet, so the
    # attempt lease is the sharpest attribution available until callers start
    # sending instance_id.
    await record_artifact_fetch(
        session,
        agent_id=agent_id,
        endpoint=ENDPOINT_SCREENER_ARTIFACT,
        requester_kind="screener",
        requester_id=screener_hotkey,
        requester_instance_id=instance_id,
        lease_id=attempt.attempt_id,
        artifact_sha256=agent.sha256,
        source_ip=client_ip(request),
        detail=request_detail(request),
    )
    return ArtifactResponse(
        agent_id=agent_id,
        sha256=agent.sha256,
        download_url=url,
        expires_at=datetime.now(UTC) + _ARTIFACT_URL_TTL,
    )


@router.post(
    "/agent/{agent_id}/review-lineage",
    response_model=ReviewLineagePacket,
    responses={
        401: {"description": "Missing/invalid screener auth."},
        404: {"description": "No agent with the given id."},
        409: {
            "description": (
                "No active attempt, no lineage parent, an unreadable parent "
                "artifact, or a packet that changed after it was bound."
            )
        },
    },
)
async def agent_review_lineage(
    agent_id: UUID,
    request: Request,
    response: Response,
    screener_hotkey: ScreenerDownloadDep,
    session: SessionDep,
    storage: StorageDep,
    attempt_id: Annotated[UUID, Query()],
    instance_id: Annotated[str | None, Query(pattern=_INSTANCE_ID_PATTERN)] = None,
) -> ReviewLineagePacket:
    """Bind and return the lineage-scoped review packet for one leased attempt.

    The packet is the diff from the attempt's lineage parent plus the prior
    rulings and the parent's automated findings. The first fetch binds its
    scope and digest to the attempt; a later fetch that would produce a
    different packet (a ruling landed mid-attempt) is refused, so the worker
    falls back to an ordinary full review rather than mixing two histories.
    """
    response.headers["Cache-Control"] = "no-store"

    def _active(attempt: ScreeningAttempt | None) -> ScreeningAttempt:
        if (
            attempt is None
            or attempt.agent_id != agent_id
            or attempt.screener_hotkey != screener_hotkey
            or attempt.status != "running"
        ):
            raise AgentNotScreenableError(
                "lineage packet does not match an active screening attempt"
            )
        deadline = attempt.deadline
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        if datetime.now(UTC) > deadline:
            raise AgentNotScreenableError("screening attempt lease has expired")
        return attempt

    async with session.begin():
        agent = await get_agent_by_id(session, agent_id=agent_id)
        if agent is None:
            raise AgentNotFoundError(f"no agent with id={agent_id}")
        attempt = _active(await get_screening_attempt(session, attempt_id=attempt_id))
        reference_mode = (
            await resolve_queue_policy_settings(session)
        ).lineage_reference_mode
        already_bound = attempt.lineage_packet_sha256 is not None
        # Released bases are considered only before the first bind; a bound
        # attempt already names the reference it was reviewed against.
        consider_bases = reference_mode == "released_base" and not already_bound
        if attempt.lineage_parent_agent_id is None and not consider_bases:
            raise AgentNotScreenableError("screening attempt has no lineage parent")
        claimed_context: ReviewLineageContext | None = None
        if attempt.lineage_parent_agent_id is not None:
            try:
                claimed_context = await load_review_lineage(
                    session, agent=agent, attempt=attempt
                )
            except ReviewLineageUnavailableError as error:
                raise AgentNotScreenableError(
                    f"lineage packet unavailable: {error}"
                ) from error
        agent_sha256 = agent.sha256
    # Artifact reads and the diff run with no transaction open: storage and
    # archive parsing must not hold a database connection.
    contexts: dict[str, ReviewLineageContext] = {}
    claimed_packet: ReviewLineagePacket | None = None
    try:
        if claimed_context is not None:
            claimed_packet = await assemble_review_lineage_packet(
                claimed_context, storage
            )
            contexts[claimed_packet.packet_sha256] = claimed_context
        alternates: list[ReviewLineagePacket] = []
        if consider_bases and (
            claimed_packet is None or claimed_packet.scope.value == "full"
        ):
            declared = await read_declared_references(agent_id, agent_sha256, storage)
            base_contexts: list[ReviewLineageContext] = []
            if not declared.empty:
                async with session.begin():
                    locked = await get_agent_by_id(session, agent_id=agent_id)
                    current = _active(
                        await get_screening_attempt(session, attempt_id=attempt_id)
                    )
                    if locked is None:
                        raise AgentNotFoundError(f"no agent with id={agent_id}")
                    for base in await resolve_declared_references(
                        session,
                        agent=locked,
                        shas=set(declared.shas),
                        agent_ids=set(declared.agent_ids),
                        name_versions=set(declared.name_versions),
                        limit=_MAX_DECLARED_BASES,
                    ):
                        if len(base_contexts) >= _MAX_DECLARED_BASES:
                            break
                        if (
                            claimed_context is not None
                            and base.agent_id == claimed_context.parent_agent_id
                        ):
                            continue
                        try:
                            base_contexts.append(
                                await load_review_lineage(
                                    session,
                                    agent=locked,
                                    attempt=current,
                                    parent_id=base.agent_id,
                                )
                            )
                        except ReviewLineageUnavailableError:
                            continue
            for base_context in base_contexts:
                try:
                    candidate = await assemble_review_lineage_packet(
                        base_context, storage
                    )
                except ReviewLineageUnavailableError:
                    continue
                contexts[candidate.packet_sha256] = base_context
                alternates.append(candidate)
        packet = choose_reference_packet(claimed_packet, alternates)
    except ReviewLineageUnavailableError as error:
        raise AgentNotScreenableError(f"lineage packet unavailable: {error}") from error
    if packet is None:
        raise AgentNotScreenableError("no lineage reference narrows this review")
    context = contexts[packet.packet_sha256]
    async with session.begin():
        attempt = _active(
            await get_screening_attempt(session, attempt_id=attempt_id, for_update=True)
        )
        if attempt.lineage_packet_sha256 is None:
            # A ruling can land between building the packet and taking this
            # lock; re-read the history under the lock and refuse to bind a
            # packet that no longer matches it (the worker retries or falls
            # back to a full review).
            locked_agent = await get_agent_by_id(
                session, agent_id=agent_id, for_update=True
            )
            if locked_agent is None:
                raise AgentNotFoundError(f"no agent with id={agent_id}")
            # The packet was diffed against the candidate read before the
            # artifact work; bind only if that is still the candidate.
            if (
                locked_agent.sha256 != agent_sha256
                or packet.artifact_sha256 != agent_sha256
            ):
                raise AgentNotScreenableError(
                    "lineage candidate changed while the packet was built"
                )
            try:
                fresh = await load_review_lineage(
                    session,
                    agent=locked_agent,
                    attempt=attempt,
                    parent_id=context.parent_agent_id,
                )
            except ReviewLineageUnavailableError as error:
                raise AgentNotScreenableError(
                    f"lineage packet unavailable: {error}"
                ) from error
            if fresh.history_digest() != context.history_digest():
                raise AgentNotScreenableError(
                    "lineage history moved while the packet was built"
                )
            attempt.lineage_parent_agent_id = context.parent_agent_id
            attempt.lineage_scope = packet.scope.value
            attempt.lineage_packet_sha256 = packet.packet_sha256
            attempt.lineage_full_review_reasons = [
                reason.value for reason in packet.full_review_reasons
            ]
            attempt.lineage_reference_kind = context.reference_kind
            attempt.lineage_changed_file_count = packet.changed_file_count
            attempt.lineage_changed_line_count = packet.changed_line_count
        elif attempt.lineage_packet_sha256 != packet.packet_sha256:
            raise AgentNotScreenableError(
                "lineage packet changed after it was bound to this attempt"
            )
    logger.info(
        "screener=%s bound lineage packet agent_id=%s attempt_id=%s parent=%s "
        "scope=%s changed_files=%d rulings=%d findings=%d",
        screener_hotkey,
        agent_id,
        attempt_id,
        packet.parent.agent_id,
        packet.scope.value,
        packet.changed_file_count,
        len(packet.rulings),
        len(packet.findings),
    )
    for audited in (agent_id, packet.parent.agent_id):
        await record_artifact_fetch(
            session,
            agent_id=audited,
            endpoint=ENDPOINT_SCREENER_REVIEW_LINEAGE,
            requester_kind="screener",
            requester_id=screener_hotkey,
            requester_instance_id=instance_id,
            lease_id=attempt_id,
            artifact_sha256=(
                agent_sha256 if audited == agent_id else packet.parent.artifact_sha256
            ),
            source_ip=client_ip(request),
            detail=request_detail(request),
        )
    return packet


@router.post(
    "/agent/{agent_id}/screened-image-upload",
    response_model=ScreenedImageUploadResponse,
    responses={
        401: {"description": "Missing/invalid screener auth."},
        409: {"description": "Screening attempt is not active."},
        422: {"description": "Malformed image metadata."},
    },
)
async def screened_image_upload(
    agent_id: UUID,
    payload: ScreenedImageUploadRequest,
    response: Response,
    screener_hotkey: ScreenerImageUploadDep,
    session: SessionDep,
    storage: StorageDep,
) -> ScreenedImageUploadResponse:
    """Initiate an immutable multipart upload bound to the active lease."""
    response.headers["Cache-Control"] = "no-store"
    expected_ref = f"ditto-screen/{agent_id}:latest"
    if payload.image_ref != expected_ref:
        raise AgentNotScreenableError("screened image ref does not match agent")
    now = datetime.now(UTC)
    image_upload_id = payload.image_upload_id or uuid4()
    required_policy = (await _required_policy(session)).required_policy_version

    def existing_response(upload: ScreenedImageUpload) -> ScreenedImageUploadResponse:
        expires_at = upload.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if (
            upload.agent_id != agent_id
            or upload.attempt_id != payload.attempt_id
            or upload.screener_hotkey != screener_hotkey
            or upload.sha256 != payload.sha256
            or upload.size_bytes != payload.size_bytes
            or upload.image_id != payload.image_id
            or upload.image_ref != payload.image_ref
            or upload.status != "initiated"
            or datetime.now(UTC) > expires_at
        ):
            raise AgentNotScreenableError(
                "screened image upload ID does not match an active initiation"
            )
        return ScreenedImageUploadResponse(
            image_upload_id=upload.image_upload_id,
            storage_upload_id=upload.storage_upload_id,
            part_size_bytes=_SCREENED_IMAGE_PART_SIZE,
            expires_at=upload.expires_at,
        )

    async with session.begin():
        attempt = await get_screening_attempt(
            session, attempt_id=payload.attempt_id, for_update=True
        )
        if (
            attempt is None
            or attempt.agent_id != agent_id
            or attempt.screener_hotkey != screener_hotkey
            or attempt.policy_version != required_policy
            or attempt.status != "running"
        ):
            raise AgentNotScreenableError(
                "screened image upload does not match an active screening attempt"
            )
        deadline = attempt.deadline
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        if now > deadline:
            raise AgentNotScreenableError("screened image upload lease has expired")
        existing = await session.get(ScreenedImageUpload, image_upload_id)
        if existing is not None:
            return existing_response(existing)

    expires_at = min(now + _SCREENED_IMAGE_UPLOAD_TTL, deadline)
    metadata = {
        "sha256": payload.sha256,
        "image-id": payload.image_id,
        "image-ref": payload.image_ref,
        "attempt-id": str(payload.attempt_id),
        "image-upload-id": str(image_upload_id),
    }
    key = _screened_image_key(agent_id, image_upload_id)
    storage_upload_id = await storage.create_multipart_upload(
        key=key,
        metadata=metadata,
    )
    reused: ScreenedImageUploadResponse | None = None
    try:
        async with session.begin():
            attempt = await get_screening_attempt(
                session, attempt_id=payload.attempt_id, for_update=True
            )
            if (
                attempt is None
                or attempt.agent_id != agent_id
                or attempt.screener_hotkey != screener_hotkey
                or attempt.policy_version != required_policy
                or attempt.status != "running"
            ):
                raise AgentNotScreenableError(
                    "screened image upload lease changed during initiation"
                )
            deadline = attempt.deadline
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=UTC)
            if datetime.now(UTC) > deadline:
                raise AgentNotScreenableError(
                    "screened image upload lease expired during initiation"
                )
            # Another request with the same ID may have completed while this
            # one was creating the storage session. The attempt row lock
            # serializes this decision without holding it across storage I/O.
            existing = await session.get(ScreenedImageUpload, image_upload_id)
            if existing is not None:
                reused = existing_response(existing)
            else:
                session.add(
                    ScreenedImageUpload(
                        image_upload_id=image_upload_id,
                        agent_id=agent_id,
                        attempt_id=payload.attempt_id,
                        screener_hotkey=screener_hotkey,
                        storage_upload_id=storage_upload_id,
                        sha256=payload.sha256,
                        size_bytes=payload.size_bytes,
                        image_id=payload.image_id,
                        image_ref=payload.image_ref,
                        status="initiated",
                        expires_at=expires_at,
                    )
                )
    except Exception:
        await storage.abort_multipart_upload(key=key, upload_id=storage_upload_id)
        raise
    if reused is not None:
        await storage.abort_multipart_upload(key=key, upload_id=storage_upload_id)
        return reused
    return ScreenedImageUploadResponse(
        image_upload_id=image_upload_id,
        storage_upload_id=storage_upload_id,
        part_size_bytes=_SCREENED_IMAGE_PART_SIZE,
        expires_at=expires_at,
    )


async def _load_active_image_upload(
    session: AsyncSession,
    *,
    agent_id: UUID,
    image_upload_id: UUID,
    attempt_id: UUID,
    storage_upload_id: str,
    screener_hotkey: str,
    for_update: bool = False,
    allow_verified: bool = False,
) -> ScreenedImageUpload:
    """Load and authenticate one unexpired, attempt-bound multipart session."""
    upload = await session.get(
        ScreenedImageUpload, image_upload_id, with_for_update=for_update
    )
    allowed_statuses = {"initiated", "verified"} if allow_verified else {"initiated"}
    if (
        upload is None
        or upload.agent_id != agent_id
        or upload.attempt_id != attempt_id
        or upload.screener_hotkey != screener_hotkey
        or upload.storage_upload_id != storage_upload_id
        or upload.status not in allowed_statuses
    ):
        raise AgentNotScreenableError(
            "screened image multipart session is not active or does not match owner"
        )
    expires_at = upload.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    # A verified session's work is done; only an unfinished upload expires.
    if upload.status != "verified" and datetime.now(UTC) > expires_at:
        raise AgentNotScreenableError("screened image multipart session has expired")
    attempt = await get_screening_attempt(
        session, attempt_id=attempt_id, for_update=for_update
    )
    if (
        attempt is None
        or attempt.agent_id != agent_id
        or attempt.screener_hotkey != screener_hotkey
        or attempt.status != "running"
        or attempt.policy_version
        != (await resolve_screener_policy_activation(session)).required_policy_version
    ):
        raise AgentNotScreenableError("screening attempt is no longer active")
    return upload


@router.post(
    "/agent/{agent_id}/screened-image-upload/{image_upload_id}/part",
    response_model=ScreenedImagePartResponse,
)
async def screened_image_upload_part(
    agent_id: UUID,
    image_upload_id: UUID,
    payload: ScreenedImagePartRequest,
    response: Response,
    screener_hotkey: ScreenerImageUploadDep,
    session: SessionDep,
    storage: StorageDep,
) -> ScreenedImagePartResponse:
    """Mint one short-lived, attempt-bound multipart part URL."""
    response.headers["Cache-Control"] = "no-store"
    async with session.begin():
        upload = await _load_active_image_upload(
            session,
            agent_id=agent_id,
            image_upload_id=image_upload_id,
            attempt_id=payload.attempt_id,
            storage_upload_id=payload.storage_upload_id,
            screener_hotkey=screener_hotkey,
        )
        max_parts = (
            upload.size_bytes + _SCREENED_IMAGE_PART_SIZE - 1
        ) // _SCREENED_IMAGE_PART_SIZE
        if payload.part_number > max_parts:
            raise AgentNotScreenableError("multipart part exceeds declared image size")
        expected_size = min(
            _SCREENED_IMAGE_PART_SIZE,
            upload.size_bytes - (payload.part_number - 1) * _SCREENED_IMAGE_PART_SIZE,
        )
        if payload.size_bytes != expected_size:
            raise AgentNotScreenableError(
                "multipart part size does not match declaration"
            )
        expires_at = upload.expires_at
    ttl = max(
        1,
        min(
            int(_SCREENED_IMAGE_UPLOAD_TTL.total_seconds()),
            int(
                (
                    expires_at.replace(tzinfo=UTC)
                    if expires_at.tzinfo is None
                    else expires_at
                ).timestamp()
                - datetime.now(UTC).timestamp()
            ),
        ),
    )
    url = await storage.presigned_upload_part_url(
        key=_screened_image_key(agent_id, image_upload_id),
        upload_id=payload.storage_upload_id,
        part_number=payload.part_number,
        expires_in=ttl,
    )
    return ScreenedImagePartResponse(
        upload_url=url,
        expires_at=datetime.now(UTC) + timedelta(seconds=ttl),
        required_headers={"Content-Length": str(payload.size_bytes)},
    )


@router.post(
    "/agent/{agent_id}/screened-image-upload/{image_upload_id}/complete",
    response_model=ScreenedImageCompleteResponse,
)
async def screened_image_upload_complete(
    agent_id: UUID,
    image_upload_id: UUID,
    payload: ScreenedImageCompleteRequest,
    response: Response,
    screener_hotkey: ScreenerImageUploadDep,
    session: SessionDep,
    storage: StorageDep,
) -> ScreenedImageCompleteResponse:
    """Complete multipart upload and verify the exact final archive bytes."""
    response.headers["Cache-Control"] = "no-store"
    async with session.begin():
        upload = await _load_active_image_upload(
            session,
            agent_id=agent_id,
            image_upload_id=image_upload_id,
            attempt_id=payload.attempt_id,
            storage_upload_id=payload.storage_upload_id,
            screener_hotkey=screener_hotkey,
            allow_verified=True,
        )
        if (
            upload.sha256 != payload.sha256
            or upload.size_bytes != payload.size_bytes
            or upload.image_id != payload.image_id
            or upload.image_ref != payload.image_ref
        ):
            raise AgentNotScreenableError(
                "multipart completion metadata does not match initiation"
            )
        # Completion is idempotent: a gateway can drop the response of a long
        # verification that still landed, and the worker replays it.
        if upload.status == "verified":
            return ScreenedImageCompleteResponse(verified=True)
    key = _screened_image_key(agent_id, image_upload_id)
    try:
        # A replay whose first request completed the object (consuming the
        # multipart session) but never marked the row verified. The object is
        # still checked byte-for-byte below; a truly missing object fails
        # head_object.
        with contextlib.suppress(ObjectNotFoundError):
            await storage.complete_multipart_upload(
                key=key,
                upload_id=payload.storage_upload_id,
                parts=[
                    {"PartNumber": part.part_number, "ETag": part.etag}
                    for part in payload.parts
                ],
            )
        stored = await storage.head_object(key=key)
        expected_metadata = {
            "sha256": payload.sha256,
            "image-id": payload.image_id,
            "image-ref": payload.image_ref,
            "attempt-id": str(payload.attempt_id),
            "image-upload-id": str(image_upload_id),
        }
        verified = await storage.verify_object_sha256(
            key=key, expected_size_bytes=payload.size_bytes
        )
    except ObjectNotFoundError as error:
        raise AgentNotScreenableError(
            "screened image upload is missing or incomplete"
        ) from error
    except (ObjectUploadFailedError, ObjectDownloadFailedError) as error:
        raise HTTPException(
            status_code=503, detail="screened image storage verification unavailable"
        ) from error
    if (
        stored.size_bytes != payload.size_bytes
        or stored.metadata != expected_metadata
        or verified.size_bytes != payload.size_bytes
        or verified.sha256 != payload.sha256
    ):
        await storage.delete_object(key=key)
        async with session.begin():
            stored_upload = await session.get(
                ScreenedImageUpload, image_upload_id, with_for_update=True
            )
            if stored_upload is not None:
                stored_upload.status = "aborted"
        raise AgentNotScreenableError(
            "completed screened image bytes do not match the declared digest"
        )
    async with session.begin():
        stored_upload = await session.get(
            ScreenedImageUpload, image_upload_id, with_for_update=True
        )
        if stored_upload is None or stored_upload.status not in {
            "initiated",
            "verified",
        }:
            raise AgentNotScreenableError("multipart session is no longer active")
        if stored_upload.status == "initiated":
            stored_upload.status = "verified"
            stored_upload.verified_at = datetime.now(UTC)
    return ScreenedImageCompleteResponse(verified=True)


@router.post(
    "/agent/{agent_id}/screened-image-upload/{image_upload_id}/abort",
    response_model=ScreenedImageAbortResponse,
)
async def screened_image_upload_abort(
    agent_id: UUID,
    image_upload_id: UUID,
    payload: ScreenedImageAbortRequest,
    response: Response,
    screener_hotkey: ScreenerImageUploadDep,
    session: SessionDep,
    storage: StorageDep,
) -> ScreenedImageAbortResponse:
    """Abort a multipart upload and mark the session terminal."""
    response.headers["Cache-Control"] = "no-store"
    async with session.begin():
        upload = await _load_active_image_upload(
            session,
            agent_id=agent_id,
            image_upload_id=image_upload_id,
            attempt_id=payload.attempt_id,
            storage_upload_id=payload.storage_upload_id,
            screener_hotkey=screener_hotkey,
            for_update=True,
        )
        upload.status = "aborted"
    await storage.abort_multipart_upload(
        key=_screened_image_key(agent_id, image_upload_id),
        upload_id=payload.storage_upload_id,
    )
    return ScreenedImageAbortResponse(aborted=True)


_RUST_CONTRACT_DIAGNOSTIC_RE = re.compile(r"^error\[(SCR-RUST-\d{3})\]:", re.IGNORECASE)
_RUST_CONTRACT_PUBLIC_REASONS = {
    "SCR-RUST-001": (
        "archive contains an unsafe path. Remove absolute paths, parent traversals, "
        "backslashes, and drive-prefixed entries."
    ),
    "SCR-RUST-002": (
        "archive contains a duplicate path. Package each path exactly once."
    ),
    "SCR-RUST-003": (
        "archive contains a link or special file. Package only regular files and "
        "directories."
    ),
    "SCR-RUST-004": (
        "archive expands beyond the safety limit. Remove generated assets and build "
        "output before packaging."
    ),
    "SCR-RUST-005": (
        "Dockerfile is missing from the archive root. Package the crate contents so "
        "Dockerfile is at the top level."
    ),
    "SCR-RUST-006": (
        "Cargo.toml is missing from the archive root. Package the crate contents, not "
        "the directory containing the crate."
    ),
    "SCR-RUST-007": (
        "no Rust source file was found under src/. Include at least one .rs source "
        "file below src/."
    ),
    "SCR-RUST-008": (
        "Cargo.toml could not be read. Recreate the archive from a readable UTF-8 "
        "crate manifest."
    ),
    "SCR-RUST-009": (
        "Cargo.toml is not valid UTF-8 TOML. Run cargo metadata locally and fix the "
        "first manifest error."
    ),
    "SCR-RUST-010": (
        "Cargo.toml has no [package] table. Submit a runnable Rust package rather "
        "than a virtual workspace."
    ),
    "SCR-RUST-011": (
        "archive is not a readable gzip-compressed tar. Recreate it as a .tar.gz "
        "archive and retry."
    ),
    "SCR-RUST-012": (
        "Dockerfile is not valid UTF-8 text. Commit a readable UTF-8 Dockerfile that "
        "builds the crate."
    ),
}

_CONTAINER_CONTRACT_DIAGNOSTIC_RE = re.compile(
    r"^error\[(SCR-(?:ARCHIVE|CONTRACT)-\d{3})\]:", re.IGNORECASE
)
_CONTAINER_CONTRACT_PUBLIC_REASONS = {
    "SCR-ARCHIVE-001": (
        "archive contains an unsafe or non-canonical path. Remove absolute paths, "
        "parent traversals, backslashes, drive prefixes, and redundant components."
    ),
    "SCR-ARCHIVE-002": (
        "archive contains a duplicate path. Package each path exactly once."
    ),
    "SCR-ARCHIVE-003": (
        "archive contains a link or special file. Package only regular files and "
        "directories."
    ),
    "SCR-ARCHIVE-004": (
        "archive expands beyond the safety limit. Remove generated assets and build "
        "output before packaging."
    ),
    "SCR-ARCHIVE-005": (
        "archive contains too many members. Remove generated directories and package "
        "only the harness."
    ),
    "SCR-ARCHIVE-006": (
        "archive is not a readable gzip-compressed tar. Recreate it as a .tar.gz "
        "archive and retry."
    ),
    "SCR-CONTRACT-001": (
        "Dockerfile is missing from the archive root. Package the harness contents "
        "so Dockerfile is at the top level."
    ),
    "SCR-CONTRACT-002": (
        "Dockerfile could not be read. Recreate the archive from readable regular "
        "files."
    ),
    "SCR-CONTRACT-003": (
        "Dockerfile is not valid UTF-8 text. Commit a readable UTF-8 Dockerfile."
    ),
    "SCR-CONTRACT-004": (
        "Dockerfile requests an insecure build entitlement. Remove host networking "
        "and insecure build security modes."
    ),
}


# Seeding-probe rejections. Screening proves an image builds and answers
# /health; a scored run opens with POST /seed, so an image that cannot persist
# state used to pass screening and fail on every validator. These map the
# screener's bounded reason codes to guidance the submission owner can act on
# without exposing a container log, a path outside the contract, or any
# private challenge payload.
_SEED_PROBE_PUBLIC_REASONS: Final[dict[str, str]] = {
    "seed-readonly-write": (
        "The application attempted to write outside the sandbox's writable /tmp "
        "filesystem during /seed. The sandbox root is read-only; configure "
        "runtime state under /tmp."
    ),
    "seed-memory-cap": (
        "The application exceeded the sandbox memory cap during /seed. "
        "Validators run the same cap; keep the memory store's working set "
        "inside it."
    ),
    "seed-exit": (
        "The application exited while serving /seed. The sandbox runs an "
        "unprivileged user with a read-only root and one bounded /tmp tmpfs."
    ),
    "seed-ack-invalid": (
        "POST /seed answered without acknowledging the wave it was given. The "
        "2xx response is the ingest acknowledgement and carries the loaded "
        "counts; return it only once every pair is embedded and queryable."
    ),
    "seed-http-error": (
        "POST /seed did not return 2xx. Scoring begins with a seeding wave, so "
        "an image that cannot ingest cannot be scored."
    ),
    "seed-oversized-response": (
        "POST /seed answered with a body past the screening safety cap. The "
        "contract's response is the loaded counts."
    ),
    "seed-unreachable": (
        "POST /seed returned no response before the screening deadline."
    ),
}


# Tool-catalog probe rejections. From bench v18 a scored case offers up to
# the contract's maximum tool catalog; a harness that copies all of it into
# each model request overflows the scoring model's context window on every
# such case (DITTO-2564). The guidance names the limit, not the probe payload.
_TOOL_CATALOG_PROBE_PUBLIC_REASONS: Final[dict[str, str]] = {
    TOOL_CATALOG_CONTEXT_OVERFLOW: (
        "Given a full-size benchmark tool catalog, the application sent a model "
        "request longer than the scoring model's 131,072-token context window. "
        "Scored cases can offer thousands of tools; send the model only the "
        "tools a turn needs (search or defer the rest) instead of the whole "
        "catalog."
    ),
}


_STATIC_CATEGORY_RE = re.compile(r"[a-z][a-z0-9_]{0,47}")
_STATIC_LOCATION_RE = re.compile(
    r"[A-Za-z0-9_.][A-Za-z0-9_./ -]{0,159}(?::[0-9]{1,10})?"
)


def _static_malicious_source_public_reason(detail: str) -> str:
    """Public text for a static safety reject, with only well-formed locations.

    The worker detail is ``static safety check matched categories=[a, b]
    locations=[path:line, ...]; ...`` (``static_malicious_source_detail`` in
    the screener). Paths come from the miner's own archive and the check runs
    before any build, so they can carry no build secret. Still, only a strict
    ``path:line`` shape and lowercase category slugs pass through, and no
    other worker text is echoed.
    """
    match = re.match(
        # A truncated detail keeps its complete tokens; the per-token checks
        # below drop a partial final location.
        r"static safety check matched categories=\[([^\]]{0,400})\] "
        r"locations=\[([^\]]{0,1400})(?:\]|$)",
        detail.strip(),
    )
    categories: list[str] = []
    locations: list[str] = []
    if match is not None:
        categories = [
            item.strip()
            for item in match.group(1).split(",")
            if _STATIC_CATEGORY_RE.fullmatch(item.strip())
        ][:8]
        locations = [
            item.strip()
            for item in match.group(2).split(",")
            if _STATIC_LOCATION_RE.fullmatch(item.strip()) and ".." not in item
        ][:8]
    reason = "Static safety check found malicious-source patterns before execution"
    if categories:
        reason += f" ({', '.join(categories)})"
    if locations:
        reason += f" at {', '.join(locations)}"
    return reason + ". Remove the flagged code or make it unreachable, then resubmit."


def _public_screening_reason(detail: str, reason_code: str | None = None) -> str:
    """Map untrusted screener detail to a stable, public-safe failure category.

    ``detail`` can include a Docker build-log tail produced by miner-controlled
    code. Never persist or return it verbatim: a malicious Dockerfile could print
    the BuildKit secret mounted for private dependency access.
    """
    if reason_code is not None and reason_code in _SEED_PROBE_PUBLIC_REASONS:
        return _SEED_PROBE_PUBLIC_REASONS[reason_code]
    if reason_code is not None and reason_code in _TOOL_CATALOG_PROBE_PUBLIC_REASONS:
        return _TOOL_CATALOG_PROBE_PUBLIC_REASONS[reason_code]
    if reason_code == "exact-cross-miner-duplicate":
        return "Artifact is an exact duplicate of another miner submission"
    if reason_code == STATIC_MALICIOUS_SOURCE:
        return _static_malicious_source_public_reason(detail)
    if reason_code == "container-harness-contract":
        match = _CONTAINER_CONTRACT_DIAGNOSTIC_RE.match(detail.strip())
        if match is not None:
            diagnostic_code = match.group(1).upper()
            public_detail = _CONTAINER_CONTRACT_PUBLIC_REASONS.get(diagnostic_code)
            if public_detail is not None:
                return (
                    "Container harness contract failed "
                    f"({diagnostic_code}): {public_detail}"
                )
        return (
            "Submission does not satisfy the container harness contract. Rebuild "
            "the archive as a readable .tar.gz containing only regular files and "
            "directories, with Dockerfile at the archive root. The implementation "
            "language is unrestricted."
        )
    if reason_code == "rust-harness-contract":
        match = _RUST_CONTRACT_DIAGNOSTIC_RE.match(detail.strip())
        if match is not None:
            diagnostic_code = match.group(1).upper()
            public_detail = _RUST_CONTRACT_PUBLIC_REASONS.get(diagnostic_code)
            if public_detail is not None:
                return (
                    f"Rust harness contract failed ({diagnostic_code}): {public_detail}"
                )
        return (
            "Submission does not satisfy the Rust harness contract. Rebuild the "
            "archive as a readable .tar.gz containing only regular files and "
            "directories, with Dockerfile and Cargo.toml at the archive root and "
            "Rust source under src/."
        )
    normalized = detail.strip().casefold()
    if reason_code == "docker-build-timeout":
        match = re.match(
            r"build failed: \[timeout after ([0-9]{1,6}(?:\.[0-9]{1,6})?)s\]",
            normalized,
        )
        limit = "configured"
        if match is not None:
            seconds = float(match.group(1))
            if 0 < seconds <= 86_400:
                limit = (
                    f"{seconds / 60:g}-minute"
                    if seconds >= 60
                    else f"{seconds:g}-second"
                )
        return (
            f"Docker image build exceeded the {limit} build time limit. "
            "Reduce build time by caching dependencies or simplifying the Dockerfile."
        )
    if reason_code == DOCKER_BUILD_INFRASTRUCTURE:
        return (
            "Docker build infrastructure failed before screening completed. This "
            "is operator-owned and is retried automatically with backoff for a "
            "limited time, then held for an operator retry."
        )
    if reason_code == L2_RUNTIME_EVIDENCE_UNAVAILABLE:
        return (
            "The scorer runtime evidence source review needs was unavailable "
            "before screening completed. This is operator-owned and is retried "
            "automatically with backoff for a limited time, then held for an "
            "operator retry."
        )
    if reason_code == SOURCE_REVIEW_ADJUDICATOR_KEY_UNAVAILABLE:
        return (
            "Source review was unavailable on the screening node before "
            "screening completed. This is operator-owned and is retried "
            "automatically with backoff for a limited time, then held for an "
            "operator retry."
        )
    if reason_code == L2_LATE_RESULT:
        return (
            "Ditto's private source review ran out of time before it finished. "
            "This is operator-owned and is retried automatically once; if it "
            "runs out of time again it is held for an operator retry."
        )
    if reason_code == IMAGE_UPLOAD_PLATFORM_UNAVAILABLE:
        return (
            "Ditto's platform was briefly unavailable while the screened image "
            "was being stored. This is operator-owned and is retried "
            "automatically with backoff for a limited time, then held for an "
            "operator retry."
        )
    if reason_code == WORKER_CLAIM_NOT_STARTED:
        return (
            "The screening worker released this submission before starting it. "
            "This is operator-owned and is retried automatically with backoff for "
            "a limited time, then held for an operator retry."
        )
    if reason_code == EXECUTOR_ISOLATION_UNAVAILABLE:
        return (
            "Screening executor isolation was unavailable before screening "
            "completed. This is operator-owned and is retried automatically up "
            "to three times with backoff; if it persists it is held for an "
            "operator retry."
        )
    if reason_code == SOURCE_REVIEW_CONFIRMED_VIOLATION:
        return (
            "Rejected under screening policy v13: independent L2 and L3 source "
            "review confirmed an invariant breach in the submitted source."
        )
    if reason_code == "docker-build" or normalized.startswith("build failed"):
        if (
            "couldn't read" in normalized or "could not read" in normalized
        ) and "no such file or directory" in normalized:
            return (
                "Docker image build failed: source code referenced by the build is "
                "missing from the submitted archive."
            )
        if "failed to calculate checksum" in normalized and "not found" in normalized:
            return (
                "Docker image build failed: Dockerfile COPY references a path that "
                "is missing from the submitted archive."
            )
        if any(
            marker in normalized
            for marker in (
                "dockerfile parse error",
                "failed to parse dockerfile",
                "unknown instruction",
            )
        ):
            return "Docker image build failed: Dockerfile syntax is invalid."
        if any(
            marker in normalized
            for marker in (
                "pull access denied",
                "manifest unknown",
                "no match for platform in manifest",
            )
        ):
            return (
                "Docker image build failed: a base image is unavailable, private, "
                "or incompatible with the screener platform."
            )
        if any(
            marker in normalized
            for marker in (
                "could not compile",
                "compilation terminated",
                "error: aborting due to",
            )
        ):
            return "Docker image build failed while compiling the submitted source."
        if "failed to solve: process" in normalized:
            return "Docker image build failed because a Dockerfile command exited."
        return "Docker image build failed"
    if "no dockerfile at tarball root" in normalized:
        return "Dockerfile missing from archive root"
    if normalized.startswith("serve check failed"):
        return (
            "Container did not return a 2xx response from GET /health on port "
            "8080 during startup"
        )
    if "tarball exceeds" in normalized:
        return "Submission archive exceeded the size limit"
    if "sha256 mismatch" in normalized:
        return "Submission artifact failed integrity verification"
    if normalized.startswith("artifact download"):
        return "Submission artifact could not be downloaded"
    if normalized.startswith("screener error"):
        return "Screening infrastructure error"
    if normalized.startswith("policy failed"):
        return "Submission failed anti-cheat screening"
    if normalized.startswith("contract failed"):
        return "Submission does not satisfy the Rust harness contract"
    if normalized.startswith("model canary"):
        return "Harness did not use the validator model gateway"
    return "Screening failed"


def _failed_screening_target(detail: str) -> AgentStatus:
    """Separate submission rejection from parked screening infrastructure."""
    normalized = detail.strip().casefold()
    infrastructure_markers = (
        "artifact download",
        "screener error",
        "could not resolve published port",
        "cannot connect to the docker daemon",
        "docker daemon",
    )
    if any(marker in normalized for marker in infrastructure_markers):
        return AgentStatus.SCREENING_FAILED
    return AgentStatus.REJECTED


def _quarantine_payload_json(
    payload: ScreenResultRequest,
) -> tuple[list[dict] | None, dict | None]:
    """JSON-encode the bounded review payloads carried on a quarantine verdict."""
    evidence_json = (
        [item.model_dump(mode="json") for item in payload.evidence]
        if payload.evidence
        else None
    )
    if payload.adjudication is not None:
        adjudication = payload.adjudication
        adjudication_evidence = {
            "module_id": "adjudication",
            "code": (
                "adjudicated-source-review-"
                + (adjudication.decision if adjudication.decision else "unknown")
            ),
            "summary": adjudication.reason[:240],
            "digest": payload.adjudication_digest,
        }
        evidence_json = [*(evidence_json or [])[:15], adjudication_evidence]
    finding_json = (
        payload.finding.model_dump(mode="json") if payload.finding is not None else None
    )
    return evidence_json, finding_json


def _court_diagnostic_json(payload: ScreenResultRequest) -> dict[str, object] | None:
    """Copy the sanitized court trace off a verdict, if this run recorded one."""
    adjudication = payload.adjudication
    if adjudication is None or adjudication.run_diagnostic is None:
        return None
    return adjudication.run_diagnostic.model_dump(mode="json")


def _court_completion_receipt_json(
    payload: ScreenResultRequest,
) -> dict[str, object] | None:
    """Copy only the typed, text-free completed-court measurements."""
    adjudication = payload.adjudication
    if adjudication is None or adjudication.completion_receipt is None:
        return None
    return adjudication.completion_receipt.model_dump(mode="json")


async def _queue_fanout_shadow_review(
    session: AsyncSession,
    *,
    agent: Agent,
    attempt: ScreeningAttempt,
    payload: ScreenResultRequest,
    settings: ScreenerReviewSettings,
) -> None:
    """Write the durable shadow outbox beside an accepted baseline verdict.

    This insert does not call a provider or alter the attempt/agent transition.
    The independently capped rental loop consumes it only after authoritative
    lanes have had first refusal on compute capacity.
    """
    if (
        settings.fanout_shadow_mode != "shadow"
        or attempt.review_settings_revision is None
        or attempt.review_settings_scope is None
        or attempt.review_settings_checksum is None
    ):
        return
    ineligible_reason = None
    if attempt.build_only or payload.policy_only or payload.deferred_source_review:
        ineligible_reason = "non-full-screening-attempt"
    elif payload.outcome == ScreenResultOutcome.RETRYABLE_INFRA:
        ineligible_reason = "authoritative-review-infrastructure-failure"
    elif payload.reason_code == "exact-cross-miner-duplicate":
        ineligible_reason = "deterministic-duplicate-precheck"
    evidence, finding = _quarantine_payload_json(payload)
    baseline = {
        "outcome": payload.outcome.value if payload.outcome is not None else None,
        "passed": payload.passed,
        "reason_code": payload.reason_code,
        "manifest_digest": payload.manifest_digest,
        "finding_digest": payload.finding_digest,
        "review_audit_digest": payload.review_audit_digest,
        "review_notes_digest": payload.review_notes_digest,
        "adjudication_digest": payload.adjudication_digest,
        "evidence": evidence,
        "finding": finding,
        "review_audit": (
            payload.review_audit.model_dump(mode="json")
            if payload.review_audit is not None
            else None
        ),
        "review_notes": (
            [note.model_dump(mode="json") for note in payload.review_notes]
            if payload.review_notes is not None
            else None
        ),
        "adjudication": (
            payload.adjudication.model_dump(mode="json")
            if payload.adjudication is not None
            else None
        ),
    }
    now = datetime.now(UTC)
    await session.execute(
        pg_insert(ScreenerFanoutShadowReview)
        .values(
            shadow_id=uuid4(),
            agent_id=agent.agent_id,
            attempt_id=attempt.attempt_id,
            environment="prod",
            artifact_sha256=agent.sha256.lower(),
            policy_version=attempt.policy_version,
            policy_manifest_profile=settings.policy_manifest_profile,
            policy_manifest_rotation_id=settings.policy_manifest_rotation_id,
            policy_manifest_digest=policy_manifest_digest(
                settings.policy_manifest_profile,
                settings.policy_manifest_rotation_id,
            ),
            settings_revision=attempt.review_settings_revision,
            settings_scope=attempt.review_settings_scope,
            settings_checksum=attempt.review_settings_checksum,
            status="skipped" if ineligible_reason else "queued",
            outcome="skipped" if ineligible_reason else None,
            baseline=baseline,
            error_code=ineligible_reason,
            completed_at=now if ineligible_reason else None,
            updated_at=now,
        )
        .on_conflict_do_nothing(constraint="screener_fanout_shadow_reviews_attempt_key")
    )


async def _backfill_quarantine_payloads(
    session: AsyncSession,
    *,
    attempt_id: UUID,
    payload: ScreenResultRequest,
) -> None:
    """Backfill review payloads onto an existing quarantine, never rewriting.

    A re-reported verdict may carry payloads an older worker, an earlier
    retry, or an older platform build did not persist. Only null fields are
    filled, and a finding is only accepted for the digest the original signed
    verdict bound.
    """
    evidence_json, finding_json = _quarantine_payload_json(payload)
    audit_json = (
        payload.review_audit.model_dump(mode="json")
        if payload.review_audit is not None
        else None
    )
    notes_json = (
        [note.model_dump(mode="json") for note in payload.review_notes]
        if payload.review_notes is not None
        else None
    )
    court_json = _court_diagnostic_json(payload)
    completion_json = _court_completion_receipt_json(payload)
    if (
        evidence_json is None
        and finding_json is None
        and audit_json is None
        and notes_json is None
        and court_json is None
        and completion_json is None
    ):
        return
    quarantine = await session.scalar(
        select(ScreeningQuarantine).where(ScreeningQuarantine.attempt_id == attempt_id)
    )
    if quarantine is None:
        return
    if audit_json is not None and payload.review_audit_digest is not None:
        if quarantine.review_audit is None and quarantine.review_audit_digest is None:
            quarantine.review_audit = audit_json
            quarantine.review_audit_digest = payload.review_audit_digest
        elif (
            quarantine.review_audit != audit_json
            or quarantine.review_audit_digest != payload.review_audit_digest
        ):
            raise AgentNotScreenableError(
                "re-reported review audit conflicts with retained evidence"
            )
    if notes_json is not None and payload.review_notes_digest is not None:
        if quarantine.review_notes is None and quarantine.review_notes_digest is None:
            quarantine.review_notes = notes_json
            quarantine.review_notes_digest = payload.review_notes_digest
        elif (
            quarantine.review_notes != notes_json
            or quarantine.review_notes_digest != payload.review_notes_digest
        ):
            raise AgentNotScreenableError(
                "re-reported review notes conflict with retained evidence"
            )
    if quarantine.evidence is None and evidence_json:
        quarantine.evidence = evidence_json
    if (
        quarantine.finding is None
        and finding_json
        and quarantine.finding_digest == payload.finding_digest
    ):
        quarantine.finding = finding_json
    if quarantine.court_diagnostic is None and court_json is not None:
        quarantine.court_diagnostic = court_json
    if completion_json is not None:
        if quarantine.court_completion_receipt is None:
            quarantine.court_completion_receipt = completion_json
        elif quarantine.court_completion_receipt != completion_json:
            raise AgentNotScreenableError(
                "re-reported court completion telemetry conflicts with retained receipt"
            )


def _backfill_private_failure_feedback(
    attempt: ScreeningAttempt,
    *,
    payload: ScreenResultRequest,
    provider: str,
) -> None:
    """Persist signed, miner-owner failure feedback without rewriting a record.

    A retry after a rolling deploy can carry a field that the first Platform
    receiver did not understand. Fill missing columns, but retain the first
    accepted diagnostic if a later report conflicts.
    """
    detail = (
        private_failure_text(
            payload.private_failure_detail,
            limit=PRIVATE_FAILURE_DETAIL_LIMIT,
        )
        if payload.private_failure_detail
        else None
    )
    log_tail = (
        private_failure_text(
            payload.private_failure_log_tail,
            limit=PRIVATE_FAILURE_LOG_TAIL_LIMIT,
        )
        if payload.private_failure_log_tail
        else None
    )
    changed = False
    if detail is not None and attempt.private_failure_detail is None:
        attempt.private_failure_detail = detail
        changed = True
    if log_tail is not None and attempt.private_failure_log_tail is None:
        attempt.private_failure_log_tail = log_tail
        changed = True
    if not changed:
        return
    if attempt.failure_provider is None:
        attempt.failure_provider = provider
    if attempt.failure_lane is None:
        attempt.failure_lane = (
            "buildkit"
            if payload.reason_code
            in {
                "docker-build",
                "docker-build-infrastructure",
                "docker-build-timeout",
                EXECUTOR_ISOLATION_UNAVAILABLE,
            }
            else "screening"
        )
    attempt.failure_captured_at = datetime.now(UTC)


def _require_claimed_attempt_owner(
    attempt: ScreeningAttempt | None,
    *,
    agent_id: UUID,
    screener_hotkey: str,
    policy_version: int,
) -> ScreeningAttempt:
    """Return ``attempt`` only when it is the caller's claim for this verdict.

    A verdict may only settle an attempt that exists, belongs to ``agent_id``,
    was claimed by the authenticated ``screener_hotkey`` (the shared fleet
    principal included), and was claimed under the reported policy version.
    """
    if (
        attempt is None
        or attempt.agent_id != agent_id
        or attempt.screener_hotkey != screener_hotkey
        or attempt.policy_version != policy_version
    ):
        raise AgentNotScreenableError(
            "verdict does not match the claimed screening attempt"
        )
    return attempt


def completion_receipt_verifies(
    *,
    screener_hotkey: str,
    agent_id: UUID,
    attempt_id: UUID,
    artifact_sha256: str,
    adjudication_digest: str,
    receipt: AdjudicationCompletionReceipt,
    signature: str,
) -> bool:
    """Whether ``signature`` binds this L4 receipt to one exact artifact attempt.

    Shared by the verdict receipt gate and the operator release of a held v13
    court clear, so both check the same signed message.
    """
    return _verify_signature(
        screener_hotkey,
        completion_receipt_signing_message(
            screener_hotkey=screener_hotkey,
            agent_id=agent_id,
            attempt_id=attempt_id,
            artifact_sha256=artifact_sha256,
            adjudication_digest=adjudication_digest,
            receipt=receipt,
        ),
        signature,
    )


@router.post(
    "/agent/{agent_id}/result",
    response_model=ScreenResultResponse,
    responses={
        401: {"description": "Invalid screener credentials or signature."},
        404: {"description": "No agent with the given id."},
        409: {
            "description": (
                "Agent is past the screening stage, or the verdict violated a "
                "database constraint and was not applied."
            )
        },
        422: {"description": "Malformed request body or UUID path parameter."},
    },
)
async def submit_result(
    agent_id: UUID,
    payload: ScreenResultRequest,
    request: Request,
    screener_hotkey: ScreenerVerdictDep,
    response: Response,
    chain: ChainDep,
    session: SessionDep,
    generator: GeneratorDep,
    storage: StorageDep,
) -> ScreenResultResponse:
    """Record the screener's verdict and advance the agent's lifecycle.

    Ordering is cheap-before-expensive; no DB write happens until every check
    passes: (1) dedicated screener bearer authentication plus a named claimed
    attempt, (2) signature over the versioned verdict and that attempt's
    ownership (agent, claiming hotkey, policy version), (3) generate the
    per-submission dataset (pass + generation enabled), (4) one transaction that
    re-checks ownership under the row lock and promotes
    ``uploaded -> evaluating`` (pass, pinning the dataset) or ``uploaded ->
    screening_failed``.

    The dataset generation (3) is a network call to the private generate service;
    it runs BEFORE the row-lock transaction (never hold a lock across I/O) and
    only when the agent isn't already pinned, so a re-reported verdict doesn't
    regenerate. If generation fails it raises and the agent is NOT promoted — the
    verdict can be retried — so an evaluating agent always has a scoreable dataset.
    """
    response.headers["Cache-Control"] = "no-store"
    screener_policy = await _required_policy(session)
    required_policy = screener_policy.required_policy_version

    if payload.screener_hotkey != screener_hotkey:
        raise ScreenerAuthError("payload hotkey does not match authenticated screener")
    # Every verdict is bound to the caller's own claimed screening attempt.
    # Without one there is no lease to check ownership against, so refuse
    # before any signature, storage, or database work.
    claimed_attempt_id = payload.attempt_id
    if claimed_attempt_id is None:
        raise AgentNotScreenableError(
            "verdict must name the caller's claimed screening attempt"
        )
    if payload.policy_version >= 9 and payload.outcome is None:
        raise AgentNotScreenableError("policy-9 verdicts require a typed outcome")
    image_upload_id = payload.image_upload_id

    # Signature proves the screener owns the hotkey and binds THIS verdict:
    #    ``passed`` is signed, so a captured result can't be replayed with the
    #    boolean flipped to grief (or unfairly promote) a miner.
    if payload.outcome is not None:
        signed = verdict_signing_message(
            screener_hotkey=payload.screener_hotkey,
            agent_id=agent_id,
            attempt_id=claimed_attempt_id,
            passed=payload.passed,
            policy_version=payload.policy_version,
            outcome=payload.outcome,
            manifest_digest=payload.manifest_digest,
            finding_digest=payload.finding_digest,
            review_audit_digest=payload.review_audit_digest,
            adjudication_digest=payload.adjudication_digest,
            review_notes_digest=payload.review_notes_digest,
            deferred_source_review=payload.deferred_source_review,
            policy_only=payload.policy_only,
            review_settings_revision=payload.review_settings_revision,
            review_settings_instance_id=payload.review_settings_instance_id,
            review_settings_scope=payload.review_settings_scope,
            review_settings_checksum=payload.review_settings_checksum,
            reason_code=payload.reason_code,
            private_failure_detail=payload.private_failure_detail,
            private_failure_log_tail=payload.private_failure_log_tail,
            image_sha256=payload.image_sha256,
            image_size_bytes=payload.image_size_bytes,
            image_id=payload.image_id,
            image_ref=payload.image_ref,
            image_upload_id=image_upload_id,
        )
    else:
        signed = verdict_signing_message(
            screener_hotkey=payload.screener_hotkey,
            agent_id=agent_id,
            attempt_id=claimed_attempt_id,
            passed=payload.passed,
            policy_version=payload.policy_version,
        )
    if not _verify_signature(payload.screener_hotkey, signed, payload.signature):
        raise ScreenerAuthError(
            f"verdict signature did not verify for hotkey {payload.screener_hotkey}"
        )
    if (
        payload.policy_version >= 13
        and payload.adjudication is not None
        and payload.adjudication.decision in {"clear", "reject"}
        and payload.outcome != ScreenResultOutcome.QUARANTINE
    ):
        # A rolling-upgrade worker may still report a v13 source-only CLEAR as
        # PASS. Do not admit it before the private/runtime receipt gate exists.
        raise AgentNotScreenableError(
            "v13 source adjudication requires quarantine transport"
        )

    # A legacy worker may still report a failure during a rolling deploy, but it
    # can never promote a submission without attesting the required policy —
    # which is the scheduled-activation version, not merely the newest one the
    # build ships.
    requires_isolated_canary_authorization = (
        payload.passed and payload.policy_version != required_policy
    )
    if (
        payload.reason_code == "exact-cross-miner-duplicate"
        and payload.outcome != ScreenResultOutcome.DETERMINISTIC_REJECT
    ):
        raise AgentNotScreenableError(
            "exact duplicate precheck requires a deterministic rejection"
        )

    verified_upload: ScreenedImageUpload | None = None
    if payload.image_sha256 is not None:
        if image_upload_id is None:
            raise AgentNotScreenableError(
                "passing screened image is missing its upload identity"
            )
        async with session.begin():
            verified_upload = await session.get(ScreenedImageUpload, image_upload_id)
        if (
            verified_upload is None
            or verified_upload.status != "verified"
            or verified_upload.agent_id != agent_id
            or verified_upload.attempt_id != claimed_attempt_id
            or verified_upload.screener_hotkey != screener_hotkey
            or verified_upload.sha256 != payload.image_sha256
            or verified_upload.size_bytes != payload.image_size_bytes
            or verified_upload.image_id != payload.image_id
            or verified_upload.image_ref != payload.image_ref
            or verified_upload.verified_at is None
        ):
            raise AgentNotScreenableError(
                "screened image was not verified for this screening attempt"
            )
        key = _screened_image_key(agent_id, image_upload_id)
        try:
            stored_image = await storage.head_object(key=key)
        except ObjectNotFoundError as error:
            raise AgentNotScreenableError(
                "verified screened image is missing from storage"
            ) from error
        if stored_image.size_bytes != payload.image_size_bytes:
            raise AgentNotScreenableError(
                "stored screened image size changed after verification"
            )

    outcome_value = payload.outcome.value if payload.outcome is not None else None
    stored_reason_code = (
        f"adjudicated-source-review-{payload.adjudication.decision}"
        if payload.adjudication is not None
        else payload.reason_code
    )
    records_review_evidence = (
        outcome_value
        in {
            "pass_inconclusive",
            "inconclusive",
            "quarantine",
        }
        or payload.adjudication is not None
        or payload.review_notes is not None
    )
    deferred_review: AthReview | None = None
    reported_attempt: ScreeningAttempt | None = None
    current_agent: Agent | None = None
    deferred_attempt_lifecycle = False
    deferred_deep_attempt = False
    restore_status = AgentStatus.SCORED
    effective_settings = ScreenerReviewSettings()
    async with session.begin():
        current_agent = await get_agent_by_id(session, agent_id=agent_id)
        if current_agent is None:
            raise AgentNotFoundError(f"no agent with id={agent_id}")
        # Cheap early refusal before any dataset generation. The locked
        # re-check inside the verdict transaction below remains authoritative.
        reported_attempt = _require_claimed_attempt_owner(
            await get_screening_attempt(session, attempt_id=claimed_attempt_id),
            agent_id=agent_id,
            screener_hotkey=screener_hotkey,
            policy_version=payload.policy_version,
        )
        deferred_review = await session.scalar(
            select(AthReview).where(
                AthReview.agent_id == agent_id,
                AthReview.algorithm_provenance["review_kind"].as_string()
                == DEFERRED_REVIEW_KIND,
            )
        )
        review_started_at = (
            deferred_review.reopened_at or deferred_review.opened_at
            if deferred_review is not None
            else None
        )
        deferred_attempt_lifecycle = bool(
            reported_attempt is not None
            and not reported_attempt.build_only
            and review_started_at is not None
            and reported_attempt.started_at >= review_started_at
        )
        deferred_deep_attempt = bool(
            deferred_attempt_lifecycle
            and current_agent is not None
            and current_agent.status == AgentStatus.ATH_PENDING_REVIEW
            and deferred_review is not None
            and deferred_review.status == "pending"
        )
        if deferred_review is not None:
            previous = deferred_review.original_evidence.get("previous_status")
            if previous == AgentStatus.LIVE.value:
                restore_status = AgentStatus.LIVE

    receipt = (
        payload.adjudication.completion_receipt
        if payload.adjudication is not None
        else None
    )
    if receipt is not None:
        if (
            payload.adjudication_digest is None
            or payload.completion_receipt_signature is None
            or reported_attempt is None
            or current_agent is None
            or reported_attempt.agent_id != agent_id
            or reported_attempt.artifact_sha256 is None
            or reported_attempt.artifact_sha256.lower() != current_agent.sha256.lower()
        ):
            raise ScreenerAuthError(
                "completion receipt is not bound to this screening artifact"
            )
        if not completion_receipt_verifies(
            screener_hotkey=screener_hotkey,
            agent_id=agent_id,
            attempt_id=claimed_attempt_id,
            artifact_sha256=reported_attempt.artifact_sha256.lower(),
            adjudication_digest=payload.adjudication_digest,
            receipt=receipt,
            signature=payload.completion_receipt_signature,
        ):
            raise ScreenerAuthError("completion receipt signature did not verify")

    # Every attempt is build-only once source review is retired; the legacy
    # deferred marker only distinguishes the signed execution mode below.
    mechanical_attempt = bool(
        reported_attempt is not None and reported_attempt.build_only
    )
    deferred_mechanical_admission = bool(
        reported_attempt is not None
        and reported_attempt.build_only
        and reported_attempt.reason_code == DEFERRED_MECHANICAL_REASON
    )
    policy_only_rescreen = bool(
        reported_attempt is not None
        and reported_attempt.reason_code == POLICY_ONLY_RESCREEN_REASON
    )
    if (
        reported_attempt is not None
        and payload.deferred_source_review != deferred_mechanical_admission
    ):
        raise AgentNotScreenableError(
            "verdict execution mode does not match the claimed screening attempt"
        )
    # A worker from before the policy-only contract ignores the unknown queue
    # field and performs a normal full screen. Permit that conservative path
    # during a rolling deploy; its passing payload still carries a newly
    # verified image. Never permit the inverse replay (policy_only=true for an
    # attempt Platform did not mark for reuse).
    if payload.policy_only and not policy_only_rescreen:
        raise AgentNotScreenableError(
            "verdict policy-only mode does not match the claimed screening attempt"
        )
    if (
        policy_only_rescreen
        and payload.passed
        and (
            current_agent is None
            or any(
                value is None
                for value in (
                    current_agent.screened_image_sha256,
                    current_agent.screened_image_size_bytes,
                    current_agent.screened_image_id,
                    current_agent.screened_image_ref,
                    current_agent.screened_image_upload_id,
                    current_agent.screened_image_verified_at,
                )
            )
        )
    ):
        raise AgentNotScreenableError(
            "policy-only rescreen requires a retained verified screened image"
        )
    public_reason: str | None
    if deferred_deep_attempt and outcome_value == "pass":
        target = restore_status
        public_reason = None
    elif deferred_deep_attempt and outcome_value in {
        "pass_inconclusive",
        "inconclusive",
        "quarantine",
    }:
        # A completed deep review that cannot clear the artifact remains a
        # reward hold. It is terminal for this attempt: no inconclusive loop.
        target = AgentStatus.ATH_PENDING_REVIEW
        public_reason = "Deferred source review requires operator adjudication"
    elif (
        deferred_deep_attempt and payload.outcome == ScreenResultOutcome.RETRYABLE_INFRA
    ):
        target = AgentStatus.ATH_PENDING_REVIEW
        public_reason = "Deferred source review was interrupted; manual retry required"
    elif (
        deferred_deep_attempt
        and payload.outcome == ScreenResultOutcome.DETERMINISTIC_REJECT
        and payload.reason_code == "health-contract"
    ):
        # The immutable artifact already passed the score-first mechanical
        # admission and completed enough validator runs to qualify for this
        # source-only review. A later container-health miss on a different
        # screener host is useful operator evidence, but cannot honestly undo
        # those retained proofs or turn a pending source review into a miner
        # rejection. Keep the reward hold and park until an operator authorizes
        # another exact attempt.
        target = AgentStatus.ATH_PENDING_REVIEW
        public_reason = (
            "Deferred source review runtime verification was interrupted; "
            "manual retry required"
        )
    elif outcome_value == "pass_inconclusive":
        target = AgentStatus.EVALUATING
        public_reason = (
            MECHANICAL_ADMISSION_PUBLIC_REASON
            if mechanical_attempt
            else "Bounded source review exhausted; admitted for scoring"
        )
    elif (
        payload.outcome == ScreenResultOutcome.INCONCLUSIVE
        and inconclusive_requires_operator_review(payload.reason_code)
        and not (reported_attempt is not None and reported_attempt.build_only)
    ):
        # A reviewer non-verdict: the source review ran and could not decide.
        # It neither passes nor rejects the submission, and retrying the same
        # artifact under the same policy has no reason to conclude otherwise,
        # so hold it as an active screening quarantine. Nothing resolves that
        # row automatically; an operator releases, rejects, or rescreens it.
        # (A build-only attempt, deferred mechanical admission included, ran no
        # source review and cannot hold.)
        target = AgentStatus.QUARANTINED
        public_reason = INCONCLUSIVE_OPERATOR_REVIEW_PUBLIC_REASON
    elif payload.outcome == ScreenResultOutcome.INCONCLUSIVE:
        # An infrastructure fault the worker carried as ``inconclusive`` (a
        # provider or transport failure after an earlier finding, or the
        # signed-runtime preflight). Persist the completed attempt and park it
        # for an exact operator-issued retry.
        target = AgentStatus.SCREENING_FAILED
        public_reason = INCONCLUSIVE_RETRY_PUBLIC_REASON
    elif payload.outcome == ScreenResultOutcome.QUARANTINE:
        # A build-only attempt rebuilds an already-adjudicated submission's
        # prerequisites and runs no source review, so it must not be able to
        # re-quarantine — that would let a screener silently override the
        # operator release / prior pass that made it EVALUATING.
        if (
            reported_attempt is not None
            and reported_attempt.build_only
            and not (deferred_mechanical_admission and payload.deferred_source_review)
        ):
            raise AgentNotScreenableError(
                "a build-only screening attempt cannot quarantine"
            )
        target = AgentStatus.QUARANTINED
        public_reason = "Submission held for anti-cheat review"
    elif payload.outcome == ScreenResultOutcome.RETRYABLE_INFRA:
        # The wire value is retained for worker compatibility. Policy is
        # fail-closed: the terminal attempt parks until an operator authorizes
        # one exact retry through Backroom, except a fleet-owned failure in
        # INFRA_AUTO_RETRY_REASON_CODES, which ``plan_infra_retries`` retries
        # automatically within its backoff, breaker, and age/streak caps.
        target = AgentStatus.SCREENING_FAILED
        public_reason = (
            _public_screening_reason(payload.detail, payload.reason_code)
            if payload.reason_code in INFRA_AUTO_RETRY_REASON_CODES
            else "Screening was interrupted; manual retry required"
        )
    elif payload.outcome == ScreenResultOutcome.DETERMINISTIC_REJECT:
        target = AgentStatus.REJECTED
        public_reason = _public_screening_reason(payload.detail, payload.reason_code)
    else:
        # Legacy workers did not send typed pass/fail outcomes. Preserve their
        # detail-based behavior during rolling upgrades.
        target = (
            AgentStatus.EVALUATING
            if payload.passed
            else _failed_screening_target(payload.detail)
        )
        public_reason = (
            None
            if payload.passed
            else _public_screening_reason(payload.detail, payload.reason_code)
        )

    # 3. Generate the scoring-version dataset (outside the row lock). A new
    #    submission received after an open rollout starts enters that desired
    #    benchmark era immediately; older submissions remain on the active
    #    version unless they separately qualify for the rollout cohort.
    #    The legacy
    #    agent-level columns hold the original/v2 pin, so their presence does not
    #    prove a v3 BenchmarkDataset exists. A policy rescreen after activation
    #    must backfill that missing row from the same immutable seed or the agent
    #    is left evaluating forever with no ticket candidate.
    new_dataset: tuple[int, int, str, str, int | None, str | None] | None = None
    if payload.passed and generator.run_size is not None:
        # Own transaction so the read commits/closes before the write txn below
        # (a bare SELECT autobegins a transaction that would collide with it).
        async with session.begin():
            existing = await get_agent_by_id(session, agent_id=agent_id)
            if existing is None:
                raise AgentNotFoundError(f"no agent with id={agent_id}")
            bench_version = await arrival_bench_version(session, agent=existing)
            versioned_dataset = await session.get(
                BenchmarkDataset, (agent_id, bench_version)
            )
            needs_dataset = versioned_dataset is None
            existing_seed = existing.dataset_seed
            existing_seed_block = existing.dataset_seed_block
            existing_seed_block_hash = existing.dataset_seed_block_hash
        if needs_dataset:
            if existing_seed is None:
                seed, block_number, block_hash = await _derive_dataset_seed(
                    chain, agent_id
                )
            else:
                seed = existing_seed
                block_number = existing_seed_block
                block_hash = existing_seed_block_hash
            dataset_sha256 = await generator.generate(seed, bench_version=bench_version)
            new_dataset = (
                bench_version,
                seed,
                dataset_sha256,
                generator.run_size,
                block_number,
                block_hash,
            )

    # 4. Atomic: apply the verdict + pin the dataset. The row lock serializes
    #    concurrent verdicts so the status guard + transition can't be lost-updated.
    async with (
        _verdict_constraint_guard(
            agent_id=agent_id,
            attempt_id=claimed_attempt_id,
            reason_code=stored_reason_code,
            outcome=outcome_value,
        ),
        session.begin(),
    ):
        agent = await get_agent_by_id(session, agent_id=agent_id, for_update=True)
        if agent is None:
            raise AgentNotFoundError(f"no agent with id={agent_id}")
        prior_review_agent_status = agent.status
        attempt_status = (
            "passed"
            if deferred_attempt_lifecycle
            and outcome_value in {"pass", "pass_inconclusive", "inconclusive"}
            else "expired"
            if payload.outcome == ScreenResultOutcome.INCONCLUSIVE
            and target != AgentStatus.QUARANTINED
            else "quarantined"
            if target == AgentStatus.QUARANTINED or outcome_value == "quarantine"
            else "passed"
            if payload.passed
            else ("rejected" if target == AgentStatus.REJECTED else "failed")
        )
        attempt = _require_claimed_attempt_owner(
            await get_screening_attempt(
                session, attempt_id=claimed_attempt_id, for_update=True
            ),
            agent_id=agent_id,
            screener_hotkey=screener_hotkey,
            policy_version=payload.policy_version,
        )
        binding = (
            payload.review_settings_revision,
            payload.review_settings_instance_id,
            payload.review_settings_scope,
            payload.review_settings_checksum,
        )
        if all(value is not None for value in binding):
            revision = await session.get(
                ScreenerReviewSettingsRevision,
                payload.review_settings_revision,
            )
            if revision is None:
                raise AgentNotScreenableError(
                    "verdict references an unknown reviewer settings revision"
                )
            settings = ScreenerReviewSettings.model_validate(revision.settings)
            allowed_scopes = {"*", payload.review_settings_instance_id}
            if attempt.review_settings_scope == INTEGRITY_DOUBLE_CHECK_SCOPE:
                # Platform pinned this claim to the double-check posture;
                # the exact claimed binding is still compared below.
                allowed_scopes.add(INTEGRITY_DOUBLE_CHECK_SCOPE)
            enrolled_node_id = getattr(request.state, "screener_node_id", None)
            if enrolled_node_id is not None and _is_enrolled_node_heartbeat_instance(
                node_id=enrolled_node_id,
                instance_id=payload.review_settings_instance_id,
            ):
                allowed_scopes.add(enrolled_node_id)
            if (
                revision.scope != payload.review_settings_scope
                or revision.checksum != payload.review_settings_checksum
                or revision.scope not in allowed_scopes
            ):
                raise AgentNotScreenableError(
                    "verdict reviewer settings binding does not match platform state"
                )
        else:
            settings = ScreenerReviewSettings()
        claimed_binding = (
            attempt.review_settings_revision,
            attempt.review_settings_instance_id,
            attempt.review_settings_scope,
            attempt.review_settings_checksum,
        )
        if all(value is not None for value in claimed_binding):
            if binding != claimed_binding:
                raise AgentNotScreenableError(
                    "verdict reviewer settings binding does not match the claim"
                )
            effective_settings = settings
        else:
            # Compatibility for attempts claimed by a worker that predates
            # claim-time settings binding. Once a claim is bound, later
            # global revisions cannot rewrite its execution contract.
            latest_rows = (
                await session.scalars(
                    select(ScreenerReviewSettingsRevision)
                    .where(
                        ScreenerReviewSettingsRevision.scope.in_(
                            ("*", payload.review_settings_instance_id or "")
                        )
                    )
                    .order_by(ScreenerReviewSettingsRevision.revision.desc())
                )
            ).all()
            effective_settings = ScreenerReviewSettings()
            effective = next(
                (
                    row
                    for row in latest_rows
                    if row.scope == payload.review_settings_instance_id
                ),
                next((row for row in latest_rows if row.scope == "*"), None),
            )
            if effective is not None:
                effective_settings = ScreenerReviewSettings.model_validate(
                    effective.settings
                )
                if effective_settings.mode == "inherit":
                    effective = next(
                        (row for row in latest_rows if row.scope == "*"), None
                    )
                    effective_settings = (
                        ScreenerReviewSettings.model_validate(effective.settings)
                        if effective is not None
                        else ScreenerReviewSettings()
                    )
                if (
                    effective is not None
                    and effective_settings.mode == "enforce"
                    and (
                        payload.review_settings_revision != effective.revision
                        or payload.review_settings_checksum != effective.checksum
                        or settings.mode != "enforce"
                    )
                ):
                    raise AgentNotScreenableError(
                        "enforced reviewer verdict is missing the effective "
                        "settings binding"
                    )
        if (
            payload.adjudication is not None
            and payload.adjudication.decision == "reject"
            and effective_settings.adjudicator_mode == "enforce"
            and payload.policy_version < 13
        ):
            # The worker transports a reject as a quarantine because a
            # policy module cannot ban a miner. Platform owns the final
            # authority boundary: execute only after verifying the exact
            # operator posture bound to the claim and signed verdict above.
            target = AgentStatus.REJECTED
            public_reason = payload.adjudication.reason
            attempt_status = "rejected"
        # An inconclusive source review is a failed verification attempt, not
        # evidence against the artifact. Repeated failures stay parked for an
        # operator; they never acquire rejection authority by being counted.
        confirmed_reason = _confirmed_violation_reason(
            payload, artifact_sha256=agent.sha256
        )
        if (
            confirmed_reason is not None
            and not deferred_attempt_lifecycle
            and (agent.status in _SCREENABLE_STATUSES or attempt.status == "rejected")
        ):
            # Policy v13: a breach the independent L3 adjudicator confirmed,
            # with complete causal proof, is the screener's to reject. The
            # worker transports it as a hold; Platform owns the terminal write.
            # A scored or live agent keeps its hold for the ATH court.
            target = AgentStatus.REJECTED
            public_reason = confirmed_reason
            attempt_status = "rejected"
        if attempt.reason_code == "exact-cross-miner-duplicate" and (
            payload.reason_code != attempt.reason_code
        ):
            raise AgentNotScreenableError(
                "verdict does not match the platform precheck disposition"
            )
        deadline = attempt.deadline
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        if attempt.status == attempt_status and (
            agent.status == target
            or (
                attempt_status == "passed"
                and agent.status in (AgentStatus.SCORED, AgentStatus.LIVE)
            )
        ):
            # Idempotent re-report: nothing transitions, but a retry may
            # carry review payloads that an earlier report (or an older
            # platform build) did not persist. Backfill them before
            # returning or they would be unrecoverable for this attempt.
            if records_review_evidence:
                await _backfill_quarantine_payloads(
                    session, attempt_id=attempt.attempt_id, payload=payload
                )
            _backfill_private_failure_feedback(
                attempt,
                payload=payload,
                provider=getattr(request.state, "screener_provider", "gcp"),
            )
            result_status = agent.status
            return ScreenResultResponse(
                agent_id=agent_id, status=result_status, accepted=True
            )
        if attempt.status != "running" or datetime.now(UTC) > deadline:
            raise AgentNotScreenableError(
                "screening attempt is expired or already completed"
            )
        deferred_review_active_now = False
        if deferred_attempt_lifecycle:
            deferred_review = await session.scalar(
                select(AthReview)
                .where(
                    AthReview.agent_id == agent_id,
                    AthReview.algorithm_provenance["review_kind"].as_string()
                    == DEFERRED_REVIEW_KIND,
                )
                .with_for_update()
            )
            deferred_review_active_now = bool(
                deferred_review is not None
                and deferred_review.status == "pending"
                and agent.status == AgentStatus.ATH_PENDING_REVIEW
            )
        late_deferred_result = (
            deferred_attempt_lifecycle and not deferred_review_active_now
        )
        scored_policy_release = await session.scalar(
            select(ScoredPolicyRescreenRelease)
            .where(ScoredPolicyRescreenRelease.attempt_id == attempt.attempt_id)
            .with_for_update()
        )
        if requires_isolated_canary_authorization:
            activation = (
                await session.get(
                    ScreenerPolicyActivation,
                    scored_policy_release.activation_revision,
                )
                if scored_policy_release is not None
                else None
            )
            if (
                scored_policy_release is None
                or scored_policy_release.state != "running"
                or scored_policy_release.target_policy_version != payload.policy_version
                or activation is None
                or not activation.canary_only
            ):
                raise AgentNotScreenableError(
                    f"passing verdict requires screening policy {required_policy}"
                )
        rescreening = (
            agent.status
            in (
                AgentStatus.EVALUATING,
                AgentStatus.SCREENING_FAILED,
                AgentStatus.REJECTED,
            )
            and agent.screening_policy_version < required_policy
        )
        # A due activation that opted scored/live rows in: the agent is being
        # rescreened in place while it stays on the ledger (mirrors the
        # rolling-rollout rescreen below).
        stale_scored_rescreen = (
            required_policy > screener_policy.floor_policy_version
            and screener_policy.rescreen_scored
            and agent.status in (AgentStatus.SCORED, AgentStatus.LIVE)
            and agent.screening_policy_version < required_policy
        )
        released_scored_rescreen = scored_policy_release is not None
        # A released policy canary retains its V10 score until L4 has produced
        # a final clear (a passing result) or reject.  Infrastructure and
        # review-inconclusive outcomes are evidence, not authority to wipe a
        # miner's existing board position; they pause the one-row rollout for
        # an explicit operator retry.
        retain_scored_policy_rescreen = (
            scored_policy_release is not None and target != AgentStatus.REJECTED
        )
        rolling_rescreen = bool(
            await session.scalar(
                select(
                    exists().where(
                        BenchmarkRolloutMember.agent_id == agent.agent_id,
                        BenchmarkRolloutMember.rollout_id
                        == BenchmarkRollout.rollout_id,
                        BenchmarkRollout.status.in_(
                            ("collecting", "blocked_ineligible")
                        ),
                    )
                )
            )
        ) and agent.status in (AgentStatus.SCORED, AgentStatus.LIVE)
        if (
            payload.outcome == ScreenResultOutcome.INCONCLUSIVE
            and target == AgentStatus.QUARANTINED
            and retain_scored_policy_rescreen
        ):
            # A released scored policy canary keeps its board position until
            # L4 clears or rejects it, so a reviewer non-verdict here cannot
            # move the agent into the quarantine court (whose resolvers need
            # a ``quarantined`` agent). Keep the one-row rollout's existing
            # contract: record the evidence and pause for an operator retry.
            target = AgentStatus.SCREENING_FAILED
            public_reason = INCONCLUSIVE_RETRY_PUBLIC_REASON
            attempt_status = "expired"
        if late_deferred_result:
            # An operator resolution is authoritative. A screener response that
            # was already in flight may finish after clear/reject; retain its
            # signed attempt evidence below, but never resurrect the hold or
            # overwrite the operator-selected status/reason.
            pass
        elif deferred_deep_attempt:
            agent.status = target
        elif (
            rolling_rescreen or stale_scored_rescreen or released_scored_rescreen
        ) and (payload.passed or retain_scored_policy_rescreen):
            pass
        elif (
            rolling_rescreen
            or stale_scored_rescreen
            or released_scored_rescreen
            or agent.status in (_SCREENABLE_STATUSES)
            or rescreening
        ):
            agent.status = target
        elif agent.status == target:
            pass  # idempotent re-report of the same verdict
        else:
            raise AgentNotScreenableError(
                f"agent {agent_id} is {agent.status}, cannot apply verdict "
                f"passed={payload.passed} (target {target})"
            )
        if (
            payload.outcome == ScreenResultOutcome.RETRYABLE_INFRA
            and payload.reason_code in INFRA_AUTO_RETRY_REASON_CODES
            and (
                agent.status != AgentStatus.SCREENING_FAILED
                or not await infra_retry_agent_admitted(session, agent_id)
            )
        ):
            # Only a parked, admitted submission is picked up by the automatic
            # retry. A retained scored/evaluating row, a held deferred review, or
            # an agent withdrawn from the queue or the active era (the claim's
            # ``prerequisite_admitted`` guard) still needs the operator, so it
            # must not be promised one.
            public_reason = "Screening was interrupted; manual retry required"
        if not late_deferred_result:
            agent.screening_reason = public_reason
            agent.screening_reason_code = (
                stored_reason_code
                if outcome_value in {"pass_inconclusive", "inconclusive", "quarantine"}
                else None
                if payload.passed
                else stored_reason_code
            )
        if late_deferred_result:
            pass
        elif payload.reason_code == "exact-cross-miner-duplicate":
            if attempt.duplicate_of is None:
                raise AgentNotScreenableError(
                    "exact duplicate verdict requires a platform precheck"
                )
            agent.duplicate_of = attempt.duplicate_of
        elif payload.passed:
            agent.duplicate_of = None
        # Persist the policy that produced either terminal verdict. Any later
        # screening run requires an explicit operator authorization or a due
        # scheduled activation's cohort-wide rescreen; infrastructure failures
        # remain retryable under the same policy.
        if (
            not late_deferred_result
            and (not retain_scored_policy_rescreen or payload.passed)
            and (payload.policy_version == required_policy or released_scored_rescreen)
        ):
            agent.screening_policy_version = payload.policy_version
        if payload.passed and not late_deferred_result and not payload.policy_only:
            prior_image_sha256 = agent.screened_image_sha256
            if (
                prior_image_sha256
                and payload.image_sha256
                and prior_image_sha256 != payload.image_sha256
            ):
                await record_moderation_audit_if_enabled(
                    session,
                    action_type=ACTION_ARTIFACT_SUPERSESSION,
                    agent_id=agent.agent_id,
                    miner_hotkey=agent.miner_hotkey,
                    artifact_sha256=agent.sha256,
                    screened_image_sha256=payload.image_sha256,
                    previous_status=str(agent.status),
                    resulting_status=str(agent.status),
                    recorded_at=datetime.now(UTC),
                    related_action_id=None,
                )
            agent.screened_image_sha256 = payload.image_sha256
            agent.screened_image_size_bytes = payload.image_size_bytes
            agent.screened_image_id = payload.image_id
            agent.screened_image_ref = payload.image_ref
            agent.screened_image_upload_id = image_upload_id
            agent.screened_image_verified_at = (
                verified_upload.verified_at if verified_upload is not None else None
            )
        if (
            deferred_deep_attempt
            and deferred_review_active_now
            and outcome_value == "pass"
        ):
            assert deferred_review is not None
            cleared_at = datetime.now(UTC)
            deferred_review.status = "resolved"
            deferred_review.resolved_at = cleared_at
            deferred_review.resolved_by = "platform:deferred-source-review"
            deferred_review.resolution = "clear"
            deferred_review.resolution_reason = (
                "Deferred source review completed without a decisive finding"
            )
            agent.review_reason = None
            agent.duplicate_of = None
            session.add(
                AthReviewAction(
                    action_id=uuid4(),
                    review_id=deferred_review.review_id,
                    action="clear",
                    reason=deferred_review.resolution_reason,
                    actor=deferred_review.resolved_by,
                    evidence={
                        "sha256": agent.sha256,
                        "score_count": int(
                            deferred_review.original_evidence.get("score_count", 0)
                        ),
                        "previous_status": deferred_review.original_evidence.get(
                            "previous_status", AgentStatus.SCORED.value
                        ),
                    },
                    created_at=cleared_at,
                )
            )
        attempt.status = attempt_status
        attempt.finished_at = datetime.now(UTC)
        attempt.public_reason = public_reason
        if attempt.reason_code != DEFERRED_MECHANICAL_REASON and (
            attempt.reason_code != POLICY_ONLY_RESCREEN_REASON or not payload.passed
        ):
            # ``policy-only-rescreen`` identifies a *running* canary's
            # execution mode. Once it fails, retain the signed worker
            # cause instead, so the miner's owner-only feedback and the
            # operator retry record say why it stopped. Successful
            # canaries keep the marker as their compact audit label.
            attempt.reason_code = stored_reason_code
        attempt.review_settings_revision = payload.review_settings_revision
        attempt.review_settings_instance_id = payload.review_settings_instance_id
        attempt.review_settings_scope = payload.review_settings_scope
        attempt.review_settings_checksum = payload.review_settings_checksum
        _backfill_private_failure_feedback(
            attempt,
            payload=payload,
            provider=getattr(request.state, "screener_provider", "gcp"),
        )
        await _queue_fanout_shadow_review(
            session,
            agent=agent,
            attempt=attempt,
            payload=payload,
            settings=effective_settings,
        )
        if scored_policy_release is not None:
            scored_policy_release.state = (
                "terminal"
                if target == AgentStatus.REJECTED or payload.passed
                else "paused"
            )
        if target == AgentStatus.QUARANTINED or records_review_evidence:
            if (
                target == AgentStatus.QUARANTINED
                and payload.outcome != ScreenResultOutcome.INCONCLUSIVE
                and (payload.manifest_digest is None or payload.reason_code is None)
            ):
                # An inconclusive hold may arrive without a review binding
                # (no audit); it falls back to the inconclusive sentinels
                # below instead of being refused.
                raise AgentNotScreenableError(
                    "quarantine result is missing bounded evidence"
                )
            # The review payloads were digest/bounds-validated at parse time
            # (the finding must hash to the signed finding_digest).
            evidence_json, finding_json = _quarantine_payload_json(payload)
            existing_quarantine = await session.scalar(
                select(ScreeningQuarantine).where(
                    ScreeningQuarantine.attempt_id == attempt.attempt_id
                )
            )
            if existing_quarantine is None:
                evidence_deferred = target != AgentStatus.QUARANTINED or (
                    deferred_attempt_lifecycle
                )
                confirmed_violation = (
                    target == AgentStatus.REJECTED
                    and stored_reason_code == SOURCE_REVIEW_CONFIRMED_VIOLATION
                )
                resolved_at = datetime.now(UTC) if evidence_deferred else None
                session.add(
                    ScreeningQuarantine(
                        quarantine_id=uuid4(),
                        agent_id=agent_id,
                        attempt_id=attempt.attempt_id,
                        screener_hotkey=screener_hotkey,
                        policy_version=payload.policy_version,
                        manifest_digest=payload.manifest_digest
                        or hashlib.sha256(
                            b"ditto:deferred-source-review:inconclusive:v1"
                        ).hexdigest(),
                        finding_digest=payload.finding_digest,
                        review_audit_digest=payload.review_audit_digest,
                        review_audit=(
                            payload.review_audit.model_dump(mode="json")
                            if payload.review_audit is not None
                            else None
                        ),
                        review_notes_digest=payload.review_notes_digest,
                        review_notes=(
                            [
                                note.model_dump(mode="json")
                                for note in payload.review_notes
                            ]
                            if payload.review_notes is not None
                            else None
                        ),
                        reason_code=stored_reason_code or INCONCLUSIVE_REASON_CODE,
                        evidence=evidence_json,
                        finding=finding_json,
                        court_diagnostic=_court_diagnostic_json(payload),
                        court_completion_receipt=_court_completion_receipt_json(
                            payload
                        ),
                        status="resolved" if evidence_deferred else "active",
                        resolved_at=resolved_at,
                        resolved_by=(
                            "platform:v13-confirmed-violation"
                            if confirmed_violation
                            else "platform:deferred-source-review"
                            if evidence_deferred
                            else None
                        ),
                        resolution=(
                            "reject"
                            if confirmed_violation
                            else "rescreen"
                            if evidence_deferred
                            else None
                        ),
                        resolution_reason=(
                            public_reason
                            if confirmed_violation
                            else payload.adjudication.reason
                            if payload.adjudication is not None
                            else (
                                "Late deep-review evidence retained after operator "
                                "action"
                            )
                            if late_deferred_result
                            else "Evidence retained on the score-qualified ATH review"
                            if deferred_attempt_lifecycle
                            else MECHANICAL_ADMISSION_PUBLIC_REASON
                            if mechanical_attempt
                            else (
                                "Source-review evidence retained on an admitted "
                                "submission"
                            )
                            if payload.review_notes is not None
                            and outcome_value == "pass"
                            else (
                                "Screening did not complete; manual review or retry "
                                "required"
                            )
                            if target == AgentStatus.SCREENING_FAILED
                            else "Bounded source review exhausted; admitted for scoring"
                        )
                        if evidence_deferred
                        else None,
                    )
                )
            else:
                await _backfill_quarantine_payloads(
                    session, attempt_id=attempt.attempt_id, payload=payload
                )
            if (
                deferred_review is not None
                and deferred_deep_attempt
                and deferred_review_active_now
            ):
                deferred_snapshot = deferred_review.original_evidence.get(
                    "deferred_review", {}
                )
                deferred_review.original_evidence = {
                    **deferred_review.original_evidence,
                    "deferred_review": {
                        **(
                            deferred_snapshot
                            if isinstance(deferred_snapshot, dict)
                            else {}
                        ),
                        "screening_reason_code": stored_reason_code,
                        "review_audit_digest": payload.review_audit_digest,
                        "review_audit": (
                            payload.review_audit.model_dump(mode="json")
                            if payload.review_audit is not None
                            else None
                        ),
                        "review_notes_digest": payload.review_notes_digest,
                        "review_notes": (
                            [
                                note.model_dump(mode="json")
                                for note in payload.review_notes
                            ]
                            if payload.review_notes is not None
                            else None
                        ),
                    },
                    "deep_review_result": {
                        "attempt_id": str(attempt.attempt_id),
                        "outcome": outcome_value,
                        "reason_code": stored_reason_code,
                        "manifest_digest": payload.manifest_digest,
                        "finding_digest": payload.finding_digest,
                        "review_audit_digest": payload.review_audit_digest,
                        "review_audit": (
                            payload.review_audit.model_dump(mode="json")
                            if payload.review_audit is not None
                            else None
                        ),
                        "review_notes_digest": payload.review_notes_digest,
                        "review_notes": (
                            [
                                note.model_dump(mode="json")
                                for note in payload.review_notes
                            ]
                            if payload.review_notes is not None
                            else None
                        ),
                    },
                }
        # Pin the generated version row once. Locking the agent serializes two
        # verdicts; the second lookup prevents a duplicate insert if another
        # path backfilled the row while generation was in flight.
        if (
            new_dataset is not None
            and not late_deferred_result
            and agent.status
            in (
                AgentStatus.EVALUATING,
                AgentStatus.SCORED,
                AgentStatus.LIVE,
            )
        ):
            (
                bench_version,
                seed,
                dataset_sha256,
                dataset_run_size,
                seed_block,
                seed_block_hash,
            ) = new_dataset
            existing_versioned = await session.get(
                BenchmarkDataset, (agent.agent_id, bench_version)
            )
            if existing_versioned is None:
                session.add(
                    BenchmarkDataset(
                        agent_id=agent.agent_id,
                        bench_version=bench_version,
                        seed=seed,
                        sha256=dataset_sha256,
                        run_size=dataset_run_size,
                        seed_block=seed_block,
                        seed_block_hash=seed_block_hash,
                    )
                )
            # First-time submissions still mirror their initial pin into the
            # compatibility columns. Never overwrite an older/v2 pin during a
            # v3 backfill.
            if agent.dataset_seed is None:
                agent.dataset_seed = seed
                agent.dataset_sha256 = dataset_sha256
                agent.dataset_run_size = dataset_run_size
                agent.dataset_seed_block = seed_block
                agent.dataset_seed_block_hash = seed_block_hash
        if attempt is not None and _appends_automated_review_event(
            records_review_evidence=records_review_evidence,
            deferred_deep_hold=(
                deferred_deep_attempt and agent.status == AgentStatus.ATH_PENDING_REVIEW
            ),
            outcome_value=outcome_value,
            build_only=attempt.build_only,
        ):
            review_quarantine = await session.scalar(
                select(ScreeningQuarantine).where(
                    ScreeningQuarantine.attempt_id == attempt.attempt_id
                )
            )
            await append_automated_review_event(
                session,
                agent=agent,
                attempt=attempt,
                quarantine=review_quarantine,
                payload=payload,
                prior_agent_status=prior_review_agent_status,
                next_agent_status=agent.status,
                effective_decision=(
                    "no_change"
                    if late_deferred_result
                    else "reject"
                    if agent.status == AgentStatus.REJECTED
                    else "hold"
                    if agent.status
                    in {
                        AgentStatus.QUARANTINED,
                        AgentStatus.ATH_PENDING_REVIEW,
                        AgentStatus.SCREENING_FAILED,
                    }
                    else "provisional_admission"
                    if outcome_value == "pass_inconclusive"
                    else "pass"
                ),
                reason_code=stored_reason_code,
                reason=public_reason,
            )
        # Failed and inconclusive reviews consume their one dispatch. Only
        # Backroom's guarded manual retry may mint a latest-attempt override.
        result_status = agent.status

    try:
        await refresh_rolling_qualification(
            session, generator=generator, now=datetime.now(UTC)
        )
    except Exception:
        # The signed verdict and image binding are already committed. A dataset
        # renderer outage must not make the screener retry an accepted verdict.
        logger.exception("rolling benchmark qualification refresh failed")

    logger.info(
        "screen verdict agent_id=%s screener=%s passed=%s status=%s dataset=%s "
        "reason=%r",
        agent_id,
        payload.screener_hotkey,
        payload.passed,
        result_status,
        "pinned" if new_dataset is not None else "none",
        agent.screening_reason,
    )
    return ScreenResultResponse(agent_id=agent_id, status=result_status, accepted=True)
