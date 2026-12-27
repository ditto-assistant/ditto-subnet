"""Async client for the platform's ``/validator/*`` HTTP API.

The worker is HTTP-decoupled from the platform: it pulls work and writes scores
over the same public contract any external validator would use, authenticating
with the ``X-Validator-Hotkey`` header and (on score submit) an sr25519
signature. It never touches the platform DB directly.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import logging
import math
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4

import httpx
from pydantic import ValidationError

from ditto.api_models.cathedral_eval import (
    CATHEDRAL_ATTESTATIONS_MAX_PAGE,
    CathedralAttestationPage,
    CathedralVerdictReport,
)
from ditto.api_models.coding import (
    CodingAuthoringEvidence,
    CodingAuthoringLeaseRequest,
    CodingAuthoringLeaseResponse,
    CodingCapabilityCertificationReceipt,
    CodingGradingLeaseRequest,
    CodingGradingLeaseResponse,
    CodingRunEvidence,
    CodingRunManifest,
    CodingTaskEvidence,
    SubmitCodingAuthoringFreezeRequest,
    SubmitCodingAuthoringFreezeResponse,
    SubmitCodingCertificationRequest,
    SubmitCodingCertificationResponse,
    SubmitCodingShadowResultRequest,
    SubmitCodingShadowResultResponse,
    canonical_digest,
    coding_authoring_evidence_digest,
    run_evidence_digest,
)
from ditto.api_models.coding_certification_leases import (
    CodingCertificationHarnessLaunchRequest,
    CodingCertificationHarnessLaunchResponse,
    CodingCertificationLeaseAbortRequest,
    CodingCertificationLeaseClaimRequest,
    CodingCertificationLeaseIssueRequest,
    CodingCertificationLeaseResponse,
    CodingCertificationLeaseStatus,
)
from ditto.api_models.coding_claims import (
    CodingClaimActionRequest,
    CodingClaimNextRequest,
    CodingClaimResponse,
)
from ditto.api_models.coding_harness import (
    CodingHarnessLaunchRequest,
    CodingHarnessLaunchResponse,
)
from ditto.api_models.coding_inference_grants import (
    CodingCertificationInferenceExchangeResponse,
    CodingCertificationInferenceGrantOffer,
    CodingCertificationInferenceGrantRequest,
    CodingCertificationInferenceRevokeResponse,
    CodingInferenceExchangeRequest,
    CodingInferenceExchangeResponse,
    CodingInferenceGrantOffer,
    CodingInferenceGrantRequest,
    CodingInferenceRevokeRequest,
    CodingInferenceRevokeResponse,
)
from ditto.api_models.generator_ledger import GeneratorLedgerResponse
from ditto.api_models.generator_round_validator import (
    DuelingSeasonCommitmentJobRequest,
    DuelingSeasonCommitmentJobResponse,
    DuelingSeasonCommitmentReportRequest,
    DuelingSeasonCommitmentReportResponse,
    GeneratorRoundCaseResult,
    GeneratorRoundCommitmentJobRequest,
    GeneratorRoundCommitmentJobResponse,
    GeneratorRoundCommitmentOutcome,
    GeneratorRoundCommitmentReportRequest,
    GeneratorRoundCommitmentReportResponse,
    GeneratorRoundFailReason,
    GeneratorRoundFailRequest,
    GeneratorRoundFailResponse,
    GeneratorRoundJobRequest,
    GeneratorRoundJobResponse,
    GeneratorRoundScoreRequest,
    GeneratorRoundScoreResponse,
)
from ditto.api_models.inference import (
    InferenceExchangeRequest,
    InferenceExchangeResponse,
)
from ditto.api_models.model_context_ledger import ModelContextLedgerResponse
from ditto.api_models.model_training_ledger import ModelTrainingLedgerResponse
from ditto.api_models.private_dataset import PrivateDatasetRequest
from ditto.api_models.receipt_diagnostics import (
    ReceiptDiagnosticObservation,
    ReceiptDiagnosticReport,
    SubmitReceiptDiagnostics,
    diagnostic_signing_message,
)
from ditto.api_models.router_ledger import RouterLedgerResponse
from ditto.api_models.validator import (
    ArtifactResponse,
    FailJobReason,
    FailJobRequest,
    FailJobResponse,
    HarnessMemoryTelemetry,
    JobRequest,
    JobResponse,
    LedgerResponse,
    ScoreReport,
    SubmitScoreRequest,
    SubmitScoreResponse,
    Top5ConfirmationJobRequest,
    ValidatorHeartbeatRequest,
    ValidatorHeartbeatResponse,
)
from ditto.api_models.validator_confirmation import (
    V9ConfirmationClaimRequest,
    V9ConfirmationCompletionReport,
    V9ConfirmationFailRequest,
    V9ConfirmationFailResponse,
    V9ConfirmationJobResponse,
    V9ConfirmationPreparedReport,
    V9ConfirmationPrepareRequest,
    V9ConfirmationScorerResult,
    V9ConfirmationSubmitRequest,
    V9ConfirmationSubmitResponse,
)
from ditto.api_models.weight_receipt import (
    FinalizedWeightReceipt,
    SubmitWeightReceiptRequest,
    SubmitWeightReceiptResponse,
    weight_receipt_digest,
    weight_receipt_signing_message,
)
from ditto.validator.coding_publication import (
    PreparedCodingPublication,
    PublicationAuthority,
)
from ditto.validator.errors import (
    PlatformError,
    PlatformHeartbeatRequiredError,
    PlatformInfrastructureError,
    PlatformRetryLaterError,
    PlatformTransientError,
    WeightReceiptConflictError,
)
from ditto.validator.signing import (
    ledger_payout_receipt_coverage,
    payout_receipts_required,
    sign_artifact_request,
    sign_coding_authoring_freeze,
    sign_coding_authoring_lease,
    sign_coding_certification_harness_launch,
    sign_coding_certification_inference_grant,
    sign_coding_certification_lease_abort,
    sign_coding_certification_lease_claim,
    sign_coding_certification_lease_issue,
    sign_coding_claim_action,
    sign_coding_claim_next,
    sign_coding_grading_lease,
    sign_coding_harness_launch,
    sign_coding_inference_exchange,
    sign_coding_inference_grant,
    sign_coding_inference_revoke,
    sign_coding_shadow_result,
    sign_inference_exchange,
    sign_job_fail_request,
    sign_job_request,
    sign_ledger_request,
    sign_top5_confirmation_job_request,
    sign_top5_confirmation_score,
    sign_transcript_request,
    sign_v9_confirmation_artifact_request,
    sign_v9_confirmation_claim,
    sign_v9_confirmation_fail,
    sign_v9_confirmation_prepare,
    v9_confirmation_prepare_wire_sha256,
    verify_ledger_entry,
)
from ditto_screening_protocol.bench_v9 import supports_confirmation

if TYPE_CHECKING:
    from ditto.validator.config import ValidatorConfig

logger = logging.getLogger(__name__)

_PREFIX = "/api/v1/validator"
# The scoring ledger lives under a sibling prefix, not /validator.
_SCORING_PREFIX = "/api/v1/scoring"
# A finished run's signed score is replayed verbatim: Platform accepts an exact
# retry of an already-consumed ticket and still refuses anything after the lease
# deadline. Back off long enough to ride out a Platform rollout's 502 window.
_SCORE_SUBMIT_RETRY_DELAYS = (2.0, 8.0, 20.0, 45.0, 90.0)
_SCORE_SUBMIT_DEADLINE_MARGIN = timedelta(seconds=30)
# An artifact fetch is a read with a fresh signed nonce per attempt, so it is
# safe to repeat. A Platform deploy refuses connections for ~6s (SN-426); these
# delays outlast that before the ticket is handed back as infrastructure.
_ARTIFACT_FETCH_RETRY_DELAYS = (1.0, 3.0, 8.0)
# A job claim Platform answers with 503 + delta-seconds ``Retry-After`` (e.g. a
# bench v16+ dueling slice still being prepared) is retried by the same slot.
# Bound the wait so a misconfigured or hostile header cannot park a slot, and
# floor it so ``Retry-After: 0`` cannot turn the retry into a hot loop.
JOB_RETRY_AFTER_MIN_SECONDS = 1.0
JOB_RETRY_AFTER_MAX_SECONDS = 120.0
# Exchange is idempotent for one signed nonce. Keep fast recovery for ordinary
# blips, but survive a full relay handover window without throwing away a
# benchmark ticket. This does not spend inference budget: no model request can
# begin until the exchange succeeds.
_INFERENCE_BUDGET_EVIDENCE_HEADERS = {
    "request_budget": "X-Ditto-Request-Budget",
    "token_budget": "X-Ditto-Token-Budget",
    "embedding_request_budget": "X-Ditto-Embedding-Request-Budget",
    "embedding_token_budget": "X-Ditto-Embedding-Token-Budget",
    "max_output_tokens": "X-Ditto-Max-Output-Tokens",
}
_INFERENCE_BUDGET_EVIDENCE_FIELDS = tuple(_INFERENCE_BUDGET_EVIDENCE_HEADERS)
_COST_CEILING_HEADER = "X-Ditto-Cost-Ceiling-Microusd"
_COST_CEILING_MODE_HEADER = "X-Ditto-Cost-Ceiling-Mode"
_COST_CEILING_MODES = frozenset({"off", "shadow", "enforce"})
# The broker decodes the ceiling as a uint64; anything larger cannot arm it.
_COST_CEILING_MAX = (1 << 64) - 1
_CODING_AUTHORING_LEASE_MAX_BYTES = 2 << 20
_CODING_AUTHORING_FREEZE_MAX_BYTES = 64 << 10
_CODING_GRADING_LEASE_MAX_BYTES = 2 << 20
_CODING_SHADOW_RESULT_MAX_BYTES = 64 << 10
_CODING_INFERENCE_GRANT_MAX_BYTES = 64 << 10
_CODING_HARNESS_LAUNCH_MAX_BYTES = 64 << 10
_CODING_CLAIM_MAX_BYTES = 64 << 10
_CODING_CERTIFICATION_LEASE_MAX_BYTES = 64 << 10


def _coding_certification_grant_authority(value: object) -> tuple[object, ...]:
    fields = (
        "coding_contract_version",
        "weight_eligible",
        "grant_id",
        "lease_id",
        "case_id",
        "profile_capability_id",
        "inference_grant_sha256",
        "model",
        "provider_api",
        "provider_route",
        "receipt_provider",
        "provider_route_profile",
        "provider_account_guardrail",
        "provider_pipeline_policy",
        "provider_cache_policy",
        "reasoning_effort",
        "request_budget",
        "prompt_token_budget",
        "completion_token_budget",
        "cost_budget_usd_micros",
        "expires_at",
    )
    return tuple(getattr(value, field) for field in fields)


def _coding_grant_authority(value: object) -> tuple[object, ...]:
    fields = (
        "coding_contract_version",
        "weight_eligible",
        "grant_id",
        "ticket_id",
        "run_row_id",
        "case_id",
        "profile_capability_id",
        "inference_grant_sha256",
        "model",
        "provider_api",
        "provider_route",
        "receipt_provider",
        "provider_route_profile",
        "provider_account_guardrail",
        "provider_pipeline_policy",
        "provider_cache_policy",
        "reasoning_effort",
        "request_budget",
        "prompt_token_budget",
        "completion_token_budget",
        "cost_budget_usd_micros",
        "expires_at",
    )
    return tuple(getattr(value, field) for field in fields)


def _json_budget_evidence(exchange: InferenceExchangeResponse) -> dict[str, int] | None:
    """Return complete JSON budget evidence, or None when the body omitted it.

    Partial JSON is a broken new-Platform response, not a mixed-rollout gap.
    """
    values = {
        field: getattr(exchange, field) for field in _INFERENCE_BUDGET_EVIDENCE_FIELDS
    }
    present = [value is not None for value in values.values()]
    if not any(present):
        return None
    if not all(present):
        raise PlatformInfrastructureError(
            "inference exchange returned incomplete budget evidence"
        )
    evidence = {
        field: int(value) for field, value in values.items() if value is not None
    }
    if any(value < 1 for value in evidence.values()):
        raise PlatformInfrastructureError(
            "inference exchange returned invalid budget evidence"
        )
    return evidence


def _inference_budget_evidence(response: httpx.Response) -> dict[str, int]:
    """Read all-or-nothing trusted budget evidence from exchange headers."""
    raw = {
        field: response.headers.get(header)
        for field, header in _INFERENCE_BUDGET_EVIDENCE_HEADERS.items()
    }
    if all(value is None for value in raw.values()):
        return {}
    if any(value is None for value in raw.values()):
        raise PlatformInfrastructureError(
            "inference exchange returned incomplete budget evidence"
        )
    try:
        evidence = {field: int(value) for field, value in raw.items() if value}
    except ValueError as error:
        raise PlatformInfrastructureError(
            "inference exchange returned invalid budget evidence"
        ) from error
    if len(evidence) != len(raw) or any(value < 1 for value in evidence.values()):
        raise PlatformInfrastructureError(
            "inference exchange returned invalid budget evidence"
        )
    return evidence


def _cost_ceiling_evidence(response: httpx.Response) -> dict[str, object]:
    """Read the cost ceiling from exchange headers when the body omitted it.

    Both headers or neither. Unlike the request/token budgets, a missing or
    malformed ceiling is not a broken exchange: without it the broker simply
    never confirms a 4110 as the agent's, which is the safe default.
    """
    raw_ceiling = response.headers.get(_COST_CEILING_HEADER)
    mode = response.headers.get(_COST_CEILING_MODE_HEADER)
    if raw_ceiling is None or mode not in _COST_CEILING_MODES:
        return {}
    # Plain ASCII digits only, as strict as a JSON integer in the body: int()
    # alone would also take " +1000 ", "1_000" and non-ASCII digits.
    if not (raw_ceiling.isascii() and raw_ceiling.isdigit()):
        return {}
    ceiling = int(raw_ceiling)
    if not _usable_cost_ceiling(ceiling):
        return {}
    return {"cost_ceiling_microusd": ceiling, "cost_ceiling_mode": mode}


def _usable_cost_ceiling(value: object) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 1 <= value <= _COST_CEILING_MAX
    )


def _without_unusable_cost_ceiling(raw: object) -> object:
    """Drop a malformed body ceiling field before the exchange is validated.

    A bad ceiling or mode must not fail the whole exchange: the pair is then
    healed from the headers or dropped, as for a body that omitted it.
    """
    if not isinstance(raw, dict):
        return raw
    cleaned = dict(raw)
    ceiling = cleaned.get("cost_ceiling_microusd")
    if ceiling is not None and not _usable_cost_ceiling(ceiling):
        del cleaned["cost_ceiling_microusd"]
    mode = cleaned.get("cost_ceiling_mode")
    # A JSON array or object is unhashable, so check the type first.
    if mode is not None and (
        not isinstance(mode, str) or mode not in _COST_CEILING_MODES
    ):
        del cleaned["cost_ceiling_mode"]
    return cleaned


# Platform names the gate behind each lease-lane 204 in this header. Set in
# the awaiting task's own context, so concurrent slots never read each other's.
JOB_DECLINE_REASON_HEADER = "X-Ditto-Decline-Reason"
_JOB_DECLINE_REASON: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "validator_job_decline_reason", default=None
)
_DECLINE_REASON_PATTERN = re.compile(r"[a-z0-9_]{1,64}")


def last_job_decline_reason() -> str | None:
    """Why this task's most recent ``request_job`` 204 was declined, if known.

    ``None`` when the last call was not a 204, or Platform predates the header.
    """
    return _JOB_DECLINE_REASON.get()


def _decline_reason(resp: httpx.Response) -> str | None:
    raw = resp.headers.get(JOB_DECLINE_REASON_HEADER, "").strip()
    return raw if _DECLINE_REASON_PATTERN.fullmatch(raw) else None


def _raw_job_retry_after_seconds(response: httpx.Response) -> float | None:
    """Parse a 503's unclamped delta-seconds ``Retry-After``, or ``None``."""
    raw = response.headers.get("Retry-After", "").strip()
    if not raw:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def _clamp_job_retry_after_seconds(seconds: float) -> float:
    return min(max(seconds, JOB_RETRY_AFTER_MIN_SECONDS), JOB_RETRY_AFTER_MAX_SECONDS)


def _job_retry_after_seconds(response: httpx.Response) -> float | None:
    """A 503's delta-seconds ``Retry-After``, clamped; ``None`` if unusable.

    HTTP-date values and anything non-numeric, negative, or non-finite are
    ignored so the caller keeps treating the refusal as a plain failure.
    """
    seconds = _raw_job_retry_after_seconds(response)
    if seconds is None:
        return None
    return _clamp_job_retry_after_seconds(seconds)


def _is_transient_platform_status(status_code: int) -> bool:
    """Request timeout, rate limit, or server error: retry later, blame nobody."""
    return status_code in (408, 429) or status_code >= 500


def _weight_receipt_conflict_code(response: httpx.Response) -> str:
    """Platform's bounded ``<code>: ...`` 409 category; never echo the rest."""
    try:
        message = response.json()["message"]
    except (ValueError, KeyError, TypeError):
        return "unknown"
    code = message.partition(":")[0] if isinstance(message, str) else ""
    return code if re.fullmatch(r"[a-z_]{1,32}", code) else "unknown"


class PlatformClient:
    """HTTP client for one platform base URL."""

    def __init__(
        self, config: ValidatorConfig, client: httpx.AsyncClient, keypair: Any
    ) -> None:
        self._config = config
        self._client = client
        self._keypair = keypair
        self._base = config.platform_api_url.rstrip("/")
        self._inference_base = (
            getattr(config, "platform_inference_base_url", "")
            or config.platform_api_url
        ).rstrip("/")
        self._headers = {"X-Validator-Hotkey": config.validator_hotkey}

    async def submit_receipt_diagnostics(
        self, observation: ReceiptDiagnosticObservation
    ) -> None:
        report = ReceiptDiagnosticReport(
            schema_version=3,
            validator_hotkey=self._config.validator_hotkey,
            netuid=self._config.netuid,
            timestamp=int(datetime.now(UTC).timestamp()),
            observation=observation,
        )
        body = SubmitReceiptDiagnostics(
            report=report,
            signature="0x"
            + bytes(self._keypair.sign(diagnostic_signing_message(report))).hex(),
        )
        response = await self._client.post(
            f"{self._base}{_PREFIX}/receipt-diagnostics",
            json=body.model_dump(mode="json"),
            headers=self._headers,
            timeout=3.0,
        )
        if response.status_code not in (200, 404):
            raise PlatformError(
                f"receipt diagnostics rejected ({response.status_code})"
            )

    async def submit_weight_receipt(
        self, receipt: FinalizedWeightReceipt
    ) -> SubmitWeightReceiptResponse:
        """Persist immutable commit provenance and require an exact signed-body ACK."""
        timestamp = int(datetime.now(UTC).timestamp())
        signature = self._keypair.sign(
            weight_receipt_signing_message(receipt, timestamp)
        )
        request = SubmitWeightReceiptRequest(
            receipt=receipt,
            timestamp=timestamp,
            signature="0x" + bytes(signature).hex(),
        )
        try:
            response = await self._client.post(
                f"{self._base}{_PREFIX}/weight-submission-receipt",
                json=request.model_dump(mode="json"),
                headers=self._headers,
            )
        except httpx.HTTPError as exc:
            raise PlatformError("weight receipt persistence outcome unknown") from exc
        if response.status_code == 409:
            raise WeightReceiptConflictError(_weight_receipt_conflict_code(response))
        if response.status_code != 200:
            raise PlatformError(f"weight receipt rejected ({response.status_code})")
        result = SubmitWeightReceiptResponse.model_validate(response.json())
        if (
            result.request_id != receipt.request_id
            or result.attempt_id != receipt.attempt.attempt_id
            or result.receipt_digest != weight_receipt_digest(receipt)
        ):
            raise PlatformError("weight receipt acknowledgement mismatch")
        return result

    async def submit_heartbeat(
        self, request: ValidatorHeartbeatRequest
    ) -> ValidatorHeartbeatResponse:
        """Publish this hotkey's signed software identity."""
        url = f"{self._base}{_PREFIX}/heartbeat"
        try:
            resp = await self._client.post(
                url, json=request.model_dump(mode="json"), headers=self._headers
            )
        except httpx.HTTPError as e:
            raise PlatformError(f"heartbeat failed: {e}") from e
        if resp.status_code != 200:
            raise PlatformError(
                f"heartbeat rejected ({resp.status_code}): {resp.text[:200]}"
            )
        return ValidatorHeartbeatResponse.model_validate(resp.json())

    async def request_job(self, slot_id: str | None = None) -> JobResponse | None:
        """Request a scoring ticket (the k=3 pull). ``None`` on 204 (no work).

        POST /validator/job issues at most :data:`SCORING_QUORUM` tickets per
        agent to distinct validators, so most calls return 204. A returned ticket
        carries the pinned dataset (``seed`` + ``dataset_sha256`` + ``run_size``)
        and the ``deadline`` to score by. After a 204, :func:`last_job_decline_reason`
        names the gate Platform declined it at, when Platform said.
        """
        _JOB_DECLINE_REASON.set(None)
        url = f"{self._base}{_PREFIX}/job"
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = JobRequest(
            validator_hotkey=self._config.validator_hotkey,
            slot_id=slot_id,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_job_request(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                nonce=nonce,
                requested_at=requested_at,
                slot_id=slot_id,
            ),
        )
        try:
            resp = await self._client.post(
                url, headers=self._headers, json=payload.model_dump(mode="json")
            )
        except httpx.HTTPError as e:
            raise PlatformTransientError(f"job request failed: {e!r}") from e
        if resp.status_code == 204:
            _JOB_DECLINE_REASON.set(_decline_reason(resp))
            return None
        if resp.status_code == 428:
            # The compatibility gate wants a fresh signed heartbeat. Typed so the
            # worker can refresh once and retry instead of isolating the slot.
            raise PlatformHeartbeatRequiredError(
                f"job request rejected (428): {resp.text[:200]}"
            )
        if resp.status_code == 503:
            # Platform is preparing something this claim needs (a v16+ dueling
            # slice) and said when to ask again. Typed so the slot waits and
            # re-polls instead of isolating itself for the rest of the sweep.
            raw_retry_after = _raw_job_retry_after_seconds(resp)
            if raw_retry_after is not None:
                retry_after = _clamp_job_retry_after_seconds(raw_retry_after)
                raise PlatformRetryLaterError(
                    f"job request deferred (503, retry after {retry_after:g}s): "
                    f"{resp.text[:200]}",
                    retry_after_seconds=retry_after,
                    raw_retry_after_seconds=raw_retry_after,
                )
        if resp.status_code != 200:
            detail = f"job request rejected ({resp.status_code}): {resp.text[:200]}"
            if _is_transient_platform_status(resp.status_code):
                raise PlatformTransientError(detail)
            raise PlatformError(detail)
        return JobResponse.model_validate(resp.json())

    async def request_coding_authoring_lease(
        self,
        ticket_id: UUID,
    ) -> CodingAuthoringLeaseResponse:
        """Fetch one explicit shadow authoring lease; the worker does not call this."""

        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingAuthoringLeaseRequest(
            validator_hotkey=self._config.validator_hotkey,
            ticket_id=ticket_id,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_authoring_lease(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                ticket_id=ticket_id,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        body = bytearray()
        try:
            async with self._client.stream(
                "POST",
                f"{self._base}{_PREFIX}/coding-shadow/authoring-lease",
                headers=self._headers,
                json=payload.model_dump(mode="json"),
                follow_redirects=False,
            ) as response:
                if response.status_code == 503:
                    raise PlatformInfrastructureError(
                        "coding authoring lease delivery is temporarily unavailable"
                    )
                if response.status_code != 200:
                    raise PlatformError(
                        f"coding authoring lease rejected ({response.status_code})"
                    )
                async for chunk in response.aiter_bytes(chunk_size=64 << 10):
                    if len(body) + len(chunk) > _CODING_AUTHORING_LEASE_MAX_BYTES:
                        raise PlatformInfrastructureError(
                            "coding authoring lease response size is invalid"
                        )
                    body.extend(chunk)
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                "coding authoring lease request failed"
            ) from error
        if not body:
            raise PlatformInfrastructureError(
                "coding authoring lease response size is invalid"
            )
        try:
            lease = CodingAuthoringLeaseResponse.model_validate_json(body)
        except ValidationError:
            raise PlatformInfrastructureError(
                "coding authoring lease response is invalid"
            ) from None
        if lease.ticket_id != ticket_id:
            raise PlatformInfrastructureError(
                "coding authoring lease response identity is invalid"
            )
        return lease

    async def request_coding_harness_launch(
        self,
        ticket_id: UUID,
    ) -> CodingHarnessLaunchResponse:
        """Fetch one ticket-bound screened-image launch capability."""

        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingHarnessLaunchRequest(
            validator_hotkey=self._config.validator_hotkey,
            ticket_id=ticket_id,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_harness_launch(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                ticket_id=ticket_id,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        body = bytearray()
        try:
            async with self._client.stream(
                "POST",
                f"{self._base}{_PREFIX}/coding-shadow/harness-launch",
                headers=self._headers,
                json=payload.model_dump(mode="json"),
                follow_redirects=False,
            ) as response:
                if response.status_code == 503:
                    raise PlatformInfrastructureError(
                        "coding harness launch is temporarily unavailable"
                    )
                if response.status_code != 200:
                    raise PlatformError(
                        f"coding harness launch rejected ({response.status_code})"
                    )
                async for chunk in response.aiter_bytes(chunk_size=16 << 10):
                    if len(body) + len(chunk) > _CODING_HARNESS_LAUNCH_MAX_BYTES:
                        raise PlatformInfrastructureError(
                            "coding harness launch response size is invalid"
                        )
                    body.extend(chunk)
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                "coding harness launch request failed"
            ) from error
        if not body:
            raise PlatformInfrastructureError(
                "coding harness launch response size is invalid"
            )
        try:
            launch = CodingHarnessLaunchResponse.model_validate_json(body)
        except ValidationError:
            raise PlatformInfrastructureError(
                "coding harness launch response is invalid"
            ) from None
        if launch.ticket_id != ticket_id:
            raise PlatformInfrastructureError(
                "coding harness launch response identity is invalid"
            )
        return launch

    async def claim_next_coding_ticket(
        self,
        instance_id: str,
        run_row_id: UUID,
    ) -> CodingClaimResponse | None:
        """Claim or recover the one shadow coding ticket for this instance."""

        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingClaimNextRequest(
            validator_hotkey=self._config.validator_hotkey,
            instance_id=instance_id,
            run_row_id=run_row_id,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_claim_next(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                instance_id=instance_id,
                run_row_id=run_row_id,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        return await self._send_coding_claim(
            path="/coding-shadow/claims/next",
            payload=payload,
            allow_empty=True,
            expected_instance_id=instance_id,
            expected_run_row_id=run_row_id,
        )

    async def start_coding_ticket_claim(
        self,
        claim: CodingClaimResponse,
    ) -> CodingClaimResponse:
        return await self._coding_claim_action("start", claim)

    async def heartbeat_coding_ticket_claim(
        self,
        claim: CodingClaimResponse,
    ) -> CodingClaimResponse:
        return await self._coding_claim_action("heartbeat", claim)

    async def _coding_claim_action(
        self,
        action: Literal["start", "heartbeat"],
        claim: CodingClaimResponse,
    ) -> CodingClaimResponse:
        if claim.validator_hotkey != self._config.validator_hotkey:
            raise PlatformInfrastructureError(
                "coding claim validator identity is invalid"
            )
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingClaimActionRequest(
            validator_hotkey=self._config.validator_hotkey,
            instance_id=claim.instance_id,
            run_row_id=claim.run_row_id,
            ticket_id=claim.ticket_id,
            claim_generation=claim.claim_generation,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_claim_action(
                self._keypair,
                action=action,
                validator_hotkey=self._config.validator_hotkey,
                instance_id=claim.instance_id,
                run_row_id=claim.run_row_id,
                ticket_id=claim.ticket_id,
                claim_generation=claim.claim_generation,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        result = await self._send_coding_claim(
            path=f"/coding-shadow/claims/{claim.ticket_id}/{action}",
            payload=payload,
            allow_empty=False,
            expected_instance_id=claim.instance_id,
            expected_run_row_id=claim.run_row_id,
            expected_ticket_id=claim.ticket_id,
            expected_generation=claim.claim_generation,
        )
        if result is None:  # pragma: no cover - allow_empty is false
            raise PlatformInfrastructureError("coding claim response is unavailable")
        return result

    async def _send_coding_claim(
        self,
        *,
        path: str,
        payload: CodingClaimNextRequest,
        allow_empty: bool,
        expected_instance_id: str,
        expected_run_row_id: UUID,
        expected_ticket_id: UUID | None = None,
        expected_generation: int | None = None,
    ) -> CodingClaimResponse | None:
        body = bytearray()
        try:
            async with self._client.stream(
                "POST",
                f"{self._base}{_PREFIX}{path}",
                headers=self._headers,
                json=payload.model_dump(mode="json"),
                follow_redirects=False,
            ) as response:
                if "no-store" not in {
                    directive.strip().lower()
                    for directive in response.headers.get("Cache-Control", "").split(
                        ","
                    )
                }:
                    raise PlatformInfrastructureError(
                        "coding claim response cache policy is invalid"
                    )
                if allow_empty and response.status_code == 404:
                    return None
                if response.status_code == 503:
                    raise PlatformInfrastructureError(
                        "coding claim service is temporarily unavailable"
                    )
                if response.status_code != 200:
                    raise PlatformError(
                        f"coding claim request rejected ({response.status_code})"
                    )
                async for chunk in response.aiter_bytes(chunk_size=16 << 10):
                    if len(body) + len(chunk) > _CODING_CLAIM_MAX_BYTES:
                        raise PlatformInfrastructureError(
                            "coding claim response size is invalid"
                        )
                    body.extend(chunk)
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError("coding claim request failed") from error
        if not body:
            raise PlatformInfrastructureError("coding claim response size is invalid")
        try:
            claim = CodingClaimResponse.model_validate_json(body)
        except ValidationError:
            raise PlatformInfrastructureError(
                "coding claim response is invalid"
            ) from None
        if (
            claim.validator_hotkey != self._config.validator_hotkey
            or claim.instance_id != expected_instance_id
            or claim.run_row_id != expected_run_row_id
            or (
                expected_ticket_id is not None and claim.ticket_id != expected_ticket_id
            )
            or (
                expected_generation is not None
                and claim.claim_generation != expected_generation
            )
        ):
            raise PlatformInfrastructureError(
                "coding claim response identity is invalid"
            )
        return claim

    async def request_coding_inference_grant(
        self,
        ticket_id: UUID,
    ) -> CodingInferenceGrantOffer:
        """Fetch the unwired shadow Luna grant bound to one coding ticket."""

        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingInferenceGrantRequest(
            validator_hotkey=self._config.validator_hotkey,
            ticket_id=ticket_id,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_inference_grant(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                ticket_id=ticket_id,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        body = bytearray()
        try:
            async with self._client.stream(
                "POST",
                f"{self._base}{_PREFIX}/coding-shadow/inference-grant",
                headers=self._headers,
                json=payload.model_dump(mode="json"),
                follow_redirects=False,
            ) as response:
                if response.status_code == 503:
                    raise PlatformInfrastructureError(
                        "coding inference grants are temporarily unavailable"
                    )
                if response.status_code != 200:
                    raise PlatformError(
                        f"coding inference grant rejected ({response.status_code})"
                    )
                async for chunk in response.aiter_bytes(chunk_size=16 << 10):
                    if len(body) + len(chunk) > _CODING_INFERENCE_GRANT_MAX_BYTES:
                        raise PlatformInfrastructureError(
                            "coding inference grant response size is invalid"
                        )
                    body.extend(chunk)
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                "coding inference grant request failed"
            ) from error
        try:
            offer = CodingInferenceGrantOffer.model_validate_json(body)
        except ValidationError:
            raise PlatformInfrastructureError(
                "coding inference grant response is invalid"
            ) from None
        expected_exchange_url = (
            f"{self._base}{_PREFIX}/coding-shadow/inference-exchange"
        )
        if offer.ticket_id != ticket_id or offer.exchange_url != expected_exchange_url:
            raise PlatformInfrastructureError(
                "coding inference grant response identity is invalid"
            )
        return offer

    async def exchange_coding_inference_grant(
        self,
        offer: CodingInferenceGrantOffer,
        *,
        broker_public_key: str,
    ) -> CodingInferenceExchangeResponse:
        """Rotate one offered coding grant onto the local trusted broker key."""

        expected_url = f"{self._base}{_PREFIX}/coding-shadow/inference-exchange"
        if offer.exchange_url != expected_url:
            raise PlatformInfrastructureError(
                "coding inference exchange URL is invalid"
            )
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingInferenceExchangeRequest(
            validator_hotkey=self._config.validator_hotkey,
            grant_id=offer.grant_id,
            broker_public_key=broker_public_key,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_inference_exchange(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                grant_id=offer.grant_id,
                broker_public_key=broker_public_key,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        body = bytearray()
        try:
            async with self._client.stream(
                "POST",
                expected_url,
                headers=self._headers,
                json=payload.model_dump(mode="json"),
                follow_redirects=False,
            ) as response:
                if response.status_code == 503:
                    raise PlatformInfrastructureError(
                        "coding inference exchange is temporarily unavailable"
                    )
                if response.status_code != 200:
                    raise PlatformError(
                        f"coding inference exchange rejected ({response.status_code})"
                    )
                async for chunk in response.aiter_bytes(chunk_size=16 << 10):
                    if len(body) + len(chunk) > _CODING_INFERENCE_GRANT_MAX_BYTES:
                        raise PlatformInfrastructureError(
                            "coding inference exchange response size is invalid"
                        )
                    body.extend(chunk)
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                "coding inference exchange request failed"
            ) from error
        try:
            exchange = CodingInferenceExchangeResponse.model_validate_json(body)
        except ValidationError:
            raise PlatformInfrastructureError(
                "coding inference exchange response is invalid"
            ) from None
        if (
            _coding_grant_authority(exchange) != _coding_grant_authority(offer)
            or exchange.generation <= offer.generation
        ):
            raise PlatformInfrastructureError(
                "coding inference exchange response identity is invalid"
            )
        return exchange

    async def revoke_coding_inference_grant(
        self,
        *,
        grant_id: UUID,
        generation: int,
    ) -> CodingInferenceRevokeResponse:
        """Durably revoke the exact coding grant generation observed locally."""

        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingInferenceRevokeRequest(
            validator_hotkey=self._config.validator_hotkey,
            grant_id=grant_id,
            generation=generation,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_inference_revoke(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                grant_id=grant_id,
                generation=generation,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        try:
            response = await self._client.post(
                f"{self._base}{_PREFIX}/coding-shadow/inference-revoke",
                headers=self._headers,
                json=payload.model_dump(mode="json"),
                follow_redirects=False,
            )
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                "coding inference revocation request failed"
            ) from error
        if response.status_code == 503:
            raise PlatformInfrastructureError(
                "coding inference revocation is temporarily unavailable"
            )
        if response.status_code != 200:
            raise PlatformError(
                f"coding inference revocation rejected ({response.status_code})"
            )
        if not response.content or len(response.content) > (
            _CODING_INFERENCE_GRANT_MAX_BYTES
        ):
            raise PlatformInfrastructureError(
                "coding inference revocation response size is invalid"
            )
        try:
            revoked = CodingInferenceRevokeResponse.model_validate_json(
                response.content
            )
        except ValidationError:
            raise PlatformInfrastructureError(
                "coding inference revocation response is invalid"
            ) from None
        if revoked.grant_id != grant_id or revoked.generation != generation:
            raise PlatformInfrastructureError(
                "coding inference revocation response identity is invalid"
            )
        return revoked

    def prepare_coding_authoring_freeze(
        self,
        agent_id: UUID,
        *,
        bench_version: int,
        run_row_id: UUID,
        ticket_id: UUID,
        ticket_deadline: datetime,
        coding_run_id: str,
        agent_artifact_sha256: str,
        screened_image_sha256: str,
        run_manifest_sha256: str,
        task_set_manifest_sha256: str,
        evidence: CodingAuthoringEvidence,
        authoring_transcript_object_key: str,
        authoring_transcript_bytes: int,
        authoring_event_count: int,
        frozen_submission_object_key: str,
    ) -> PreparedCodingPublication:
        evidence_sha256 = coding_authoring_evidence_digest(evidence)
        payload = SubmitCodingAuthoringFreezeRequest(
            validator_hotkey=self._config.validator_hotkey,
            agent_id=agent_id,
            bench_version=bench_version,
            run_row_id=run_row_id,
            ticket_id=ticket_id,
            ticket_deadline=ticket_deadline,
            coding_run_id=coding_run_id,
            agent_artifact_sha256=agent_artifact_sha256,
            screened_image_sha256=screened_image_sha256,
            run_manifest_sha256=run_manifest_sha256,
            task_set_manifest_sha256=task_set_manifest_sha256,
            authoring_evidence_sha256=evidence_sha256,
            evidence=evidence,
            authoring_transcript_object_key=authoring_transcript_object_key,
            authoring_transcript_bytes=authoring_transcript_bytes,
            authoring_event_count=authoring_event_count,
            frozen_submission_object_key=frozen_submission_object_key,
            signature=sign_coding_authoring_freeze(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                agent_id=agent_id,
                bench_version=bench_version,
                run_row_id=run_row_id,
                ticket_id=ticket_id,
                ticket_deadline=ticket_deadline,
                coding_run_id=coding_run_id,
                agent_artifact_sha256=agent_artifact_sha256,
                screened_image_sha256=screened_image_sha256,
                run_manifest_sha256=run_manifest_sha256,
                task_set_manifest_sha256=task_set_manifest_sha256,
                authoring_evidence_sha256=evidence_sha256,
                authoring_transcript_object_key=authoring_transcript_object_key,
                authoring_transcript_bytes=authoring_transcript_bytes,
                authoring_event_count=authoring_event_count,
                frozen_submission_object_key=frozen_submission_object_key,
            ),
        )
        return PreparedCodingPublication(
            stage="authoring_freeze",
            ticket_id=ticket_id,
            agent_id=agent_id,
            agent_artifact_sha256=agent_artifact_sha256,
            ticket_deadline=ticket_deadline,
            authority=PublicationAuthority(
                agent_id=agent_id,
                bench_version=bench_version,
                run_row_id=run_row_id,
                coding_run_id=coding_run_id,
                screened_image_sha256=screened_image_sha256,
                run_manifest_sha256=run_manifest_sha256,
                task_set_manifest_sha256=task_set_manifest_sha256,
                evidence_sha256=evidence_sha256,
            ),
            body=payload.model_dump_json(by_alias=True).encode(),
        )

    def prepare_coding_shadow_result(
        self,
        agent_id: UUID,
        *,
        bench_version: int,
        run_row_id: UUID,
        ticket_id: UUID,
        ticket_deadline: datetime,
        agent_artifact_sha256: str,
        screened_image_sha256: str,
        run_manifest: CodingRunManifest,
        evidence: CodingRunEvidence,
        task_evidence: list[CodingTaskEvidence],
    ) -> PreparedCodingPublication:
        try:
            if (
                run_manifest.agent_id != str(agent_id)
                or run_manifest.agent_artifact_sha256 != agent_artifact_sha256
            ):
                raise ValueError("agent identity disagrees with run manifest")
            evidence_sha256 = run_evidence_digest(
                run_manifest,
                str(ticket_id),
                evidence,
                task_evidence,
            )
        except ValueError as error:
            raise PlatformInfrastructureError(
                "coding shadow result local authority is invalid"
            ) from error
        payload = SubmitCodingShadowResultRequest(
            validator_hotkey=self._config.validator_hotkey,
            bench_version=bench_version,
            run_row_id=run_row_id,
            ticket_id=ticket_id,
            ticket_deadline=ticket_deadline,
            agent_artifact_sha256=agent_artifact_sha256,
            screened_image_sha256=screened_image_sha256,
            run_evidence_sha256=evidence_sha256,
            evidence=evidence,
            signature=sign_coding_shadow_result(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                agent_id=agent_id,
                run_row_id=run_row_id,
                ticket_id=ticket_id,
                bench_version=bench_version,
                ticket_deadline=ticket_deadline,
                agent_artifact_sha256=agent_artifact_sha256,
                screened_image_sha256=screened_image_sha256,
                run_evidence_sha256=evidence_sha256,
            ),
        )
        return PreparedCodingPublication(
            stage="terminal_result",
            ticket_id=ticket_id,
            agent_id=agent_id,
            agent_artifact_sha256=agent_artifact_sha256,
            ticket_deadline=ticket_deadline,
            authority=PublicationAuthority(
                agent_id=agent_id,
                bench_version=bench_version,
                run_row_id=run_row_id,
                coding_run_id=run_manifest.coding_run_id,
                screened_image_sha256=screened_image_sha256,
                run_manifest_sha256=canonical_digest(run_manifest),
                task_set_manifest_sha256=run_manifest.task_set_manifest_sha256,
                evidence_sha256=evidence_sha256,
            ),
            body=payload.model_dump_json(by_alias=True).encode(),
        )

    async def publish_prepared_coding_publication(
        self,
        prepared: PreparedCodingPublication,
    ) -> tuple[
        SubmitCodingAuthoringFreezeResponse | SubmitCodingShadowResultResponse,
        bytes,
    ]:
        try:
            if prepared.stage == "authoring_freeze":
                authoring_request = (
                    SubmitCodingAuthoringFreezeRequest.model_validate_json(
                        prepared.body
                    )
                )
                path = "/coding-shadow/authoring-freeze"
                maximum = _CODING_AUTHORING_FREEZE_MAX_BYTES
                if (
                    authoring_request.agent_id != prepared.agent_id
                    or authoring_request.ticket_id != prepared.ticket_id
                    or authoring_request.run_row_id != prepared.authority.run_row_id
                    or authoring_request.bench_version
                    != prepared.authority.bench_version
                    or authoring_request.coding_run_id
                    != prepared.authority.coding_run_id
                    or authoring_request.agent_artifact_sha256
                    != prepared.agent_artifact_sha256
                    or authoring_request.ticket_deadline != prepared.ticket_deadline
                    or authoring_request.screened_image_sha256
                    != prepared.authority.screened_image_sha256
                    or authoring_request.run_manifest_sha256
                    != prepared.authority.run_manifest_sha256
                    or authoring_request.task_set_manifest_sha256
                    != prepared.authority.task_set_manifest_sha256
                    or authoring_request.authoring_evidence_sha256
                    != prepared.authority.evidence_sha256
                    or prepared.authority.agent_id != prepared.agent_id
                ):
                    raise ValueError("prepared authoring identity mismatch")
            else:
                terminal_request = SubmitCodingShadowResultRequest.model_validate_json(
                    prepared.body
                )
                path = f"/agent/{prepared.agent_id}/coding-shadow-result"
                maximum = _CODING_SHADOW_RESULT_MAX_BYTES
                if (
                    terminal_request.ticket_id != prepared.ticket_id
                    or terminal_request.run_row_id != prepared.authority.run_row_id
                    or terminal_request.bench_version
                    != prepared.authority.bench_version
                    or terminal_request.agent_artifact_sha256
                    != prepared.agent_artifact_sha256
                    or terminal_request.ticket_deadline != prepared.ticket_deadline
                    or terminal_request.screened_image_sha256
                    != prepared.authority.screened_image_sha256
                    or terminal_request.evidence.coding_run_id
                    != prepared.authority.coding_run_id
                    or terminal_request.evidence.run_manifest_sha256
                    != prepared.authority.run_manifest_sha256
                    or terminal_request.evidence.task_set_manifest_sha256
                    != prepared.authority.task_set_manifest_sha256
                    or terminal_request.run_evidence_sha256
                    != prepared.authority.evidence_sha256
                    or prepared.authority.agent_id != prepared.agent_id
                ):
                    raise ValueError("prepared terminal identity mismatch")
        except (ValidationError, ValueError):
            raise PlatformInfrastructureError(
                "prepared coding publication is invalid"
            ) from None
        response_body = bytearray()
        headers = {**self._headers, "Content-Type": "application/json"}
        try:
            async with self._client.stream(
                "POST",
                f"{self._base}{_PREFIX}{path}",
                headers=headers,
                content=prepared.body,
                follow_redirects=False,
            ) as response:
                if response.status_code == 503:
                    raise PlatformInfrastructureError(
                        "coding publication is temporarily unavailable"
                    )
                if response.status_code != 200:
                    raise PlatformError(
                        f"coding publication rejected ({response.status_code})"
                    )
                if "no-store" not in {
                    directive.strip().lower()
                    for directive in response.headers.get("Cache-Control", "").split(
                        ","
                    )
                }:
                    raise PlatformInfrastructureError(
                        "coding publication response cache policy is invalid"
                    )
                async for chunk in response.aiter_bytes(chunk_size=16 << 10):
                    if len(response_body) + len(chunk) > maximum:
                        raise PlatformInfrastructureError(
                            "coding publication response size is invalid"
                        )
                    response_body.extend(chunk)
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                "coding publication request failed"
            ) from error
        if not response_body:
            raise PlatformInfrastructureError(
                "coding publication response size is invalid"
            )
        try:
            if prepared.stage == "authoring_freeze":
                authoring_accepted = (
                    SubmitCodingAuthoringFreezeResponse.model_validate_json(
                        response_body
                    )
                )
                if (
                    authoring_accepted.agent_id != prepared.agent_id
                    or authoring_accepted.ticket_id != prepared.ticket_id
                    or authoring_accepted.run_row_id != prepared.authority.run_row_id
                    or authoring_accepted.authoring_evidence_sha256
                    != prepared.authority.evidence_sha256
                ):
                    raise ValueError("authoring acknowledgement mismatch")
                return authoring_accepted, bytes(response_body)
            else:
                terminal_accepted = (
                    SubmitCodingShadowResultResponse.model_validate_json(response_body)
                )
                if (
                    terminal_accepted.agent_id != prepared.agent_id
                    or terminal_accepted.ticket_id != prepared.ticket_id
                    or terminal_accepted.run_row_id != prepared.authority.run_row_id
                    or terminal_accepted.coding_run_id
                    != prepared.authority.coding_run_id
                ):
                    raise ValueError("terminal acknowledgement mismatch")
                return terminal_accepted, bytes(response_body)
        except (ValidationError, ValueError):
            raise PlatformInfrastructureError(
                "coding publication response is invalid"
            ) from None

    async def submit_coding_authoring_freeze(
        self,
        agent_id: UUID,
        *,
        bench_version: int,
        run_row_id: UUID,
        ticket_id: UUID,
        ticket_deadline: datetime,
        coding_run_id: str,
        agent_artifact_sha256: str,
        screened_image_sha256: str,
        run_manifest_sha256: str,
        task_set_manifest_sha256: str,
        evidence: CodingAuthoringEvidence,
        authoring_transcript_object_key: str,
        authoring_transcript_bytes: int,
        authoring_event_count: int,
        frozen_submission_object_key: str,
    ) -> SubmitCodingAuthoringFreezeResponse:
        """Persist one freeze transition; no worker invokes this shadow method."""

        evidence_sha256 = coding_authoring_evidence_digest(evidence)
        signature = sign_coding_authoring_freeze(
            self._keypair,
            validator_hotkey=self._config.validator_hotkey,
            agent_id=agent_id,
            bench_version=bench_version,
            run_row_id=run_row_id,
            ticket_id=ticket_id,
            ticket_deadline=ticket_deadline,
            coding_run_id=coding_run_id,
            agent_artifact_sha256=agent_artifact_sha256,
            screened_image_sha256=screened_image_sha256,
            run_manifest_sha256=run_manifest_sha256,
            task_set_manifest_sha256=task_set_manifest_sha256,
            authoring_evidence_sha256=evidence_sha256,
            authoring_transcript_object_key=authoring_transcript_object_key,
            authoring_transcript_bytes=authoring_transcript_bytes,
            authoring_event_count=authoring_event_count,
            frozen_submission_object_key=frozen_submission_object_key,
        )
        payload = SubmitCodingAuthoringFreezeRequest(
            validator_hotkey=self._config.validator_hotkey,
            agent_id=agent_id,
            bench_version=bench_version,
            run_row_id=run_row_id,
            ticket_id=ticket_id,
            ticket_deadline=ticket_deadline,
            coding_run_id=coding_run_id,
            agent_artifact_sha256=agent_artifact_sha256,
            screened_image_sha256=screened_image_sha256,
            run_manifest_sha256=run_manifest_sha256,
            task_set_manifest_sha256=task_set_manifest_sha256,
            authoring_evidence_sha256=evidence_sha256,
            evidence=evidence,
            authoring_transcript_object_key=authoring_transcript_object_key,
            authoring_transcript_bytes=authoring_transcript_bytes,
            authoring_event_count=authoring_event_count,
            frozen_submission_object_key=frozen_submission_object_key,
            signature=signature,
        )
        body = bytearray()
        try:
            async with self._client.stream(
                "POST",
                f"{self._base}{_PREFIX}/coding-shadow/authoring-freeze",
                headers=self._headers,
                json=payload.model_dump(mode="json"),
                follow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    raise PlatformError(
                        f"coding authoring freeze rejected ({response.status_code})"
                    )
                async for chunk in response.aiter_bytes(chunk_size=16 << 10):
                    if len(body) + len(chunk) > _CODING_AUTHORING_FREEZE_MAX_BYTES:
                        raise PlatformInfrastructureError(
                            "coding authoring freeze response size is invalid"
                        )
                    body.extend(chunk)
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                "coding authoring freeze submission failed"
            ) from error
        if not body:
            raise PlatformInfrastructureError(
                "coding authoring freeze response size is invalid"
            )
        try:
            accepted = SubmitCodingAuthoringFreezeResponse.model_validate_json(body)
        except ValidationError:
            raise PlatformInfrastructureError(
                "coding authoring freeze response is invalid"
            ) from None
        if (
            accepted.agent_id != agent_id
            or accepted.run_row_id != run_row_id
            or accepted.ticket_id != ticket_id
            or accepted.coding_run_id != coding_run_id
            or accepted.authoring_evidence_sha256 != evidence_sha256
        ):
            raise PlatformInfrastructureError(
                "coding authoring freeze response identity is invalid"
            )
        return accepted

    async def request_coding_grading_lease(
        self,
        *,
        agent_id: UUID,
        run_row_id: UUID,
        ticket_id: UUID,
        freeze_id: UUID,
        claim_instance_id: str,
        authoring_evidence_sha256: str,
        expected_frozen_patch_sha256: str,
    ) -> CodingGradingLeaseResponse:
        """Fetch a grading lease bound to the validator's local frozen patch."""

        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingGradingLeaseRequest(
            validator_hotkey=self._config.validator_hotkey,
            agent_id=agent_id,
            run_row_id=run_row_id,
            ticket_id=ticket_id,
            freeze_id=freeze_id,
            claim_instance_id=claim_instance_id,
            authoring_evidence_sha256=authoring_evidence_sha256,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_grading_lease(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                agent_id=agent_id,
                run_row_id=run_row_id,
                ticket_id=ticket_id,
                freeze_id=freeze_id,
                claim_instance_id=claim_instance_id,
                authoring_evidence_sha256=authoring_evidence_sha256,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        body = bytearray()
        try:
            async with self._client.stream(
                "POST",
                f"{self._base}{_PREFIX}/coding-shadow/grading-lease",
                headers=self._headers,
                json=payload.model_dump(mode="json"),
                follow_redirects=False,
            ) as response:
                if response.status_code == 503:
                    raise PlatformInfrastructureError(
                        "coding grading lease delivery is temporarily unavailable"
                    )
                if response.status_code != 200:
                    raise PlatformError(
                        f"coding grading lease rejected ({response.status_code})"
                    )
                async for chunk in response.aiter_bytes(chunk_size=64 << 10):
                    if len(body) + len(chunk) > _CODING_GRADING_LEASE_MAX_BYTES:
                        raise PlatformInfrastructureError(
                            "coding grading lease response size is invalid"
                        )
                    body.extend(chunk)
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                "coding grading lease request failed"
            ) from error
        if not body:
            raise PlatformInfrastructureError(
                "coding grading lease response size is invalid"
            )
        try:
            lease = CodingGradingLeaseResponse.model_validate_json(body)
        except ValidationError:
            raise PlatformInfrastructureError(
                "coding grading lease response is invalid"
            ) from None
        if (
            lease.agent_id != agent_id
            or lease.run_row_id != run_row_id
            or lease.ticket_id != ticket_id
            or lease.freeze_id != freeze_id
            or lease.authoring_evidence_sha256 != authoring_evidence_sha256
            or lease.frozen_patch_sha256 != expected_frozen_patch_sha256
        ):
            raise PlatformInfrastructureError(
                "coding grading lease response identity is invalid"
            )
        return lease

    async def submit_coding_shadow_result(
        self,
        agent_id: UUID,
        *,
        bench_version: int,
        run_row_id: UUID,
        ticket_id: UUID,
        ticket_deadline: datetime,
        agent_artifact_sha256: str,
        screened_image_sha256: str,
        run_manifest: CodingRunManifest,
        evidence: CodingRunEvidence,
        task_evidence: list[CodingTaskEvidence],
    ) -> SubmitCodingShadowResultResponse:
        """Submit one terminal shadow result without touching ordinary scores."""

        try:
            if (
                run_manifest.agent_id != str(agent_id)
                or run_manifest.agent_artifact_sha256 != agent_artifact_sha256
            ):
                raise ValueError("agent identity disagrees with run manifest")
            evidence_sha256 = run_evidence_digest(
                run_manifest,
                str(ticket_id),
                evidence,
                task_evidence,
            )
        except ValueError as error:
            raise PlatformInfrastructureError(
                "coding shadow result local authority is invalid"
            ) from error
        payload = SubmitCodingShadowResultRequest(
            validator_hotkey=self._config.validator_hotkey,
            bench_version=bench_version,
            run_row_id=run_row_id,
            ticket_id=ticket_id,
            ticket_deadline=ticket_deadline,
            agent_artifact_sha256=agent_artifact_sha256,
            screened_image_sha256=screened_image_sha256,
            run_evidence_sha256=evidence_sha256,
            evidence=evidence,
            signature=sign_coding_shadow_result(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                agent_id=agent_id,
                run_row_id=run_row_id,
                ticket_id=ticket_id,
                bench_version=bench_version,
                ticket_deadline=ticket_deadline,
                agent_artifact_sha256=agent_artifact_sha256,
                screened_image_sha256=screened_image_sha256,
                run_evidence_sha256=evidence_sha256,
            ),
        )
        body = bytearray()
        try:
            async with self._client.stream(
                "POST",
                f"{self._base}{_PREFIX}/agent/{agent_id}/coding-shadow-result",
                headers=self._headers,
                json=payload.model_dump(mode="json"),
                follow_redirects=False,
            ) as response:
                if response.status_code == 503:
                    raise PlatformInfrastructureError(
                        "coding shadow result submission is temporarily unavailable"
                    )
                if response.status_code != 200:
                    raise PlatformError(
                        f"coding shadow result rejected ({response.status_code})"
                    )
                async for chunk in response.aiter_bytes(chunk_size=16 << 10):
                    if len(body) + len(chunk) > _CODING_SHADOW_RESULT_MAX_BYTES:
                        raise PlatformInfrastructureError(
                            "coding shadow result response size is invalid"
                        )
                    body.extend(chunk)
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                "coding shadow result submission failed"
            ) from error
        if not body:
            raise PlatformInfrastructureError(
                "coding shadow result response size is invalid"
            )
        try:
            accepted = SubmitCodingShadowResultResponse.model_validate_json(body)
        except ValidationError:
            raise PlatformInfrastructureError(
                "coding shadow result response is invalid"
            ) from None
        if (
            accepted.agent_id != agent_id
            or accepted.run_row_id != run_row_id
            or accepted.ticket_id != ticket_id
            or accepted.coding_run_id != evidence.coding_run_id
        ):
            raise PlatformInfrastructureError(
                "coding shadow result response identity is invalid"
            )
        return accepted

    async def request_v9_confirmation_job(
        self,
        *,
        slot_id: str,
        profile_revision: str,
        profile_checksum: str,
        broker_public_key: str,
    ) -> V9ConfirmationJobResponse | None:
        """Claim one internal exact-profile bundle; ``None`` means no work."""
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = V9ConfirmationClaimRequest(
            validator_hotkey=self._config.validator_hotkey,
            slot_id=slot_id,
            profile_revision=profile_revision,
            profile_checksum=profile_checksum,
            broker_public_key=broker_public_key,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_v9_confirmation_claim(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                slot_id=slot_id,
                profile_revision=profile_revision,
                profile_checksum=profile_checksum,
                broker_public_key=broker_public_key,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        url = f"{self._base}{_PREFIX}/v9-confirmation/job"
        try:
            response = await self._client.post(
                url,
                headers=self._headers,
                json=payload.model_dump(mode="json"),
            )
        except httpx.HTTPError as error:
            raise PlatformError(f"v9 confirmation claim failed: {error}") from error
        if response.status_code == 204:
            return None
        if response.status_code != 200:
            raise PlatformError(
                "v9 confirmation claim rejected "
                f"({response.status_code}): {response.text[:200]}"
            )
        try:
            job = V9ConfirmationJobResponse.model_validate(response.json())
        except (ValidationError, ValueError) as error:
            raise PlatformError("v9 confirmation job response was invalid") from error
        if (
            job.slot_id != slot_id
            or job.execution_profile.revision != profile_revision
            or job.execution_profile.checksum != profile_checksum
        ):
            raise PlatformError(
                "v9 confirmation job response did not match the signed claim"
            )
        return job

    async def get_v9_confirmation_artifact(
        self, job: V9ConfirmationJobResponse
    ) -> ArtifactResponse:
        """Fetch source through the bundle ticket, never a canonical ticket."""
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        headers = {
            **self._headers,
            "X-Confirmation-Ticket-Id": str(job.ticket_id),
            "X-Confirmation-Nonce": str(nonce),
            "X-Confirmation-Requested-At": requested_at.isoformat(),
            "X-Confirmation-Signature": sign_v9_confirmation_artifact_request(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                bundle_id=job.bundle_id,
                ticket_id=job.ticket_id,
                nonce=nonce,
                requested_at=requested_at,
            ),
        }
        url = f"{self._base}{_PREFIX}/v9-confirmation/bundle/{job.bundle_id}/artifact"
        try:
            response = await self._client.get(url, headers=headers)
        except httpx.HTTPError as error:
            raise PlatformError(
                f"v9 confirmation artifact fetch failed: {error}"
            ) from error
        if response.status_code != 200:
            raise PlatformError(
                "v9 confirmation artifact rejected "
                f"({response.status_code}): {response.text[:200]}"
            )
        try:
            artifact = ArtifactResponse.model_validate(response.json())
        except (ValidationError, ValueError) as error:
            raise PlatformError(
                "v9 confirmation artifact response was invalid"
            ) from error
        if (
            artifact.agent_id != job.agent_id
            or artifact.sha256 != job.artifact_sha256
            or not supports_confirmation(artifact.bench_version)
            or artifact.bench_version != job.bench_version
        ):
            raise PlatformError("v9 confirmation artifact identity mismatch")
        return artifact

    async def prepare_v9_confirmation_report(
        self,
        job: V9ConfirmationJobResponse,
        result: V9ConfirmationScorerResult,
    ) -> V9ConfirmationPreparedReport:
        """Normalize native scorer evidence and derive its Platform-owned root."""
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        longmemeval = result.longmemeval.model_dump(mode="json")
        inference_ablation = result.inference_ablation.model_dump(mode="json")
        embedding_ablation = result.embedding_ablation.model_dump(mode="json")
        wire_sha256 = v9_confirmation_prepare_wire_sha256(
            ablation_coordinator_latency_ms=result.ablation_coordinator_latency_ms,
            longmemeval=longmemeval,
            inference_ablation=inference_ablation,
            embedding_ablation=embedding_ablation,
        )
        if result.evidence_sha256 != wire_sha256:
            raise PlatformError("v9 confirmation scorer native wire digest was invalid")
        payload = V9ConfirmationPrepareRequest(
            validator_hotkey=self._config.validator_hotkey,
            ticket_id=job.ticket_id,
            nonce=nonce,
            requested_at=requested_at,
            wire_sha256=wire_sha256,
            ablation_coordinator_latency_ms=result.ablation_coordinator_latency_ms,
            longmemeval=result.longmemeval,
            inference_ablation=result.inference_ablation,
            embedding_ablation=result.embedding_ablation,
            signature=sign_v9_confirmation_prepare(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                bundle_id=job.bundle_id,
                ticket_id=job.ticket_id,
                wire_sha256=wire_sha256,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        url = (
            f"{self._base}{_PREFIX}/v9-confirmation/"
            f"bundle/{job.bundle_id}/prepare-report"
        )
        try:
            response = await self._client.post(
                url,
                headers=self._headers,
                json=payload.model_dump(mode="json"),
            )
        except httpx.HTTPError as error:
            raise PlatformError(
                f"v9 confirmation report preparation failed: {error}"
            ) from error
        if response.status_code != 200:
            raise PlatformError(
                "v9 confirmation report preparation rejected "
                f"({response.status_code}): {response.text[:200]}"
            )
        try:
            prepared = V9ConfirmationPreparedReport.model_validate(response.json())
        except (ValidationError, ValueError) as error:
            raise PlatformError(
                "v9 confirmation prepared report response was invalid"
            ) from error
        if (
            prepared.bundle_id != job.bundle_id
            or prepared.ticket_id != job.ticket_id
            or prepared.ablation_coordinator_latency_ms
            != result.ablation_coordinator_latency_ms
        ):
            raise PlatformError("v9 confirmation prepared report identity mismatch")
        return prepared

    async def submit_v9_confirmation_report(
        self,
        job: V9ConfirmationJobResponse,
        report: V9ConfirmationCompletionReport,
    ) -> V9ConfirmationSubmitResponse:
        payload = V9ConfirmationSubmitRequest(
            validator_hotkey=self._config.validator_hotkey,
            ticket_id=job.ticket_id,
            report=report,
        )
        url = f"{self._base}{_PREFIX}/v9-confirmation/bundle/{job.bundle_id}/report"
        try:
            response = await self._client.post(
                url,
                headers=self._headers,
                json=payload.model_dump(mode="json"),
            )
        except httpx.HTTPError as error:
            raise PlatformError(f"v9 confirmation report failed: {error}") from error
        if response.status_code != 200:
            raise PlatformError(
                "v9 confirmation report rejected "
                f"({response.status_code}): {response.text[:200]}"
            )
        try:
            accepted = V9ConfirmationSubmitResponse.model_validate(response.json())
        except (ValidationError, ValueError) as error:
            raise PlatformError(
                "v9 confirmation submit response was invalid"
            ) from error
        if accepted.bundle_id != job.bundle_id or accepted.ticket_id != job.ticket_id:
            raise PlatformError("v9 confirmation acceptance identity mismatch")
        return accepted

    async def fail_v9_confirmation_job(
        self,
        job: V9ConfirmationJobResponse,
        *,
        reason: Literal["execution_failed", "deadline", "cancelled", "infrastructure"],
        failure_class: str | None = None,
        failure_stage: str | None = None,
        failure_status: int | None = None,
    ) -> V9ConfirmationFailResponse:
        """Close one private v9 lease without touching canonical fail routes."""
        url = f"{self._base}{_PREFIX}/v9-confirmation/bundle/{job.bundle_id}/fail"
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = V9ConfirmationFailRequest(
            validator_hotkey=self._config.validator_hotkey,
            ticket_id=job.ticket_id,
            reason=reason,
            failure_class=failure_class,
            failure_stage=failure_stage,
            failure_status=failure_status,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_v9_confirmation_fail(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                bundle_id=job.bundle_id,
                ticket_id=job.ticket_id,
                reason=reason,
                failure_class=failure_class,
                failure_stage=failure_stage,
                failure_status=failure_status,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        try:
            response = await self._client.post(
                url,
                headers=self._headers,
                json=payload.model_dump(mode="json"),
            )
        except httpx.HTTPError as error:
            raise PlatformError(
                f"v9 confirmation failure hand-back failed: {error}"
            ) from error
        if response.status_code != 200:
            raise PlatformError(
                "v9 confirmation failure rejected "
                f"({response.status_code}): {response.text[:200]}"
            )
        try:
            failed = V9ConfirmationFailResponse.model_validate(response.json())
        except (ValidationError, ValueError) as error:
            raise PlatformError(
                "v9 confirmation failure response was invalid"
            ) from error
        if failed.bundle_id != job.bundle_id or failed.ticket_id != job.ticket_id:
            raise PlatformError("v9 confirmation failure response identity mismatch")
        return failed

    async def exchange_inference_grant(
        self, grant_id: UUID, broker_public_key: str, exchange_url: str
    ) -> InferenceExchangeResponse:
        """Authorize one trusted broker key for the exact live ticket grant.

        This request is single-shot. Any transport or Platform failure parks
        the validation attempt for an explicit Backroom retry.
        """
        # The platform may serve its inference plane on a different public
        # hostname than the API host this validator posts jobs and scores to
        # (DITTO_INFERENCE_PUBLIC_BASE_URL vs the API base). Accept either, and
        # nothing else: this stays a two-entry allowlist, so a malicious ticket
        # still cannot point a grant exchange at a host of its choosing.
        permitted = {
            f"{base}/api/v1/inference/exchange"
            for base in (self._base, self._inference_base)
        }
        verified_url = exchange_url.rstrip("/")
        if verified_url not in permitted:
            raise PlatformError("ticket inference exchange URL is not the platform")
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = InferenceExchangeRequest(
            validator_hotkey=self._config.validator_hotkey,
            grant_id=grant_id,
            broker_public_key=broker_public_key,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_inference_exchange(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                grant_id=grant_id,
                broker_public_key=broker_public_key,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        try:
            response = await self._client.post(
                verified_url,
                headers=self._headers,
                json=payload.model_dump(mode="json"),
            )
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                f"inference exchange failed: {error}"
            ) from error
        if response.status_code == 200:
            exchange = InferenceExchangeResponse.model_validate(
                _without_unusable_cost_ceiling(response.json())
            )
            # JSON is authoritative. Prefer it when complete so a Cloudflare
            # hop that drops X-Ditto-* headers cannot disarm the broker.
            if (
                exchange.cost_ceiling_mode is None
                or exchange.cost_ceiling_microusd is None
            ):
                # The ceiling travels as a pair. A body with half of it is
                # healed from the paired headers, or dropped whole, so the
                # broker never receives a ceiling it can neither arm nor check.
                exchange = exchange.model_copy(
                    update={
                        "cost_ceiling_microusd": None,
                        "cost_ceiling_mode": None,
                        **_cost_ceiling_evidence(response),
                    }
                )
            json_evidence = _json_budget_evidence(exchange)
            if json_evidence is not None:
                return exchange
            return exchange.model_copy(update=_inference_budget_evidence(response))
        message = (
            f"inference exchange rejected ({response.status_code}): "
            f"{response.text[:200]}"
        )
        if response.status_code in {408, 429} or response.status_code >= 500:
            raise PlatformInfrastructureError(message)
        raise PlatformError(message)

    async def report_ticket_failed(
        self,
        job: JobResponse,
        reason: FailJobReason,
        failure_detail: str | None = None,
        container_log_tail: str | None = None,
        harness_memory: HarnessMemoryTelemetry | None = None,
    ) -> FailJobResponse:
        """Report one failed ticket so Platform can park the attempt.

        POST /validator/job/fail closes the still-live lease for
        ``(job.agent_id, job.deadline)`` immediately (rather than waiting for it
        to expire) and preserves its terminal evidence for Backroom. It does
        not authorize another lease. Raises :class:`PlatformError` on
        any non-200; callers MUST treat this as best-effort and never let a
        failed report crash the scoring sweep — an old platform without this
        endpoint just leaves the ticket to expire on its own, exactly as before.

        ``failure_detail`` is the reporter's own code or diagnostic message
        behind ``reason`` (see :func:`ditto.validator.errors.failure_detail`). It
        is optional and unsigned, exactly as ``reason`` is, so a platform
        predating the field ignores it and a validator predating it simply omits
        it. Bounded by the wire model, and truncated before it gets here.

        ``container_log_tail`` is the failing harness's own bounded, redacted
        output (see :func:`ditto.validator.errors.container_log_tail`), carried
        beside ``failure_detail`` rather than inside it so the latter stays the
        one field an operator can group by. Optional and unsigned on the same
        terms.

        It needs no skew handling. ``FailJobRequest``
        does not set ``extra="forbid"``, so a platform predating the field
        ignores the key rather than rejecting the report; and ``exclude_none`` in
        :meth:`_post_job_fail` drops it entirely when absent, keeping a
        tail-free hand-back byte-identical to the previous wire format. The
        sending-side cap in
        :data:`~ditto.validator.errors.CONTAINER_LOG_TAIL_MAX_LENGTH` means a
        new platform's own bound can never be the thing that 422s. A rejection
        is terminal for this delivery; no compatibility replay is attempted.
        """
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = FailJobRequest(
            validator_hotkey=self._config.validator_hotkey,
            agent_id=job.agent_id,
            ticket_deadline=job.deadline,
            reason=reason,
            failure_detail=failure_detail,
            container_log_tail=container_log_tail,
            harness_memory=harness_memory,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_job_fail_request(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                agent_id=job.agent_id,
                ticket_deadline=job.deadline,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        resp = await self._post_job_fail(payload)
        if resp.status_code != 200:
            raise PlatformError(
                f"job fail report rejected ({resp.status_code}): {resp.text[:200]}"
            )
        return FailJobResponse.model_validate(resp.json())

    async def _post_job_fail(self, payload: FailJobRequest) -> httpx.Response:
        """POST one hand-back attempt, returning the response uninterpreted."""
        try:
            return await self._client.post(
                f"{self._base}{_PREFIX}/job/fail",
                headers=self._headers,
                # exclude_none drops only the optional fields (failure_detail,
                # container_log_tail, harness_memory) — every other field is
                # required and non-None — so a report without them is
                # byte-identical to what this client sent before they existed,
                # and an older platform sees no new key at all.
                json=payload.model_dump(mode="json", exclude_none=True),
            )
        except httpx.HTTPError as e:
            raise PlatformError(f"job fail report failed: {e}") from e

    async def request_top5_confirmation_job(
        self, *, slot_id: str
    ) -> JobResponse | None:
        """Ask Platform to route one authoritative continual retest to a slot.

        The validator deliberately supplies no champion or cohort member. Those
        are durable scheduling decisions and must be derived in the same
        transaction that reserves the lease; a local ledger projection can be
        stale by the time this request reaches Platform.
        """
        url = f"{self._base}{_PREFIX}/top5-confirmation-job"
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = Top5ConfirmationJobRequest(
            validator_hotkey=self._config.validator_hotkey,
            slot_id=slot_id,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_top5_confirmation_job_request(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                slot_id=slot_id,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        try:
            resp = await self._client.post(
                url, headers=self._headers, json=payload.model_dump(mode="json")
            )
        except httpx.HTTPError as e:
            raise PlatformError(f"top-5 confirmation job request failed: {e}") from e
        if resp.status_code == 204:
            return None
        if resp.status_code == 503:
            # Same deferral as ``request_job``: a v16+ confirmation lease also
            # waits on the season's dueling slice for its seed.
            raw_retry_after = _raw_job_retry_after_seconds(resp)
            if raw_retry_after is not None:
                retry_after = _clamp_job_retry_after_seconds(raw_retry_after)
                raise PlatformRetryLaterError(
                    f"top-5 confirmation job deferred (503, retry after "
                    f"{retry_after:g}s): {resp.text[:200]}",
                    retry_after_seconds=retry_after,
                    raw_retry_after_seconds=raw_retry_after,
                )
        if resp.status_code != 200:
            raise PlatformError(
                f"top-5 confirmation job rejected "
                f"({resp.status_code}): {resp.text[:200]}"
            )
        return JobResponse.model_validate(resp.json())

    async def request_generator_round_job(
        self, *, slot_id: str
    ) -> GeneratorRoundJobResponse | None:
        """Ask Platform for one generator-round panel run on ``slot_id``.

        ``None`` (HTTP 204) means no round panel run is claimable: no round is
        running, every panel agent is done or leased, or this validator's
        scorer lacks the ``generator_rounds`` capability.
        """
        payload = GeneratorRoundJobRequest(
            validator_hotkey=self._config.validator_hotkey,
            slot_id=slot_id,
            nonce=uuid4(),
            requested_at=datetime.now(UTC),
        )
        payload.signature = self._keypair.sign(payload.signing_message()).hex()
        url = f"{self._base}{_PREFIX}/generator-round-job"
        try:
            resp = await self._client.post(
                url, headers=self._headers, json=payload.model_dump(mode="json")
            )
        except httpx.HTTPError as exc:
            raise PlatformError(f"generator round job request failed: {exc}") from exc
        if resp.status_code == 204:
            return None
        if resp.status_code != 200:
            raise PlatformError(
                f"generator round job rejected ({resp.status_code}): {resp.text[:200]}"
            )
        return GeneratorRoundJobResponse.model_validate(resp.json())

    async def submit_generator_round_score(
        self,
        job: GeneratorRoundJobResponse,
        *,
        run_id: str,
        results: list[GeneratorRoundCaseResult],
    ) -> GeneratorRoundScoreResponse:
        """Post one panel agent's signed per-case round results."""
        payload = GeneratorRoundScoreRequest(
            validator_hotkey=self._config.validator_hotkey,
            round_index=job.round_index,
            ticket_deadline=job.deadline,
            dataset_sha256=job.dataset_sha256,
            run_id=run_id,
            results=results,
        )
        payload.signature = self._keypair.sign(
            payload.signing_message(job.agent_id)
        ).hex()
        url = f"{self._base}{_PREFIX}/agent/{job.agent_id}/generator-round-score"
        try:
            resp = await self._client.post(
                url, headers=self._headers, json=payload.model_dump(mode="json")
            )
        except httpx.HTTPError as exc:
            raise PlatformError(f"generator round submit failed: {exc}") from exc
        if resp.status_code != 200:
            raise PlatformError(
                f"generator round results rejected ({resp.status_code}): "
                f"{resp.text[:200]}"
            )
        return GeneratorRoundScoreResponse.model_validate(resp.json())

    async def fail_generator_round_job(
        self,
        job: GeneratorRoundJobResponse,
        *,
        reason: GeneratorRoundFailReason,
        detail: str | None = None,
    ) -> GeneratorRoundFailResponse | None:
        """Best-effort release of a round lease this host could not finish.

        Never raises: an unreleased round lease simply expires, and a round run
        never charges the agent an attempt either way.
        """
        payload = GeneratorRoundFailRequest(
            validator_hotkey=self._config.validator_hotkey,
            round_index=job.round_index,
            ticket_deadline=job.deadline,
            reason=reason,
            detail=(detail or None) and detail[:500],
            nonce=uuid4(),
            requested_at=datetime.now(UTC),
        )
        payload.signature = self._keypair.sign(
            payload.signing_message(job.agent_id)
        ).hex()
        url = f"{self._base}{_PREFIX}/agent/{job.agent_id}/generator-round-fail"
        try:
            async with asyncio.timeout(30):
                resp = await self._client.post(
                    url, headers=self._headers, json=payload.model_dump(mode="json")
                )
        except (httpx.HTTPError, TimeoutError) as exc:
            logger.warning("generator round release failed: %s", exc)
            return None
        if resp.status_code != 200:
            logger.warning(
                "generator round release rejected (%s): %s",
                resp.status_code,
                resp.text[:200],
            )
            return None
        return GeneratorRoundFailResponse.model_validate(resp.json())

    async def request_generator_round_commitment_job(
        self,
    ) -> GeneratorRoundCommitmentJobResponse | None:
        """Ask Platform whether this validator should publish a round commitment.

        ``None`` (HTTP 204) means nothing needs this validator: no round is
        waiting for publication, or another validator is elected for it.
        """
        payload = GeneratorRoundCommitmentJobRequest(
            validator_hotkey=self._config.validator_hotkey,
            nonce=uuid4(),
            requested_at=datetime.now(UTC),
        )
        payload.signature = self._keypair.sign(payload.signing_message()).hex()
        url = f"{self._base}{_PREFIX}/generator-round-commitment-job"
        try:
            async with asyncio.timeout(30):
                resp = await self._client.post(
                    url, headers=self._headers, json=payload.model_dump(mode="json")
                )
        except (httpx.HTTPError, TimeoutError) as exc:
            raise PlatformError(f"commitment job request failed: {exc}") from exc
        if resp.status_code == 204:
            return None
        if resp.status_code != 200:
            raise PlatformError(
                f"commitment job rejected ({resp.status_code}): {resp.text[:200]}"
            )
        return GeneratorRoundCommitmentJobResponse.model_validate(resp.json())

    async def report_generator_round_commitment(
        self,
        job: GeneratorRoundCommitmentJobResponse,
        *,
        outcome: GeneratorRoundCommitmentOutcome,
        block_number: int | None = None,
        extrinsic_hash: str | None = None,
        detail: str | None = None,
    ) -> GeneratorRoundCommitmentReportResponse:
        """Post the signed outcome of one elected commitment publication."""
        payload = GeneratorRoundCommitmentReportRequest(
            validator_hotkey=self._config.validator_hotkey,
            round_index=job.round_index,
            commitment=job.commitment,
            outcome=outcome,
            block_number=block_number,
            extrinsic_hash=extrinsic_hash,
            detail=(detail or None) and detail[:500],
            nonce=uuid4(),
            requested_at=datetime.now(UTC),
        )
        payload.signature = self._keypair.sign(payload.signing_message()).hex()
        url = f"{self._base}{_PREFIX}/generator-round-commitment-report"
        try:
            async with asyncio.timeout(30):
                resp = await self._client.post(
                    url, headers=self._headers, json=payload.model_dump(mode="json")
                )
        except (httpx.HTTPError, TimeoutError) as exc:
            raise PlatformError(f"commitment report failed: {exc}") from exc
        if resp.status_code != 200:
            raise PlatformError(
                f"commitment report rejected ({resp.status_code}): {resp.text[:200]}"
            )
        return GeneratorRoundCommitmentReportResponse.model_validate(resp.json())

    async def request_dueling_season_commitment_job(
        self,
    ) -> DuelingSeasonCommitmentJobResponse | None:
        """Ask Platform whether this validator should publish a dueling season
        commitment (``dds1``). ``None`` (HTTP 204) means nothing needs it."""
        payload = DuelingSeasonCommitmentJobRequest(
            validator_hotkey=self._config.validator_hotkey,
            nonce=uuid4(),
            requested_at=datetime.now(UTC),
        )
        payload.signature = self._keypair.sign(payload.signing_message()).hex()
        url = f"{self._base}{_PREFIX}/dueling-season-commitment-job"
        try:
            async with asyncio.timeout(30):
                resp = await self._client.post(
                    url, headers=self._headers, json=payload.model_dump(mode="json")
                )
        except (httpx.HTTPError, TimeoutError) as exc:
            raise PlatformError(f"season commitment job request failed: {exc}") from exc
        if resp.status_code == 204:
            return None
        if resp.status_code != 200:
            raise PlatformError(
                f"season commitment job rejected ({resp.status_code}): "
                f"{resp.text[:200]}"
            )
        return DuelingSeasonCommitmentJobResponse.model_validate(resp.json())

    async def report_dueling_season_commitment(
        self,
        job: DuelingSeasonCommitmentJobResponse,
        *,
        outcome: GeneratorRoundCommitmentOutcome,
        block_number: int | None = None,
        extrinsic_hash: str | None = None,
        detail: str | None = None,
    ) -> DuelingSeasonCommitmentReportResponse:
        """Post the signed outcome of one elected season commitment publication."""
        payload = DuelingSeasonCommitmentReportRequest(
            validator_hotkey=self._config.validator_hotkey,
            season_id=job.season_id,
            season_index=job.season_index,
            commitment=job.commitment,
            outcome=outcome,
            block_number=block_number,
            extrinsic_hash=extrinsic_hash,
            detail=(detail or None) and detail[:500],
            nonce=uuid4(),
            requested_at=datetime.now(UTC),
        )
        payload.signature = self._keypair.sign(payload.signing_message()).hex()
        url = f"{self._base}{_PREFIX}/dueling-season-commitment-report"
        try:
            async with asyncio.timeout(30):
                resp = await self._client.post(
                    url, headers=self._headers, json=payload.model_dump(mode="json")
                )
        except (httpx.HTTPError, TimeoutError) as exc:
            raise PlatformError(f"season commitment report failed: {exc}") from exc
        if resp.status_code != 200:
            raise PlatformError(
                f"season commitment report rejected ({resp.status_code}): "
                f"{resp.text[:200]}"
            )
        return DuelingSeasonCommitmentReportResponse.model_validate(resp.json())

    async def get_ledger(self) -> LedgerResponse:
        """Pull the best-score-per-payment-coldkey ledger folded into weights.

        The platform resolves ownership from the immutable coldkey captured at
        payment time and returns only the winning generation's hotkey. The
        validator must weight that returned hotkey without re-resolving current
        chain ownership.

        This is the durable scoring pool (``GET /scoring/scores``) — the source
        of the on-chain weight vector every epoch, so a scored agent keeps its
        weight until genuinely dethroned instead of being zeroed the moment it
        leaves the ``evaluating`` queue.
        """
        url = f"{self._base}{_SCORING_PREFIX}/scores"
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        proof_headers = {
            **self._headers,
            "X-Validator-Ledger-Nonce": str(nonce),
            "X-Validator-Ledger-Requested-At": requested_at.isoformat(),
            "X-Validator-Ledger-Signature": sign_ledger_request(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                nonce=nonce,
                requested_at=requested_at,
            ),
        }
        try:
            resp = await self._client.get(url, headers=proof_headers)
        except httpx.HTTPError as e:
            raise PlatformError(f"ledger fetch failed: {e}") from e
        if resp.status_code != 200:
            raise PlatformError(
                f"ledger rejected ({resp.status_code}): {resp.text[:200]}"
            )
        ledger = LedgerResponse.model_validate(resp.json())
        # Every row the fold can read must carry its own verifiable quorum
        # receipts. The protocol-28 provisional incumbent is deliberately kept
        # out of ``entries`` (it is crowned but never paid), yet it still
        # decides the champion, tail and score-ceiling cohort, so it is held to
        # exactly the same proof contract as a payable row.
        served = (
            [*ledger.entries, ledger.provisional_incumbent]
            if ledger.provisional_incumbent is not None
            else ledger.entries
        )
        # Enforce is fail-closed for every confirmation-capable version, the
        # same population Platform's ranked predicate gates on, not only v9
        # (#2989). A v13 row served under enforce without a receipt would
        # otherwise be withheld silently by ``filter_weight_confirmed`` instead
        # of rejecting a ledger that cannot match the Platform pin.
        if ledger.v9_confirmation_mode == "enforce" and any(
            supports_confirmation(entry.bench_version) and entry.v9_confirmation is None
            for entry in served
        ):
            raise PlatformError(
                "confirmation enforce ledger contained a row without full confirmation"
            )
        if ledger.v9_confirmation_mode is None and any(
            entry.v9_confirmation is not None for entry in served
        ):
            raise PlatformError(
                "ledger carried v9 confirmation receipts without enforce marker"
            )
        netuid = self._config.netuid
        invalid = [
            entry.agent_id
            for entry in served
            if not verify_ledger_entry(entry, netuid=netuid)
        ]
        if invalid:
            sample = ", ".join(str(agent_id) for agent_id in invalid[:3])
            raise PlatformError(
                "ledger score proof verification failed for "
                f"{len(invalid)} entr{'y' if len(invalid) == 1 else 'ies'}: {sample}"
            )
        if not any(payout_receipts_required(entry.bench_version) for entry in served):
            # Report-only until MIN_PAYOUT_RECEIPT_BENCH_VERSION is set (#2661).
            valid, total = ledger_payout_receipt_coverage(served, netuid=netuid)
            logger.info(
                "ledger payout receipts: %d of %d quorum proofs carry a valid receipt",
                valid,
                total,
            )
        return ledger

    async def get_router_ledger(self) -> RouterLedgerResponse:
        """Pull the shadow router-track ledger the validator folds each epoch.

        The router eval runs on one trusted, offloaded ``dittobench-api`` scorer
        that publishes a ledger; the platform relays it here behind the same
        signed proof-of-possession as :meth:`get_ledger` (``GET
        /scoring/router-ledger``). The validator only reads and folds it, so no
        provider secret or harness container ever touches a validator.

        The read is best-effort by contract: :class:`PlatformRouterLedgerSource`
        wraps this and degrades any failure to an empty ledger (zero router
        emission), so a scorer outage or malformed publish cannot distort the
        ``put_weights`` fold. In v1 the whole track is shadow
        (``weight_eligible=False``), so even a served ledger contributes zero.
        """
        url = f"{self._base}{_SCORING_PREFIX}/router-ledger"
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        proof_headers = {
            **self._headers,
            "X-Validator-Ledger-Nonce": str(nonce),
            "X-Validator-Ledger-Requested-At": requested_at.isoformat(),
            "X-Validator-Ledger-Signature": sign_ledger_request(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                nonce=nonce,
                requested_at=requested_at,
            ),
        }
        try:
            resp = await self._client.get(url, headers=proof_headers)
        except httpx.HTTPError as e:
            raise PlatformError(f"router ledger fetch failed: {e}") from e
        if resp.status_code != 200:
            raise PlatformError(
                f"router ledger rejected ({resp.status_code}): {resp.text[:200]}"
            )
        try:
            return RouterLedgerResponse.model_validate(resp.json())
        except (ValidationError, ValueError) as e:
            raise PlatformError("router ledger response was invalid") from e

    def _ledger_proof_headers(self) -> dict[str, str]:
        """Fresh hotkey proof-of-possession headers, as the ledger reads use."""
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        return {
            **self._headers,
            "X-Validator-Ledger-Nonce": str(nonce),
            "X-Validator-Ledger-Requested-At": requested_at.isoformat(),
            "X-Validator-Ledger-Signature": sign_ledger_request(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                nonce=nonce,
                requested_at=requested_at,
            ),
        }

    async def get_cathedral_attestations(
        self, *, after: str | None, limit: int
    ) -> CathedralAttestationPage:
        """Read one page of the Cathedral eval attestation feed.

        ``GET /validator/cathedral-eval/attestations?after=&limit=`` with the
        same hotkey proof as the scoring-ledger reads. Bundles are verified
        locally (:mod:`ditto.validator.cathedral_verify`); Platform's own
        verdict is never trusted.
        """
        params: dict[str, str | int] = {
            "limit": max(1, min(limit, CATHEDRAL_ATTESTATIONS_MAX_PAGE))
        }
        if after is not None:
            params["after"] = after
        url = f"{self._base}{_PREFIX}/cathedral-eval/attestations"
        try:
            resp = await self._client.get(
                url, params=params, headers=self._ledger_proof_headers()
            )
        except httpx.HTTPError as e:
            raise PlatformError(f"cathedral attestation fetch failed: {e}") from e
        if resp.status_code != 200:
            raise PlatformError(
                "cathedral attestations rejected "
                f"({resp.status_code}): {resp.text[:200]}"
            )
        try:
            return CathedralAttestationPage.model_validate(resp.json())
        except (ValidationError, ValueError) as e:
            raise PlatformError("cathedral attestation page was invalid") from e

    async def post_cathedral_verdicts(
        self, verdicts: Sequence[CathedralVerdictReport]
    ) -> None:
        """Report local verdicts (``POST /validator/cathedral-eval/verdicts``).

        Advisory: Platform compares them with its ingest verdict and alerts on
        disagreement. Folding never waits on this call.
        """
        if not verdicts:
            return
        url = f"{self._base}{_PREFIX}/cathedral-eval/verdicts"
        try:
            resp = await self._client.post(
                url,
                json=[v.model_dump(mode="json") for v in verdicts],
                headers=self._ledger_proof_headers(),
            )
        except httpx.HTTPError as e:
            raise PlatformError(f"cathedral verdict report failed: {e}") from e
        if resp.status_code not in (200, 201, 202, 204):
            raise PlatformError(
                f"cathedral verdicts rejected ({resp.status_code}): {resp.text[:200]}"
            )

    async def get_generator_ledger(self) -> GeneratorLedgerResponse:
        """Pull the shadow generator-competition ledger (best-effort).

        Same signed proof-of-possession as :meth:`get_router_ledger`, against
        ``GET /scoring/generator-ledger``. :class:`PlatformGeneratorLedgerSource`
        degrades any failure to an empty ledger.
        """
        url = f"{self._base}{_SCORING_PREFIX}/generator-ledger"
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        proof_headers = {
            **self._headers,
            "X-Validator-Ledger-Nonce": str(nonce),
            "X-Validator-Ledger-Requested-At": requested_at.isoformat(),
            "X-Validator-Ledger-Signature": sign_ledger_request(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                nonce=nonce,
                requested_at=requested_at,
            ),
        }
        try:
            resp = await self._client.get(url, headers=proof_headers)
        except httpx.HTTPError as e:
            raise PlatformError(f"generator ledger fetch failed: {e}") from e
        if resp.status_code != 200:
            raise PlatformError(
                f"generator ledger rejected ({resp.status_code}): {resp.text[:200]}"
            )
        try:
            return GeneratorLedgerResponse.model_validate(resp.json())
        except (ValidationError, ValueError) as e:
            raise PlatformError("generator ledger response was invalid") from e

    async def get_model_context_ledger(self) -> ModelContextLedgerResponse:
        """Pull the model_context (CPM) ledger (shadow, best-effort).

        Same signed proof-of-possession as :meth:`get_router_ledger`, against
        ``GET /scoring/model-context-ledger``.
        :class:`~ditto.validator.worker.PlatformModelContextLedgerSource` folds
        any failure to an empty ledger.
        """
        url = f"{self._base}{_SCORING_PREFIX}/model-context-ledger"
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        proof_headers = {
            **self._headers,
            "X-Validator-Ledger-Nonce": str(nonce),
            "X-Validator-Ledger-Requested-At": requested_at.isoformat(),
            "X-Validator-Ledger-Signature": sign_ledger_request(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                nonce=nonce,
                requested_at=requested_at,
            ),
        }
        try:
            resp = await self._client.get(url, headers=proof_headers)
        except httpx.HTTPError as e:
            raise PlatformError(f"model_context ledger fetch failed: {e}") from e
        if resp.status_code != 200:
            raise PlatformError(
                f"model_context ledger rejected ({resp.status_code}): {resp.text[:200]}"
            )
        try:
            return ModelContextLedgerResponse.model_validate(resp.json())
        except (ValidationError, ValueError) as e:
            raise PlatformError("model_context ledger response was invalid") from e

    async def get_model_training_ledger(self) -> ModelTrainingLedgerResponse:
        """Pull the model_training shadow ledger (best-effort)."""
        url = f"{self._base}{_SCORING_PREFIX}/model-training-ledger"
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        proof_headers = {
            **self._headers,
            "X-Validator-Ledger-Nonce": str(nonce),
            "X-Validator-Ledger-Requested-At": requested_at.isoformat(),
            "X-Validator-Ledger-Signature": sign_ledger_request(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                nonce=nonce,
                requested_at=requested_at,
            ),
        }
        try:
            resp = await self._client.get(url, headers=proof_headers)
        except httpx.HTTPError as e:
            raise PlatformError(f"model_training ledger fetch failed: {e}") from e
        if resp.status_code != 200:
            raise PlatformError(
                f"model_training ledger rejected ({resp.status_code}): "
                f"{resp.text[:200]}"
            )
        try:
            return ModelTrainingLedgerResponse.model_validate(resp.json())
        except (ValidationError, ValueError) as e:
            raise PlatformError("model_training ledger response was invalid") from e

    async def get_private_dataset(
        self, agent_id: UUID, *, dataset_sha256: str, deadline: datetime
    ) -> bytes:
        payload = PrivateDatasetRequest(
            validator_hotkey=self._config.validator_hotkey,
            dataset_sha256=dataset_sha256,
            deadline=deadline,
            nonce=uuid4(),
            requested_at=datetime.now(UTC),
            signature="0" * 128,
        )
        payload.signature = self._keypair.sign(payload.signing_message(agent_id)).hex()
        url = f"{self._base}{_PREFIX}/agent/{agent_id}/private-dataset"
        try:
            async with self._client.stream(
                "POST", url, headers=self._headers, json=payload.model_dump(mode="json")
            ) as response:
                if _is_transient_platform_status(response.status_code):
                    # A Platform or database blip says nothing about the agent;
                    # handing it back as scoring_error would spend the miner's
                    # base attempt and let this slot fail every lease it claims.
                    raise PlatformInfrastructureError(
                        f"private dataset download unavailable ({response.status_code})"
                    )
                if response.status_code != 200:
                    raise PlatformError(
                        f"private dataset download rejected ({response.status_code})"
                    )
                parts = []
                total = 0
                async for chunk in response.aiter_bytes(65536):
                    total += len(chunk)
                    if total > 32 << 20:
                        raise PlatformError("private dataset exceeds size limit")
                    parts.append(chunk)
                body = b"".join(parts)
        except httpx.HTTPError:
            raise PlatformInfrastructureError(
                "private dataset transport failed"
            ) from None
        if not body or hashlib.sha256(body).hexdigest() != dataset_sha256:
            raise PlatformError("private dataset digest mismatch")
        return body

    async def get_artifact(self, agent_id: UUID) -> ArtifactResponse:
        """Get a presigned tarball URL with fresh proof of hotkey ownership.

        A timeout, rate limit, 5xx or transport failure is Platform's fault,
        not the miner's: it is retried with backoff, and one that outlasts the
        retries raises :class:`PlatformInfrastructureError` so the ticket is
        handed back as no-fault ``infrastructure`` rather than ``scoring_error``
        (SN-426). Any other refusal stays a plain :class:`PlatformError`.
        """
        attempts = len(_ARTIFACT_FETCH_RETRY_DELAYS) + 1
        for attempt in range(attempts):
            try:
                return await self._get_artifact_once(agent_id)
            except PlatformInfrastructureError as failure:
                if attempt + 1 >= attempts:
                    raise
                delay = _ARTIFACT_FETCH_RETRY_DELAYS[attempt]
                logger.warning(
                    "artifact fetch for %s hit Platform infrastructure (%s); "
                    "retrying in %.0fs (attempt %d/%d)",
                    agent_id,
                    failure,
                    delay,
                    attempt + 1,
                    attempts,
                )
                await asyncio.sleep(delay)
        raise AssertionError("unreachable")

    async def _get_artifact_once(self, agent_id: UUID) -> ArtifactResponse:
        url = f"{self._base}{_PREFIX}/agent/{agent_id}/artifact"
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        proof_headers = {
            **self._headers,
            "X-Validator-Artifact-Nonce": str(nonce),
            "X-Validator-Artifact-Requested-At": requested_at.isoformat(),
            "X-Validator-Artifact-Signature": sign_artifact_request(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                agent_id=agent_id,
                nonce=nonce,
                requested_at=requested_at,
            ),
        }
        try:
            resp = await self._client.get(url, headers=proof_headers)
        except httpx.HTTPError as e:
            raise PlatformInfrastructureError(f"artifact fetch failed: {e}") from e
        if _is_transient_platform_status(resp.status_code):
            raise PlatformInfrastructureError(
                f"artifact unavailable ({resp.status_code}): {resp.text[:200]}"
            )
        if resp.status_code != 200:
            raise PlatformError(
                f"artifact rejected ({resp.status_code}): {resp.text[:200]}"
            )
        try:
            return ArtifactResponse.model_validate(resp.json())
        except (ValidationError, ValueError) as e:
            # A malformed artifact is scoped to one ticket. Normalize model/JSON
            # failures to the worker's typed platform boundary so the ticket is
            # skipped without abandoning the remainder of the scoring sweep.
            raise PlatformError("artifact response was invalid") from e

    async def submit_score(
        self,
        agent_id: UUID,
        *,
        signature: str,
        report: ScoreReport,
        ticket_deadline: datetime | None = None,
        payout_signature: str | None = None,
        harness_memory: HarnessMemoryTelemetry | None = None,
    ) -> SubmitScoreResponse:
        """Report a signed score for ``agent_id``.

        ``payout_signature`` is the optional payout receipt (#2661); without it
        the body is byte-identical to what this client sent before the field.

        A 5xx or transport failure after a finished run is Platform
        infrastructure. Resending the identical signed report is free and
        idempotent (Platform accepts an exact retry of a consumed ticket), so
        it is replayed with backoff while the lease has room. Only a failure
        that outlasts the retries parks the attempt for Backroom.
        """
        url = f"{self._base}{_PREFIX}/agent/{agent_id}/score"
        try:
            payload = SubmitScoreRequest(
                validator_hotkey=self._config.validator_hotkey,
                ticket_deadline=ticket_deadline,
                signature=signature,
                report=report,
                payout_signature=payout_signature,
                harness_memory=harness_memory,
            )
        except ValueError as error:
            # Nothing was sent: the request itself is invalid, and resending it
            # can never succeed. A scoring failure, which resolves the ticket,
            # never ``infrastructure``, which would re-lease it forever.
            raise PlatformError(f"score request did not validate: {error}") from error
        body = payload.model_dump(mode="json")
        if harness_memory is None:
            # SN-500 telemetry is optional and unsigned: without it the body
            # is byte-identical to what this client sent before the field.
            body.pop("harness_memory", None)
        attempts = len(_SCORE_SUBMIT_RETRY_DELAYS) + 1
        for attempt in range(attempts):
            try:
                resp = await self._client.post(url, json=body, headers=self._headers)
            except httpx.HTTPError as error:
                failure: PlatformInfrastructureError = PlatformInfrastructureError(
                    f"score submit failed: {error}"
                )
                failure.__cause__ = error
            else:
                if resp.status_code == 200:
                    try:
                        return SubmitScoreResponse.model_validate(resp.json())
                    except ValueError as error:
                        # A 200 whose body did not parse or validate. Platform
                        # may still have committed the score, so this is never
                        # read as a refusal (or, by the worker, a revocation):
                        # it is handed back as infrastructure.
                        raise PlatformInfrastructureError(
                            f"score submission returned an invalid response: {error}"
                        ) from error
                message = f"score rejected ({resp.status_code}): {resp.text[:200]}"
                if resp.status_code not in {408, 429} and resp.status_code < 500:
                    raise PlatformError(message)
                failure = PlatformInfrastructureError(message)
            if attempt + 1 >= attempts:
                raise failure
            delay = _SCORE_SUBMIT_RETRY_DELAYS[attempt]
            # Like the worker's lease guard, only an aware deadline is comparable.
            if (
                ticket_deadline is not None
                and ticket_deadline.tzinfo is not None
                and (
                    datetime.now(UTC) + timedelta(seconds=delay)
                    >= ticket_deadline - _SCORE_SUBMIT_DEADLINE_MARGIN
                )
            ):
                raise failure
            logger.warning(
                "score submit for %s hit Platform infrastructure (%s); "
                "replaying in %.0fs (attempt %d/%d)",
                agent_id,
                failure,
                delay,
                attempt + 2,
                attempts,
            )
            await asyncio.sleep(delay)
        raise AssertionError("score submit retry loop did not return")

    async def issue_coding_certification_lease(
        self,
        agent_id: UUID,
        *,
        bench_version: int,
    ) -> CodingCertificationLeaseResponse | None:
        """Mint one public-canary lease, or return None when the agent is ineligible."""

        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingCertificationLeaseIssueRequest(
            validator_hotkey=self._config.validator_hotkey,
            agent_id=agent_id,
            bench_version=bench_version,
            coding_contract_version=1,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_certification_lease_issue(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                agent_id=agent_id,
                bench_version=bench_version,
                coding_contract_version=1,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        return await self._send_coding_certification_lease(
            path="/coding-certification-leases",
            payload=payload,
            allow_empty=True,
            expected_agent_id=agent_id,
        )

    async def claim_coding_certification_lease(
        self,
        lease_id: UUID,
    ) -> CodingCertificationLeaseResponse:
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingCertificationLeaseClaimRequest(
            validator_hotkey=self._config.validator_hotkey,
            lease_id=lease_id,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_certification_lease_claim(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                lease_id=lease_id,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        result = await self._send_coding_certification_lease(
            path=f"/coding-certification-leases/{lease_id}/claim",
            payload=payload,
            allow_empty=False,
            expected_lease_id=lease_id,
        )
        if result is None:  # pragma: no cover - allow_empty is false
            raise PlatformInfrastructureError(
                "coding certification lease response is unavailable"
            )
        return result

    async def abort_coding_certification_lease(
        self,
        lease_id: UUID,
    ) -> CodingCertificationLeaseResponse:
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingCertificationLeaseAbortRequest(
            validator_hotkey=self._config.validator_hotkey,
            lease_id=lease_id,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_certification_lease_abort(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                lease_id=lease_id,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        result = await self._send_coding_certification_lease(
            path=f"/coding-certification-leases/{lease_id}/abort",
            payload=payload,
            allow_empty=False,
            expected_lease_id=lease_id,
        )
        if result is None:  # pragma: no cover - allow_empty is false
            raise PlatformInfrastructureError(
                "coding certification lease response is unavailable"
            )
        return result

    async def request_coding_certification_harness_launch(
        self,
        lease_id: UUID,
    ) -> CodingCertificationHarnessLaunchResponse:
        """Fetch one claimed-lease screened-image launch capability."""

        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingCertificationHarnessLaunchRequest(
            validator_hotkey=self._config.validator_hotkey,
            lease_id=lease_id,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_certification_harness_launch(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                lease_id=lease_id,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        body = bytearray()
        try:
            async with self._client.stream(
                "POST",
                f"{self._base}{_PREFIX}/coding-certification-leases/{lease_id}/harness-launch",
                headers=self._headers,
                json=payload.model_dump(mode="json"),
                follow_redirects=False,
            ) as response:
                if response.status_code == 503:
                    raise PlatformInfrastructureError(
                        "coding certification harness launch is temporarily unavailable"
                    )
                if response.status_code != 200:
                    raise PlatformError(
                        "coding certification harness launch rejected "
                        f"({response.status_code})"
                    )
                async for chunk in response.aiter_bytes(chunk_size=16 << 10):
                    if len(body) + len(chunk) > _CODING_HARNESS_LAUNCH_MAX_BYTES:
                        raise PlatformInfrastructureError(
                            "coding certification harness launch response "
                            "size is invalid"
                        )
                    body.extend(chunk)
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                "coding certification harness launch request failed"
            ) from error
        if not body:
            raise PlatformInfrastructureError(
                "coding certification harness launch response size is invalid"
            )
        try:
            launch = CodingCertificationHarnessLaunchResponse.model_validate_json(body)
        except ValidationError:
            raise PlatformInfrastructureError(
                "coding certification harness launch response is invalid"
            ) from None
        if launch.lease_id != lease_id:
            raise PlatformInfrastructureError(
                "coding certification harness launch response identity is invalid"
            )
        return launch

    async def request_coding_certification_inference_grant(
        self,
        lease_id: UUID,
    ) -> CodingCertificationInferenceGrantOffer:
        """Fetch the unwired Luna grant bound to one claimed canary lease."""

        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingCertificationInferenceGrantRequest(
            validator_hotkey=self._config.validator_hotkey,
            lease_id=lease_id,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_certification_inference_grant(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                lease_id=lease_id,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        body = bytearray()
        try:
            async with self._client.stream(
                "POST",
                f"{self._base}{_PREFIX}/coding-certification-leases/{lease_id}/inference-grant",
                headers=self._headers,
                json=payload.model_dump(mode="json"),
                follow_redirects=False,
            ) as response:
                if response.status_code == 503:
                    raise PlatformInfrastructureError(
                        "coding certification inference grants are "
                        "temporarily unavailable"
                    )
                if response.status_code != 200:
                    raise PlatformError(
                        "coding certification inference grant rejected "
                        f"({response.status_code})"
                    )
                async for chunk in response.aiter_bytes(chunk_size=16 << 10):
                    if len(body) + len(chunk) > _CODING_INFERENCE_GRANT_MAX_BYTES:
                        raise PlatformInfrastructureError(
                            "coding certification inference grant response "
                            "size is invalid"
                        )
                    body.extend(chunk)
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                "coding certification inference grant request failed"
            ) from error
        try:
            offer = CodingCertificationInferenceGrantOffer.model_validate_json(body)
        except ValidationError:
            raise PlatformInfrastructureError(
                "coding certification inference grant response is invalid"
            ) from None
        expected_exchange_url = (
            f"{self._base}{_PREFIX}/coding-certification-leases/inference-exchange"
        )
        if offer.lease_id != lease_id or offer.exchange_url != expected_exchange_url:
            raise PlatformInfrastructureError(
                "coding certification inference grant response identity is invalid"
            )
        return offer

    async def exchange_coding_certification_inference_grant(
        self,
        offer: CodingCertificationInferenceGrantOffer,
        *,
        broker_public_key: str,
    ) -> CodingCertificationInferenceExchangeResponse:
        """Rotate one offered canary grant onto the local trusted broker key."""

        expected_url = (
            f"{self._base}{_PREFIX}/coding-certification-leases/inference-exchange"
        )
        if offer.exchange_url != expected_url:
            raise PlatformInfrastructureError(
                "coding certification inference exchange URL is invalid"
            )
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingInferenceExchangeRequest(
            validator_hotkey=self._config.validator_hotkey,
            grant_id=offer.grant_id,
            broker_public_key=broker_public_key,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_inference_exchange(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                grant_id=offer.grant_id,
                broker_public_key=broker_public_key,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        body = bytearray()
        try:
            async with self._client.stream(
                "POST",
                expected_url,
                headers=self._headers,
                json=payload.model_dump(mode="json"),
                follow_redirects=False,
            ) as response:
                if response.status_code == 503:
                    raise PlatformInfrastructureError(
                        "coding certification inference exchange is "
                        "temporarily unavailable"
                    )
                if response.status_code != 200:
                    raise PlatformError(
                        "coding certification inference exchange rejected "
                        f"({response.status_code})"
                    )
                async for chunk in response.aiter_bytes(chunk_size=16 << 10):
                    if len(body) + len(chunk) > _CODING_INFERENCE_GRANT_MAX_BYTES:
                        raise PlatformInfrastructureError(
                            "coding certification inference exchange "
                            "response size is invalid"
                        )
                    body.extend(chunk)
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                "coding certification inference exchange request failed"
            ) from error
        try:
            exchange = CodingCertificationInferenceExchangeResponse.model_validate_json(
                body
            )
        except ValidationError:
            raise PlatformInfrastructureError(
                "coding certification inference exchange response is invalid"
            ) from None
        if (
            _coding_certification_grant_authority(exchange)
            != _coding_certification_grant_authority(offer)
            or exchange.generation <= offer.generation
        ):
            raise PlatformInfrastructureError(
                "coding certification inference exchange response identity is invalid"
            )
        return exchange

    async def revoke_coding_certification_inference_grant(
        self,
        *,
        grant_id: UUID,
        generation: int,
    ) -> CodingCertificationInferenceRevokeResponse:
        """Durably revoke the exact canary grant generation observed locally."""

        requested_at = datetime.now(UTC)
        nonce = uuid4()
        payload = CodingInferenceRevokeRequest(
            validator_hotkey=self._config.validator_hotkey,
            grant_id=grant_id,
            generation=generation,
            nonce=nonce,
            requested_at=requested_at,
            signature=sign_coding_inference_revoke(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                grant_id=grant_id,
                generation=generation,
                nonce=nonce,
                requested_at=requested_at,
            ),
        )
        try:
            response = await self._client.post(
                f"{self._base}{_PREFIX}/coding-certification-leases/inference-revoke",
                headers=self._headers,
                json=payload.model_dump(mode="json"),
                follow_redirects=False,
            )
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                "coding certification inference revocation request failed"
            ) from error
        if response.status_code == 503:
            raise PlatformInfrastructureError(
                "coding certification inference revocation is temporarily unavailable"
            )
        if response.status_code != 200:
            raise PlatformError(
                "coding certification inference revocation rejected "
                f"({response.status_code})"
            )
        if not response.content or len(response.content) > (
            _CODING_INFERENCE_GRANT_MAX_BYTES
        ):
            raise PlatformInfrastructureError(
                "coding certification inference revocation response size is invalid"
            )
        try:
            revoked = CodingCertificationInferenceRevokeResponse.model_validate_json(
                response.content
            )
        except ValidationError:
            raise PlatformInfrastructureError(
                "coding certification inference revocation response is invalid"
            ) from None
        if revoked.grant_id != grant_id or revoked.generation != generation:
            raise PlatformInfrastructureError(
                "coding certification inference revocation response identity is invalid"
            )
        return revoked

    async def _send_coding_certification_lease(
        self,
        *,
        path: str,
        payload: (
            CodingCertificationLeaseIssueRequest
            | CodingCertificationLeaseClaimRequest
            | CodingCertificationLeaseAbortRequest
        ),
        allow_empty: bool,
        expected_agent_id: UUID | None = None,
        expected_lease_id: UUID | None = None,
    ) -> CodingCertificationLeaseResponse | None:
        body = bytearray()
        try:
            async with self._client.stream(
                "POST",
                f"{self._base}{_PREFIX}{path}",
                headers=self._headers,
                json=payload.model_dump(mode="json"),
                follow_redirects=False,
            ) as response:
                if "no-store" not in {
                    directive.strip().lower()
                    for directive in response.headers.get("Cache-Control", "").split(
                        ","
                    )
                }:
                    raise PlatformInfrastructureError(
                        "coding certification lease cache policy is invalid"
                    )
                if allow_empty and response.status_code == 404:
                    return None
                if response.status_code == 503:
                    raise PlatformInfrastructureError(
                        "public certification canary is unavailable"
                    )
                if response.status_code != 200:
                    raise PlatformError(
                        "coding certification lease request rejected "
                        f"({response.status_code})"
                    )
                async for chunk in response.aiter_bytes(chunk_size=16 << 10):
                    if len(body) + len(chunk) > _CODING_CERTIFICATION_LEASE_MAX_BYTES:
                        raise PlatformInfrastructureError(
                            "coding certification lease response size is invalid"
                        )
                    body.extend(chunk)
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                "coding certification lease request failed"
            ) from error
        if not body:
            raise PlatformInfrastructureError(
                "coding certification lease response size is invalid"
            )
        try:
            lease = CodingCertificationLeaseResponse.model_validate_json(body)
        except ValidationError:
            raise PlatformInfrastructureError(
                "coding certification lease response is invalid"
            ) from None
        if (
            lease.weight_eligible
            or lease.authority.weight_eligible
            or lease.authority.validator_hotkey != self._config.validator_hotkey
            or (
                expected_agent_id is not None
                and lease.authority.agent_id != expected_agent_id
            )
            or (
                expected_lease_id is not None
                and lease.authority.lease_id != expected_lease_id
            )
            or lease.status
            not in {
                CodingCertificationLeaseStatus.ISSUED,
                CodingCertificationLeaseStatus.CLAIMED,
                CodingCertificationLeaseStatus.ABORTED,
            }
        ):
            raise PlatformInfrastructureError(
                "coding certification lease response identity is invalid"
            )
        return lease

    async def submit_coding_certification(
        self,
        agent_id: UUID,
        *,
        bench_version: int,
        lease_id: UUID,
        screened_image_sha256: str,
        receipt: CodingCapabilityCertificationReceipt,
        signature: str,
    ) -> SubmitCodingCertificationResponse:
        """Persist one signed, shadow-only coding capability receipt."""

        url = f"{self._base}{_PREFIX}/agent/{agent_id}/coding-certification"
        payload = SubmitCodingCertificationRequest(
            validator_hotkey=self._config.validator_hotkey,
            bench_version=bench_version,
            lease_id=lease_id,
            screened_image_sha256=screened_image_sha256,
            receipt=receipt,
            signature=signature,
        )
        try:
            response = await self._client.post(
                url, json=payload.model_dump(mode="json"), headers=self._headers
            )
        except httpx.HTTPError as error:
            raise PlatformInfrastructureError(
                f"coding certification submit failed: {error}"
            ) from error
        if response.status_code == 200:
            return SubmitCodingCertificationResponse.model_validate_json(
                response.content
            )
        message = (
            "coding certification rejected "
            f"({response.status_code}): {response.text[:200]}"
        )
        if response.status_code in {408, 429} or response.status_code >= 500:
            raise PlatformInfrastructureError(message)
        raise PlatformError(message)

    async def submit_top5_confirmation_score(
        self,
        agent_id: UUID,
        *,
        report: ScoreReport,
        ticket_deadline: datetime,
    ) -> SubmitScoreResponse:
        """Append shared-seed evidence without replacing the canonical score."""
        if (
            report.bench_version is None
            or report.confirmation_seeds is None
            or report.confirmation_composites is None
        ):
            raise PlatformError("top-5 confirmation report is incomplete")
        signature = sign_top5_confirmation_score(
            self._keypair,
            validator_hotkey=self._config.validator_hotkey,
            agent_id=agent_id,
            ticket_deadline=ticket_deadline,
            run_id=report.run_id,
            bench_version=report.bench_version,
            confirmation_seeds=report.confirmation_seeds,
            confirmation_composites=report.confirmation_composites,
            base_evidence_sha256=report.base_evidence_sha256,
        )
        url = f"{self._base}{_PREFIX}/agent/{agent_id}/top5-confirmation-score"
        payload = SubmitScoreRequest(
            validator_hotkey=self._config.validator_hotkey,
            ticket_deadline=ticket_deadline,
            signature=signature,
            report=report,
        )
        try:
            resp = await self._client.post(
                url, json=payload.model_dump(mode="json"), headers=self._headers
            )
        except httpx.HTTPError as exc:
            raise PlatformError(f"top-5 confirmation submit failed: {exc}") from exc
        if resp.status_code != 200:
            raise PlatformError(
                f"top-5 confirmation rejected ({resp.status_code}): {resp.text[:200]}"
            )
        return SubmitScoreResponse.model_validate(resp.json())

    async def submit_transcript(
        self, agent_id: UUID, *, run_id: str, body: bytes
    ) -> None:
        """Publish the run's transcript artifact behind an already-submitted score.

        ``PUT /validator/agent/{id}/transcript/{run_id}`` with the raw canonical
        bytes. The platform accepts them only when their SHA-256 equals the
        digest the signed score declared (``details["transcript_sha256"]``) and
        stores them content-addressed in the public bucket. Raises
        :class:`PlatformError` on rejection so the caller can log it; callers
        treat failure as best-effort (the score already stands)."""
        url = f"{self._base}{_PREFIX}/agent/{agent_id}/transcript/{run_id}"
        requested_at = datetime.now(UTC)
        nonce = uuid4()
        digest = hashlib.sha256(body).hexdigest()
        proof_headers = {
            **self._headers,
            "X-Validator-Transcript-Sha256": digest,
            "X-Validator-Transcript-Nonce": str(nonce),
            "X-Validator-Transcript-Requested-At": requested_at.isoformat(),
            "X-Validator-Transcript-Signature": sign_transcript_request(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                agent_id=agent_id,
                run_id=run_id,
                transcript_sha256=digest,
                nonce=nonce,
                requested_at=requested_at,
            ),
        }
        try:
            resp = await self._client.put(url, content=body, headers=proof_headers)
        except httpx.HTTPError as e:
            raise PlatformError(f"transcript submit failed: {e}") from e
        if resp.status_code != 200:
            raise PlatformError(
                f"transcript rejected ({resp.status_code}): {resp.text[:200]}"
            )
