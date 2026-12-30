"""Wire models for the Cathedral eval offload.

Design: ``docs/design/cathedral-eval-offload.md``.

Three audiences:

- the Cathedral eval worker (service token): lease, result, failure;
- validators (hotkey auth): attestation feed and signed verdict reports;
- operators (admin token, via Backroom) and the public status card.

This module depends only on the standard library and pydantic so the
validator can load it by file (see ``ditto/tests/platform_model_context.py``)
or mirror it byte-for-byte. Lease and bundle bodies stay plain JSON objects
here: their schema is owned by ``ditto_cathedral_attestation`` (``LeasePublic``,
``BUNDLE_SCHEMA``), which both sides parse with the same code.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

CathedralEvalMode = Literal["off", "shadow", "canary", "cutover"]
CathedralLeaseStatus = Literal[
    "issued",
    "running",
    "submitted",
    "verified",
    "rejected",
    "infra_failed",
    "expired",
    "requeued",
]
CathedralLeasePurpose = Literal["shadow", "canary", "cutover"]
CathedralVerdict = Literal["verified", "rejected"]

#: The heartbeat protocol that advertises the offline verifier (design §8).
CATHEDRAL_VERIFIER_PROTOCOL: Final = 38
#: KOTH_DETHRONE_Z: the shadow agreement band and the dethrone margin agree.
DEFAULT_SCORE_DIFF_Z: Final = 1.64
#: Ingest cap for one result body. Bundles are ~0.3-2 MB (design §4).
RESULT_MAX_BYTES: Final = 8 * 1024 * 1024
#: Max raw per_case.jsonl bytes the worker reads so base64 (~6.67 MiB) +
#: statement_b64 + evidence always fit under ``RESULT_MAX_BYTES``.
PER_CASE_MAX_BYTES: Final = 5 * 1024 * 1024
VERDICTS_MAX_ITEMS: Final = 200
VERDICTS_MAX_BYTES: Final = 256 * 1024
FEED_MAX_LIMIT: Final = 100
"""The validator asks for at most 100 (``CATHEDRAL_ATTESTATIONS_MAX_PAGE``)."""

_CODE_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
_HEX64_PATTERN = r"^[0-9a-f]{64}$"


class CathedralEvalSettingsValues(BaseModel):
    """The operator knob. Every field has a default; the default is ``off``."""

    model_config = ConfigDict(extra="ignore")

    mode: CathedralEvalMode = "off"
    canary_agent_ids: Annotated[list[UUID], Field(max_length=64)] = Field(
        default_factory=list
    )
    max_concurrent_rooms: Annotated[int, Field(ge=0, le=64)] = 2
    dedicated_hotel_id: Annotated[str | None, Field(min_length=1, max_length=128)] = (
        None
    )
    validator_fallback: bool = True
    fallback_after_minutes: Annotated[int, Field(ge=1, le=10080)] = 60
    score_diff_z: Annotated[float, Field(gt=0, le=10)] = DEFAULT_SCORE_DIFF_Z
    runner_policy: dict[str, Any] | None = Field(
        default=None,
        description=(
            "RunnerPolicy JSON (ditto.sn118.cathedral_runner_policy.v1). "
            "Required for any mode other than off; Platform parses it with the "
            "shared verifier before saving."
        ),
    )
    shadow_sample_per_hour: Annotated[int, Field(ge=0, le=120)] = 4
    replicates_per_agent: Annotated[int, Field(ge=1, le=3)] = Field(
        default=3,
        description=(
            "Weight-eligible Cathedral replicates per agent in canary/cutover. "
            "Default 3 (median-of-three for legacy KotH); values below 3 "
            "(e.g. 1 for fast single-pass Stage-1 qualification) are allowed "
            "only when popi_settings.mode == 'enforce'."
        ),
    )


class CathedralEvalSettingsView(BaseModel):
    settings: CathedralEvalSettingsValues
    defaults: CathedralEvalSettingsValues
    version: int
    updated_by: str | None = None
    updated_at: datetime | None = None
    runner_policy_digest: str | None = None
    room_command_sha256: str | None = None
    confirmation_hint: str


class CathedralEvalSettingsUpdate(BaseModel):
    expected_version: Annotated[int, Field(ge=0)]
    settings: CathedralEvalSettingsValues
    # Operator reasons are bounded below only (see test_factory).
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=320)]
    confirmation: Annotated[str, Field(min_length=1, max_length=128)]

    @field_validator("reason", "actor")
    @classmethod
    def _strip(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


def settings_confirmation(mode: str) -> str:
    """The exact phrase a settings write must carry."""
    return f"APPLY CATHEDRAL EVAL {mode.upper()}"


def lease_requeue_confirmation(lease_id: str) -> str:
    """The exact phrase a manual lease requeue must carry."""
    return f"REQUEUE CATHEDRAL LEASE {lease_id}"


class CathedralLeaseRequeueRequest(BaseModel):
    """Explicit operator action to release a failed/expired lease slot."""

    model_config = ConfigDict(extra="ignore")

    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=320)]
    confirmation: Annotated[str, Field(min_length=1, max_length=128)]

    @field_validator("reason", "actor")
    @classmethod
    def _strip(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class CathedralLeaseRequeueResponse(BaseModel):
    lease_id: str
    agent_id: UUID
    bench_version: int
    previous_status: Literal["infra_failed", "expired"]
    lease_status: Literal["requeued"]
    actor: str
    reason: str
    requeued_at: datetime


class CathedralEvalSettingsAuditRow(BaseModel):
    id: int
    version: int
    actor: str
    reason: str
    before: dict[str, Any]
    after: dict[str, Any]
    created_at: datetime


class CathedralEvalSettingsAuditPage(BaseModel):
    items: list[CathedralEvalSettingsAuditRow]
    count: int
    limit: int
    offset: int


# ─── Worker ──────────────────────────────────────────────────────────────────


class CathedralLeaseRequest(BaseModel):
    worker_id: Annotated[str, Field(min_length=1, max_length=128)]


class CathedralLeaseResponse(BaseModel):
    """One issued lease, in the shape the Cathedral eval worker (#3821) reads."""

    lease: dict[str, Any] = Field(description="LeasePublic.to_json().")
    runner_policy: dict[str, Any] = Field(description="RunnerPolicy.to_json().")
    room_input_b64: str = Field(
        description=(
            "Base64 of the exact lease.json bytes the room reads "
            "(ditto.sn118.cathedral_room_input.v1): the LeasePublic fields at "
            "the top level plus runner_policy, job (the JobResponse a validator "
            "would lease), artifact, inference_exchange {url, token} and "
            "optional scorer endpoints. Its SHA-256 is the statement's "
            "lease_bundle_sha256. Never served to validators."
        )
    )


class CathedralExchangeRequest(BaseModel):
    """The room binds its lease's grant to its in-scorer broker key.

    Authenticated by the lease-scoped bearer from ``room_input_b64``
    (``inference_exchange.token``), not by a validator hotkey.
    """

    lease_id: Annotated[str, Field(pattern=r"^cel_[0-9a-f]{32}$")]
    grant_id: UUID
    broker_public_key: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43}=?$")]
    nonce: UUID
    requested_at: datetime

    @field_validator("requested_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("requested_at must include a timezone")
        return value


class CathedralResultRequest(BaseModel):
    bundle: dict[str, Any]


class CathedralResultResponse(BaseModel):
    lease_id: str
    bundle_sha256: str
    platform_verdict: CathedralVerdict
    rejection_code: str | None = None
    detail: str | None = None
    lease_status: CathedralLeaseStatus


class CathedralFailureRequest(BaseModel):
    code: Annotated[str, Field(pattern=_CODE_PATTERN)]
    detail: Annotated[str | None, Field(max_length=2000)] = None


class CathedralFailureResponse(BaseModel):
    lease_id: str
    lease_status: CathedralLeaseStatus


# ─── Validator ───────────────────────────────────────────────────────────────


class CathedralAttestationFeedItem(BaseModel):
    cursor: str = Field(description="Opaque; pass the page's next_cursor.")
    lease: dict[str, Any] = Field(description="LeasePublic.to_json().")
    runner_policy: dict[str, Any]
    bundle: dict[str, Any]
    bundle_sha256: str
    platform_verdict: CathedralVerdict


class CathedralAttestationFeed(BaseModel):
    items: list[CathedralAttestationFeedItem]
    next_cursor: str | None = Field(
        default=None,
        description="Opaque; pass as ``after``. Null (or a short page) ends paging.",
    )


class CathedralVerdictReport(BaseModel):
    """One element of the bare JSON array ``POST .../verdicts`` takes."""

    bundle_sha256: Annotated[str, Field(pattern=_HEX64_PATTERN)]
    verdict: CathedralVerdict
    code: Annotated[str | None, Field(pattern=_CODE_PATTERN)] = None


class CathedralVerdictsResponse(BaseModel):
    accepted: int
    unknown_bundles: list[str]


# ─── Admin and public reads ──────────────────────────────────────────────────


class CathedralLeaseRow(BaseModel):
    lease_id: str
    agent_id: UUID
    miner_hotkey: str
    bench_version: int
    seed: int
    replicate: int
    purpose: CathedralLeasePurpose
    status: CathedralLeaseStatus
    weight_eligible: bool
    worker_id: str
    dueling_season_id: str | None = None
    issued_at: int
    deadline: int
    failure_code: str | None = None
    failure_detail: str | None = None
    created_at: datetime
    finished_at: datetime | None = None


class CathedralLeasePage(BaseModel):
    items: list[CathedralLeaseRow]
    count: int
    limit: int
    offset: int


class CathedralAttestationRow(BaseModel):
    id: int
    lease_id: str
    agent_id: UUID
    bench_version: int
    purpose: CathedralLeasePurpose
    bundle_sha256: str
    platform_verdict: CathedralVerdict
    rejection_code: str | None = None
    detail: str | None = None
    verifier_package_version: str
    composite: float | None = None
    composite_stderr: float | None = None
    cost_usd: float | None = None
    wall_ms: int | None = None
    hotel: str | None = None
    measurement: str | None = None
    tenancy: str | None = None
    validator_verified: int = 0
    validator_rejected: int = 0
    created_at: datetime


class CathedralAttestationPage(BaseModel):
    items: list[CathedralAttestationRow]
    count: int
    limit: int
    offset: int


class CathedralValidatorVerdictRow(BaseModel):
    validator_hotkey: str
    verdict: CathedralVerdict
    code: str | None = None
    protocol: int | None = None
    reported_at: datetime


class CathedralAttestationDetail(BaseModel):
    attestation: CathedralAttestationRow
    lease: dict[str, Any]
    runner_policy: dict[str, Any]
    statement: dict[str, Any] | None = Field(
        default=None, description="Decoded statement.json, when it parses."
    )
    validator_verdicts: list[CathedralValidatorVerdictRow]
    bundle_bytes: int


class CathedralShadowDiffRow(BaseModel):
    agent_id: UUID
    bench_version: int
    cathedral_composite: float
    cathedral_stderr: float
    validator_median_composite: float
    validator_stderr: float
    validator_scores: int
    diff: float
    z: float | None = None
    within: bool


class CathedralShadowSummary(BaseModel):
    n_agents: int
    n_within: int
    pct_within: float | None = None
    mean_diff: float | None = None
    mean_diff_ci95: tuple[float, float] | None = None
    verifier_disagreements: int
    score_diff_z: float


class CathedralShadowDiffs(BaseModel):
    summary: CathedralShadowSummary
    rows: list[CathedralShadowDiffRow]
    count: int
    limit: int
    offset: int


class CathedralVerifierFleetRow(BaseModel):
    validator_hotkey: str
    verified: int
    rejected: int
    disagreements: int
    last_reported_at: datetime | None = None
    last_report_protocol: int | None = None
    heartbeat_protocol: int | None = None
    heartbeat_seen_at: datetime | None = None
    verifier_mode: str | None = Field(
        default=None,
        description="Heartbeat cathedral_verifier.mode (off|shadow|enforce).",
    )
    supports_verifier: bool
    cutover_ready: bool = Field(
        default=False, description="Protocol >= 38 and verifier mode enforce."
    )


class CathedralVerifierFleet(BaseModel):
    required_protocol: int
    required_mode: Literal["enforce"] = "enforce"
    live_validators: int
    live_supporting: int = Field(description="Live at protocol >= 38.")
    live_enforcing: int = Field(description="Live at protocol >= 38 in enforce.")
    fleet_ready: bool = Field(
        description=(
            "Every recently-live weight setter is at protocol >= 38 with its "
            "verifier in enforce: the cutover gate. No force."
        )
    )
    rows: list[CathedralVerifierFleetRow]


class CathedralPublicStatus(BaseModel):
    mode: CathedralEvalMode
    verified_count: int
    rejected_count: int
    last_verified_at: datetime | None = None
    shadow_agents_compared: int
    shadow_agreement_rate: float | None = None


class CathedralPublicAgentStatus(BaseModel):
    agent_id: UUID
    mode: CathedralEvalMode
    verified: int
    rejected: int
    pending: int
    latest_bundle_sha256: str | None = None
    latest_verdict: CathedralVerdict | None = None
    latest_at: datetime | None = None
