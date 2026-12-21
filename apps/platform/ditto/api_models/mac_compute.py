"""Wire models for SN118 Shadow-Mode Mac Compute Sub-IM.

All wire models use ``ConfigDict(extra="ignore")`` for forward-compatible
rolling upgrades. While ``mode`` is ``"off"`` or ``"shadow"`` (the default),
``live_emissions_active`` is strictly ``False`` and ``live_weight_bps`` is
strictly ``0`` across every node and hotkey.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

MacComputeMode = Literal["off", "shadow", "hybrid", "enforce"]
MacComputeTier = Literal["tier1", "tier2", "tier2-mdm"]
MacComputeNodeSource = Literal["ditto_desktop_sidecar", "standalone_miner"]
MacComputeKeyBacking = Literal["secure-enclave", "software-fallback"]
MacComputeNodeStatus = Literal["active", "paused", "drained", "revoked"]
MacComputeProbeType = Literal["liveness", "attestation", "benchmark"]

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
_Bps = Annotated[int, Field(ge=0, le=BASIS_POINT_SCALE)]


def mac_compute_settings_confirmation(mode: MacComputeMode) -> str:
    """Exact confirmation phrase required to mutate Mac Compute IM settings."""
    return f"APPLY MAC COMPUTE {mode.upper()}"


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


class MacComputeSettingsView(BaseModel):
    """Read view of ``mac_compute_im_settings`` singleton."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    version: int
    settings: MacComputeSettingsValues
    live_emissions_active: bool
    updated_by: str | None = None
    updated_at: datetime | None = None
    confirmation_hint: str


class MacComputeSettingsUpdate(BaseModel):
    """CAS-guarded operator mutation of Mac Compute Sub-IM settings."""

    model_config = ConfigDict(extra="ignore")

    expected_version: Annotated[int, Field(ge=0)]
    settings: MacComputeSettingsValues
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"
    confirmation: Annotated[str, Field(min_length=1, max_length=128)]


class MacComputeChallengeRequest(BaseModel):
    """Request a single-use 32-byte hex attestation challenge."""

    model_config = ConfigDict(extra="ignore")

    miner_hotkey: Annotated[str, Field(min_length=1, max_length=128)]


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
    metal_gflops: Annotated[float, Field(ge=0.0)] = 0.0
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

    miner_hotkey: Annotated[str, Field(min_length=1, max_length=128)]
    challenge: _Hex64
    source: MacComputeNodeSource = "standalone_miner"
    attestation_report: MacComputeAttestationReportWire
    capabilities: MacComputeHostCapabilities = Field(
        default_factory=MacComputeHostCapabilities
    )


class MacComputeHeartbeatRequest(BaseModel):
    """Periodic liveness/slot heartbeat with optional fresh attestation."""

    model_config = ConfigDict(extra="ignore")

    node_id: Annotated[str, Field(min_length=1, max_length=128)]
    miner_hotkey: Annotated[str, Field(min_length=1, max_length=128)]
    available_vm_slots: Annotated[int, Field(ge=0, le=64)]
    max_vm_slots: Annotated[int | None, Field(default=None, ge=0, le=64)] = None
    paused: bool = False
    uptime_seconds_24h: Annotated[int | None, Field(default=None, ge=0, le=86400)] = (
        None
    )
    metal_gflops: Annotated[float | None, Field(default=None, ge=0.0)] = None
    challenge: _Hex64 | None = None
    attestation_report: MacComputeAttestationReportWire | None = None


class MacComputeNodeRow(BaseModel):
    """Public / admin view of a registered Mac Compute node."""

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
    status: MacComputeNodeStatus
    last_attestation_at: datetime | None = None
    last_heartbeat_at: datetime | None = None
    uptime_seconds_24h: int
    verified_probe_passes: int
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
    total_shadow_weight_bps: int
    total_live_weight_bps: int


class MacComputeNodePage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    items: list[MacComputeNodeRow]
    count: int
    limit: int
    offset: int


class MacComputeProbeReceiptRequest(BaseModel):
    """Record a synthetic liveness/attestation/benchmark probe receipt."""

    model_config = ConfigDict(extra="ignore")

    node_id: Annotated[str, Field(min_length=1, max_length=128)]
    probe_type: MacComputeProbeType
    passed: bool
    challenge: Annotated[str | None, Field(default=None, max_length=128)] = None
    metal_gflops: Annotated[float | None, Field(default=None, ge=0.0)] = None
    latency_ms: Annotated[float | None, Field(default=None, ge=0.0)] = None
    details: dict[str, Any] = Field(default_factory=dict)
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"


class MacComputeProbeReceiptRow(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    receipt_id: UUID
    node_id: str
    probe_type: MacComputeProbeType
    passed: bool
    challenge: str | None = None
    metal_gflops: float | None = None
    latency_ms: float | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    recorded_by: str
    recorded_at: datetime
