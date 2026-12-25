"""Screener wire shapes layered over the shared verdict protocol."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ditto.api_models.system_health import (
    FleetRelease,
    HostSpecs,
    SystemMetrics,
)
from ditto_screening_protocol import (
    SCREENING_POLICY_VERSION,
    ScreenedImageCompletedPart,
    ScreenedImageUploadRequest,
    ScreenedImageUploadResponse,
    ScreenerQueueItem,
    ScreenerQueueResponse,
    ScreenerReviewSettingsOverride,
    ScreenEvidenceItem,
    ScreenResultRequest,
    ScreenResultResponse,
    ScreenReviewAudit,
    SourceReviewEvidenceItem,
    SourceReviewFinding,
    SubmissionImageBuildRequest,
    SubmissionImageBuildResponse,
    SubmissionSourceReviewRequest,
    SubmissionSourceReviewResponse,
)
from ditto_screening_protocol import (
    ScreenedImagePartUploadRequest as ScreenedImagePartRequest,
)
from ditto_screening_protocol import (
    ScreenedImagePartUploadResponse as ScreenedImagePartResponse,
)
from ditto_screening_protocol import (
    ScreenedImageUploadAbortRequest as ScreenedImageAbortRequest,
)
from ditto_screening_protocol import (
    ScreenedImageUploadAbortResponse as ScreenedImageAbortResponse,
)
from ditto_screening_protocol import (
    ScreenedImageUploadCompleteRequest as ScreenedImageCompleteRequest,
)
from ditto_screening_protocol import (
    ScreenedImageUploadCompleteResponse as ScreenedImageCompleteResponse,
)

_SS58_PATTERN = r"^[1-9A-HJ-NP-Za-km-z]{47,48}$"
_SIGNATURE_HEX_PATTERN = r"^[0-9a-fA-F]{128}$"
_SOFTWARE_VERSION_PATTERN = r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,63}$"
# Per-instance identity (heartbeat v3). Excludes ':' so it can never break the
# colon-delimited signing message; mirrors ditto-screener's _INSTANCE_ID_PATTERN.
_INSTANCE_ID_PATTERN = r"^[a-zA-Z0-9._-]{1,63}$"


class ScreeningVerificationReceiptRequest(BaseModel):
    """Digest-only evidence emitted by the active trusted screener lease.

    This records execution observations, not a policy pass or an authorization
    to release a source-integrity hold. Runtime receipts remain unverified until
    the complete v13 decision record is assembled.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    attempt_id: UUID
    artifact_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    policy_version: Annotated[int, Field(ge=13, le=SCREENING_POLICY_VERSION)]
    check_code: Literal[
        "archive_sha",
        "build_image_digest",
        "health",
        "ordinary_model_run",
        "tool_selection_run",
        "seed_memory_run",
        "two_user_isolation",
    ]
    evidence_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    image_sha256: Annotated[str | None, Field(pattern=r"^[0-9a-f]{64}$")] = None

    @model_validator(mode="after")
    def image_binding(self) -> ScreeningVerificationReceiptRequest:
        if self.check_code == "build_image_digest" and self.image_sha256 is None:
            raise ValueError("build image receipt requires image SHA")
        if self.check_code == "archive_sha" and self.image_sha256 is not None:
            raise ValueError("archive receipt cannot bind an image")
        return self


ScreenerRuntimeState = Literal["polling", "screening", "error", "paused"]
ScreenerProgressStage = Literal[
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
]


class ScreenerProgress(BaseModel):
    """Signed, public-safe progress for one active screening job."""

    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    stage: ScreenerProgressStage
    started_at: Annotated[int, Field(ge=0)]


class ScreenerReviewSettingsStatus(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    revision: Annotated[int, Field(ge=0)]
    scope: Annotated[str, Field(pattern=r"^(?:bootstrap|\*|[a-zA-Z0-9._-]{1,63})$")]
    mode: Literal["off", "shadow", "enforce"]
    checksum: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    source: Literal["platform", "cache", "bootstrap"]
    policy_manifest_profile: Literal["core", "l1", "l1_l2"] = "l1"
    policy_manifest_rotation_id: Annotated[
        str, Field(pattern=r"^[a-zA-Z0-9._-]{1,80}$")
    ] = "v8-luna-source-review-behavioral-oracle"
    policy_manifest_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] = "0" * 64

    @model_validator(mode="before")
    @classmethod
    def preserve_legacy_manifest_identity(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        legacy = dict(value)
        if "policy_manifest_profile" not in legacy:
            legacy["policy_manifest_profile"] = (
                "l1_l2" if legacy.get("mode") == "enforce" else "l1"
            )
        if "policy_manifest_rotation_id" not in legacy:
            legacy["policy_manifest_rotation_id"] = (
                "v8-luna-sol-l2-source-review-behavioral-oracle"
                if legacy.get("mode") == "enforce"
                else "v8-luna-source-review-behavioral-oracle"
            )
        return legacy


class ScreenerHeartbeatRequest(BaseModel):
    """Dedicated screener identity, work, and optional host-health report."""

    model_config = ConfigDict(extra="ignore")

    screener_hotkey: Annotated[str, Field(pattern=_SS58_PATTERN)]
    software_version: Annotated[str, Field(pattern=_SOFTWARE_VERSION_PATTERN)]
    protocol_version: Annotated[int, Field(ge=1, le=2**31 - 1)]
    policy_version: Annotated[int, Field(ge=1, le=2**31 - 1)]
    state: ScreenerRuntimeState
    active_agent_id: UUID | None = None
    # Optional so v1/v2 workers stay accepted during rollout; required for v3.
    instance_id: Annotated[str, Field(pattern=_INSTANCE_ID_PATTERN)] | None = None
    progress: ScreenerProgress | None = None
    system_metrics: SystemMetrics | None = None
    review_settings: ScreenerReviewSettingsStatus | None = None
    # Announced hardware; required from heartbeat protocol v6.
    host_specs: HostSpecs | None = None
    release: FleetRelease | None = None
    nonce: UUID | None = None
    timestamp: Annotated[int, Field(ge=0)]
    signature: Annotated[str, Field(pattern=_SIGNATURE_HEX_PATTERN)]

    @model_validator(mode="after")
    def validate_instance_id(self) -> ScreenerHeartbeatRequest:
        if self.protocol_version >= 3 and not self.instance_id:
            raise ValueError("heartbeat protocol v3 requires an instance_id")
        return self

    @model_validator(mode="after")
    def validate_progress(self) -> ScreenerHeartbeatRequest:
        if self.progress is None:
            return self
        if self.protocol_version < 2:
            raise ValueError("progress requires heartbeat protocol v2")
        if self.state != "screening" or self.active_agent_id is None:
            raise ValueError("progress requires active screening work")
        if self.progress.started_at > self.timestamp:
            raise ValueError("progress start cannot be after the heartbeat")
        if self.timestamp - self.progress.started_at > 6 * 60 * 60:
            raise ValueError("progress start is outside the bounded job window")
        return self

    @model_validator(mode="after")
    def validate_review_settings(self) -> ScreenerHeartbeatRequest:
        if self.protocol_version >= 4 and self.review_settings is None:
            raise ValueError("heartbeat protocol v4 requires review settings status")
        if self.protocol_version < 4 and self.review_settings is not None:
            raise ValueError("review settings status requires heartbeat protocol v4")
        if (
            self.protocol_version >= 5
            and self.review_settings is not None
            and self.review_settings.policy_manifest_digest == "0" * 64
        ):
            raise ValueError("heartbeat protocol v5 requires a policy manifest digest")
        return self

    @model_validator(mode="after")
    def validate_host_specs(self) -> ScreenerHeartbeatRequest:
        if self.protocol_version >= 6 and self.host_specs is None:
            raise ValueError("heartbeat protocol v6 requires host specs")
        if self.protocol_version < 6 and self.host_specs is not None:
            raise ValueError("host specs require heartbeat protocol v6")
        return self

    @model_validator(mode="after")
    def validate_release(self) -> ScreenerHeartbeatRequest:
        if self.protocol_version >= 7 and self.release is None:
            raise ValueError("heartbeat protocol v7 requires the fleet release")
        if self.protocol_version < 7 and self.release is not None:
            raise ValueError("fleet release requires heartbeat protocol v7")
        return self


class ScreenerHeartbeatResponse(BaseModel):
    """Acknowledgement that a signed screener heartbeat was persisted."""

    model_config = ConfigDict(extra="ignore")

    accepted: bool
    seen_at: datetime
    lease_deadline: datetime | None = None
    source_fixture_v1_heartbeat_supported: bool = False


class ShadowReviewUsage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    input_tokens: Annotated[int, Field(ge=0)]
    output_tokens: Annotated[int, Field(ge=0)]
    cached_input_tokens: Annotated[int, Field(ge=0)]
    reasoning_tokens: Annotated[int, Field(ge=0)]
    estimated_cost_usd: Annotated[float, Field(ge=0, le=25)]
    reported_cost_usd: Annotated[float, Field(ge=0, le=25)] | None = None


# One shadow observation records every provider stage the L2/L3 trajectory
# used: each analyst turn, the critic, and every adjudicator, including model
# failover retries. A bounded escalation therefore reports far more than a
# handful of stages. The screener truncates to the most recent 50 stages
# (MAX_SHADOW_PROVIDER_STAGES in ditto_screener), and this
# bound must not be tighter, or the platform silently rejects the telemetry it
# asked the screener to collect.
MAX_SHADOW_PROVIDER_STAGES = 50


class ShadowReviewObservationRequest(BaseModel):
    """Bounded, non-authoritative observation for an active attempt."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    attempt_id: UUID
    artifact_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    settings_revision: Annotated[int, Field(ge=1)]
    settings_scope: Annotated[str, Field(pattern=r"^(?:\*|[a-zA-Z0-9._-]{1,63})$")]
    settings_checksum: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    disposition: Literal["safe", "violation", "inconclusive", "retryable_infra"]
    risk_level: Literal["low", "medium", "high"] | None = None
    categories: tuple[Annotated[str, Field(max_length=64)], ...] = ()
    finding_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None
    resolution_basis: Annotated[str, Field(max_length=80)] | None = None
    clearance_path: Annotated[str, Field(max_length=100)] | None = None
    critic_disposition: Annotated[str, Field(max_length=80)] | None = None
    adjudicator_disposition: Annotated[str, Field(max_length=80)] | None = None
    response_models: tuple[Annotated[str, Field(max_length=100)], ...] = ()
    response_providers: tuple[Annotated[str, Field(max_length=100)], ...] = ()
    usage: ShadowReviewUsage

    @model_validator(mode="after")
    def validate_bounds(self) -> ShadowReviewObservationRequest:
        if len(self.categories) > 8:
            raise ValueError("shadow review has too many categories")
        if (
            len(self.response_models) > MAX_SHADOW_PROVIDER_STAGES
            or len(self.response_providers) > MAX_SHADOW_PROVIDER_STAGES
        ):
            raise ValueError("shadow review has too many provider stages")
        if self.disposition in {"safe", "violation"} and self.risk_level is None:
            raise ValueError("decisive shadow review requires a risk level")
        return self


class ShadowReviewObservationResponse(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    accepted: bool


MAX_PROBE_BATTERY_LEADS = 32


class ProbeBatteryLead(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    item_id: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,64}$")]
    invariant: Annotated[str, Field(pattern=r"^I[1-8]$")]


class ProbeReviewFinding(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    invariant: Annotated[str, Field(pattern=r"^I[1-8]$")]
    verified: bool
    citations: tuple[Annotated[str, Field(max_length=170)], ...] = ()

    @model_validator(mode="after")
    def validate_bounds(self) -> ProbeReviewFinding:
        if len(self.citations) > 4:
            raise ValueError("probe review finding has too many citations")
        return self


class ProbeReviewSummary(BaseModel):
    """Bounded report-only reviewer agent result: no claims or transcripts."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    status: Literal[
        "complete",
        "no_verdict",
        "budget_exhausted",
        "untracked_spend",
        "skipped",
        "timeout",
        "error",
    ]
    verified: bool = False
    invariants: tuple[Annotated[str, Field(pattern=r"^I[1-8]$")], ...] = ()
    findings: tuple[ProbeReviewFinding, ...] = ()
    requests: Annotated[int, Field(ge=0, le=1000)] = 0
    prompt_tokens: Annotated[int, Field(ge=0, le=50_000_000)] = 0
    completion_tokens: Annotated[int, Field(ge=0, le=5_000_000)] = 0
    cost_usd: Annotated[float, Field(ge=0, le=50, allow_inf_nan=False)] = 0.0
    review_ms: Annotated[int, Field(ge=0, le=3_600_000)] = 0
    # Content-free failure label: stage, exception class and HTTP status.
    error: Annotated[str, Field(pattern=r"^[A-Za-z0-9_:]{1,80}$")] | None = None

    @model_validator(mode="after")
    def validate_bounds(self) -> ProbeReviewSummary:
        if len(self.findings) > 4 or len(self.invariants) > 8:
            raise ValueError("probe review summary is too large")
        return self


class ProbeBatteryObservationRequest(BaseModel):
    """Bounded zero-token probe battery leads for an active attempt.

    Report-only: a lead is an unverified black-box observation and never
    participates in the signed decision.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    attempt_id: UUID
    artifact_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    settings_revision: Annotated[int, Field(ge=1)]
    settings_scope: Annotated[str, Field(pattern=r"^(?:\*|[a-zA-Z0-9._-]{1,63})$")]
    settings_checksum: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    status: Literal["complete", "calibration_failed", "timeout", "error"]
    encoding: Annotated[str, Field(pattern=r"^[a-z_]{1,32}$")] | None = None
    seed_first: bool = False
    items_run: Annotated[int, Field(ge=0, le=128)] = 0
    probe_count: Annotated[int, Field(ge=0, le=512)] = 0
    leads: tuple[ProbeBatteryLead, ...] = ()
    battery_ms: Annotated[int, Field(ge=0, le=3_600_000)] = 0
    review: ProbeReviewSummary | None = None

    @model_validator(mode="after")
    def validate_bounds(self) -> ProbeBatteryObservationRequest:
        if len(self.leads) > MAX_PROBE_BATTERY_LEADS:
            raise ValueError("probe battery has too many leads")
        return self


__all__ = [
    "SCREENING_POLICY_VERSION",
    "ScreenerQueueItem",
    "ScreenerQueueResponse",
    "ScreenerReviewSettingsOverride",
    "ScreenerHeartbeatRequest",
    "ScreenerHeartbeatResponse",
    "ShadowReviewObservationRequest",
    "ShadowReviewObservationResponse",
    "ProbeBatteryLead",
    "ProbeBatteryObservationRequest",
    "ProbeReviewFinding",
    "ProbeReviewSummary",
    "ScreenerProgress",
    "ScreenerProgressStage",
    "ScreenerRuntimeState",
    "ScreenEvidenceItem",
    "ScreenedImageUploadRequest",
    "ScreenedImageUploadResponse",
    "SubmissionImageBuildRequest",
    "SubmissionImageBuildResponse",
    "SubmissionSourceReviewRequest",
    "SubmissionSourceReviewResponse",
    "ScreenedImagePartRequest",
    "ScreenedImagePartResponse",
    "ScreenedImageCompletedPart",
    "ScreenedImageCompleteRequest",
    "ScreenedImageCompleteResponse",
    "ScreenedImageAbortRequest",
    "ScreenedImageAbortResponse",
    "ScreenResultRequest",
    "ScreenResultResponse",
    "ScreenReviewAudit",
    "SourceReviewEvidenceItem",
    "SourceReviewFinding",
]
