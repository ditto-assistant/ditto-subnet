"""Wire models for SN118 Proof of Product Improvement (PoPI / PoBI).

All wire models use ``ConfigDict(extra="ignore")`` for forward-compatible
rolling upgrades. Private backend internals are never stored or returned in any
model here; private-repo merges are referenced solely by opaque SHA-256 commit
attestations alongside public blog post URLs and miner source SHA-256s.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PopiMode = Literal["off", "shadow", "hybrid", "enforce"]
PopiTrack = Literal["agent", "generator", "mac_runner_security"]
PopiDisclosureChannel = Literal["public", "private_advisory_or_encrypted_submission"]
PopiTaperCurve = Literal["power_law", "exponential"]
PopiImpactTier = Literal["T1", "T2", "T3"]
PopiCouncilStatus = Literal[
    "accepted",
    "rejected",
    "needs_tiebreaker",
    "needs_human_review",
    "gate_only",
]
PopiRejectionCode = Literal[
    "BELOW_RESEARCHABILITY_GATE",
    "ALREADY_SHIPPED_IN_PRODUCT",
    "OVERFIT_OR_BENCH_SPECIFIC",
    "NO_MATERIAL_NOVELTY",
    "HARNESS_ONLY_OPTIMIZATION",
]

BASIS_POINT_SCALE = 10_000
HEX64_PATTERN = r"^[0-9a-f]{64}$"
SLUG_PATTERN = r"^[a-z0-9][a-z0-9_-]{1,95}$"
SEMVER_PATTERN = r"^\d+\.\d+\.\d+$"

DEFAULT_TIER_CREDITS: dict[PopiImpactTier, float] = {
    "T1": 1.0,
    "T2": 3.0,
    "T3": 8.0,
}

MAC_RUNNER_SECURITY_TARGET_REPO = "ditto-assistant/mac-runner"
PRIVATE_DISCLOSURE_CHANNEL: PopiDisclosureChannel = (
    "private_advisory_or_encrypted_submission"
)


class PopiSecurityRubricTier(BaseModel):
    """One severity tier in the PoPI mac_runner_security pentest rubric."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    tier: PopiImpactTier
    credits: float
    severity: str
    summary: str


class PopiSecurityTrackPolicy(BaseModel):
    """Authoritative PoPI policy & responsible disclosure rules for mac-runner."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    track: Literal["mac_runner_security"] = "mac_runner_security"
    title: str = "Mac Runner Security & Pentest"
    target_repo: str = MAC_RUNNER_SECURITY_TARGET_REPO
    disclosure_channel: PopiDisclosureChannel = PRIVATE_DISCLOSURE_CHANNEL
    reproducible_poc_required: bool = True
    private_until_fix_merged: bool = True
    tier_rubric: list[PopiSecurityRubricTier] = Field(
        default_factory=lambda: [
            PopiSecurityRubricTier(
                tier="T1",
                credits=1.0,
                severity="Low / Medium",
                summary=(
                    "Verified Low/Medium hardening PR or defense-in-depth fix in "
                    "ditto-assistant/mac-runner (with regression test)."
                ),
            ),
            PopiSecurityRubricTier(
                tier="T2",
                credits=3.0,
                severity="High",
                summary=(
                    "Verified High-severity vulnerability + PoC/fix (e.g., sidecar "
                    "auth/CSRF bypass, pf network leak, host-integrity spoofing, "
                    "race bypassing 2-VM cap)."
                ),
            ),
            PopiSecurityRubricTier(
                tier="T3",
                credits=8.0,
                severity="Critical",
                summary=(
                    "Verified Critical Tier 2 bypass / VM isolation escape / "
                    "operator-reads-renter-memory or renter-escapes-to-host "
                    "vulnerability + reproducible PoC + fix."
                ),
            ),
        ]
    )


MAC_RUNNER_SECURITY_TRACK_POLICY = PopiSecurityTrackPolicy()

_Hex64 = Annotated[str, Field(pattern=HEX64_PATTERN)]
_Slug = Annotated[str, Field(pattern=SLUG_PATTERN)]
_Semver = Annotated[str, Field(pattern=SEMVER_PATTERN, max_length=64)]
_Bps = Annotated[int, Field(ge=0, le=BASIS_POINT_SCALE)]


def popi_settings_confirmation(mode: PopiMode) -> str:
    """Exact confirmation phrase required to mutate PoPI settings."""
    return f"APPLY POPI {mode.upper()}"


class PopiSettingsValues(BaseModel):
    """Complete operator-controlled PoPI policy stored in ``popi_settings``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    mode: PopiMode = "off"
    hybrid_popi_share_bps: _Bps = 5000
    agent_popi_share_bps: _Bps = 6400
    generator_pobi_share_bps: _Bps = 1600
    security_popi_share_bps: _Bps = 800
    gate_slice_share_bps: _Bps = 1200
    agent_target_active_credits: Annotated[float, Field(gt=0.0, le=100_000.0)] = 10.0
    generator_target_active_credits: Annotated[float, Field(gt=0.0, le=100_000.0)] = 4.0
    security_target_active_credits: Annotated[float, Field(gt=0.0, le=100_000.0)] = 4.0
    gate_target_active_submissions: Annotated[int, Field(ge=1, le=10_000)] = 5
    min_burn_bps: _Bps = 0
    taper_curve: PopiTaperCurve = "power_law"
    taper_tau_days: Annotated[float, Field(gt=0.0, le=3650.0)] = 30.0
    taper_power_p: Annotated[float, Field(gt=0.0, le=10.0)] = 1.5
    taper_half_life_days: Annotated[float, Field(gt=0.0, le=3650.0)] = 45.0
    tier_credits: dict[PopiImpactTier, Annotated[float, Field(gt=0.0, le=1000.0)]] = (
        Field(default_factory=lambda: dict(DEFAULT_TIER_CREDITS))
    )
    gate_window_days: Annotated[int, Field(ge=1, le=365)] = 14
    agent_gate_quality_floor: Annotated[float, Field(ge=0.0, le=1.0)] = 0.70
    generator_gate_discrimination_floor: Annotated[float, Field(ge=0.0, le=1.0)] = 0.15
    disable_continual_retests: bool = False
    disable_dueling_seasons: bool = False
    disable_top5_confirmations: bool = False
    single_pass_generator_gate: bool = False
    agent_stage1_quorum: Annotated[int, Field(ge=1, le=3)] = 3

    @field_validator("tier_credits")
    @classmethod
    def _validate_tiers(
        cls, value: dict[PopiImpactTier, float]
    ) -> dict[PopiImpactTier, float]:
        required: tuple[PopiImpactTier, ...] = ("T1", "T2", "T3")
        missing = [tier for tier in required if tier not in value]
        if missing:
            raise ValueError(
                f"tier_credits must define all tiers {required}; missing {missing}"
            )
        return {tier: float(value[tier]) for tier in required}

    @model_validator(mode="after")
    def _validate_bucket_sum(self) -> PopiSettingsValues:
        total = (
            self.agent_popi_share_bps
            + self.generator_pobi_share_bps
            + self.security_popi_share_bps
            + self.gate_slice_share_bps
        )
        if total != BASIS_POINT_SCALE:
            raise ValueError(
                "agent_popi_share_bps + generator_pobi_share_bps "
                "+ security_popi_share_bps + gate_slice_share_bps "
                f"must equal {BASIS_POINT_SCALE}, got {total}"
            )
        return self


class PopiSettingsView(BaseModel):
    """Read view of the current PoPI policy singleton."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    version: int
    settings: PopiSettingsValues
    updated_by: str | None = None
    updated_at: datetime | None = None
    confirmation_hint: str


class PopiSettingsUpdate(BaseModel):
    """CAS-guarded operator mutation of PoPI policy settings."""

    model_config = ConfigDict(extra="ignore")

    expected_version: Annotated[int, Field(ge=0)]
    settings: PopiSettingsValues
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"
    confirmation: Annotated[str, Field(min_length=1, max_length=128)]


class PopiSettingsAuditRow(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    id: int
    version: int
    actor: str
    reason: str
    before: dict
    after: dict
    created_at: datetime


class PopiCouncilVote(BaseModel):
    """One independent model family's blind rubric evaluation."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    model_family: Annotated[str, Field(min_length=1, max_length=64)]
    model_id: Annotated[str, Field(min_length=1, max_length=128)]
    verdict: Literal["accept", "reject"]
    novelty: Annotated[int, Field(ge=1, le=5)]
    generalizability: Annotated[int, Field(ge=1, le=5)]
    product_fit: Annotated[int, Field(ge=1, le=5)]
    impact_tier: PopiImpactTier | None = None
    rationale: Annotated[str, Field(min_length=1, max_length=1000)]

    @model_validator(mode="after")
    def _tier_required_on_accept(self) -> PopiCouncilVote:
        if self.verdict == "accept" and self.impact_tier is None:
            raise ValueError("impact_tier is required when verdict is 'accept'")
        return self


class PopiCouncilVerdictSummary(BaseModel):
    """Sanitized council verdict stored on a PoPI/PoBI receipt."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    consensus: Literal["unanimous_accept", "tiebreaker_accept", "human_override"]
    votes: list[PopiCouncilVote] = Field(default_factory=list)
    notes: Annotated[str | None, Field(default=None, max_length=1000)] = None


class PopiCapabilityRow(BaseModel):
    """Public Shipped-Capabilities Catalog entry."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    slug: _Slug
    title: str
    summary: str
    blog_post_url: str
    track: PopiTrack
    generator_semver: str | None = None
    shipped_at: datetime
    created_by: str
    created_at: datetime


class PopiCapabilityUpsertRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    slug: _Slug
    title: Annotated[str, Field(min_length=1, max_length=200)]
    summary: Annotated[str, Field(min_length=1, max_length=2000)]
    blog_post_url: Annotated[str, Field(min_length=1, max_length=512)]
    track: PopiTrack
    generator_semver: _Semver | None = None
    shipped_at: datetime | None = None
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"


class PopiCapabilityPage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    items: list[PopiCapabilityRow]
    count: int
    limit: int
    offset: int


class PopiReceiptRow(BaseModel):
    """Verifiable PoPI / PoBI receipt (public proof, opaque private merge hash)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    receipt_id: UUID
    track: PopiTrack
    miner_coldkey: str
    miner_hotkey: str
    submission_id: str
    source_sha256: str
    feature_slug: str
    feature_title: str
    feature_summary: str
    impact_tier: PopiImpactTier
    tier_credit: float
    current_taper: float
    current_effective_credit: float
    blog_post_url: str
    private_merge_attestation_sha: str
    council_verdict_json: dict
    shipped_at: datetime
    revoked_at: datetime | None = None
    revocation_reason: str | None = None
    disclosure_channel: PopiDisclosureChannel | None = None
    target_repo: str | None = None
    generator_semver: str | None = None
    minted_by: str
    created_at: datetime


class PopiReceiptMintRequest(BaseModel):
    """Mint a signed PoPI / PoBI receipt and auto-update the capability catalog."""

    model_config = ConfigDict(extra="ignore")

    track: PopiTrack
    miner_coldkey: Annotated[str, Field(min_length=1, max_length=128)]
    miner_hotkey: Annotated[str, Field(min_length=1, max_length=128)]
    submission_id: Annotated[str, Field(min_length=1, max_length=128)]
    source_sha256: _Hex64
    feature_slug: _Slug
    feature_title: Annotated[str, Field(min_length=1, max_length=200)]
    feature_summary: Annotated[str, Field(min_length=1, max_length=2000)]
    impact_tier: PopiImpactTier
    blog_post_url: Annotated[str, Field(min_length=1, max_length=512)]
    private_merge_attestation_sha: _Hex64
    council_verdict: PopiCouncilVerdictSummary
    shipped_at: datetime | None = None
    disclosure_channel: PopiDisclosureChannel | None = None
    target_repo: Annotated[
        str | None, Field(default=None, min_length=1, max_length=200)
    ] = None
    generator_semver: _Semver | None = None
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"
    confirmation: Annotated[str, Field(min_length=1, max_length=128)]

    @model_validator(mode="after")
    def _enforce_security_disclosure(self) -> PopiReceiptMintRequest:
        if self.track == "mac_runner_security":
            if (
                self.disclosure_channel is not None
                and self.disclosure_channel != PRIVATE_DISCLOSURE_CHANNEL
            ):
                raise ValueError(
                    "mac_runner_security receipts require disclosure_channel="
                    f"{PRIVATE_DISCLOSURE_CHANNEL!r}"
                )
            self.disclosure_channel = PRIVATE_DISCLOSURE_CHANNEL
            if (
                self.target_repo is not None
                and self.target_repo != MAC_RUNNER_SECURITY_TARGET_REPO
            ):
                raise ValueError(
                    "mac_runner_security receipts must target "
                    f"{MAC_RUNNER_SECURITY_TARGET_REPO!r}"
                )
            self.target_repo = MAC_RUNNER_SECURITY_TARGET_REPO
        return self


class PopiReceiptRevokeRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"
    confirmation: Annotated[str, Field(min_length=1, max_length=128)]


class PopiReceiptPage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    items: list[PopiReceiptRow]
    count: int
    limit: int
    offset: int


class PopiEvaluationRecordRequest(BaseModel):
    """Record a Stage-1 Researchability Gate result, council votes, or rejection."""

    model_config = ConfigDict(extra="ignore")

    track: PopiTrack
    submission_id: Annotated[str, Field(min_length=1, max_length=128)]
    miner_coldkey: Annotated[str, Field(min_length=1, max_length=128)]
    miner_hotkey: Annotated[str, Field(min_length=1, max_length=128)]
    source_sha256: _Hex64
    stage1_gate_passed: bool
    stage1_score: Annotated[float | None, Field(default=None, ge=0.0, le=1.0)] = None
    council_votes: list[PopiCouncilVote] = Field(default_factory=list)
    override_status: PopiCouncilStatus | None = None
    override_tier: PopiImpactTier | None = None
    rejection_code: PopiRejectionCode | None = None
    public_rationale: Annotated[str | None, Field(default=None, max_length=2000)] = None
    cited_blog_url: Annotated[str | None, Field(default=None, max_length=512)] = None
    cited_submission_id: Annotated[str | None, Field(default=None, max_length=128)] = (
        None
    )
    gate_slice_eligible: bool | None = None
    disclosure_channel: PopiDisclosureChannel | None = None
    reproducible_poc_required: bool | None = None
    target_repo: Annotated[
        str | None, Field(default=None, min_length=1, max_length=200)
    ] = None
    fix_merged: bool = False
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"

    @model_validator(mode="after")
    def _enforce_security_disclosure(self) -> PopiEvaluationRecordRequest:
        if self.track == "mac_runner_security":
            if (
                self.disclosure_channel is not None
                and self.disclosure_channel != PRIVATE_DISCLOSURE_CHANNEL
            ):
                raise ValueError(
                    "mac_runner_security evaluations require disclosure_channel="
                    f"{PRIVATE_DISCLOSURE_CHANNEL!r}"
                )
            self.disclosure_channel = PRIVATE_DISCLOSURE_CHANNEL
            if self.reproducible_poc_required is False:
                raise ValueError(
                    "mac_runner_security evaluations require "
                    "reproducible_poc_required=True"
                )
            self.reproducible_poc_required = True
            if (
                self.target_repo is not None
                and self.target_repo != MAC_RUNNER_SECURITY_TARGET_REPO
            ):
                raise ValueError(
                    "mac_runner_security evaluations must target "
                    f"{MAC_RUNNER_SECURITY_TARGET_REPO!r}"
                )
            self.target_repo = MAC_RUNNER_SECURITY_TARGET_REPO
        else:
            if self.reproducible_poc_required is None:
                self.reproducible_poc_required = False
        return self


class PopiEvaluationRetryRequest(BaseModel):
    """Supersede an existing evaluation row so ``popi_council_loop`` re-evaluates it."""

    model_config = ConfigDict(extra="ignore")

    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"
    confirmation: Annotated[str, Field(min_length=1, max_length=128)]


class PopiEvaluationRow(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    evaluation_id: UUID
    track: PopiTrack
    submission_id: str
    miner_coldkey: str
    miner_hotkey: str
    source_sha256: str
    stage1_gate_passed: bool
    stage1_score: float | None = None
    council_status: PopiCouncilStatus
    recommended_tier: PopiImpactTier | None = None
    council_votes: list[PopiCouncilVote] = Field(default_factory=list)
    rejection_code: PopiRejectionCode | None = None
    public_rationale: str | None = None
    cited_blog_url: str | None = None
    cited_submission_id: str | None = None
    gate_slice_eligible: bool
    disclosure_channel: PopiDisclosureChannel | None = None
    reproducible_poc_required: bool = False
    target_repo: str | None = None
    fix_merged: bool = False
    redacted_for_responsible_disclosure: bool = False
    recorded_by: str
    evaluated_at: datetime
    superseded_at: datetime | None = None
    superseded_by: str | None = None
    superseded_reason: str | None = None


class PopiEvaluationPage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    items: list[PopiEvaluationRow]
    count: int
    limit: int
    offset: int


class PopiMinerWeightRow(BaseModel):
    """Per-miner weight breakdown across the 4 PoPI emission buckets."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    miner_hotkey: str
    miner_coldkey: str | None = None
    agent_popi_weight: float
    generator_pobi_weight: float
    security_popi_weight: float = 0.0
    gate_slice_weight: float
    total_weight: float
    active_agent_receipts: int
    active_generator_receipts: int
    active_security_receipts: int = 0
    gate_slice_submissions: int


class PopiBucketUtilization(BaseModel):
    """Per-bucket active innovation load, target capacity, and burn breakdown."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    active_load: Annotated[float, Field(ge=0.0)] = 0.0
    target: Annotated[float, Field(gt=0.0)] = 1.0
    utilization: Annotated[float, Field(ge=0.0, le=1.0)] = 0.0
    paid_bps: _Bps = 0
    burned_bps: _Bps = 0


class PopiWeightEnvelope(BaseModel):
    """Compact deterministic PoPI policy + weight vector served on ``LedgerResponse``.

    Omitted (``None``) when ``mode == "off"`` and all cost-cut toggles are
    ``False`` so the legacy scoring ledger wire is byte-identical on deploy.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    mode: PopiMode = "off"
    hybrid_popi_share_bps: _Bps = 5000
    weights: dict[str, float] = Field(default_factory=dict)
    burn_fraction: Annotated[float, Field(ge=0.0, le=1.0)] = 0.0
    effective_burn_bps: _Bps = 0
    bucket_utilization: dict[str, PopiBucketUtilization] = Field(default_factory=dict)
    disable_continual_retests: bool = False
    disable_dueling_seasons: bool = False
    disable_top5_confirmations: bool = False
    single_pass_generator_gate: bool = False
    agent_stage1_quorum: Annotated[int, Field(ge=1, le=3)] = 3
    settings_version: int = 0
    as_of: datetime | None = None


class PopiWeightDiffEntry(BaseModel):
    """Per-hotkey comparison between shadow/PoPI weights and live KOTH weights."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    miner_hotkey: str
    popi_weight: float
    live_weight: float
    delta: float


class PopiCouncilLoopRuntime(BaseModel):
    """Health and last-tick observability for the automated PoPI council loop."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    running: bool = False
    enabled: bool = False
    api_key_configured: bool = False
    interval_seconds: float = 30.0
    max_per_tick: int = 10
    concurrency: int = 3
    last_tick_started_at: datetime | None = None
    last_tick_finished_at: datetime | None = None
    last_skip_reason: str | None = None
    last_tick_counters: dict[str, int] = Field(default_factory=dict)
    last_tick_error: str | None = None
    backoff_count: int = 0


class PopiStatusResponse(BaseModel):
    """Unified Backroom MCP observability view for the PoPI migration."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    settings_view: PopiSettingsView
    as_of: datetime
    active_agent_receipts: int
    active_generator_receipts: int
    active_security_receipts: int = 0
    revoked_receipts: int
    capabilities_count: int
    gate_slice_active_submissions: int
    pending_tiebreaker_count: int
    pending_human_review_count: int
    accepted_unminted_count: int
    effective_bucket_shares: dict[str, float]
    burn_fraction: Annotated[float, Field(ge=0.0, le=1.0)] = 0.0
    effective_burn_bps: _Bps = 0
    bucket_utilization: dict[str, PopiBucketUtilization] = Field(default_factory=dict)
    top_miners: list[PopiMinerWeightRow]
    shadow_vs_live_diff: list[PopiWeightDiffEntry]
    shadow_l1_distance: float
    recent_audit: list[PopiSettingsAuditRow]
    security_track_policy: PopiSecurityTrackPolicy = Field(
        default_factory=lambda: MAC_RUNNER_SECURITY_TRACK_POLICY
    )
    council_loop: PopiCouncilLoopRuntime | None = None


class PopiPublicLeaderboardResponse(BaseModel):
    """Public time-tapered PoPI / PoBI lifetime leaderboard."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    mode: PopiMode
    as_of: datetime
    taper_curve: PopiTaperCurve
    taper_tau_days: float
    taper_power_p: float
    taper_half_life_days: float
    bucket_shares_bps: dict[str, int]
    burn_fraction: Annotated[float, Field(ge=0.0, le=1.0)] = 0.0
    effective_burn_bps: _Bps = 0
    bucket_utilization: dict[str, PopiBucketUtilization] = Field(default_factory=dict)
    tier_credits: dict[str, float]
    entries: list[PopiMinerWeightRow]
    total_active_receipts: int
    total_capabilities: int
    security_track_policy: PopiSecurityTrackPolicy = Field(
        default_factory=lambda: MAC_RUNNER_SECURITY_TRACK_POLICY
    )
