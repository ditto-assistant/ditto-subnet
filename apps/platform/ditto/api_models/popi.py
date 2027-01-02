"""Wire models for SN118 Proof of Product Improvement (PoPI / PoBI).

All wire models use ``ConfigDict(extra="ignore")`` for forward-compatible
rolling upgrades. Private backend internals are never stored or returned in any
model here; private-repo merges are referenced solely by opaque SHA-256 commit
attestations, next to the miner source SHA-256 and an optional public blog post.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

PopiMode = Literal["off", "shadow", "hybrid", "enforce"]
PopiTrack = Literal["agent", "generator", "mac_runner_security"]
POPI_TRACKS: tuple[PopiTrack, ...] = ("agent", "generator", "mac_runner_security")
# Merged contributions have receipts but no submission, council evaluation or
# track manifest, so requests that take a ``PopiTrack`` can never name them. That
# includes the ordinary mint request.
MERGED_CONTRIBUTION_TRACK: Literal["merged_contribution"] = "merged_contribution"
PopiReceiptTrack = Literal[
    "agent", "generator", "mac_runner_security", "merged_contribution"
]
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
PopiCouncilBillingMode = Literal[
    "hosted_openrouter",
    "direct_provider_key",
    "manual_local",
]
PopiCouncilEvalBillingMode = Literal[
    "hosted_openrouter",
    "direct_provider_key",
    "manual_local",
    "mixed",
]
PopiCouncilCostSource = Literal[
    "provider_usage_cost",
    "rate_card_estimate",
    "included_quota",
    "manual_local",
    "unmetered",
]
PopiRejectionCode = Literal[
    "BELOW_RESEARCHABILITY_GATE",
    "ALREADY_SHIPPED_IN_PRODUCT",
    "OVERFIT_OR_BENCH_SPECIFIC",
    "NO_MATERIAL_NOVELTY",
    "HARNESS_ONLY_OPTIMIZATION",
]
PopiImpactOutcome = Literal["gain", "neutral", "harm", "not_measured"]
PopiBlindResult = Literal["preferred", "no_clear_preference", "not_run"]
PopiReceiptState = Literal["confirmed", "merged", "live"]
PopiReceiptAuditAction = Literal["mint", "update", "revoke"]

RECEIPT_STATE_LABELS: dict[PopiReceiptState, str] = {
    "confirmed": "Improvement confirmed",
    "merged": "Merged",
    "live": "Live",
}

BASIS_POINT_SCALE = 10_000
RECEIPT_UPDATE_FIELDS = (
    "blog_post_url",
    "private_merge_attestation_sha",
    "shipped_at",
)
HEX64_PATTERN = r"^[0-9a-f]{64}$"
SLUG_PATTERN = r"^[a-z0-9][a-z0-9_-]{1,95}$"
SEMVER_PATTERN = r"^\d+\.\d+\.\d+$"
TARGET_REPO_PATTERN = r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"
TARGET_REPO_RE = re.compile(TARGET_REPO_PATTERN)

DEFAULT_TIER_CREDITS: dict[PopiImpactTier, float] = {
    "T1": 1.0,
    "T2": 3.0,
    "T3": 8.0,
}

MAC_RUNNER_SECURITY_TARGET_REPO = "ditto-assistant/mac-runner"
DEFAULT_SECURITY_TARGET_REPOS: tuple[str, ...] = (MAC_RUNNER_SECURITY_TARGET_REPO,)
PRIVATE_DISCLOSURE_CHANNEL: PopiDisclosureChannel = (
    "private_advisory_or_encrypted_submission"
)


class PopiTrackInstruction(BaseModel):
    """Operator-editable per-track competition guide for agents and human miners."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    title: Annotated[str, Field(min_length=1, max_length=200)]
    summary: Annotated[str, Field(min_length=1, max_length=1000)]
    submission_channel: Annotated[str, Field(min_length=1, max_length=128)]
    submission_url: Annotated[str | None, Field(default=None, max_length=512)] = None
    skill_repo_url: Annotated[str | None, Field(default=None, max_length=512)] = None
    how_to_submit: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list, max_length=20
    )
    focus_areas: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list, max_length=20
    )
    instructions_markdown: Annotated[str, Field(default="", max_length=16_000)] = ""


DEFAULT_TRACK_INSTRUCTIONS: dict[PopiTrack, PopiTrackInstruction] = {
    "agent": PopiTrackInstruction(
        title="Agent PoPI",
        summary=(
            "Generalizable HeyDitto agent product improvements (memory, retrieval, "
            "tool routing, reasoning) that clear Stage-1 DittoBench quality and "
            "measurably help."
        ),
        submission_channel="dittobench_agent_upload",
        submission_url="https://dittobench.ai/reviews",
        skill_repo_url=(
            "https://github.com/ditto-assistant/ditto-subnet/blob/main/"
            ".agents/skills/mine/SKILL.md"
        ),
        how_to_submit=[
            (
                "Check shipped and already rewarded features first via "
                "GET /api/v1/public/popi/capabilities?track=agent"
                "&include_unshipped=true. The council rejects copies of both."
            ),
            (
                "Implement a generalizable product-ready improvement on top of the "
                "SN118 starter kit and validate it locally with DittoBench rehearsal."
            ),
            (
                "Include a concise DECLARATION.md naming the concrete mechanism, "
                "where it lives in the diff, and why it generalizes to real users."
            ),
            (
                "Package and upload your tarball via the SN118 miner CLI "
                "(`ditto upload`); Stage-1 qualification gates entry into the blind "
                "Multi-Model Council."
            ),
            (
                "Track Stage-1 gate results, council votes, and any structured "
                "rejection code via "
                "GET /api/v1/public/popi/evaluations/{submission_id}."
            ),
            (
                "Ditto tests an accepted feature on and off. You are paid once the "
                "test confirms an improvement. Merging, shipping and the write-up "
                "follow, and each step is shown on the public receipt."
            ),
        ],
        focus_areas=[
            (
                "Long-horizon episodic memory indexing, temporal reasoning, and "
                "contradiction resolution"
            ),
            (
                "Multi-tool planning, grounded parameter extraction, and error "
                "recovery under noisy observations"
            ),
            (
                "Token-efficient context compaction and recall that transfers "
                "directly to HeyDitto production"
            ),
        ],
        instructions_markdown=(
            "## Agent PoPI — Proof of Product Improvement\n\n"
            "Agent PoPI rewards **generalizable agent capabilities** that improve "
            "real HeyDitto users rather than overfitting to benchmark templates or "
            "harness boilerplate.\n\n"
            "### Qualification & Review Pipeline\n"
            "1. **Stage-1 Researchability Gate:** Your uploaded agent must clear "
            "the live DittoBench quality floor (`agent_gate_quality_floor`). "
            "Gate-passing submissions that are novel and avoid overfitting also "
            "share the rolling Researchability Gate engagement slice, one slot per "
            "owner coldkey. Already-shipped work earns no slot.\n"
            "2. **Blind Multi-Model Council:** Independent model families inspect "
            "your bounded code diff (with comments stripped) and `DECLARATION.md` "
            "against the public catalog of shipped and already rewarded features, "
            "grading `novelty`, `generalizability`, and `product_fit` (1-5).\n"
            "3. **Receipt:** Once a test confirms the improvement, you receive a "
            "receipt (`T1`/`T2`/`T3`) and start to earn tapered royalties from the "
            "Agent PoPI bucket. You do not wait for the feature to ship.\n"
            '4. **Ship and write-up:** The receipt then moves from "Improvement '
            'confirmed" to "Merged" and "Live", and gains a public write-up. '
            "Every change is in the public log at "
            "`/api/v1/public/popi/receipt-audit`.\n\n"
            "### Measured Impact\n"
            "Before a new agent receipt is minted, Ditto answers the same questions "
            "with the feature on and off.\n"
            "- **Gain:** the main metric improves and the interval excludes zero. "
            "The receipt can be minted.\n"
            "- **No measurable drop:** the receipt can be minted if a blind "
            "side-by-side comparison clearly prefers the feature.\n"
            "- **Drop:** the feature needs a fix and a new measurement first.\n"
            "- **Not measured:** there is no result yet, or too little data to "
            "tell. This says nothing about whether the feature helps.\n\n"
            "Receipts minted before this rule stay active and are labelled "
            '"Impact not measured" until they are tested.\n\n'
            "### Common Rejection Codes to Avoid\n"
            "- `ALREADY_SHIPPED_IN_PRODUCT`: Duplicates an entry in "
            "`/api/v1/public/popi/capabilities?track=agent`.\n"
            "- `OVERFIT_OR_BENCH_SPECIFIC`: Relies on hardcoded app/entity tables "
            "or benchmark-only regex heuristics.\n"
            "- `HARNESS_ONLY_OPTIMIZATION`: Only tunes harness plumbing without "
            "transferable product value.\n"
            "- `NO_MATERIAL_NOVELTY`: Cosmetic refactor or claims unsupported by "
            "the code diff."
        ),
    ),
    "generator": PopiTrackInstruction(
        title="Generator PoBI",
        summary=(
            "DittoBench benchmark and task-generator improvements that raise "
            "real-world discrimination, eliminate shortcut regexes, and ship into "
            "versioned DittoBench packs."
        ),
        submission_channel="dittobench_generator_upload",
        submission_url="https://dittobench.ai/generators",
        skill_repo_url=(
            "https://github.com/ditto-assistant/ditto-subnet/blob/main/"
            ".agents/skills/mine/SKILL.md"
        ),
        how_to_submit=[
            (
                "Check already-shipped generator capabilities via "
                "GET /api/v1/public/popi/capabilities?track=generator before "
                "designing new benchmark task families."
            ),
            (
                "Build a deterministic, reproducible benchmark generator pack that "
                "separates strong agents from shortcut heuristics without answer "
                "leakage."
            ),
            (
                "Include a DECLARATION.md documenting the targeted failure mode, "
                "verifier invariants, and resistance to regex/template gaming."
            ),
            (
                "Submit your generator via the SN118 generator upload workflow "
                "(`ditto generator upload`) to clear the Stage-1 discrimination "
                "floor and enter Multi-Model Council review."
            ),
            (
                "Check Stage-1 discrimination metrics and council verdicts at "
                "GET /api/v1/public/popi/evaluations/{submission_id}."
            ),
        ],
        focus_areas=[
            (
                "Un-regexable real-world multi-step reasoning and cross-tool "
                "state consistency tasks"
            ),
            (
                "Temporal conflict, stale-fact correction, and long-horizon "
                "memory stress tests"
            ),
            (
                "Deterministic, leakage-free verifiers that increase frontier "
                "discrimination"
            ),
        ],
        instructions_markdown=(
            "## Generator PoBI — Proof of Benchmark Improvement\n\n"
            "Generator PoBI rewards **new, high-discrimination benchmark task "
            "families and verifiers** that make DittoBench harder to game and "
            "more predictive of real-world assistant quality.\n\n"
            "### Qualification & Review Pipeline\n"
            "1. **Stage-1 Discrimination Gate:** Generator submissions must clear "
            "the live discrimination floor (`generator_gate_discrimination_floor`) "
            "and pass determinism/validity checks.\n"
            "2. **Blind Multi-Model Council:** Independent model families grade "
            "novelty against `/api/v1/public/popi/capabilities?track=generator`, "
            "anti-shortcut rigor, and DittoBench product fit.\n"
            "3. **Versioned Ship & Receipt:** Accepted generators ship into "
            "DittoBench with a recorded `generator_semver` and mint a tapered "
            "PoBI receipt (`T1`/`T2`/`T3`)."
        ),
    ),
    "mac_runner_security": PopiTrackInstruction(
        title="Mac Runner Security",
        summary=(
            "Responsible-disclosure vulnerabilities, reproducible PoCs, and "
            "defense-in-depth hardening PRs for allowlisted Ditto security target "
            "repositories (starting with ditto-assistant/mac-runner)."
        ),
        submission_channel="github_private_vulnerability_reporting",
        submission_url=(
            "https://github.com/ditto-assistant/mac-runner/security/advisories/new"
        ),
        skill_repo_url=(
            "https://github.com/ditto-assistant/mac-runner/blob/main/"
            ".agents/skills/sn118-security-popi/SKILL.md"
        ),
        how_to_submit=[
            (
                "Link your GitHub account to your SN118 hotkey on "
                "https://dittobench.ai (Miner sign-in -> GitHub link) so advisories "
                "and fixes attribute cleanly to your hotkey."
            ),
            (
                "Check already-shipped security fixes first via "
                "GET /api/v1/public/popi/capabilities?track=mac_runner_security to "
                "avoid duplicate reports."
            ),
            (
                "Confirm the repository is on the live security_target_repos "
                "allowlist via GET /api/v1/public/popi/security-policy."
            ),
            (
                "Submit ALL findings privately via GitHub Private Vulnerability "
                "Reporting (https://github.com/ditto-assistant/mac-runner/"
                "security/advisories/new) — NEVER open public issues or public "
                "PRs for unpatched vulnerabilities."
            ),
            (
                "Include your miner_hotkey, miner_coldkey, target_repo, claimed "
                "tier (T1/T2/T3), root-cause analysis, reproducible PoC, and "
                "optional private-fork fix PR + CLA v1 acceptance."
            ),
        ],
        focus_areas=[
            (
                "Tier 2 Apple Silicon VM isolation, renter-to-host escapes, and "
                "operator-reads-renter-memory attacks"
            ),
            (
                "Sidecar authentication, CSRF/origin validation, and pf firewall "
                "/ egress network isolation"
            ),
            (
                "Host-integrity attestation spoofing, Secure Enclave verification, "
                "and 2-VM cap race conditions"
            ),
        ],
        instructions_markdown=(
            "## Mac Runner Security & Pentest PoPI\n\n"
            "Security PoPI rewards **responsible-disclosure vulnerabilities, "
            "reproducible PoCs, and defense-in-depth hardening fixes** across the "
            "live `security_target_repos` allowlist (default: "
            "`ditto-assistant/mac-runner`).\n\n"
            "### Mandatory Pre-Submission Checklist\n"
            "1. **Link GitHub to your SN118 Hotkey:** Sign in at "
            "`https://dittobench.ai` (Miner sign-in) and complete GitHub linking "
            "before filing your advisory.\n"
            "2. **Check Prior Art:** Query "
            "`GET /api/v1/public/popi/capabilities?track=mac_runner_security` "
            "first so you do not resubmit an already-patched issue.\n"
            "3. **Private Disclosure ONLY:** Submit ALL findings privately via "
            "GitHub Private Vulnerability Reporting "
            "(`https://github.com/ditto-assistant/mac-runner/security/advisories/new` "
            "or the target repo's `/security/advisories/new` page). Public "
            "disclosure before a fix merges disqualifies the submission.\n"
            "4. **Required Advisory Payload:**\n"
            "   - `miner_hotkey` (SS58) and `miner_coldkey` (SS58)\n"
            "   - `target_repo` (must be in live `security_target_repos`)\n"
            "   - Claimed impact tier (`T1` Low/Medium hardening, `T2` High, "
            "`T3` Critical VM escape / Tier 2 bypass)\n"
            "   - Clear root-cause analysis and **reproducible PoC**\n"
            "   - Optional private-fork fix PR with regression test + **CLA v1** "
            "acceptance\n\n"
            "### Responsible Disclosure Protection\n"
            "All technical evaluation rationales and council votes for "
            "`mac_runner_security` remain redacted on public APIs until "
            "`fix_merged=true`."
        ),
    ),
}


def default_track_instructions() -> dict[PopiTrack, PopiTrackInstruction]:
    """Return a fresh copy of the default per-track PoPI instructions."""
    return {track: DEFAULT_TRACK_INSTRUCTIONS[track] for track in POPI_TRACKS}


class PopiSecurityRubricTier(BaseModel):
    """One severity tier in the PoPI mac_runner_security pentest rubric."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    tier: PopiImpactTier
    credits: float
    severity: str
    summary: str


class PopiSecurityTrackPolicy(BaseModel):
    """Authoritative PoPI policy & responsible disclosure rules for security track."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    track: Literal["mac_runner_security"] = "mac_runner_security"
    title: str = "Mac Runner Security & Pentest"
    target_repo: str = MAC_RUNNER_SECURITY_TARGET_REPO
    target_repos: list[str] = Field(
        default_factory=lambda: [MAC_RUNNER_SECURITY_TARGET_REPO]
    )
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
                    "an allowlisted security target repo (with regression test)."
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


def build_security_track_policy(
    settings: PopiSettingsValues,
) -> PopiSecurityTrackPolicy:
    """Build a live security track policy reflecting operator-configured repos."""
    repos = list(settings.security_target_repos) or [MAC_RUNNER_SECURITY_TARGET_REPO]
    rubric = [
        tier.model_copy(
            update={
                "credits": float(
                    settings.tier_credits.get(
                        tier.tier, DEFAULT_TIER_CREDITS[tier.tier]
                    )
                )
            }
        )
        for tier in MAC_RUNNER_SECURITY_TRACK_POLICY.tier_rubric
    ]
    return PopiSecurityTrackPolicy(
        target_repo=repos[0],
        target_repos=repos,
        tier_rubric=rubric,
    )


_Hex64 = Annotated[str, Field(pattern=HEX64_PATTERN)]
_Slug = Annotated[str, Field(pattern=SLUG_PATTERN)]
_Semver = Annotated[str, Field(pattern=SEMVER_PATTERN, max_length=64)]
_TargetRepo = Annotated[str, Field(pattern=TARGET_REPO_PATTERN, max_length=200)]
_Bps = Annotated[int, Field(ge=0, le=BASIS_POINT_SCALE)]


class PopiImpactThresholds(BaseModel):
    """Thresholds for the agent receipt impact rule.

    The subnet owner approved these defaults on 2026-12-23. ``owner_confirmed``
    stays ``False`` until an operator records that approval in the audited
    settings. Values are fractions, so ``0.02`` means 2 points.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    owner_confirmed: Annotated[
        bool, Field(description="The subnet owner approved these numbers.")
    ] = False

    min_sample_size: Annotated[
        int,
        Field(ge=1, le=1_000_000, description="Fewest on/off pairs that count."),
    ] = 1000
    min_confidence_level: Annotated[
        float, Field(ge=0.8, lt=1.0, description="Lowest accepted interval level.")
    ] = 0.95
    min_gain: Annotated[
        float, Field(ge=0.0, le=1.0, description="Smallest effect called a gain.")
    ] = 0.02
    max_neutral_drop: Annotated[
        float,
        Field(gt=0.0, le=1.0, description="Drop a neutral result must rule out."),
    ] = 0.01
    min_blind_comparisons: Annotated[
        int, Field(ge=1, le=1_000_000, description="Fewest blind comparisons.")
    ] = 100
    min_blind_preference: Annotated[
        float,
        Field(gt=0.5, le=1.0, description="Share that must prefer the feature."),
    ] = 0.60


DEFAULT_CONTRIBUTION_REPO = "ditto-assistant/ditto-subnet"
# GitHub account ids of people with write or admin access to that repository.
# GitHub hides private organisation membership, so the list is explicit.
DEFAULT_CONTRIBUTION_STAFF_GITHUB_IDS: tuple[int, ...] = (
    177026,
    1734084,
    6766068,
    9583972,
    25784745,
    71854660,
    83975216,
)
_GithubUserId = Annotated[int, Field(gt=0, le=2**53 - 1)]


class PopiContributionOperator(BaseModel):
    """The GitHub account behind one Backroom login, for conflict checks."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    actor: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, to_lower=True, min_length=1, max_length=320
        ),
    ]
    github_user_id: _GithubUserId


class PopiContributionPolicy(BaseModel):
    """Operator policy for merged contributions.

    ``owner_confirmed`` stays ``False`` until the subnet owner approves these
    numbers. The bucket cannot be given a share before then.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    owner_confirmed: bool = False
    target_repos: Annotated[list[_TargetRepo], Field(min_length=1, max_length=32)] = (
        Field(default_factory=lambda: [DEFAULT_CONTRIBUTION_REPO])
    )
    hold_days: Annotated[
        int, Field(ge=7, le=90, description="Days a merge must stand unreverted.")
    ] = 7
    target_active_credits: Annotated[float, Field(gt=0.0, le=100_000.0)] = 4.0
    max_active_credits_per_person: Annotated[
        float,
        Field(
            gt=0.0,
            le=100_000.0,
            description=(
                "Active credits one person can hold at a time. GitHub accounts "
                "and coldkeys that share a receipt count as one person."
            ),
        ),
    ] = 12.0
    preview_share_bps: Annotated[
        int,
        Field(
            ge=0,
            le=BASIS_POINT_SCALE,
            description="Pretend share for the preview. It never affects payouts.",
        ),
    ] = 500
    staff_github_user_ids: Annotated[list[_GithubUserId], Field(max_length=200)] = (
        Field(default_factory=lambda: list(DEFAULT_CONTRIBUTION_STAFF_GITHUB_IDS))
    )
    operators: Annotated[list[PopiContributionOperator], Field(max_length=50)] = Field(
        default_factory=list
    )

    @field_validator("target_repos")
    @classmethod
    def _canonical_repos(cls, value: list[str]) -> list[str]:
        # GitHub ignores case in repository names.
        return list(dict.fromkeys(repo.lower() for repo in value))

    @field_validator("operators")
    @classmethod
    def _one_account_per_operator(
        cls, value: list[PopiContributionOperator]
    ) -> list[PopiContributionOperator]:
        actors = {operator.actor for operator in value}
        accounts = {operator.github_user_id for operator in value}
        if len(actors) != len(value) or len(accounts) != len(value):
            raise ValueError(
                "each operator needs one Backroom login and one GitHub account"
            )
        return value


def contribution_share_confirmation(share_bps: int) -> str:
    """Exact extra phrase required to give the contribution bucket a share."""
    return f"PAY CONTRIBUTION BUCKET {share_bps}"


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
    contribution_popi_share_bps: _Bps = 0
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
    council_loop_enabled: bool = True
    sla_auto_credit_enabled: bool = False
    sla_auto_credit_wait_hours: Annotated[int, Field(ge=1, le=720)] = 48
    sla_auto_credit_daily_cap: Annotated[int, Field(ge=1, le=500)] = 25
    agent_stage1_quorum: Annotated[int, Field(ge=1, le=3)] = 3
    security_target_repos: list[_TargetRepo] = Field(
        default_factory=lambda: [MAC_RUNNER_SECURITY_TARGET_REPO],
        min_length=1,
        max_length=32,
    )
    track_instructions: dict[PopiTrack, PopiTrackInstruction] = Field(
        default_factory=default_track_instructions
    )
    impact_thresholds: PopiImpactThresholds = Field(
        default_factory=PopiImpactThresholds
    )
    contribution_policy: PopiContributionPolicy = Field(
        default_factory=PopiContributionPolicy
    )

    @field_validator("security_target_repos")
    @classmethod
    def _validate_security_target_repos(cls, value: list[str]) -> list[str]:
        deduped: list[str] = []
        seen: set[str] = set()
        for repo in value:
            cleaned = repo.strip()
            if not TARGET_REPO_RE.match(cleaned):
                raise ValueError(
                    f"security_target_repos entry {repo!r} must match 'owner/repo'"
                )
            if cleaned not in seen:
                seen.add(cleaned)
                deduped.append(cleaned)
        if not deduped:
            raise ValueError("security_target_repos must contain at least one repo")
        return deduped

    @field_validator("track_instructions")
    @classmethod
    def _validate_track_instructions(
        cls, value: dict[PopiTrack, PopiTrackInstruction]
    ) -> dict[PopiTrack, PopiTrackInstruction]:
        merged = default_track_instructions()
        for track in POPI_TRACKS:
            if track in value:
                merged[track] = value[track]
        return merged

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
            + self.contribution_popi_share_bps
        )
        if total != BASIS_POINT_SCALE:
            raise ValueError(
                "agent_popi_share_bps + generator_pobi_share_bps "
                "+ security_popi_share_bps + gate_slice_share_bps "
                "+ contribution_popi_share_bps "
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
    # Needed only to raise the contribution bucket above its current share.
    contribution_share_confirmation: Annotated[
        str | None, Field(default=None, max_length=128)
    ] = None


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
    prompt_tokens: Annotated[int | None, Field(default=None, ge=0)] = None
    completion_tokens: Annotated[int | None, Field(default=None, ge=0)] = None
    reasoning_tokens: Annotated[int | None, Field(default=None, ge=0)] = None
    total_tokens: Annotated[int | None, Field(default=None, ge=0)] = None
    latency_ms: Annotated[int | None, Field(default=None, ge=0)] = None
    provider_cost_microusd: Annotated[int | None, Field(default=None, ge=0)] = None
    cost_microusd: Annotated[int | None, Field(default=None, ge=0)] = None
    cost_source: PopiCouncilCostSource | None = None
    billing_mode: PopiCouncilBillingMode | None = None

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
    """Public catalog entry: a shipped capability or a rewarded one not yet live."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    slug: _Slug
    title: str
    summary: str
    blog_post_url: str | None = None
    track: PopiTrack
    generator_semver: str | None = None
    state: PopiReceiptState = "live"
    state_label: str = RECEIPT_STATE_LABELS["live"]
    shipped_at: datetime | None = None
    receipt_id: UUID | None = None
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


_OperatorReason = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=8, max_length=2000)
]

# Audit reasons keep the operator's full text.
_AuditReason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=8)]

_PLACEHOLDER_HOSTS = ("example.com", "example.org", "example.net", "localhost")
_PLACEHOLDER_WORDS = frozenset(
    {
        "coming-soon",
        "n-a",
        "na",
        "none",
        "null",
        "pending",
        "placeholder",
        "tba",
        "tbd",
        "todo",
        "xxx",
    }
)
_PRIVATE_REPO_URL_RE = re.compile(
    r"ditto-assistant/(?:backend|heyditto-stack)(?![\w.-])", re.IGNORECASE
)
_EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
_EARLIEST_SHIPPED_AT = datetime(2024, 1, 1, tzinfo=UTC)


def _check_blog_post_url(value: str) -> str:
    """Accept a real public https page. Leave the field out when there is none."""
    url = value.strip()
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").lower()
    if (
        parts.scheme != "https"
        or "." not in host
        or parts.username is not None
        or re.search(r"\s", url)
    ):
        raise ValueError("blog_post_url must be a public https URL")
    segments = [s.lower() for s in parts.path.split("/") if s]
    if (
        not segments
        or any(host == h or host.endswith(f".{h}") for h in _PLACEHOLDER_HOSTS)
        or _PLACEHOLDER_WORDS.intersection(segments)
    ):
        raise ValueError(
            "blog_post_url looks like a placeholder; omit it until the post exists"
        )
    if _PRIVATE_REPO_URL_RE.search(url):
        raise ValueError("blog_post_url must not link to a private repository")
    return url


def _check_merge_attestation(value: str) -> str:
    """Reject digests that are made up: a repeated pattern or the empty hash."""
    if value in (value + value)[1:-1] or value == _EMPTY_SHA256:
        raise ValueError(
            "private_merge_attestation_sha looks like a placeholder; "
            "omit it until the change is merged"
        )
    return value


def _check_shipped_at(value: datetime) -> datetime:
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if aware < _EARLIEST_SHIPPED_AT:
        raise ValueError(
            "shipped_at looks like a placeholder; omit it until the feature is live"
        )
    return aware


_BlogPostUrl = Annotated[
    str,
    Field(min_length=1, max_length=512),
    AfterValidator(_check_blog_post_url),
]
_MergeAttestation = Annotated[_Hex64, AfterValidator(_check_merge_attestation)]
_ShippedAt = Annotated[datetime, AfterValidator(_check_shipped_at)]


class PopiImpactSummary(BaseModel):
    """Public impact label for one agent feature. Details stay in Backroom."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    outcome: PopiImpactOutcome = "not_measured"
    label: str = "Impact not measured"
    feature_slug: str | None = None


class PopiBlindComparison(BaseModel):
    """Counts from a comparison where graders did not know which side was which."""

    model_config = ConfigDict(extra="forbid")

    on_preferred: Annotated[int, Field(ge=0, le=1_000_000)]
    off_preferred: Annotated[int, Field(ge=0, le=1_000_000)]
    ties: Annotated[int, Field(ge=0, le=1_000_000)] = 0


class PopiImpactRecordRequest(BaseModel):
    """Append one on/off result. The server decides the outcome from the numbers.

    ``off_value``, ``on_value`` and the interval of ``on_value - off_value`` are
    fractions where higher is better. Public endpoints show the outcome label
    only. Everything else stays in Backroom.
    """

    model_config = ConfigDict(extra="forbid")

    evaluation_id: UUID | None = None
    receipt_id: UUID | None = None
    feature_slug: _Slug | None = None
    metric: _Slug
    sample_size: Annotated[int, Field(ge=1, le=100_000_000)]
    off_value: Annotated[float, Field(ge=0.0, le=1.0)]
    on_value: Annotated[float, Field(ge=0.0, le=1.0)]
    interval_low: Annotated[float, Field(ge=-1.0, le=1.0)]
    interval_high: Annotated[float, Field(ge=-1.0, le=1.0)]
    confidence_level: Annotated[float, Field(gt=0.0, lt=1.0)] = 0.95
    blind_comparison: PopiBlindComparison | None = None
    eval_set_commitment: _Hex64
    code_revision: Annotated[str, Field(pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$")]
    supersedes_id: UUID | None = None
    correction_reason: _OperatorReason | None = None
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"
    confirmation: Annotated[str, Field(min_length=1, max_length=128)]

    @model_validator(mode="after")
    def _check_consistency(self) -> PopiImpactRecordRequest:
        if (self.evaluation_id is None) == (self.receipt_id is None):
            raise ValueError("set exactly one of evaluation_id or receipt_id")
        if self.evaluation_id is not None and self.feature_slug is None:
            raise ValueError("feature_slug is required with evaluation_id")
        if self.interval_low > self.interval_high:
            raise ValueError("interval_low must not be above interval_high")
        effect = self.on_value - self.off_value
        if not self.interval_low - 1e-6 <= effect <= self.interval_high + 1e-6:
            raise ValueError(
                "interval_low and interval_high must contain on_value - off_value"
            )
        if (self.supersedes_id is None) != (self.correction_reason is None):
            raise ValueError("supersedes_id and correction_reason go together")
        return self


class PopiImpactRecordRow(BaseModel):
    """One stored on/off result with the thresholds that decided its outcome."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    impact_record_id: UUID
    submission_id: str
    source_sha256: str
    feature_slug: str
    evaluation_id: UUID | None = None
    receipt_id: UUID | None = None
    metric: str
    sample_size: int
    off_value: float
    on_value: float
    effect: float
    interval_low: float
    interval_high: float
    confidence_level: float
    blind_on_preferred: int | None = None
    blind_off_preferred: int | None = None
    blind_ties: int | None = None
    blind_result: PopiBlindResult
    eval_set_commitment: str
    code_revision: str
    outcome: PopiImpactOutcome
    outcome_detail: str
    label: str
    mintable: bool
    thresholds: PopiImpactThresholds
    settings_version: int
    supersedes_id: UUID | None = None
    superseded_by_id: UUID | None = None
    correction_reason: str | None = None
    recorded_by: str
    created_at: datetime


class PopiImpactRecordPage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    items: list[PopiImpactRecordRow]
    count: int
    limit: int
    offset: int


class PopiReceiptRow(BaseModel):
    """Verifiable PoPI / PoBI receipt (public proof, opaque private merge hash)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    receipt_id: UUID
    track: PopiReceiptTrack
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
    state: PopiReceiptState
    state_label: str
    blog_post_url: str | None = None
    private_merge_attestation_sha: str | None = None
    council_verdict_json: dict
    shipped_at: datetime | None = None
    # The payout clock. Set once at mint; publishing details never moves it.
    taper_started_at: datetime
    version: int
    # Public view of a security receipt whose fix is not merged yet.
    redacted_for_responsible_disclosure: bool = False
    revoked_at: datetime | None = None
    revocation_reason: str | None = None
    disclosure_channel: PopiDisclosureChannel | None = None
    target_repo: str | None = None
    generator_semver: str | None = None
    # Agent receipts only; ``None`` on tracks the impact rule does not cover.
    impact: PopiImpactSummary | None = None
    impact_record_id: UUID | None = None
    impact_override: bool = False
    impact_override_reason: str | None = None
    minted_by: str
    created_at: datetime


class PopiReceiptMintRequest(BaseModel):
    """Mint a PoPI / PoBI receipt once an improvement is confirmed.

    ``blog_post_url``, ``private_merge_attestation_sha`` and ``shipped_at`` are
    optional and can be added later with an update. Omit them until they are real.
    """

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
    blog_post_url: _BlogPostUrl | None = None
    private_merge_attestation_sha: _MergeAttestation | None = None
    council_verdict: PopiCouncilVerdictSummary
    shipped_at: _ShippedAt | None = None
    # Public audit reason. Defaults to the basis the receipt was minted on.
    reason: _AuditReason | None = None
    disclosure_channel: PopiDisclosureChannel | None = None
    target_repo: Annotated[
        str | None, Field(default=None, min_length=1, max_length=200)
    ] = None
    generator_semver: _Semver | None = None
    # Agent track only: mint without a qualifying impact record. Public.
    impact_override_reason: _OperatorReason | None = None
    impact_override_confirmation: Annotated[
        str | None, Field(default=None, max_length=128)
    ] = None
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"
    confirmation: Annotated[str, Field(min_length=1, max_length=128)]

    @model_validator(mode="after")
    def _impact_override_is_agent_only(self) -> PopiReceiptMintRequest:
        if self.track != "agent" and (
            self.impact_override_reason is not None
            or self.impact_override_confirmation is not None
        ):
            raise ValueError("impact overrides apply to the agent track only")
        return self

    @model_validator(mode="after")
    def _enforce_security_disclosure(self) -> PopiReceiptMintRequest:
        if self.target_repo is not None and not TARGET_REPO_RE.match(self.target_repo):
            raise ValueError(
                f"target_repo {self.target_repo!r} must match 'owner/repo'"
            )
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
            if self.target_repo is None:
                self.target_repo = MAC_RUNNER_SECURITY_TARGET_REPO
        return self


class PopiMintDraft(BaseModel):
    """A mint request filled in from an evaluation and its impact record."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    track: PopiTrack
    miner_coldkey: str
    miner_hotkey: str
    submission_id: str
    source_sha256: str
    feature_slug: str
    # Suggestions. The operator rewrites these in plain words before minting.
    feature_title: str
    feature_summary: str
    # Missing when the council accepted without a tier.
    impact_tier: PopiImpactTier | None = None
    council_verdict: PopiCouncilVerdictSummary


class PopiReadyToRewardItem(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    evaluation_id: UUID
    evaluated_at: datetime
    impact: PopiImpactRecordRow
    # Set when the catalog already has this feature: possible prior art.
    catalog_state: PopiReceiptState | None = None
    mint_request: PopiMintDraft
    confirmation: str


class PopiReadyToRewardPage(BaseModel):
    """Accepted evaluations with a qualifying impact record and no receipt."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    items: list[PopiReadyToRewardItem]
    count: int
    limit: int
    offset: int


class PopiReceiptUpdateRequest(BaseModel):
    """Set, correct or clear the shipping details of a receipt.

    A field that is left out stays as it is. An explicit ``null`` clears it.
    Nothing else on a receipt can be changed.
    """

    model_config = ConfigDict(extra="forbid")

    expected_version: Annotated[int, Field(ge=1)]
    blog_post_url: _BlogPostUrl | None = None
    private_merge_attestation_sha: _MergeAttestation | None = None
    shipped_at: _ShippedAt | None = None
    reason: _AuditReason
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"
    confirmation: Annotated[str, Field(min_length=1, max_length=128)]

    @model_validator(mode="after")
    def _names_a_field(self) -> PopiReceiptUpdateRequest:
        if not self.model_fields_set.intersection(RECEIPT_UPDATE_FIELDS):
            raise ValueError(f"set at least one of {', '.join(RECEIPT_UPDATE_FIELDS)}")
        return self


class PopiReceiptChange(BaseModel):
    """One field of a receipt before and after an audited action."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    field: str
    old: str | None = None
    new: str | None = None


class PopiReceiptAuditRow(BaseModel):
    """One entry of the append-only receipt log."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    id: int
    receipt_id: UUID
    receipt_version: int
    action: PopiReceiptAuditAction
    changes: list[PopiReceiptChange]
    reason: str
    operator_role: str
    # Backroom only. Public endpoints show the role.
    operator: str | None = None
    # Backroom only: whether Platform verified the operator's signed session
    # (verified, missing, invalid, unavailable). Null when it was not checked.
    operator_proof: str | None = None
    # Built from the receipt when the log was added, not written at the time.
    backfilled: bool = False
    created_at: datetime


class PopiReceiptAuditPage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    items: list[PopiReceiptAuditRow]
    count: int
    limit: int
    offset: int


class PopiReceiptRevokeRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    reason: _AuditReason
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
    council_billing_mode: PopiCouncilBillingMode | None = None
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"

    @model_validator(mode="after")
    def _enforce_security_disclosure(self) -> PopiEvaluationRecordRequest:
        if self.target_repo is not None and not TARGET_REPO_RE.match(self.target_repo):
            raise ValueError(
                f"target_repo {self.target_repo!r} must match 'owner/repo'"
            )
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
            if self.target_repo is None:
                self.target_repo = MAC_RUNNER_SECURITY_TARGET_REPO
            # Security advisories are recorded for patched/shipped vulnerabilities
            # and earn solely from the security_popi receipt bucket, never from the
            # Stage-1 Researchability Gate slice.
            self.gate_slice_eligible = False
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


class PopiRewardDecisionRequest(BaseModel):
    """Decline the reward for an accepted evaluation, or undo that.

    ``feature_slug`` limits the decision to one credited feature. Leave it out to
    cover the whole submission.
    """

    model_config = ConfigDict(extra="forbid")

    action: Literal["decline", "undo"]
    feature_slug: _Slug | None = None
    # Shown to the miner. Declines only.
    public_reason: Annotated[
        str | None,
        StringConstraints(strip_whitespace=True, min_length=8, max_length=500),
    ] = None
    # Backroom only.
    reason: _AuditReason
    actor: Annotated[str, Field(min_length=1, max_length=320)] = "admin_api"
    confirmation: Annotated[str, Field(min_length=1, max_length=256)]

    @model_validator(mode="after")
    def _public_reason_goes_with_decline(self) -> PopiRewardDecisionRequest:
        if (self.action == "decline") != (self.public_reason is not None):
            raise ValueError("public_reason is required to decline and only then")
        return self


class PopiRewardDecisionRow(BaseModel):
    """One entry of the reward decision log. Backroom only."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    id: int
    evaluation_id: UUID
    action: Literal["decline", "undo"]
    feature_slug: str | None = None
    public_reason: str | None = None
    reason: str
    operator: str
    operator_proof: str
    created_at: datetime


class PopiRewardDecline(BaseModel):
    """A decision in force not to reward accepted work. Not a council rejection."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    label: str
    covers: Literal["submission", "feature"]
    # Backroom only: the feature may not be announced.
    feature_slug: str | None = None
    public_reason: str
    decided_at: datetime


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
    council_prompt_tokens: int = 0
    council_completion_tokens: int = 0
    council_reasoning_tokens: int = 0
    council_cost_microusd: int = 0
    council_billing_mode: PopiCouncilEvalBillingMode | None = None
    council_metered_votes: int = 0
    council_unmetered_votes: int = 0
    # Current impact label per measured feature. Empty means none recorded.
    impact: list[PopiImpactSummary] = Field(default_factory=list)
    # Operator decisions in force not to reward this. The verdict above stands.
    not_rewarded: list[PopiRewardDecline] = Field(default_factory=list)
    # Backroom only: every decline and undo for this submission, oldest first.
    reward_decisions: list[PopiRewardDecisionRow] = Field(default_factory=list)


class PopiEvaluationPage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    items: list[PopiEvaluationRow]
    count: int
    limit: int
    offset: int


class PopiPendingCandidate(BaseModel):
    """One Stage-1 gate-passing submission awaiting PoPI council evaluation."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    track: PopiTrack
    submission_id: str
    miner_coldkey: str
    miner_hotkey: str
    source_sha256: str
    stage1_score: float
    submitted_at: datetime | None = None
    finalized_at: datetime
    agent_name: str | None = None
    agent_version: int | None = None
    generator_module: str | None = None
    generator_name: str | None = None
    is_retry: bool = False
    prior_superseded_evaluation_ids: list[UUID] = Field(default_factory=list)


class PopiPendingCandidatePage(BaseModel):
    """Read-only feed of pending Stage-1 gate-passing PoPI council candidates."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    as_of: datetime
    mode: PopiMode
    council_loop_enabled: bool
    gate_window_days: int
    agent_gate_quality_floor: float
    generator_gate_discrimination_floor: float
    agent_stage1_quorum: int
    items: list[PopiPendingCandidate]
    count: int
    limit: int
    has_more: bool = False
    next_cursor: str | None = None


class PopiMinerWeightRow(BaseModel):
    """Per-miner weight breakdown across the PoPI emission buckets."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    miner_hotkey: str
    miner_coldkey: str | None = None
    agent_popi_weight: float
    generator_pobi_weight: float
    security_popi_weight: float = 0.0
    contribution_popi_weight: float = 0.0
    gate_slice_weight: float
    total_weight: float
    active_agent_receipts: int
    active_generator_receipts: int
    active_security_receipts: int = 0
    active_contribution_receipts: int = 0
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


class PopiSlaAutoCreditLoopRuntime(BaseModel):
    """Health and last-tick observability for the automated SLA upload-credit loop."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    running: bool = False
    enabled: bool = False
    wait_hours: int = 48
    daily_cap: int = 25
    granted_last_24h: int = 0
    interval_seconds: float = 300.0
    last_tick_started_at: datetime | None = None
    last_tick_finished_at: datetime | None = None
    last_skip_reason: str | None = None
    last_tick_counters: dict[str, int] = Field(default_factory=dict)
    last_tick_error: str | None = None


class PopiStatusResponse(BaseModel):
    """Unified Backroom MCP observability view for the PoPI migration."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    settings_view: PopiSettingsView
    as_of: datetime
    active_agent_receipts: int
    active_generator_receipts: int
    active_security_receipts: int = 0
    agent_receipts_impact_not_measured: int = 0
    agent_receipts_impact_override: int = 0
    revoked_receipts: int
    capabilities_count: int
    gate_slice_active_submissions: int
    pending_tiebreaker_count: int
    pending_human_review_count: int
    # Accepted submissions with no receipt that nobody has declined.
    accepted_unminted_count: int
    # Accepted submissions declined as a whole.
    accepted_declined_count: int = 0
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
    sla_auto_credit_loop: PopiSlaAutoCreditLoopRuntime | None = None
    # Result of checking the caller's Backroom operator proof on this read:
    # verified, missing, invalid or unavailable. PoPI writes use the same check.
    operator_proof: str | None = None
    # record accepts an unverified PoPI write; require refuses it. Host setting.
    operator_proof_mode: str | None = None
    # Unverified PoPI writes in the last 7 days, by outcome. Counts stored watcher
    # events, at most 200 a day.
    unverified_writes_7d: dict[str, int] | None = None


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
    track_instructions: dict[PopiTrack, PopiTrackInstruction] = Field(
        default_factory=default_track_instructions
    )


class PopiPublicTrackManifest(BaseModel):
    """Self-describing per-track competition manifest for agents and human miners."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    track: PopiTrack
    bucket_key: str
    title: str
    summary: str
    share_bps: _Bps
    active_load: Annotated[float, Field(ge=0.0)] = 0.0
    target_credits: Annotated[float, Field(gt=0.0)] = 1.0
    utilization: Annotated[float, Field(ge=0.0, le=1.0)] = 0.0
    paid_bps: _Bps = 0
    burned_bps: _Bps = 0
    active_receipts: Annotated[int, Field(ge=0)] = 0
    target_repos: list[str] = Field(default_factory=list)
    tier_credits: dict[PopiImpactTier, float] = Field(
        default_factory=lambda: dict(DEFAULT_TIER_CREDITS)
    )
    disclosure_channel: PopiDisclosureChannel = "public"
    reproducible_poc_required: bool = False
    submission_channel: str
    submission_url: str | None = None
    skill_url: str
    skill_repo_url: str | None = None
    capabilities_url: str
    receipts_url: str
    how_to_submit: list[str] = Field(default_factory=list)
    focus_areas: list[str] = Field(default_factory=list)
    instructions_markdown: str = ""


class PopiPublicTracksResponse(BaseModel):
    """Agent- and human-friendly discovery manifest across all SN118 PoPI tracks."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    mode: PopiMode
    as_of: datetime
    taper_curve: PopiTaperCurve
    taper_tau_days: float
    taper_power_p: float
    taper_half_life_days: float
    burn_fraction: Annotated[float, Field(ge=0.0, le=1.0)] = 0.0
    effective_burn_bps: _Bps = 0
    tier_credits: dict[PopiImpactTier, float] = Field(
        default_factory=lambda: dict(DEFAULT_TIER_CREDITS)
    )
    already_shipped_capabilities_url: str = "/api/v1/public/popi/capabilities"
    leaderboard_url: str = "/api/v1/public/popi/leaderboard"
    receipts_url: str = "/api/v1/public/popi/receipts"
    impact_thresholds: PopiImpactThresholds = Field(
        default_factory=PopiImpactThresholds
    )
    # Live Stage-1 gate policy, so miners read the floors instead of asking.
    agent_gate_quality_floor: Annotated[float, Field(ge=0.0, le=1.0)]
    generator_gate_discrimination_floor: Annotated[float, Field(ge=0.0, le=1.0)]
    gate_window_days: Annotated[int, Field(ge=1, le=365)]
    evaluations_url_template: str = "/api/v1/public/popi/evaluations/{submission_id}"
    security_policy_url: str = "/api/v1/public/popi/security-policy"
    github_link_url: str = "https://dittobench.ai/reviews"
    tracks: list[PopiPublicTrackManifest]
    tracks_by_id: dict[PopiTrack, PopiPublicTrackManifest]
