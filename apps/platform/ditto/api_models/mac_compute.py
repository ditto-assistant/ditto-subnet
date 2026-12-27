"""Wire models for SN118 Shadow-Mode Mac Compute Sub-IM (v2).

All wire models use ``ConfigDict(extra="ignore")`` for forward-compatible
rolling upgrades. While ``mode`` is ``"off"`` or ``"shadow"`` (the default),
``live_emissions_active`` is strictly ``False`` and ``live_weight_bps`` is
strictly ``0`` across every node and hotkey.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MacComputeMode = Literal["off", "shadow", "hybrid", "enforce"]
MacComputeTier = Literal["tier1", "tier2", "tier2-mdm"]
MacComputeNodeSource = Literal["ditto_desktop_sidecar", "standalone_miner"]
MacComputeKeyBacking = Literal["secure-enclave", "software-fallback"]
MacComputeNodeStatus = Literal["active", "offline", "paused", "drained", "revoked"]
# Where a node says its jobs run. Only ``virtual-machine`` separates a job from the
# operator's account; ``unattested`` covers runners too old to report it.
MacComputeJobIsolation = Literal["virtual-machine", "os-sandbox", "none", "unattested"]
MacComputeProbeType = Literal["liveness", "attestation", "benchmark", "network"]
MacComputeLeaseOutcomeType = Literal[
    "lease_completed",
    "lease_failed_start",
    "lease_node_lost",
    "lease_graceful_drain",
]

BASIS_POINT_SCALE = 10_000
HEX64_PATTERN = r"^[0-9a-f]{64}$"
DEFAULT_EXPECTED_TEAM_ID = "HS4W876DT9"
DEFAULT_V126_BINARY_SHA256 = (
    "04509447560686e51966dac12f2f5f6f5ba6177ae4a2852a2c871aea20937201"
)
DEFAULT_V1261_BINARY_SHA256 = (
    "65638d4cf2e83ce0b9ee678606142fd2a34fe2f455fa5ea4f5580f782cae3198"
)
DEFAULT_ALLOWED_BINARY_SHA256S: tuple[str, ...] = (
    DEFAULT_V1261_BINARY_SHA256,
    DEFAULT_V126_BINARY_SHA256,
)

_Hex64 = Annotated[str, Field(pattern=HEX64_PATTERN)]
# No whitespace or control characters: the hotkey is a line in a signed message.
_Hotkey = Annotated[str, Field(pattern=r"^[!-~]{1,128}$")]
_Bps = Annotated[int, Field(ge=0, le=BASIS_POINT_SCALE)]


def _require_finite(value: float | None, field_name: str) -> float | None:
    if value is not None and not math.isfinite(value):
        raise ValueError(f"{field_name} must be finite")
    return value


def mac_compute_settings_confirmation(mode: MacComputeMode) -> str:
    """Exact confirmation phrase required to mutate Mac Compute IM settings."""
    return f"APPLY MAC COMPUTE {mode.upper()}"


class MacComputeScoringParams(BaseModel):
    """Audit-logged, operator-configurable parameters for Mac Compute IM v2.

    All floats are strictly finite and bounded so operators can tune weights
    via Backroom without redeploys while preserving monotonic anti-gaming caps.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    # Hardware & capacity scoring
    capacity_gflops_weight: Annotated[
        float, Field(ge=0.0, le=1.0, allow_inf_nan=False)
    ] = 0.45
    capacity_ram_weight: Annotated[
        float, Field(ge=0.0, le=1.0, allow_inf_nan=False)
    ] = 0.30
    capacity_slot_weight: Annotated[
        float, Field(ge=0.0, le=1.0, allow_inf_nan=False)
    ] = 0.25
    capacity_max_gflops_norm: Annotated[
        float, Field(ge=1.0, le=20.0, allow_inf_nan=False)
    ] = 6.0
    capacity_max_ram_norm: Annotated[
        float, Field(ge=1.0, le=32.0, allow_inf_nan=False)
    ] = 8.0
    capacity_max_slot_norm: Annotated[
        float, Field(ge=1.0, le=8.0, allow_inf_nan=False)
    ] = 1.0
    capacity_slot_avail_floor: Annotated[
        float, Field(ge=0.1, le=1.0, allow_inf_nan=False)
    ] = 0.50
    tier2_mdm_bonus: Annotated[float, Field(ge=1.0, le=1.5, allow_inf_nan=False)] = 1.05

    # Multi-window uptime & continuity
    uptime_24h_weight: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)] = (
        0.35
    )
    uptime_7d_weight: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)] = (
        0.65
    )
    uptime_streak_ramp_hours: Annotated[
        float, Field(ge=1.0, le=720.0, allow_inf_nan=False)
    ] = 72.0
    uptime_streak_floor: Annotated[
        float, Field(ge=0.05, le=1.0, allow_inf_nan=False)
    ] = 0.45
    uptime_restart_penalty_rate: Annotated[
        float, Field(ge=0.0, le=0.9, allow_inf_nan=False)
    ] = 0.12
    uptime_restart_floor: Annotated[
        float, Field(ge=0.05, le=1.0, allow_inf_nan=False)
    ] = 0.25
    uptime_floor: Annotated[float, Field(ge=0.01, le=1.0, allow_inf_nan=False)] = 0.15

    # Verified network quality (RTT, jitter, upload/download throughput)
    network_latency_weight: Annotated[
        float, Field(ge=0.0, le=1.0, allow_inf_nan=False)
    ] = 0.35
    network_jitter_weight: Annotated[
        float, Field(ge=0.0, le=1.0, allow_inf_nan=False)
    ] = 0.15
    network_upload_weight: Annotated[
        float, Field(ge=0.0, le=1.0, allow_inf_nan=False)
    ] = 0.30
    network_download_weight: Annotated[
        float, Field(ge=0.0, le=1.0, allow_inf_nan=False)
    ] = 0.20
    network_latency_good_ms: Annotated[
        float, Field(ge=1.0, le=500.0, allow_inf_nan=False)
    ] = 25.0
    network_latency_bad_ms: Annotated[
        float, Field(ge=10.0, le=5000.0, allow_inf_nan=False)
    ] = 250.0
    network_jitter_good_ms: Annotated[
        float, Field(ge=0.5, le=200.0, allow_inf_nan=False)
    ] = 5.0
    network_jitter_bad_ms: Annotated[
        float, Field(ge=2.0, le=1000.0, allow_inf_nan=False)
    ] = 60.0
    network_upload_target_mbps: Annotated[
        float, Field(ge=10.0, le=100_000.0, allow_inf_nan=False)
    ] = 500.0
    network_download_target_mbps: Annotated[
        float, Field(ge=10.0, le=100_000.0, allow_inf_nan=False)
    ] = 500.0
    network_unprobed_factor: Annotated[
        float, Field(ge=0.1, le=1.0, allow_inf_nan=False)
    ] = 0.65
    network_floor: Annotated[float, Field(ge=0.05, le=1.0, allow_inf_nan=False)] = 0.20
    network_ewma_alpha: Annotated[
        float, Field(ge=0.05, le=0.95, allow_inf_nan=False)
    ] = 0.30

    # Lease execution reliability & time-decaying mid-lease drop slash
    reliability_node_lost_slash: Annotated[
        float, Field(ge=0.0, le=0.95, allow_inf_nan=False)
    ] = 0.45
    reliability_node_lost_halflife_hours: Annotated[
        float, Field(ge=1.0, le=720.0, allow_inf_nan=False)
    ] = 72.0
    reliability_failed_start_penalty: Annotated[
        float, Field(ge=0.0, le=0.5, allow_inf_nan=False)
    ] = 0.08
    reliability_failed_start_halflife_hours: Annotated[
        float, Field(ge=1.0, le=720.0, allow_inf_nan=False)
    ] = 24.0
    reliability_completion_bonus_cap: Annotated[
        float, Field(ge=0.0, le=0.5, allow_inf_nan=False)
    ] = 0.10
    reliability_completion_bonus_step: Annotated[
        float, Field(ge=0.0, le=0.1, allow_inf_nan=False)
    ] = 0.005
    reliability_floor: Annotated[float, Field(ge=0.01, le=1.0, allow_inf_nan=False)] = (
        0.05
    )

    # Synthetic verification probes
    probe_floor: Annotated[float, Field(ge=0.05, le=1.0, allow_inf_nan=False)] = 0.25
    probe_unprobed_base: Annotated[
        float, Field(ge=0.1, le=1.0, allow_inf_nan=False)
    ] = 0.75

    # Anti-Sybil per-hotkey concentration normalization
    hotkey_diminishing_returns_start: Annotated[int, Field(ge=1, le=256)] = 8
    hotkey_diminishing_returns_exponent: Annotated[
        float, Field(ge=0.2, le=1.0, allow_inf_nan=False)
    ] = 0.85

    @model_validator(mode="after")
    def _validate_relations(self) -> MacComputeScoringParams:
        if (
            self.capacity_gflops_weight
            + self.capacity_ram_weight
            + self.capacity_slot_weight
            <= 0.0
        ):
            raise ValueError("capacity sub-weights must sum to > 0")
        if self.uptime_24h_weight + self.uptime_7d_weight <= 0.0:
            raise ValueError("uptime sub-weights must sum to > 0")
        if (
            self.network_latency_weight
            + self.network_jitter_weight
            + self.network_upload_weight
            + self.network_download_weight
            <= 0.0
        ):
            raise ValueError("network sub-weights must sum to > 0")
        if self.network_latency_bad_ms <= self.network_latency_good_ms:
            raise ValueError(
                "network_latency_bad_ms must be greater than network_latency_good_ms"
            )
        if self.network_jitter_bad_ms <= self.network_jitter_good_ms:
            raise ValueError(
                "network_jitter_bad_ms must be greater than network_jitter_good_ms"
            )
        return self


class MacComputeScoreBreakdown(BaseModel):
    """Per-component IM v2 score decomposition for node observability."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    formula_version: Literal["v2"] = "v2"
    policy_eligible: bool = False
    capacity_factor: float = 0.0
    uptime_factor: float = 0.0
    network_factor: float = 0.0
    reliability_factor: float = 0.0
    probe_factor: float = 0.0
    sybil_factor: float = 1.0
    composite_score: float = 0.0
    uptime_24h_ratio: float = 0.0
    uptime_7d_ratio: float = 0.0
    uptime_streak_multiplier: float = 0.0
    uptime_restart_multiplier: float = 1.0
    network_probed: bool = False
    decayed_node_lost_faults: float = 0.0
    decayed_failed_start_faults: float = 0.0


class MacComputeSettingsValues(BaseModel):
    """Operator-controlled policy stored in ``mac_compute_im_settings``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    mode: MacComputeMode = "shadow"
    shadow_emission_share_bps: _Bps = 1000
    expected_team_id: Annotated[str, Field(min_length=1, max_length=64)] = (
        DEFAULT_EXPECTED_TEAM_ID
    )
    allowed_binary_sha256s: list[str] = Field(
        default_factory=lambda: list(DEFAULT_ALLOWED_BINARY_SHA256S)
    )
    require_strict_mdm: bool = False
    min_tier: MacComputeTier = "tier2"
    scoring_params: MacComputeScoringParams = Field(
        default_factory=MacComputeScoringParams
    )

    @field_validator("allowed_binary_sha256s")
    @classmethod
    def _normalize_sha_list(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in value:
            digest = raw.strip().lower()
            if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                raise ValueError(
                    f"allowed_binary_sha256s entries must be 64-char lowercase hex, "
                    f"got {raw!r}"
                )
            if digest not in seen:
                seen.add(digest)
                normalized.append(digest)
        return normalized


class MacComputeSettingsRevisionRow(BaseModel):
    """Single audit-logged revision of ``mac_compute_im_settings``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    version: int
    settings: MacComputeSettingsValues
    reason: str
    actor: str
    created_at: datetime


class MacComputeSettingsView(BaseModel):
    """Read view of ``mac_compute_im_settings`` singleton plus audit history."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    version: int
    settings: MacComputeSettingsValues
    live_emissions_active: bool
    updated_by: str | None = None
    updated_at: datetime | None = None
    confirmation_hint: str
    history: list[MacComputeSettingsRevisionRow] = Field(default_factory=list)


class MacComputeSettingsUpdate(BaseModel):
    """CAS-guarded operator mutation of Mac Compute Sub-IM settings."""

    model_config = ConfigDict(extra="ignore")

    expected_version: Annotated[int, Field(ge=0)]
    settings: MacComputeSettingsValues
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"
    confirmation: Annotated[str, Field(min_length=1, max_length=128)]

    @field_validator("settings")
    @classmethod
    def _needs_an_allowed_runner(
        cls, value: MacComputeSettingsValues
    ) -> MacComputeSettingsValues:
        # Checked on writes only, so an old stored value can still be read and fixed.
        if not value.allowed_binary_sha256s:
            raise ValueError("allowed_binary_sha256s must name at least one runner")
        return value


class MacComputeChallengeRequest(BaseModel):
    """Request a single-use 32-byte hex attestation challenge."""

    model_config = ConfigDict(extra="ignore")

    miner_hotkey: _Hotkey


class MacComputeChallengeResponse(BaseModel):
    """Single-use replay-protected attestation challenge."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    challenge: _Hex64
    miner_hotkey: str
    expires_at: datetime
    ttl_seconds: int


class MacComputeHostCapabilities(BaseModel):
    """Apple Silicon host hardware summary from ``mac-runner probe``."""

    model_config = ConfigDict(extra="ignore")

    chip_model: Annotated[str, Field(min_length=1, max_length=200)] = "Apple Silicon"
    hardware_model: Annotated[str, Field(min_length=1, max_length=128)] = "Mac"
    unified_memory_bytes: Annotated[int, Field(ge=0)] = 0
    total_physical_cores: Annotated[int, Field(ge=0)] = 0
    metal_gflops: Annotated[float, Field(ge=0.0, allow_inf_nan=False)] = 0.0
    max_vm_slots: Annotated[int, Field(ge=0, le=64)] = 2
    available_vm_slots: Annotated[int, Field(ge=0, le=64)] = 2


class MacComputeAttestationReportWire(BaseModel):
    """Wire shape of ``mac-runner`` ``AttestationReport`` JSON.

    ``payload`` is kept as a raw dict so canonical sorted-key JSON signature
    verification matches Swift ``JSONEncoder`` byte-for-byte without injecting
    default/null keys that were omitted when signing.
    """

    model_config = ConfigDict(extra="ignore")

    payload: dict[str, Any]
    publicKeyPEM: Annotated[str | None, Field(default=None, max_length=4096)] = None
    publicKeyBase64: Annotated[str | None, Field(default=None, max_length=1024)] = None
    signatureAlgorithm: Annotated[str, Field(min_length=1, max_length=64)] = (
        "ECDSA-P256-SHA256"
    )
    signatureBase64: Annotated[str, Field(min_length=1, max_length=1024)]


class MacComputeRegisterRequest(BaseModel):
    """Register or re-attest an Apple Silicon node using a signed report."""

    model_config = ConfigDict(extra="ignore")

    miner_hotkey: _Hotkey
    challenge: _Hex64
    source: MacComputeNodeSource = "standalone_miner"
    attestation_report: MacComputeAttestationReportWire
    capabilities: MacComputeHostCapabilities = Field(
        default_factory=MacComputeHostCapabilities
    )


class MacComputeHeartbeatRequest(BaseModel):
    """Liveness/slot heartbeat signed by the node's registered attestation key.

    ``node_id`` and ``miner_hotkey`` are public, so the signature is what proves
    the sender. Uptime is measured by the server and cannot be supplied here.
    """

    model_config = ConfigDict(extra="ignore")

    node_id: Annotated[str, Field(pattern=r"^node-[0-9a-f]{32}$")]
    miner_hotkey: _Hotkey
    available_vm_slots: Annotated[int, Field(ge=0, le=64)]
    max_vm_slots: Annotated[int | None, Field(default=None, ge=0, le=64)] = None
    paused: bool = False
    draining: bool = False
    unscheduled_restart: bool = False
    # Sender's Unix time in milliseconds. Must increase with every heartbeat.
    sequence: Annotated[int, Field(gt=0, le=2**53 - 1)]
    signature_base64: Annotated[str, Field(min_length=1, max_length=1024)]
    # A fresh attestation needs both; the signature covers both.
    challenge: _Hex64 | None = None
    attestation_report: MacComputeAttestationReportWire | None = None

    @model_validator(mode="after")
    def _attestation_is_complete(self) -> MacComputeHeartbeatRequest:
        if (self.challenge is None) != (self.attestation_report is None):
            raise ValueError("challenge and attestation_report must be sent together")
        return self


class MacComputeNodeRow(BaseModel):
    """Public / admin view of a registered Mac Compute node with IM v2 breakdown."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    node_id: str
    node_fingerprint: str
    owner_hotkey: str
    source: MacComputeNodeSource
    key_backing: MacComputeKeyBacking
    chip_model: str
    hardware_model: str
    unified_memory_bytes: int
    total_physical_cores: int
    metal_gflops: float
    max_vm_slots: int
    available_vm_slots: int
    security_tier: MacComputeTier
    tier2_eligible: bool
    tier2_strict_mdm_eligible: bool
    runner_binary_sha256: str | None = None
    team_identifier: str | None = None
    blocking_reasons: list[str] = Field(default_factory=list)
    job_isolation: MacComputeJobIsolation = "unattested"
    status: MacComputeNodeStatus
    last_attestation_at: datetime | None = None
    last_heartbeat_at: datetime | None = None
    uptime_seconds_24h: int
    uptime_seconds_7d: int = 0
    consecutive_uptime_seconds: int = 0
    unscheduled_restarts_7d: int = 0
    network_latency_ewma_ms: float | None = None
    network_latency_p95_ms: float | None = None
    network_jitter_ms: float | None = None
    network_upload_mbps: float | None = None
    network_download_mbps: float | None = None
    last_network_probe_at: datetime | None = None
    lease_completed_count: int = 0
    lease_failed_start_count: int = 0
    lease_node_lost_count: int = 0
    lease_graceful_drain_count: int = 0
    last_node_lost_at: datetime | None = None
    verified_probe_passes: int
    score_breakdown: MacComputeScoreBreakdown = Field(
        default_factory=MacComputeScoreBreakdown
    )
    shadow_score: float
    shadow_weight_bps: int
    live_weight_bps: int = 0


class MacComputeHotkeyWeightRow(BaseModel):
    """Aggregated shadow & live weight per owner hotkey."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    owner_hotkey: str
    node_count: int
    tier2_node_count: int
    total_vm_slots: int
    available_vm_slots: int
    total_metal_gflops: float
    shadow_score: float
    shadow_weight_bps: int
    live_weight_bps: int = 0


class MacComputeLeaderboardResponse(BaseModel):
    """Public Shadow-Mode Mac Compute leaderboard."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    mode: MacComputeMode
    live_emissions_active: bool
    shadow_emission_share_bps: int
    live_emission_share_bps: int
    require_strict_mdm: bool
    min_tier: MacComputeTier
    scoring_params: MacComputeScoringParams = Field(
        default_factory=MacComputeScoringParams
    )
    as_of: datetime
    total_nodes: int
    active_tier2_nodes: int
    total_vm_slots: int
    available_vm_slots: int
    total_metal_gflops: float
    nodes: list[MacComputeNodeRow]
    hotkeys: list[MacComputeHotkeyWeightRow]


class MacComputeStatusResponse(BaseModel):
    """Public or admin summary of Shadow-Mode Mac Compute Sub-IM."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    mode: MacComputeMode
    live_emissions_active: bool
    shadow_emission_share_bps: int
    live_emission_share_bps: int
    expected_team_id: str
    allowed_binary_sha256s: list[str]
    require_strict_mdm: bool
    min_tier: MacComputeTier
    scoring_params: MacComputeScoringParams = Field(
        default_factory=MacComputeScoringParams
    )
    settings_version: int
    as_of: datetime
    total_nodes: int
    active_nodes: int
    active_tier2_nodes: int
    active_strict_mdm_nodes: int
    ditto_desktop_nodes: int
    standalone_miner_nodes: int
    total_vm_slots: int
    available_vm_slots: int
    total_metal_gflops: float
    total_probe_receipts: int
    passed_probe_receipts: int
    total_lease_outcomes: int = 0
    total_lease_node_lost: int = 0
    total_shadow_weight_bps: int
    total_live_weight_bps: int


class MacComputeNodePage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    items: list[MacComputeNodeRow]
    count: int
    limit: int
    offset: int


class MacComputeProbeReceiptRequest(BaseModel):
    """Record a verified synthetic liveness/attestation/benchmark/network probe."""

    model_config = ConfigDict(extra="ignore")

    node_id: Annotated[str, Field(min_length=1, max_length=128)]
    probe_type: MacComputeProbeType
    passed: bool
    challenge: Annotated[str | None, Field(default=None, max_length=128)] = None
    metal_gflops: Annotated[
        float | None, Field(default=None, ge=0.0, allow_inf_nan=False)
    ] = None
    latency_ms: Annotated[
        float | None, Field(default=None, ge=0.0, allow_inf_nan=False)
    ] = None
    jitter_ms: Annotated[
        float | None, Field(default=None, ge=0.0, allow_inf_nan=False)
    ] = None
    upload_mbps: Annotated[
        float | None, Field(default=None, ge=0.0, allow_inf_nan=False)
    ] = None
    download_mbps: Annotated[
        float | None, Field(default=None, ge=0.0, allow_inf_nan=False)
    ] = None
    details: dict[str, Any] = Field(default_factory=dict)
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"

    @field_validator(
        "metal_gflops", "latency_ms", "jitter_ms", "upload_mbps", "download_mbps"
    )
    @classmethod
    def _check_finite(cls, value: float | None, info: Any) -> float | None:
        return _require_finite(value, str(info.field_name))


class MacComputeProbeReceiptRow(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    receipt_id: UUID
    node_id: str
    probe_type: MacComputeProbeType
    passed: bool
    challenge: str | None = None
    metal_gflops: float | None = None
    latency_ms: float | None = None
    jitter_ms: float | None = None
    upload_mbps: float | None = None
    download_mbps: float | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    recorded_by: str
    recorded_at: datetime


class MacComputeLeaseOutcomeRequest(BaseModel):
    """Idempotent lease execution outcome reported by Ditto's Compute Router."""

    model_config = ConfigDict(extra="ignore")

    event_id: Annotated[str, Field(min_length=1, max_length=128)]
    node_id: Annotated[str, Field(min_length=1, max_length=128)]
    lease_id: Annotated[str, Field(min_length=1, max_length=128)]
    outcome: MacComputeLeaseOutcomeType
    duration_seconds: Annotated[
        float | None, Field(default=None, ge=0.0, allow_inf_nan=False)
    ] = None
    occurred_at: datetime | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "compute_router"

    @field_validator("duration_seconds")
    @classmethod
    def _check_duration_finite(cls, value: float | None) -> float | None:
        return _require_finite(value, "duration_seconds")


class MacComputeLeaseOutcomeReport(BaseModel):
    """What Ditto's Compute Router may report about one finished Mac lease."""

    model_config = ConfigDict(extra="ignore")

    event_id: UUID
    node_id: Annotated[str, Field(pattern=r"^node-[0-9a-f]{32}$")]
    lease_id: UUID
    outcome: Literal["lease_completed", "lease_failed_start", "lease_node_lost"]
    duration_seconds: Annotated[
        float | None, Field(default=None, ge=0.0, allow_inf_nan=False)
    ] = None
    occurred_at: datetime
    jobs_completed: Annotated[int, Field(ge=0, le=2**31 - 1)] = 0
    jobs_failed: Annotated[int, Field(ge=0, le=2**31 - 1)] = 0
    # The renter and the Mac's owner are the same person or linked accounts. The
    # result is recorded but never affects the node's score.
    self_requested: bool


class MacComputeLeaseOutcomeRow(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    event_id: str
    node_id: str
    lease_id: str
    outcome: MacComputeLeaseOutcomeType
    duration_seconds: float | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    recorded_by: str
    occurred_at: datetime
    recorded_at: datetime
    idempotent_replay: bool = False
    node_shadow_score: float | None = None
    node_shadow_weight_bps: int | None = None
    node_score_breakdown: MacComputeScoreBreakdown | None = None


class MacComputeLeaseOutcomePage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    items: list[MacComputeLeaseOutcomeRow]
    count: int
    limit: int
    offset: int
