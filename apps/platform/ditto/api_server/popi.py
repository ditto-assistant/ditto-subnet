"""Core domain logic for SN118 Proof of Product Improvement (PoPI / PoBI).

Implements:
1. Sybil-proof time-tapered lifetime weighting (Power-Law Royalty & Exponential
   Half-Life) summed linearly per miner hotkey across non-revoked receipts.
2. Emission allocation across the Agent PoPI, Generator PoBI, Mac Runner
   Security PoPI and Researchability Gate buckets, plus a merged-contribution
   bucket that is absent while its share is 0, with dynamic innovation-scaled
   utilization and burn.
3. Multi-Model Council consensus resolution (unanimous accept/reject, split-vote
   tiebreaker escalation, conservative/median tier selection).
4. CAS-guarded settings updates, receipt mint, update and revocation (each logged
   in public, with the capability catalog kept in step), evaluation recording, and
   live-vs-shadow diff.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.popi import (
    BASIS_POINT_SCALE,
    DEFAULT_SECURITY_TARGET_REPOS,
    DEFAULT_TIER_CREDITS,
    MAC_RUNNER_SECURITY_TARGET_REPO,
    MERGED_CONTRIBUTION_TRACK,
    POPI_TRACKS,
    PRIVATE_DISCLOSURE_CHANNEL,
    RECEIPT_STATE_LABELS,
    RECEIPT_UPDATE_FIELDS,
    PopiBucketUtilization,
    PopiCapabilityRow,
    PopiCapabilityUpsertRequest,
    PopiContributionPolicy,
    PopiCouncilBillingMode,
    PopiCouncilEvalBillingMode,
    PopiCouncilLoopRuntime,
    PopiCouncilStatus,
    PopiCouncilVote,
    PopiEvaluationRecordRequest,
    PopiEvaluationRetryRequest,
    PopiEvaluationRow,
    PopiImpactRecordRequest,
    PopiImpactRecordRow,
    PopiImpactThresholds,
    PopiImpactTier,
    PopiMinerWeightRow,
    PopiPublicTrackManifest,
    PopiPublicTracksResponse,
    PopiReceiptAuditAction,
    PopiReceiptAuditPage,
    PopiReceiptAuditRow,
    PopiReceiptChange,
    PopiReceiptMintRequest,
    PopiReceiptRevokeRequest,
    PopiReceiptRow,
    PopiReceiptState,
    PopiReceiptUpdateRequest,
    PopiRewardDecisionRequest,
    PopiSettingsAuditRow,
    PopiSettingsUpdate,
    PopiSettingsValues,
    PopiSettingsView,
    PopiSlaAutoCreditLoopRuntime,
    PopiStatusResponse,
    PopiTrack,
    PopiTrackInstruction,
    PopiWeightDiffEntry,
    PopiWeightEnvelope,
    build_security_track_policy,
    contribution_share_confirmation,
    default_track_instructions,
    popi_settings_confirmation,
)
from ditto.api_server import popi_declines, popi_impact
from ditto.api_server.operator_proof import OperatorProofOutcome
from ditto.api_server.popi_declines import RewardDecisions
from ditto.db.models import (
    Agent,
    GeneratorSubmission,
    MinerGithubLink,
    PopiCapability,
    PopiEvaluation,
    PopiImpactRecord,
    PopiReceipt,
    PopiReceiptAudit,
    PopiRewardDecision,
    PopiSettings,
    PopiSettingsAudit,
)

logger = logging.getLogger(__name__)

SETTINGS_ID: Final = 1
RECEIPT_STATES: Final[tuple[str, ...]] = ("confirmed", "merged", "live")
_CLOCK_SKEW: Final = timedelta(minutes=5)
TIER_ORDER: Final[tuple[PopiImpactTier, ...]] = ("T1", "T2", "T3")
_RETRYABLE_COUNCIL_TRACKS: Final[frozenset[str]] = frozenset({"agent", "generator"})
DEFAULT_SETTINGS: Final = PopiSettingsValues()
# Tracks excluded from the Stage-1 Researchability Gate engagement slice.
# Security advisories are manually recorded for patched/shipped vulnerabilities
# and earn exclusively from the dedicated security_popi receipt bucket.
GATE_SLICE_INELIGIBLE_TRACKS: Final[frozenset[str]] = frozenset({"mac_runner_security"})
# Outcomes that never earn the researchability gate slice. Work that is already
# shipped or not novel is excluded alongside gate failures and overfitting, so
# re-uploading variants of a known submission cannot farm the slice.
GATE_SLICE_INELIGIBLE_CODES: Final[frozenset[str]] = frozenset(
    {
        "BELOW_RESEARCHABILITY_GATE",
        "OVERFIT_OR_BENCH_SPECIFIC",
        "ALREADY_SHIPPED_IN_PRODUCT",
        "NO_MATERIAL_NOVELTY",
    }
)


def compute_taper(age_days: float, settings: PopiSettingsValues) -> float:
    """Compute time-based royalty taper in ``(0, 1]`` for an improvement age.

    Negative ages (clock skew) are clamped to ``0.0`` (full weight ``1.0``).
    """
    age = max(0.0, float(age_days))
    if not math.isfinite(age):
        return 0.0
    if settings.taper_curve == "exponential":
        return float(0.5 ** (age / settings.taper_half_life_days))
    # Default: Power-Law Royalty: 1 / (1 + age / tau)^p
    return float(
        1.0 / ((1.0 + age / settings.taper_tau_days) ** settings.taper_power_p)
    )


def resolve_council_consensus(
    *,
    stage1_gate_passed: bool,
    votes: Sequence[PopiCouncilVote],
    override_status: PopiCouncilStatus | None = None,
    override_tier: PopiImpactTier | None = None,
) -> tuple[PopiCouncilStatus, PopiImpactTier | None]:
    """Resolve Multi-Model Council consensus from independent blind votes.

    Rules:
    - Explicit operator override takes precedence when supplied.
    - Stage-1 gate failure with no votes -> ``rejected``
      (``BELOW_RESEARCHABILITY_GATE``).
    - No votes on a gate-passing submission -> ``gate_only``.
    - 1 vote -> ``needs_tiebreaker`` (requires >= 2 independent model families).
    - 2+ votes:
      - Unanimous ``accept`` -> ``accepted`` with conservative/lower-median tier.
      - Unanimous ``reject`` -> ``rejected``.
      - Split 2-vote (1 accept, 1 reject) -> ``needs_tiebreaker``.
      - 3+ votes with strict majority ``accept`` -> ``accepted`` (lower-median of
        accept votes); strict majority ``reject`` -> ``rejected``;
        tie -> ``needs_human_review``.
    """
    if override_status is not None:
        return override_status, override_tier
    if not stage1_gate_passed:
        return "rejected", None
    if not votes:
        return "gate_only", None
    if len(votes) == 1:
        return "needs_tiebreaker", None

    accept_votes = [v for v in votes if v.verdict == "accept"]
    reject_votes = [v for v in votes if v.verdict == "reject"]

    if len(accept_votes) == len(votes):
        return "accepted", _conservative_tier(accept_votes)
    if len(reject_votes) == len(votes):
        return "rejected", None
    if len(votes) == 2:
        return "needs_tiebreaker", None
    if len(accept_votes) > len(reject_votes):
        return "accepted", _conservative_tier(accept_votes)
    if len(reject_votes) > len(accept_votes):
        return "rejected", None
    return "needs_human_review", None


def _conservative_tier(accept_votes: Sequence[PopiCouncilVote]) -> PopiImpactTier:
    """Return the lower-median (conservative) impact tier across accept votes."""
    indices = sorted(
        TIER_ORDER.index(v.impact_tier)
        for v in accept_votes
        if v.impact_tier is not None
    )
    if not indices:
        return "T1"
    # Lower median: for 2 votes picks min; for 3 votes picks middle.
    mid = (len(indices) - 1) // 2
    return TIER_ORDER[indices[mid]]


@dataclass(frozen=True)
class PopiWeightComputation:
    weights: dict[str, float]
    rows: list[PopiMinerWeightRow]
    effective_bucket_shares: dict[str, float]
    burn_fraction: float
    effective_burn_bps: int
    bucket_utilization: dict[str, PopiBucketUtilization]


def _bucket_utilization(
    *,
    bucket_bps: int,
    active_load: float,
    target: float,
    min_burn_scale: float,
) -> tuple[float, PopiBucketUtilization]:
    """Compute one bucket's paid emission share and utilization telemetry."""
    bucket_share = bucket_bps / BASIS_POINT_SCALE
    utilization = 0.0 if active_load <= 0.0 else min(1.0, active_load / target)
    paid_share = bucket_share * utilization * min_burn_scale
    paid_bps = min(bucket_bps, max(0, round(paid_share * BASIS_POINT_SCALE)))
    burned_bps = bucket_bps - paid_bps
    return paid_share, PopiBucketUtilization(
        active_load=active_load,
        target=target,
        utilization=utilization,
        paid_bps=paid_bps,
        burned_bps=burned_bps,
    )


# One (coldkey, GitHub account id) pair that belongs to the same person.
ContributorLink = tuple[str, int]


class ContributorPeople:
    """Groups GitHub accounts and coldkeys that any link connects."""

    def __init__(self, links: Iterable[ContributorLink] = ()) -> None:
        self._parent: dict[tuple[str, str], tuple[str, str]] = {}
        for coldkey, account in links:
            self.join(coldkey, account)

    def _find(self, node: tuple[str, str]) -> tuple[str, str]:
        self._parent.setdefault(node, node)
        while self._parent[node] != node:
            self._parent[node] = self._parent[self._parent[node]]
            node = self._parent[node]
        return node

    def join(self, coldkey: str, account: int) -> None:
        self._parent[self._find(("github", str(account)))] = self._find(
            ("coldkey", coldkey)
        )

    def of_account(self, account: int) -> tuple[str, str]:
        return self._find(("github", str(account)))

    def of_coldkey(self, coldkey: str) -> tuple[str, str]:
        return self._find(("coldkey", coldkey))


def tapered_credit(
    tier: PopiImpactTier,
    started_at: datetime,
    *,
    settings: PopiSettingsValues,
    as_of: datetime,
) -> float:
    age_days = max(0.0, (_utc(as_of) - _utc(started_at)).total_seconds() / 86400)
    return float(settings.tier_credits[tier]) * compute_taper(age_days, settings)


def cap_credits(
    held: Sequence[tuple[tuple[str, str], float]], *, cap: float
) -> list[float]:
    """Scale each ``(person, credit)`` so no person holds more than ``cap``."""
    totals: dict[tuple[str, str], float] = {}
    for person, credit in held:
        totals[person] = totals.get(person, 0.0) + credit
    return [
        credit * min(1.0, cap / totals[person]) if credit > 0.0 else 0.0
        for person, credit in held
    ]


def contribution_active_credits(
    receipts: Sequence[PopiReceipt],
    *,
    settings: PopiSettingsValues,
    as_of: datetime,
    links: Iterable[ContributorLink] = (),
) -> dict[str, float]:
    """Tapered merged-contribution credits per hotkey, capped per person.

    GitHub accounts and coldkeys that a receipt or a GitHub link connects are one
    person, however long the chain, so splitting work across keys does not raise
    the cap. Credits over the cap are left out until older ones taper.
    """
    people = ContributorPeople(links)
    # A fixed order, so every reader sums the same floats alike.
    ordered = sorted(
        (r for r in receipts if r.track == MERGED_CONTRIBUTION_TRACK),
        key=lambda r: (receipt_clock_start(r), str(r.receipt_id)),
    )
    for receipt in ordered:
        # The database requires the account on every receipt of this track.
        assert receipt.contributor_github_user_id is not None
        people.join(receipt.miner_coldkey, receipt.contributor_github_user_id)
    active = [r for r in ordered if r.revoked_at is None]
    capped = cap_credits(
        [
            (
                people.of_coldkey(receipt.miner_coldkey),
                tapered_credit(
                    receipt.impact_tier,  # type: ignore[arg-type]
                    receipt_clock_start(receipt),
                    settings=settings,
                    as_of=as_of,
                ),
            )
            for receipt in active
        ],
        cap=settings.contribution_policy.max_active_credits_per_person,
    )
    credits: dict[str, float] = {}
    for receipt, credit in zip(active, capped, strict=True):
        if credit > 0.0:
            hotkey = receipt.miner_hotkey
            credits[hotkey] = credits.get(hotkey, 0.0) + credit
    return credits


async def contributor_links(session: AsyncSession) -> list[ContributorLink]:
    """Every verified link, revoked ones included: they still name one person."""
    rows = await session.execute(
        select(MinerGithubLink.coldkey, MinerGithubLink.github_user_id).distinct()
    )
    return sorted((coldkey, account) for coldkey, account in rows)


async def paid_contributor_links(
    session: AsyncSession, settings: PopiSettingsValues
) -> list[ContributorLink]:
    """The links the live fold needs: none, and no query, at a zero share."""
    if settings.contribution_popi_share_bps == 0:
        return []
    return await contributor_links(session)


def compute_popi_weights(
    *,
    receipts: Sequence[PopiReceipt],
    gate_evaluations: Sequence[PopiEvaluation],
    settings: PopiSettingsValues,
    as_of: datetime,
    links: Iterable[ContributorLink] = (),
) -> PopiWeightComputation:
    """Deterministic, Sybil-proof lifetime PoPI/PoBI + Gate Slice weight fold.

    Each non-revoked receipt contributes ``TierCredit_i * Taper(as_of - clock_start_i)``
    linearly to its miner hotkey inside its track bucket (``agent``, ``generator``,
    or ``mac_runner_security``).
    Gate-slice-eligible evaluations inside the rolling ``gate_window_days`` window
    split the gate engagement bucket equally per owner coldkey: each coldkey holds
    one slot, paid to the hotkey of its newest qualifying submission, however many
    submissions, hotkeys, or tracks it uses. Evaluations on
    ``GATE_SLICE_INELIGIBLE_TRACKS`` (``mac_runner_security``) never hold
    gate-slice slots.

    Dynamic innovation-scaled emission burn: each bucket unlocks
    ``utilization_b = min(1.0, active_load_b / target_b)`` of its configured
    bps share (further scaled by ``(10000 - min_burn_bps) / 10000``). Any
    unutilized capacity accrues to ``burn_fraction`` (routed to the burn UID)
    instead of overpaying capital.

    The merged-contribution bucket takes part only while it has a share. At zero
    it is absent from every output, so the served envelope is byte for byte what
    it was before the bucket existed, whatever receipts are stored.
    """
    now_utc = as_of.astimezone(UTC) if as_of.tzinfo else as_of.replace(tzinfo=UTC)
    window_start = now_utc - timedelta(days=settings.gate_window_days)

    agent_raw: dict[str, float] = {}
    gen_raw: dict[str, float] = {}
    security_raw: dict[str, float] = {}
    gate_raw: dict[str, float] = {}
    coldkey_by_hotkey: dict[str, str] = {}
    agent_counts: dict[str, int] = {}
    gen_counts: dict[str, int] = {}
    security_counts: dict[str, int] = {}
    gate_counts: dict[str, int] = {}

    for receipt in receipts:
        if receipt.revoked_at is not None:
            continue
        started = receipt_clock_start(receipt)
        age_days = max(0.0, (now_utc - started).total_seconds() / 86400.0)
        tier: PopiImpactTier = receipt.impact_tier  # type: ignore[assignment]
        credit = float(settings.tier_credits.get(tier, DEFAULT_TIER_CREDITS["T1"]))
        effective = credit * compute_taper(age_days, settings)
        if effective <= 0.0:
            continue
        hk = receipt.miner_hotkey
        coldkey_by_hotkey.setdefault(hk, receipt.miner_coldkey)
        if receipt.track == "agent":
            agent_raw[hk] = agent_raw.get(hk, 0.0) + effective
            agent_counts[hk] = agent_counts.get(hk, 0) + 1
        elif receipt.track == "mac_runner_security":
            security_raw[hk] = security_raw.get(hk, 0.0) + effective
            security_counts[hk] = security_counts.get(hk, 0) + 1
        elif receipt.track == "generator":
            gen_raw[hk] = gen_raw.get(hk, 0.0) + effective
            gen_counts[hk] = gen_counts.get(hk, 0) + 1

    # One gate slot per owner coldkey: keep its newest qualifying evaluation.
    gate_slots: dict[str, tuple[datetime, str, str]] = {}
    for ev in gate_evaluations:
        if ev.superseded_at is not None:
            continue
        if ev.track in GATE_SLICE_INELIGIBLE_TRACKS:
            continue
        if not ev.gate_slice_eligible or not ev.stage1_gate_passed:
            continue
        if ev.rejection_code in GATE_SLICE_INELIGIBLE_CODES:
            continue
        ev_time = (
            ev.evaluated_at.astimezone(UTC)
            if ev.evaluated_at.tzinfo
            else ev.evaluated_at.replace(tzinfo=UTC)
        )
        if ev_time < window_start:
            continue
        # The submission id breaks timestamp ties so every reader folds alike.
        candidate = (ev_time, ev.submission_id, ev.miner_hotkey)
        held = gate_slots.get(ev.miner_coldkey)
        if held is None or candidate > held:
            gate_slots[ev.miner_coldkey] = candidate
    for coldkey, (_, _, hk) in sorted(gate_slots.items()):
        coldkey_by_hotkey.setdefault(hk, coldkey)
        gate_raw[hk] = gate_raw.get(hk, 0.0) + 1.0
        gate_counts[hk] = gate_counts.get(hk, 0) + 1

    agent_total = sum(agent_raw.values())
    gen_total = sum(gen_raw.values())
    security_total = sum(security_raw.values())
    gate_total = sum(gate_raw.values())
    pays_contributions = settings.contribution_popi_share_bps > 0
    contribution_raw = (
        contribution_active_credits(
            receipts, settings=settings, as_of=now_utc, links=links
        )
        if pays_contributions
        else {}
    )
    contribution_total = sum(contribution_raw.values())
    contribution_counts: dict[str, int] = {}
    if pays_contributions:
        for receipt in receipts:
            if (
                receipt.track == MERGED_CONTRIBUTION_TRACK
                and receipt.revoked_at is None
            ):
                hk = receipt.miner_hotkey
                coldkey_by_hotkey.setdefault(hk, receipt.miner_coldkey)
                contribution_counts[hk] = contribution_counts.get(hk, 0) + 1

    min_burn_scale = (BASIS_POINT_SCALE - settings.min_burn_bps) / BASIS_POINT_SCALE
    agent_share, agent_util = _bucket_utilization(
        bucket_bps=settings.agent_popi_share_bps,
        active_load=agent_total,
        target=float(settings.agent_target_active_credits),
        min_burn_scale=min_burn_scale,
    )
    gen_share, gen_util = _bucket_utilization(
        bucket_bps=settings.generator_pobi_share_bps,
        active_load=gen_total,
        target=float(settings.generator_target_active_credits),
        min_burn_scale=min_burn_scale,
    )
    security_share, security_util = _bucket_utilization(
        bucket_bps=settings.security_popi_share_bps,
        active_load=security_total,
        target=float(settings.security_target_active_credits),
        min_burn_scale=min_burn_scale,
    )
    gate_share, gate_util = _bucket_utilization(
        bucket_bps=settings.gate_slice_share_bps,
        active_load=gate_total,
        target=float(settings.gate_target_active_submissions),
        min_burn_scale=min_burn_scale,
    )

    total_paid_share = agent_share + gen_share + security_share + gate_share
    contribution_share = 0.0
    if pays_contributions:
        contribution_share, contribution_util = _bucket_utilization(
            bucket_bps=settings.contribution_popi_share_bps,
            active_load=contribution_total,
            target=float(settings.contribution_policy.target_active_credits),
            min_burn_scale=min_burn_scale,
        )
        total_paid_share += contribution_share
    burn_fraction = min(1.0, max(0.0, 1.0 - total_paid_share))
    effective_burn_bps = min(
        BASIS_POINT_SCALE, max(0, round(burn_fraction * BASIS_POINT_SCALE))
    )
    bucket_utilization = {
        "agent_popi": agent_util,
        "generator_pobi": gen_util,
        "security_popi": security_util,
        "gate_slice": gate_util,
    }
    if pays_contributions:
        bucket_utilization["contribution_popi"] = contribution_util

    if total_paid_share <= 0.0:
        return PopiWeightComputation(
            weights={},
            rows=[],
            effective_bucket_shares={
                "agent_popi": 0.0,
                "generator_pobi": 0.0,
                "security_popi": 0.0,
                "gate_slice": 0.0,
                **({"contribution_popi": 0.0} if pays_contributions else {}),
            },
            burn_fraction=1.0,
            effective_burn_bps=BASIS_POINT_SCALE,
            bucket_utilization=bucket_utilization,
        )

    all_hotkeys = sorted(
        set(agent_raw)
        | set(gen_raw)
        | set(security_raw)
        | set(gate_raw)
        | set(contribution_raw)
    )
    weights: dict[str, float] = {}
    rows: list[PopiMinerWeightRow] = []

    for hk in all_hotkeys:
        a_w = (
            (agent_raw.get(hk, 0.0) / agent_total) * agent_share
            if agent_total > 0.0
            else 0.0
        )
        g_w = (gen_raw.get(hk, 0.0) / gen_total) * gen_share if gen_total > 0.0 else 0.0
        sec_w = (
            (security_raw.get(hk, 0.0) / security_total) * security_share
            if security_total > 0.0
            else 0.0
        )
        gate_w = (
            (gate_raw.get(hk, 0.0) / gate_total) * gate_share
            if gate_total > 0.0
            else 0.0
        )
        contribution_w = (
            (contribution_raw.get(hk, 0.0) / contribution_total) * contribution_share
            if contribution_total > 0.0
            else 0.0
        )
        total_w = a_w + g_w + sec_w + gate_w + contribution_w
        if total_w <= 0.0:
            continue
        weights[hk] = total_w
        rows.append(
            PopiMinerWeightRow(
                miner_hotkey=hk,
                miner_coldkey=coldkey_by_hotkey.get(hk),
                agent_popi_weight=a_w,
                generator_pobi_weight=g_w,
                security_popi_weight=sec_w,
                contribution_popi_weight=contribution_w,
                gate_slice_weight=gate_w,
                total_weight=total_w,
                active_agent_receipts=agent_counts.get(hk, 0),
                active_generator_receipts=gen_counts.get(hk, 0),
                active_security_receipts=security_counts.get(hk, 0),
                active_contribution_receipts=contribution_counts.get(hk, 0),
                gate_slice_submissions=gate_counts.get(hk, 0),
            )
        )

    rows.sort(key=lambda r: (-r.total_weight, r.miner_hotkey))
    return PopiWeightComputation(
        weights=weights,
        rows=rows,
        effective_bucket_shares={
            "agent_popi": agent_share,
            "generator_pobi": gen_share,
            "security_popi": security_share,
            "gate_slice": gate_share,
            **({"contribution_popi": contribution_share} if pays_contributions else {}),
        },
        burn_fraction=burn_fraction,
        effective_burn_bps=effective_burn_bps,
        bucket_utilization=bucket_utilization,
    )


def compute_shadow_diff(
    popi_weights: Mapping[str, float],
    live_weights: Mapping[str, float],
    *,
    limit: int = 20,
) -> tuple[list[PopiWeightDiffEntry], float]:
    """Compare PoPI weights against live KOTH weights (L1 distance + top movers)."""
    keys = sorted(set(popi_weights) | set(live_weights))
    entries: list[PopiWeightDiffEntry] = []
    l1 = 0.0
    for hk in keys:
        pw = float(popi_weights.get(hk, 0.0))
        lw = float(live_weights.get(hk, 0.0))
        delta = pw - lw
        l1 += abs(delta)
        entries.append(
            PopiWeightDiffEntry(
                miner_hotkey=hk,
                popi_weight=pw,
                live_weight=lw,
                delta=delta,
            )
        )
    entries.sort(key=lambda e: (-abs(e.delta), e.miner_hotkey))
    return entries[:limit], l1


def _parse_track_instructions_json(
    raw: dict | None,
) -> dict[PopiTrack, PopiTrackInstruction]:
    merged = default_track_instructions()
    if not isinstance(raw, dict):
        return merged
    for track in POPI_TRACKS:
        entry = raw.get(track)
        if isinstance(entry, dict):
            merged[track] = PopiTrackInstruction.model_validate(entry)
    return merged


def _row_to_settings_values(row: PopiSettings | None) -> PopiSettingsValues:
    if row is None:
        return DEFAULT_SETTINGS
    raw_repos = row.security_target_repos
    repos = (
        list(raw_repos)
        if isinstance(raw_repos, list) and len(raw_repos) > 0
        else list(DEFAULT_SECURITY_TARGET_REPOS)
    )
    return PopiSettingsValues(
        mode=row.mode,  # type: ignore[arg-type]
        hybrid_popi_share_bps=row.hybrid_popi_share_bps,
        agent_popi_share_bps=row.agent_popi_share_bps,
        generator_pobi_share_bps=row.generator_pobi_share_bps,
        security_popi_share_bps=row.security_popi_share_bps,
        gate_slice_share_bps=row.gate_slice_share_bps,
        contribution_popi_share_bps=row.contribution_popi_share_bps,
        agent_target_active_credits=row.agent_target_active_credits,
        generator_target_active_credits=row.generator_target_active_credits,
        security_target_active_credits=row.security_target_active_credits,
        gate_target_active_submissions=row.gate_target_active_submissions,
        min_burn_bps=row.min_burn_bps,
        taper_curve=row.taper_curve,  # type: ignore[arg-type]
        taper_tau_days=row.taper_tau_days,
        taper_power_p=row.taper_power_p,
        taper_half_life_days=row.taper_half_life_days,
        tier_credits=row.tier_credits_json or dict(DEFAULT_TIER_CREDITS),  # type: ignore[arg-type]
        gate_window_days=row.gate_window_days,
        agent_gate_quality_floor=row.agent_gate_quality_floor,
        generator_gate_discrimination_floor=row.generator_gate_discrimination_floor,
        disable_continual_retests=row.disable_continual_retests,
        disable_dueling_seasons=row.disable_dueling_seasons,
        disable_top5_confirmations=row.disable_top5_confirmations,
        single_pass_generator_gate=row.single_pass_generator_gate,
        council_loop_enabled=bool(row.council_loop_enabled),
        sla_auto_credit_enabled=bool(row.sla_auto_credit_enabled),
        sla_auto_credit_wait_hours=int(row.sla_auto_credit_wait_hours),
        sla_auto_credit_daily_cap=int(row.sla_auto_credit_daily_cap),
        agent_stage1_quorum=row.agent_stage1_quorum,
        security_target_repos=repos,
        track_instructions=_parse_track_instructions_json(row.track_instructions),
        impact_thresholds=PopiImpactThresholds.model_validate(
            row.impact_thresholds or {}
        ),
        contribution_policy=PopiContributionPolicy.model_validate(
            row.contribution_policy or {}
        ),
    )


def effective_agent_stage1_quorum(settings: PopiSettingsValues) -> int:
    """Effective Stage-1 score quorum for agents.

    Outside PoPI ``enforce`` mode (``off`` / ``shadow`` / ``hybrid``), legacy
    KOTH/leaderboard contracts always require the full 3-validator quorum
    (``SCORING_QUORUM``). Under ``enforce`` mode, Stage 1 is strictly the
    quality floor gate before the AI Council, so operators may lower
    ``agent_stage1_quorum`` down to 1 without risking legacy weight contracts.
    """
    from ditto.db.queries.scores import SCORING_QUORUM

    if settings.mode != "enforce":
        return SCORING_QUORUM
    return max(1, min(SCORING_QUORUM, int(settings.agent_stage1_quorum)))


def settings_view(
    values: PopiSettingsValues, row: PopiSettings | None
) -> PopiSettingsView:
    return PopiSettingsView(
        version=row.version if row is not None else 0,
        settings=values,
        updated_by=row.updated_by if row is not None else None,
        updated_at=row.updated_at if row is not None else None,
        confirmation_hint=popi_settings_confirmation(values.mode),
    )


async def load_settings(
    session: AsyncSession,
) -> tuple[PopiSettingsValues, PopiSettings | None]:
    row = await session.get(PopiSettings, SETTINGS_ID)
    return _row_to_settings_values(row), row


def _merge_contribution_settings(
    settings: PopiSettingsValues,
    before: PopiSettingsValues,
    payload: PopiSettingsUpdate,
) -> PopiSettingsValues:
    """Keep contribution fields a client left out, and guard giving it a share.

    A client that predates the track must not reset its policy or its share.
    """
    sent = settings.model_fields_set
    share = (
        settings.contribution_popi_share_bps
        if "contribution_popi_share_bps" in sent
        else before.contribution_popi_share_bps
    )
    policy = before.contribution_policy
    if "contribution_policy" in sent:
        changes = settings.contribution_policy.model_dump(exclude_unset=True)
        policy = PopiContributionPolicy.model_validate(
            {**policy.model_dump(), **changes}
        )
    merged = settings.model_copy(
        update={"contribution_popi_share_bps": share, "contribution_policy": policy}
    )
    total = (
        merged.agent_popi_share_bps
        + merged.generator_pobi_share_bps
        + merged.security_popi_share_bps
        + merged.gate_slice_share_bps
        + share
    )
    if total != BASIS_POINT_SCALE:
        raise HTTPException(
            status_code=422,
            detail=(
                f"the five bucket shares must sum to {BASIS_POINT_SCALE}, got "
                f"{total}; contribution_popi_share_bps is {share}"
            ),
        )
    if share > 0 and not policy.owner_confirmed:
        raise HTTPException(
            status_code=422,
            detail=(
                "the contribution bucket cannot have a share until "
                "contribution_policy.owner_confirmed is true"
            ),
        )
    if share > before.contribution_popi_share_bps:
        expected = contribution_share_confirmation(share)
        if payload.contribution_share_confirmation != expected:
            raise HTTPException(
                status_code=400,
                detail=(
                    "contribution_share_confirmation must match exact phrase: "
                    f"{expected!r}"
                ),
            )
    return merged


async def apply_settings(
    session: AsyncSession,
    payload: PopiSettingsUpdate,
    *,
    now: datetime | None = None,
) -> PopiSettingsView:
    """CAS-guarded update to ``popi_settings`` with explicit confirmation and audit."""
    expected_phrase = popi_settings_confirmation(payload.settings.mode)
    if payload.confirmation != expected_phrase:
        raise HTTPException(
            status_code=400,
            detail=f"confirmation must match exact phrase: {expected_phrase!r}",
        )
    ts = now or datetime.now(UTC)
    row = await session.get(PopiSettings, SETTINGS_ID, with_for_update=True)
    if row is None:
        row = PopiSettings(id=SETTINGS_ID, version=0)
        session.add(row)
        await session.flush()

    if row.version != payload.expected_version:
        raise HTTPException(
            status_code=409,
            detail=(
                f"stale popi_settings version: expected {payload.expected_version}, "
                f"current is {row.version}"
            ),
        )

    before_values = _row_to_settings_values(row)
    before_quorum = effective_agent_stage1_quorum(before_values)
    before_dict = before_values.model_dump(mode="json")
    s = payload.settings
    if "impact_thresholds" not in s.model_fields_set:
        # A client that predates the impact rule must not reset its thresholds.
        s = s.model_copy(update={"impact_thresholds": before_values.impact_thresholds})
    sla_preserved: dict[str, object] = {}
    for field_name in (
        "sla_auto_credit_enabled",
        "sla_auto_credit_wait_hours",
        "sla_auto_credit_daily_cap",
    ):
        if field_name not in s.model_fields_set:
            sla_preserved[field_name] = getattr(before_values, field_name)
    if sla_preserved:
        # A client that predates the SLA auto-credit policy must not reset it.
        s = s.model_copy(update=sla_preserved)
    s = _merge_contribution_settings(s, before_values, payload)
    if (
        s.mode != "enforce"
        and s.agent_stage1_quorum < 3
        and s.agent_stage1_quorum != before_values.agent_stage1_quorum
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                f"agent_stage1_quorum={s.agent_stage1_quorum} (< 3) "
                "is only allowed when mode == 'enforce'"
            ),
        )
    row.mode = s.mode
    row.hybrid_popi_share_bps = s.hybrid_popi_share_bps
    row.agent_popi_share_bps = s.agent_popi_share_bps
    row.generator_pobi_share_bps = s.generator_pobi_share_bps
    row.security_popi_share_bps = s.security_popi_share_bps
    row.gate_slice_share_bps = s.gate_slice_share_bps
    row.contribution_popi_share_bps = s.contribution_popi_share_bps
    row.agent_target_active_credits = s.agent_target_active_credits
    row.generator_target_active_credits = s.generator_target_active_credits
    row.security_target_active_credits = s.security_target_active_credits
    row.gate_target_active_submissions = s.gate_target_active_submissions
    row.min_burn_bps = s.min_burn_bps
    row.taper_curve = s.taper_curve
    row.taper_tau_days = s.taper_tau_days
    row.taper_power_p = s.taper_power_p
    row.taper_half_life_days = s.taper_half_life_days
    row.tier_credits_json = dict(s.tier_credits)
    row.gate_window_days = s.gate_window_days
    row.agent_gate_quality_floor = s.agent_gate_quality_floor
    row.generator_gate_discrimination_floor = s.generator_gate_discrimination_floor
    row.disable_continual_retests = s.disable_continual_retests
    row.disable_dueling_seasons = s.disable_dueling_seasons
    row.disable_top5_confirmations = s.disable_top5_confirmations
    row.single_pass_generator_gate = s.single_pass_generator_gate
    row.council_loop_enabled = s.council_loop_enabled
    row.sla_auto_credit_enabled = s.sla_auto_credit_enabled
    row.sla_auto_credit_wait_hours = s.sla_auto_credit_wait_hours
    row.sla_auto_credit_daily_cap = s.sla_auto_credit_daily_cap
    row.agent_stage1_quorum = s.agent_stage1_quorum
    row.security_target_repos = list(s.security_target_repos)
    row.track_instructions = {
        track: instruction.model_dump(mode="json")
        for track, instruction in s.track_instructions.items()
    }
    row.impact_thresholds = s.impact_thresholds.model_dump(mode="json")
    row.contribution_policy = s.contribution_policy.model_dump(mode="json")
    row.version = row.version + 1
    row.updated_by = payload.actor
    row.updated_at = ts

    after_dict = s.model_dump(mode="json")
    session.add(
        PopiSettingsAudit(
            version=row.version,
            actor=payload.actor,
            reason=payload.reason,
            before=before_dict,
            after=after_dict,
            created_at=ts,
        )
    )
    await session.flush()
    after_quorum = effective_agent_stage1_quorum(s)
    if after_quorum > before_quorum:
        # Agents finalized under the lower quorum are ``scored``, which the
        # ticket allocator never leases: without this they could never collect
        # the scores the raised quorum now asks for.
        from ditto.db.queries.quorum_reopen import reopen_below_quorum_agents

        await reopen_below_quorum_agents(session, required_quorum=after_quorum, now=ts)
    return settings_view(s, row)


def receipt_state(
    shipped_at: datetime | None, private_merge_attestation_sha: str | None
) -> PopiReceiptState:
    """Public state of a receipt. Merged code can still be switched off."""
    if shipped_at is not None:
        return "live"
    if private_merge_attestation_sha is not None:
        return "merged"
    return "confirmed"


def receipt_clock_start(receipt: PopiReceipt) -> datetime:
    """When a receipt's taper started, in UTC. Fixed at mint, never moved."""
    return _utc(receipt.taper_started_at)


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def _withhold_details(receipt: PopiReceipt) -> bool:
    """A security fix that has not landed must not be described in public."""
    return (
        receipt.track == "mac_runner_security"
        and receipt_state(receipt.shipped_at, receipt.private_merge_attestation_sha)
        == "confirmed"
    )


def receipt_to_row(
    receipt: PopiReceipt,
    *,
    settings: PopiSettingsValues,
    as_of: datetime,
    impact: Mapping[popi_impact.FeatureKey, PopiImpactRecord],
    public_view: bool = False,
) -> PopiReceiptRow:
    """Render a receipt with the current impact label from ``impact``."""
    age_days = max(
        0.0, (_utc(as_of) - receipt_clock_start(receipt)).total_seconds() / 86400.0
    )
    tier: PopiImpactTier = receipt.impact_tier  # type: ignore[assignment]
    credit = float(settings.tier_credits.get(tier, DEFAULT_TIER_CREDITS["T1"]))
    taper = 0.0 if receipt.revoked_at is not None else compute_taper(age_days, settings)
    state = receipt_state(receipt.shipped_at, receipt.private_merge_attestation_sha)
    row = PopiReceiptRow(
        receipt_id=receipt.receipt_id,
        track=receipt.track,  # type: ignore[arg-type]
        miner_coldkey=receipt.miner_coldkey,
        miner_hotkey=receipt.miner_hotkey,
        submission_id=receipt.submission_id,
        source_sha256=receipt.source_sha256,
        feature_slug=receipt.feature_slug,
        feature_title=receipt.feature_title,
        feature_summary=receipt.feature_summary,
        impact_tier=tier,
        tier_credit=credit,
        current_taper=taper,
        current_effective_credit=credit * taper,
        state=state,
        state_label=RECEIPT_STATE_LABELS[state],
        blog_post_url=receipt.blog_post_url,
        private_merge_attestation_sha=receipt.private_merge_attestation_sha,
        council_verdict_json=dict(receipt.council_verdict_json or {}),
        shipped_at=receipt.shipped_at,
        taper_started_at=receipt.taper_started_at,
        version=receipt.version,
        revoked_at=receipt.revoked_at,
        revocation_reason=receipt.revocation_reason,
        disclosure_channel=receipt.disclosure_channel,  # type: ignore[arg-type]
        target_repo=receipt.target_repo,
        generator_semver=receipt.generator_semver,
        impact=(
            popi_impact.receipt_impact_summary(receipt, impact)
            if receipt.track == "agent"
            else None
        ),
        impact_record_id=receipt.impact_record_id,
        impact_override=receipt.impact_override_reason is not None,
        impact_override_reason=receipt.impact_override_reason,
        minted_by=receipt.minted_by,
        created_at=receipt.created_at,
    )
    if not public_view:
        return row
    updates: dict[str, object] = {
        "minted_by": operator_role(receipt.minted_by),
        "impact_override_reason": _public_reason(receipt.impact_override_reason),
        "revocation_reason": _public_reason(receipt.revocation_reason),
    }
    if _withhold_details(receipt):
        updates |= {
            "feature_slug": _WITHHELD,
            "feature_title": "Security fix under responsible disclosure",
            "feature_summary": (
                "Technical details stay withheld until the fix is merged."
            ),
            "council_verdict_json": {},
            "blog_post_url": None,
            "redacted_for_responsible_disclosure": True,
        }
    return row.model_copy(update=updates)


# --- Receipt audit log ------------------------------------------------------

_WITHHELD: Final = "withheld"
_AUDITED_MINT_FIELDS: Final = (
    "track",
    "feature_slug",
    "impact_tier",
    "miner_hotkey",
    "taper_started_at",
    *RECEIPT_UPDATE_FIELDS,
)
# Operator reasons are free text, so anything private is scrubbed when shown.
_PRIVATE_REASON_RE: Final = re.compile(
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"  # email addresses
    r"|\bditto-assistant/(?!(?:ditto-subnet|mac-runner)(?![\w.-]))[\w.-]+\S*"
    r"|\bheyditto-stack\b\S*"
    r"|\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,64}\b",  # commit hashes
    re.IGNORECASE,
)


def operator_role(actor: str) -> str:
    """Public stand-in for who acted. Never the operator's email."""
    return "system" if actor.startswith(("system:", "seed:")) else "operator"


def _public_reason(reason: str | None) -> str | None:
    return reason and _PRIVATE_REASON_RE.sub("[redacted]", reason)


def _audit_value(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _utc(value).isoformat()
    return str(value)


def mint_changes(receipt: PopiReceipt) -> list[PopiReceiptChange]:
    """The recorded starting values of a new receipt."""
    return [
        PopiReceiptChange(field=field, old=None, new=_audit_value(value))
        for field in _AUDITED_MINT_FIELDS
        if (value := getattr(receipt, field)) is not None
    ]


async def append_receipt_audit(
    session: AsyncSession,
    receipt: PopiReceipt,
    *,
    action: PopiReceiptAuditAction,
    changes: Sequence[PopiReceiptChange],
    reason: str,
    actor: str,
    now: datetime,
    operator_proof: OperatorProofOutcome | None = None,
) -> PopiReceiptAudit:
    """Append one log entry inside the caller's transaction.

    ``operator_proof`` says how sure ``actor`` is; ``None`` when nobody checked.
    """
    entry = PopiReceiptAudit(
        receipt_id=receipt.receipt_id,
        receipt_version=receipt.version,
        action=action,
        changes=[c.model_dump(mode="json") for c in changes],
        reason=reason,
        operator=actor,
        operator_role=operator_role(actor),
        operator_proof=operator_proof,
        backfilled=False,
        created_at=now,
    )
    session.add(entry)
    await session.flush()
    return entry


def _audit_to_row(
    entry: PopiReceiptAudit, receipt: PopiReceipt, *, public_view: bool
) -> PopiReceiptAuditRow:
    changes = [PopiReceiptChange.model_validate(c) for c in entry.changes]
    reason = entry.reason
    if public_view:
        reason = _public_reason(reason) or ""
        if _withhold_details(receipt):
            reason = "Withheld under responsible disclosure until the fix is merged."
            changes = [
                c.model_copy(
                    update={
                        "old": c.old and _WITHHELD,
                        "new": c.new and _WITHHELD,
                    }
                )
                if c.field in ("feature_slug", "blog_post_url")
                else c
                for c in changes
            ]
    return PopiReceiptAuditRow(
        id=entry.id,
        receipt_id=entry.receipt_id,
        receipt_version=entry.receipt_version,
        action=entry.action,  # type: ignore[arg-type]
        changes=changes,
        reason=reason,
        operator_role=entry.operator_role,
        operator=None if public_view else entry.operator,
        operator_proof=None if public_view else entry.operator_proof,
        backfilled=entry.backfilled,
        created_at=entry.created_at,
    )


async def list_receipt_audit(
    session: AsyncSession,
    *,
    receipt_id: UUID | None,
    limit: int,
    offset: int,
    public_view: bool,
) -> PopiReceiptAuditPage:
    """Receipt log newest first, including entries of revoked receipts."""
    stmt = select(PopiReceiptAudit, PopiReceipt).join(
        PopiReceipt, PopiReceipt.receipt_id == PopiReceiptAudit.receipt_id
    )
    count_stmt = select(func.count()).select_from(PopiReceiptAudit)
    if receipt_id is not None:
        stmt = stmt.where(PopiReceiptAudit.receipt_id == receipt_id)
        count_stmt = count_stmt.where(PopiReceiptAudit.receipt_id == receipt_id)
    rows = (
        await session.execute(
            stmt.order_by(PopiReceiptAudit.id.desc()).limit(limit).offset(offset)
        )
    ).all()
    return PopiReceiptAuditPage(
        items=[_audit_to_row(e, r, public_view=public_view) for e, r in rows],
        count=int(await session.scalar(count_stmt) or 0),
        limit=limit,
        offset=offset,
    )


def validate_security_target_repo(
    target_repo: str | None, settings: PopiSettingsValues
) -> str:
    """Validate a security track target_repo against the live allowlist."""
    allowed = list(settings.security_target_repos)
    repo = target_repo or MAC_RUNNER_SECURITY_TARGET_REPO
    if repo not in allowed:
        raise HTTPException(
            status_code=422,
            detail=(
                f"mac_runner_security target_repo {repo!r} is not in live "
                f"security_target_repos allowlist: {allowed}"
            ),
        )
    return repo


def evaluation_to_row(
    ev: PopiEvaluation,
    *,
    public_view: bool = False,
    impact: Collection[PopiImpactRecord] = (),
    decisions: Mapping[popi_declines.SubmissionKey, RewardDecisions] | None = None,
) -> PopiEvaluationRow:
    rewards = (decisions or {}).get((ev.track, ev.submission_id), popi_declines.NONE)
    votes = [PopiCouncilVote.model_validate(v) for v in (ev.council_votes_json or [])]
    redact = (
        public_view and ev.track == "mac_runner_security" and not bool(ev.fix_merged)
    )
    if redact:
        repo_label = ev.target_repo or MAC_RUNNER_SECURITY_TARGET_REPO
        redacted_vote = (
            f"[Withheld under responsible disclosure until fix merges in {repo_label}]"
        )
        votes = [v.model_copy(update={"rationale": redacted_vote}) for v in votes]
        public_rationale: str | None = (
            f"Private security evaluation for {repo_label} is under "
            "responsible disclosure. Technical details remain withheld until a "
            "fix merges."
        )
    else:
        public_rationale = ev.public_rationale
    return PopiEvaluationRow(
        evaluation_id=ev.evaluation_id,
        track=ev.track,  # type: ignore[arg-type]
        submission_id=ev.submission_id,
        miner_coldkey=ev.miner_coldkey,
        miner_hotkey=ev.miner_hotkey,
        source_sha256=ev.source_sha256,
        stage1_gate_passed=ev.stage1_gate_passed,
        stage1_score=ev.stage1_score,
        council_status=ev.council_status,  # type: ignore[arg-type]
        recommended_tier=ev.recommended_tier,  # type: ignore[arg-type]
        council_votes=votes,
        rejection_code=ev.rejection_code,  # type: ignore[arg-type]
        public_rationale=public_rationale,
        cited_blog_url=ev.cited_blog_url,
        cited_submission_id=ev.cited_submission_id,
        gate_slice_eligible=(
            bool(ev.gate_slice_eligible)
            and ev.track not in GATE_SLICE_INELIGIBLE_TRACKS
        ),
        disclosure_channel=ev.disclosure_channel,  # type: ignore[arg-type]
        reproducible_poc_required=bool(ev.reproducible_poc_required),
        target_repo=ev.target_repo,
        fix_merged=bool(ev.fix_merged),
        redacted_for_responsible_disclosure=redact,
        recorded_by=operator_role(ev.recorded_by) if public_view else ev.recorded_by,
        evaluated_at=ev.evaluated_at,
        superseded_at=ev.superseded_at,
        superseded_by=(
            operator_role(ev.superseded_by)
            if public_view and ev.superseded_by is not None
            else ev.superseded_by
        ),
        superseded_reason=ev.superseded_reason,
        council_prompt_tokens=int(ev.council_prompt_tokens or 0),
        council_completion_tokens=int(ev.council_completion_tokens or 0),
        council_reasoning_tokens=int(ev.council_reasoning_tokens or 0),
        council_cost_microusd=int(ev.council_cost_microusd or 0),
        council_billing_mode=ev.council_billing_mode,  # type: ignore[arg-type]
        council_metered_votes=int(ev.council_metered_votes or 0),
        council_unmetered_votes=int(ev.council_unmetered_votes or 0),
        impact=[
            popi_impact.impact_summary(record, show_slug=not public_view)
            for record in impact
            if ev.track == "agent"
            and record.submission_id == ev.submission_id
            and record.source_sha256 == ev.source_sha256
        ],
        not_rewarded=popi_declines.public_declines(
            rewards,
            show_slug=not public_view,
            withheld=(
                "Withheld under responsible disclosure until the fix is merged."
                if redact
                else None
            ),
        ),
        reward_decisions=([] if public_view else popi_declines.log_rows(rewards.log)),
    )


async def load_current_impact(
    session: AsyncSession, rows: Sequence[PopiReceipt] | Sequence[PopiEvaluation]
) -> dict[popi_impact.FeatureKey, PopiImpactRecord]:
    """Current impact records for a page of receipts or evaluations."""
    return await popi_impact.load_current_records(
        session, {row.submission_id for row in rows if row.track == "agent"}
    )


async def record_impact(
    session: AsyncSession,
    payload: PopiImpactRecordRequest,
    *,
    now: datetime | None = None,
) -> PopiImpactRecordRow:
    values, row = await load_settings(session)
    return await popi_impact.record_impact(
        session,
        payload,
        thresholds=values.impact_thresholds,
        settings_version=row.version if row is not None else 0,
        now=now,
    )


def capability_to_row(
    cap: PopiCapability, *, public_view: bool = False
) -> PopiCapabilityRow:
    state: PopiReceiptState = cap.state  # type: ignore[assignment]
    return PopiCapabilityRow(
        slug=cap.slug,
        title=cap.title,
        summary=cap.summary,
        blog_post_url=cap.blog_post_url,
        track=cap.track,  # type: ignore[arg-type]
        generator_semver=cap.generator_semver,
        state=state,
        state_label=RECEIPT_STATE_LABELS[state],
        shipped_at=cap.shipped_at,
        receipt_id=cap.receipt_id,
        created_by=operator_role(cap.created_by) if public_view else cap.created_by,
        created_at=cap.created_at,
    )


def describable_capability() -> ColumnElement[bool]:
    """Leaves out rewarded security fixes that have not landed yet."""
    return or_(
        PopiCapability.track != "mac_runner_security",
        PopiCapability.state != "confirmed",
    )


async def upsert_capability(
    session: AsyncSession,
    payload: PopiCapabilityUpsertRequest,
    *,
    now: datetime | None = None,
) -> PopiCapabilityRow:
    """Seed or edit a shipped capability by hand."""
    ts = now or datetime.now(UTC)
    existing = await session.get(PopiCapability, payload.slug, with_for_update=True)
    if existing is None:
        if payload.shipped_at is None:
            raise HTTPException(
                status_code=422,
                detail="shipped_at is required for a new shipped capability",
            )
        cap = PopiCapability(
            slug=payload.slug,
            title=payload.title,
            summary=payload.summary,
            blog_post_url=payload.blog_post_url,
            track=payload.track,
            generator_semver=payload.generator_semver,
            state="live",
            shipped_at=payload.shipped_at,
            created_by=payload.actor,
            created_at=ts,
        )
        session.add(cap)
    else:
        if existing.state != "live":
            # Only the receipt, and so its public log, can say a feature shipped.
            raise HTTPException(
                status_code=409,
                detail=(
                    "this feature is rewarded but not live; set the shipped date "
                    f"on receipt {existing.receipt_id}"
                ),
            )
        existing.title = payload.title
        existing.summary = payload.summary
        existing.blog_post_url = payload.blog_post_url
        existing.track = payload.track
        if payload.generator_semver is not None:
            existing.generator_semver = payload.generator_semver
        if payload.shipped_at is not None:
            existing.shipped_at = payload.shipped_at
        cap = existing
    await session.flush()
    return capability_to_row(cap)


async def sync_receipt_capability(
    session: AsyncSession, receipt: PopiReceipt, *, actor: str, now: datetime
) -> None:
    """Make the catalog entry for a receipt's feature follow the receipt.

    The entry exists from mint so the council can reject copies. A receipt never
    takes over an entry that is further along for another reason. A merged
    contribution has no entry: a fix is not a product capability.
    """
    if receipt.track == MERGED_CONTRIBUTION_TRACK:
        return
    state = receipt_state(receipt.shipped_at, receipt.private_merge_attestation_sha)
    cap = await session.get(PopiCapability, receipt.feature_slug, with_for_update=True)
    if cap is None:
        cap = PopiCapability(
            slug=receipt.feature_slug, created_by=actor, created_at=now
        )
        session.add(cap)
    elif cap.receipt_id != receipt.receipt_id and (
        RECEIPT_STATES.index(state) < RECEIPT_STATES.index(cap.state)
    ):
        return
    if cap.receipt_id != receipt.receipt_id:
        cap.title = receipt.feature_title
        cap.summary = receipt.feature_summary
        cap.track = receipt.track
        if receipt.generator_semver is not None:
            cap.generator_semver = receipt.generator_semver
        cap.receipt_id = receipt.receipt_id
    cap.blog_post_url = receipt.blog_post_url
    cap.state = state
    cap.shipped_at = receipt.shipped_at
    await session.flush()


async def _release_receipt_capability(
    session: AsyncSession, receipt: PopiReceipt, *, now: datetime
) -> None:
    """Stop an unmerged feature from blocking others once its receipt is revoked.

    Merged and live features stay in the catalog: the product has them.
    """
    cap = await session.get(PopiCapability, receipt.feature_slug, with_for_update=True)
    if cap is None or cap.receipt_id != receipt.receipt_id or cap.state != "confirmed":
        return
    await session.delete(cap)
    await session.flush()
    others = (
        await session.scalars(
            select(PopiReceipt).where(
                PopiReceipt.feature_slug == receipt.feature_slug,
                PopiReceipt.revoked_at.is_(None),
            )
        )
    ).all()
    for other in others:
        await sync_receipt_capability(session, other, actor=other.minted_by, now=now)


def _check_shipping_details(
    *,
    shipped_at: datetime | None,
    private_merge_attestation_sha: str | None,
    source_sha256: str,
    now: datetime,
) -> None:
    if shipped_at is not None and _utc(shipped_at) > now + _CLOCK_SKEW:
        raise HTTPException(
            status_code=422,
            detail="shipped_at is in the future; add it once the feature is live",
        )
    if private_merge_attestation_sha == source_sha256:
        raise HTTPException(
            status_code=422,
            detail=(
                "private_merge_attestation_sha must be the merge proof, not the "
                "miner's source_sha256"
            ),
        )


async def mint_receipt(
    session: AsyncSession,
    payload: PopiReceiptMintRequest,
    *,
    now: datetime | None = None,
    operator_proof: OperatorProofOutcome | None = None,
) -> PopiReceiptRow:
    """Mint a PoPI / PoBI receipt, log it, and enter its feature in the catalog.

    The payout clock starts now, whatever shipping details are given.

    Agent receipts need a qualifying impact record or an explicit public override.
    The council's ``human_override`` consensus does not satisfy the impact rule.
    """
    expected_phrase = f"MINT POPI RECEIPT {payload.feature_slug}"
    if payload.confirmation != expected_phrase:
        raise HTTPException(
            status_code=400,
            detail=f"confirmation must match exact phrase: {expected_phrase!r}",
        )
    await popi_declines.require_not_declined(
        session,
        track=payload.track,
        submission_id=payload.submission_id,
        feature_slug=payload.feature_slug,
    )
    values, _ = await load_settings(session)
    target_repo = payload.target_repo
    if payload.track == "mac_runner_security":
        target_repo = validate_security_target_repo(payload.target_repo, values)
    impact_record: PopiImpactRecord | None = None
    if payload.track == "agent":
        impact_record = await popi_impact.require_mintable_impact(
            session,
            submission_id=payload.submission_id,
            source_sha256=payload.source_sha256,
            feature_slug=payload.feature_slug,
            override_reason=payload.impact_override_reason,
            override_confirmation=payload.impact_override_confirmation,
            thresholds=values.impact_thresholds,
        )
    ts = now or datetime.now(UTC)
    _check_shipping_details(
        shipped_at=payload.shipped_at,
        private_merge_attestation_sha=payload.private_merge_attestation_sha,
        source_sha256=payload.source_sha256,
        now=ts,
    )
    receipt = PopiReceipt(
        receipt_id=uuid4(),
        track=payload.track,
        miner_coldkey=payload.miner_coldkey,
        miner_hotkey=payload.miner_hotkey,
        submission_id=payload.submission_id,
        source_sha256=payload.source_sha256,
        feature_slug=payload.feature_slug,
        feature_title=payload.feature_title,
        feature_summary=payload.feature_summary,
        impact_tier=payload.impact_tier,
        blog_post_url=payload.blog_post_url,
        private_merge_attestation_sha=payload.private_merge_attestation_sha,
        council_verdict_json=payload.council_verdict.model_dump(mode="json"),
        shipped_at=payload.shipped_at,
        taper_started_at=ts,
        version=1,
        disclosure_channel=payload.disclosure_channel,
        target_repo=target_repo,
        generator_semver=payload.generator_semver,
        impact_record_id=(
            impact_record.impact_record_id if impact_record is not None else None
        ),
        impact_override_reason=payload.impact_override_reason,
        minted_by=payload.actor,
        created_at=ts,
    )
    session.add(receipt)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail=(
                f"a receipt for track={payload.track!r} "
                f"submission_id={payload.submission_id!r} "
                f"feature_slug={payload.feature_slug!r} already exists"
            ),
        ) from exc

    if payload.impact_override_reason is not None:
        basis = f"Impact override: {payload.impact_override_reason}"
    elif impact_record is not None:
        label = popi_impact.impact_summary(impact_record).label
        basis = f"Improvement confirmed by an on/off test: {label}"
    else:
        basis = "Receipt minted after operator review"
    await append_receipt_audit(
        session,
        receipt,
        action="mint",
        changes=mint_changes(receipt),
        reason=payload.reason or basis,
        actor=payload.actor,
        now=ts,
        operator_proof=operator_proof,
    )
    await sync_receipt_capability(session, receipt, actor=payload.actor, now=ts)

    return receipt_to_row(
        receipt,
        settings=values,
        as_of=ts,
        impact=await load_current_impact(session, [receipt]),
    )


async def update_receipt(
    session: AsyncSession,
    receipt_id: UUID,
    payload: PopiReceiptUpdateRequest,
    *,
    now: datetime | None = None,
    operator_proof: OperatorProofOutcome | None = None,
) -> PopiReceiptRow:
    """Set, correct or clear a receipt's blog post, merge proof or shipped date.

    Payouts do not read these fields, so an update never changes a weight.
    """
    expected_phrase = f"UPDATE POPI RECEIPT {receipt_id}"
    if payload.confirmation != expected_phrase:
        raise HTTPException(
            status_code=400,
            detail=f"confirmation must match exact phrase: {expected_phrase!r}",
        )
    receipt = await session.get(PopiReceipt, receipt_id, with_for_update=True)
    if receipt is None:
        raise HTTPException(status_code=404, detail="PoPI receipt not found")
    if receipt.revoked_at is not None:
        raise HTTPException(status_code=409, detail="PoPI receipt is revoked")
    if (
        receipt.track == MERGED_CONTRIBUTION_TRACK
        and "private_merge_attestation_sha" in payload.model_fields_set
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "a merged contribution's merge proof is the digest of its GitHub "
                "evidence and cannot be changed"
            ),
        )
    if receipt.version != payload.expected_version:
        raise HTTPException(
            status_code=409,
            detail=(
                f"stale receipt version: expected {payload.expected_version}, "
                f"current is {receipt.version}"
            ),
        )
    ts = now or datetime.now(UTC)
    values, _ = await load_settings(session)
    requested = {
        field: getattr(payload, field)
        for field in RECEIPT_UPDATE_FIELDS
        if field in payload.model_fields_set
    }
    _check_shipping_details(
        shipped_at=requested.get("shipped_at"),
        private_merge_attestation_sha=requested.get("private_merge_attestation_sha"),
        source_sha256=receipt.source_sha256,
        now=ts,
    )
    changes = [
        PopiReceiptChange(field=field, old=old, new=new)
        for field, value in requested.items()
        if (old := _audit_value(getattr(receipt, field)))
        != (new := _audit_value(value))
    ]
    if not changes:
        raise HTTPException(
            status_code=409, detail="the receipt already has these values"
        )
    for change in changes:
        setattr(receipt, change.field, requested[change.field])
    receipt.version += 1
    await append_receipt_audit(
        session,
        receipt,
        action="update",
        changes=changes,
        reason=payload.reason,
        actor=payload.actor,
        now=ts,
        operator_proof=operator_proof,
    )
    await sync_receipt_capability(session, receipt, actor=payload.actor, now=ts)
    return receipt_to_row(
        receipt,
        settings=values,
        as_of=ts,
        impact=await load_current_impact(session, [receipt]),
    )


async def revoke_receipt(
    session: AsyncSession,
    receipt_id: UUID,
    payload: PopiReceiptRevokeRequest,
    *,
    now: datetime | None = None,
    operator_proof: OperatorProofOutcome | None = None,
) -> PopiReceiptRow:
    expected_phrase = f"REVOKE POPI RECEIPT {receipt_id}"
    if payload.confirmation != expected_phrase:
        raise HTTPException(
            status_code=400,
            detail=f"confirmation must match exact phrase: {expected_phrase!r}",
        )
    receipt = await session.get(PopiReceipt, receipt_id, with_for_update=True)
    if receipt is None:
        raise HTTPException(status_code=404, detail="PoPI receipt not found")
    if receipt.revoked_at is not None:
        raise HTTPException(status_code=409, detail="PoPI receipt is already revoked")
    ts = now or datetime.now(UTC)
    receipt.revoked_at = ts
    receipt.revocation_reason = payload.reason
    receipt.version += 1
    await append_receipt_audit(
        session,
        receipt,
        action="revoke",
        changes=[PopiReceiptChange(field="revoked_at", old=None, new=_audit_value(ts))],
        reason=payload.reason,
        actor=payload.actor,
        now=ts,
        operator_proof=operator_proof,
    )
    await _release_receipt_capability(session, receipt, now=ts)
    values, _ = await load_settings(session)
    return receipt_to_row(
        receipt,
        settings=values,
        as_of=ts,
        impact=await load_current_impact(session, [receipt]),
    )


def _normalize_and_rollup_council_votes(
    votes: Sequence[PopiCouncilVote],
    *,
    default_billing_mode: PopiCouncilBillingMode | None = None,
) -> tuple[
    list[PopiCouncilVote],
    int,
    int,
    int,
    int,
    PopiCouncilEvalBillingMode | None,
    int,
    int,
]:
    """Normalize vote telemetry and compute durable ``popi_evaluations`` rollups."""
    normalized: list[PopiCouncilVote] = []
    prompt_tokens = 0
    completion_tokens = 0
    reasoning_tokens = 0
    cost_microusd = 0
    metered_votes = 0
    unmetered_votes = 0
    billing_modes: set[PopiCouncilBillingMode] = set()

    for vote in votes:
        updates: dict[str, object] = {}
        effective_mode = vote.billing_mode or default_billing_mode
        if effective_mode is not None and vote.billing_mode is None:
            updates["billing_mode"] = effective_mode
        effective_cost_source = vote.cost_source
        effective_cost = vote.cost_microusd
        if effective_mode == "manual_local" and effective_cost_source is None:
            effective_cost_source = "manual_local"
            updates["cost_source"] = "manual_local"
            if effective_cost is None:
                effective_cost = 0
                updates["cost_microusd"] = 0
        norm_vote = vote.model_copy(update=updates) if updates else vote
        normalized.append(norm_vote)

        if norm_vote.billing_mode is not None:
            billing_modes.add(norm_vote.billing_mode)

        prompt_tokens += int(norm_vote.prompt_tokens or 0)
        completion_tokens += int(norm_vote.completion_tokens or 0)
        reasoning_tokens += int(norm_vote.reasoning_tokens or 0)
        cost_microusd += int(norm_vote.cost_microusd or 0)

        is_metered = norm_vote.cost_source in (
            "provider_usage_cost",
            "rate_card_estimate",
            "included_quota",
            "manual_local",
        ) or (norm_vote.cost_source is None and norm_vote.cost_microusd is not None)
        if is_metered:
            metered_votes += 1
        else:
            unmetered_votes += 1

    rollup_mode: PopiCouncilEvalBillingMode | None
    if len(billing_modes) == 1:
        rollup_mode = next(iter(billing_modes))
    elif len(billing_modes) > 1:
        rollup_mode = "mixed"
    else:
        rollup_mode = default_billing_mode

    return (
        normalized,
        prompt_tokens,
        completion_tokens,
        reasoning_tokens,
        cost_microusd,
        rollup_mode,
        metered_votes,
        unmetered_votes,
    )


async def record_evaluation(
    session: AsyncSession,
    payload: PopiEvaluationRecordRequest,
    *,
    now: datetime | None = None,
) -> PopiEvaluationRow:
    target_repo = payload.target_repo
    if payload.track == "mac_runner_security":
        values, _ = await load_settings(session)
        target_repo = validate_security_target_repo(payload.target_repo, values)
    ts = now or datetime.now(UTC)
    (
        normalized_votes,
        council_prompt_tokens,
        council_completion_tokens,
        council_reasoning_tokens,
        council_cost_microusd,
        council_billing_mode,
        council_metered_votes,
        council_unmetered_votes,
    ) = _normalize_and_rollup_council_votes(
        payload.council_votes,
        default_billing_mode=payload.council_billing_mode,
    )
    status, tier = resolve_council_consensus(
        stage1_gate_passed=payload.stage1_gate_passed,
        votes=normalized_votes,
        override_status=payload.override_status,
        override_tier=payload.override_tier,
    )
    rejection_code = payload.rejection_code
    if not payload.stage1_gate_passed and rejection_code is None:
        rejection_code = "BELOW_RESEARCHABILITY_GATE"

    if payload.track in GATE_SLICE_INELIGIBLE_TRACKS:
        gate_eligible = False
    elif payload.gate_slice_eligible is not None:
        gate_eligible = payload.gate_slice_eligible
    else:
        gate_eligible = (
            payload.stage1_gate_passed
            and rejection_code not in GATE_SLICE_INELIGIBLE_CODES
        )

    ev = PopiEvaluation(
        evaluation_id=uuid4(),
        track=payload.track,
        submission_id=payload.submission_id,
        miner_coldkey=payload.miner_coldkey,
        miner_hotkey=payload.miner_hotkey,
        source_sha256=payload.source_sha256,
        stage1_gate_passed=payload.stage1_gate_passed,
        stage1_score=payload.stage1_score,
        council_status=status,
        recommended_tier=tier,
        council_votes_json=[v.model_dump(mode="json") for v in normalized_votes],
        rejection_code=rejection_code,
        public_rationale=payload.public_rationale,
        cited_blog_url=payload.cited_blog_url,
        cited_submission_id=payload.cited_submission_id,
        gate_slice_eligible=gate_eligible,
        disclosure_channel=payload.disclosure_channel,
        reproducible_poc_required=bool(payload.reproducible_poc_required),
        target_repo=target_repo,
        fix_merged=bool(payload.fix_merged),
        recorded_by=payload.actor,
        evaluated_at=ts,
        council_prompt_tokens=council_prompt_tokens,
        council_completion_tokens=council_completion_tokens,
        council_reasoning_tokens=council_reasoning_tokens,
        council_cost_microusd=council_cost_microusd,
        council_billing_mode=council_billing_mode,
        council_metered_votes=council_metered_votes,
        council_unmetered_votes=council_unmetered_votes,
    )
    session.add(ev)
    await session.flush()
    return evaluation_to_row(ev)


async def _validate_retry_eligibility(
    session: AsyncSession,
    ev: PopiEvaluation,
) -> None:
    """Ensure ``popi_council_loop`` can actually rediscover and re-evaluate ``ev``.

    Validates before mutating ``superseded_at`` so ineligible rows (such as
    manually-recorded ``mac_runner_security`` evaluations or retired/missing
    submissions) are never hidden without a replacement evaluation.
    """
    if ev.track not in _RETRYABLE_COUNCIL_TRACKS:
        raise HTTPException(
            status_code=409,
            detail=(
                f"PoPI evaluation track {ev.track!r} is not managed by the "
                "automated council loop and cannot be retried"
            ),
        )
    if not ev.stage1_gate_passed:
        raise HTTPException(
            status_code=409,
            detail=(
                "Only Stage-1 gate-passing evaluations can be retried by the "
                "automated council loop"
            ),
        )
    try:
        submission_uuid = UUID(ev.submission_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Evaluation submission_id {ev.submission_id!r} is not a valid "
                "submission UUID and cannot be re-evaluated by the council loop"
            ),
        ) from exc

    if ev.track == "agent":
        agent_row = (
            await session.execute(
                select(
                    Agent.agent_id,
                    Agent.sha256,
                    Agent.status,
                    Agent.shadow,
                ).where(Agent.agent_id == submission_uuid)
            )
        ).first()
        if agent_row is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Backing agent submission not found; council loop cannot "
                    "re-evaluate this row"
                ),
            )
        if agent_row.sha256 != ev.source_sha256:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Backing agent source_sha256 no longer matches this "
                    "evaluation; council loop cannot re-evaluate this row"
                ),
            )
        if agent_row.status != AgentStatus.SCORED:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Backing agent status is {agent_row.status!r} (must be "
                    "'scored' for council re-evaluation)"
                ),
            )
        if agent_row.shadow:
            raise HTTPException(
                status_code=409,
                detail="Shadow agent submissions cannot be retried by the council loop",
            )
        return

    gen_row = (
        await session.execute(
            select(
                GeneratorSubmission.submission_id,
                GeneratorSubmission.source_sha256,
                GeneratorSubmission.status,
                GeneratorSubmission.public_default,
                GeneratorSubmission.copy_held_at,
            ).where(GeneratorSubmission.submission_id == submission_uuid)
        )
    ).first()
    if gen_row is None:
        raise HTTPException(
            status_code=409,
            detail=(
                "Backing generator submission not found; council loop cannot "
                "re-evaluate this row"
            ),
        )
    if gen_row.source_sha256 != ev.source_sha256:
        raise HTTPException(
            status_code=409,
            detail=(
                "Backing generator source_sha256 no longer matches this "
                "evaluation; council loop cannot re-evaluate this row"
            ),
        )
    if gen_row.status != "active":
        raise HTTPException(
            status_code=409,
            detail=(
                f"Backing generator submission status is {gen_row.status!r} "
                "(must be 'active' for council re-evaluation)"
            ),
        )
    if gen_row.public_default:
        raise HTTPException(
            status_code=409,
            detail=(
                "Public default generator submissions cannot be retried by the "
                "council loop"
            ),
        )
    if gen_row.copy_held_at is not None:
        raise HTTPException(
            status_code=409,
            detail=("Held generator submissions cannot be retried by the council loop"),
        )


async def retry_evaluation(
    session: AsyncSession,
    evaluation_id: UUID,
    payload: PopiEvaluationRetryRequest,
    *,
    now: datetime | None = None,
) -> PopiEvaluationRow:
    """Supersede an existing evaluation row so ``popi_council_loop`` re-evaluates it.

    Preserves the full audit trail on ``popi_evaluations`` by stamping
    ``superseded_at``, ``superseded_by``, and ``superseded_reason`` instead of
    deleting the historical row. Validates council-loop eligibility before
    mutating the row so ineligible rows return ``409`` unchanged. Idempotent on
    already-superseded rows: returns the already-superseded row unchanged.
    """
    expected_phrase = f"RETRY POPI EVALUATION {evaluation_id}"
    if payload.confirmation != expected_phrase:
        raise HTTPException(
            status_code=400,
            detail=f"confirmation must match exact phrase: {expected_phrase!r}",
        )
    ev = await session.get(PopiEvaluation, evaluation_id, with_for_update=True)
    if ev is None:
        raise HTTPException(status_code=404, detail="PoPI evaluation not found")
    if ev.superseded_at is not None:
        return evaluation_to_row(ev)

    await _validate_retry_eligibility(session, ev)

    ts = now or datetime.now(UTC)
    ev.superseded_at = ts
    ev.superseded_by = payload.actor
    ev.superseded_reason = payload.reason
    await session.flush()
    return evaluation_to_row(ev)


async def decide_reward(
    session: AsyncSession,
    evaluation_id: UUID,
    payload: PopiRewardDecisionRequest,
    *,
    operator_proof: OperatorProofOutcome,
    now: datetime | None = None,
) -> PopiEvaluationRow:
    """Decline the reward for accepted work, or undo that. Appends one log row.

    The evaluation itself is not written, so the verdict, votes, gate slice and
    every receipt stay as they are.
    """
    verb = "DECLINE POPI REWARD" if payload.action == "decline" else "UNDO POPI DECLINE"
    slug = payload.feature_slug
    expected_phrase = f"{verb} {evaluation_id}" + (f" {slug}" if slug else "")
    if payload.confirmation != expected_phrase:
        raise HTTPException(
            status_code=400,
            detail=f"confirmation must match exact phrase: {expected_phrase!r}",
        )
    if payload.public_reason and _PRIVATE_REASON_RE.search(payload.public_reason):
        raise HTTPException(
            status_code=422,
            detail=(
                "public_reason must not contain an email address, a private "
                "repository or a commit hash"
            ),
        )
    ev = await session.get(PopiEvaluation, evaluation_id)
    if ev is None:
        raise HTTPException(status_code=404, detail="PoPI evaluation not found")
    key = (ev.track, ev.submission_id)
    await popi_declines.lock(session, track=ev.track, submission_id=ev.submission_id)
    decisions = (await popi_declines.load(session, [ev.submission_id])).get(
        key, RewardDecisions()
    )
    if payload.action == "undo":
        if slug not in decisions.active:
            raise HTTPException(
                status_code=409, detail="there is no decline like this to undo"
            )
    else:
        await _require_declinable(session, ev, slug, decisions)
    row = PopiRewardDecision(
        evaluation_id=evaluation_id,
        track=ev.track,
        submission_id=ev.submission_id,
        feature_slug=slug,
        action=payload.action,
        public_reason=payload.public_reason,
        reason=payload.reason,
        operator=payload.actor,
        operator_proof=operator_proof,
        created_at=now or datetime.now(UTC),
    )
    session.add(row)
    await session.flush()
    decisions.add(row)
    impact = (await load_current_impact(session, [ev])).values()
    return evaluation_to_row(ev, impact=impact, decisions={key: decisions})


async def _require_declinable(
    session: AsyncSession,
    ev: PopiEvaluation,
    slug: str | None,
    decisions: RewardDecisions,
) -> None:
    problem: str | None = None
    # Read again under the lock: a retry may have replaced the evaluation.
    await session.refresh(ev)
    rewarded = set(
        await session.scalars(
            select(PopiReceipt.feature_slug).where(
                PopiReceipt.track == ev.track,
                PopiReceipt.submission_id == ev.submission_id,
                PopiReceipt.revoked_at.is_(None),
            )
        )
    )
    if ev.council_status != "accepted" or ev.superseded_at is not None:
        problem = "only a current, accepted evaluation can be declined"
    elif decisions.whole or slug in decisions.active:
        problem = "this is already declined"
    elif slug is None and rewarded:
        problem = (
            "part of this submission has a receipt; give the feature_slug of the "
            "part to decline"
        )
    elif slug in rewarded:
        problem = "this feature has a receipt; revoke the receipt instead"
    elif slug is not None:
        problem = await _unknown_feature(session, ev, slug, rewarded, decisions)
    if problem is not None:
        raise HTTPException(status_code=409, detail=problem)


async def _unknown_feature(
    session: AsyncSession,
    ev: PopiEvaluation,
    slug: str,
    rewarded: set[str],
    decisions: RewardDecisions,
) -> str | None:
    """Say why ``slug`` cannot be a feature of this submission, if so.

    Only impact records name features before a receipt does. The unpaid rest of a
    partly paid submission may never have been measured, so it is accepted once no
    measured feature is waiting that the operator could have meant instead.
    """
    measured: set[str] = set()
    if ev.track == "agent":
        measured = set(
            await session.scalars(
                select(PopiImpactRecord.feature_slug).where(
                    PopiImpactRecord.submission_id == ev.submission_id
                )
            )
        )
    if slug in measured:
        return None
    waiting = sorted(s for s in measured - rewarded if not decisions.blocks(s))
    if waiting:
        return (
            "no impact record of this submission has this feature_slug; "
            f"features waiting for a decision: {', '.join(waiting)}"
        )
    if not rewarded:
        return (
            "this submission has no feature with this slug; leave feature_slug out "
            "to decline the whole submission"
        )
    return None


async def load_active_gate_evaluations(
    session: AsyncSession,
    *,
    window_start: datetime,
) -> Sequence[PopiEvaluation]:
    """Load non-superseded, gate-slice-eligible evaluations in the rolling window.

    Excludes tracks in ``GATE_SLICE_INELIGIBLE_TRACKS`` (such as
    ``mac_runner_security``) at query time in addition to the read-time guard in
    :func:`compute_popi_weights`.
    """
    return (
        await session.scalars(
            select(PopiEvaluation).where(
                PopiEvaluation.gate_slice_eligible.is_(True),
                PopiEvaluation.track.notin_(GATE_SLICE_INELIGIBLE_TRACKS),
                PopiEvaluation.evaluated_at >= window_start,
                PopiEvaluation.superseded_at.is_(None),
            )
        )
    ).all()


async def build_weight_envelope(
    session: AsyncSession,
    *,
    as_of: datetime | None = None,
) -> PopiWeightEnvelope | None:
    """Build the ``LedgerResponse.popi_weight_envelope`` field.

    Returns ``None`` when ``mode == "off"`` and all cost-cut toggles are
    ``False`` so the legacy scoring ledger wire is byte-identical on deploy.
    """
    values, row = await load_settings(session)
    any_cost_cut = (
        values.disable_continual_retests
        or values.disable_dueling_seasons
        or values.disable_top5_confirmations
        or values.single_pass_generator_gate
    )
    if values.mode == "off" and not any_cost_cut:
        return None

    ts = as_of or datetime.now(UTC)
    weights: dict[str, float] = {}
    burn_fraction = 0.0
    effective_burn_bps = 0
    bucket_utilization: dict[str, PopiBucketUtilization] = {}
    if values.mode != "off":
        receipts = (
            await session.scalars(
                select(PopiReceipt).where(PopiReceipt.revoked_at.is_(None))
            )
        ).all()
        window_start = ts - timedelta(days=values.gate_window_days)
        evals = await load_active_gate_evaluations(session, window_start=window_start)
        computed = compute_popi_weights(
            receipts=receipts,
            gate_evaluations=evals,
            settings=values,
            links=await paid_contributor_links(session, values),
            as_of=ts,
        )
        weights = computed.weights
        burn_fraction = computed.burn_fraction
        effective_burn_bps = computed.effective_burn_bps
        bucket_utilization = computed.bucket_utilization

    return PopiWeightEnvelope(
        mode=values.mode,
        hybrid_popi_share_bps=values.hybrid_popi_share_bps,
        weights=weights,
        burn_fraction=burn_fraction,
        effective_burn_bps=effective_burn_bps,
        bucket_utilization=bucket_utilization,
        disable_continual_retests=values.disable_continual_retests,
        disable_dueling_seasons=values.disable_dueling_seasons,
        disable_top5_confirmations=values.disable_top5_confirmations,
        single_pass_generator_gate=values.single_pass_generator_gate,
        settings_version=row.version if row is not None else 0,
        as_of=ts,
    )


async def build_status(
    session: AsyncSession,
    *,
    live_weights: Mapping[str, float] | None = None,
    as_of: datetime | None = None,
    council_loop: PopiCouncilLoopRuntime | None = None,
    sla_auto_credit_loop: PopiSlaAutoCreditLoopRuntime | None = None,
) -> PopiStatusResponse:
    ts = as_of or datetime.now(UTC)
    values, row = await load_settings(session)
    all_receipts = (await session.scalars(select(PopiReceipt))).all()
    active_receipts = [r for r in all_receipts if r.revoked_at is None]
    revoked_count = len(all_receipts) - len(active_receipts)

    window_start = ts - timedelta(days=values.gate_window_days)
    gate_evals = await load_active_gate_evaluations(session, window_start=window_start)

    computed = compute_popi_weights(
        receipts=active_receipts,
        gate_evaluations=gate_evals,
        settings=values,
        links=await paid_contributor_links(session, values),
        as_of=ts,
    )

    cap_count = int(
        await session.scalar(
            select(func.count())
            .select_from(PopiCapability)
            .where(PopiCapability.state == "live")
        )
        or 0
    )
    pending_tiebreaker = int(
        await session.scalar(
            select(func.count())
            .select_from(PopiEvaluation)
            .where(
                PopiEvaluation.council_status == "needs_tiebreaker",
                PopiEvaluation.superseded_at.is_(None),
            )
        )
        or 0
    )
    pending_human = int(
        await session.scalar(
            select(func.count())
            .select_from(PopiEvaluation)
            .where(
                PopiEvaluation.council_status == "needs_human_review",
                PopiEvaluation.superseded_at.is_(None),
            )
        )
        or 0
    )
    accepted = {
        (track, submission_id)
        for track, submission_id in (
            await session.execute(
                select(PopiEvaluation.track, PopiEvaluation.submission_id).where(
                    PopiEvaluation.council_status == "accepted",
                    PopiEvaluation.superseded_at.is_(None),
                )
            )
        ).tuples()
    }
    decisions = await popi_declines.load(session, {sub for _, sub in accepted})
    declined = {key for key in accepted if decisions.get(key, popi_declines.NONE).whole}
    minted_subs = {r.submission_id for r in active_receipts}
    accepted_unminted = len({sub for _, sub in accepted - declined} - minted_subs)

    audit_rows = (
        await session.scalars(
            select(PopiSettingsAudit).order_by(PopiSettingsAudit.id.desc()).limit(10)
        )
    ).all()

    agent_receipts = [r for r in active_receipts if r.track == "agent"]
    impact = await load_current_impact(session, agent_receipts)
    not_measured = sum(
        1
        for r in agent_receipts
        if popi_impact.receipt_impact_summary(r, impact).outcome == "not_measured"
    )

    diff_entries, l1 = compute_shadow_diff(computed.weights, live_weights or {})

    return PopiStatusResponse(
        settings_view=settings_view(values, row),
        as_of=ts,
        active_agent_receipts=len(agent_receipts),
        agent_receipts_impact_not_measured=not_measured,
        agent_receipts_impact_override=sum(
            1 for r in agent_receipts if r.impact_override_reason is not None
        ),
        active_generator_receipts=sum(
            1 for r in active_receipts if r.track == "generator"
        ),
        active_security_receipts=sum(
            1 for r in active_receipts if r.track == "mac_runner_security"
        ),
        revoked_receipts=revoked_count,
        capabilities_count=cap_count,
        gate_slice_active_submissions=sum(
            r.gate_slice_submissions for r in computed.rows
        ),
        pending_tiebreaker_count=pending_tiebreaker,
        pending_human_review_count=pending_human,
        accepted_unminted_count=accepted_unminted,
        accepted_declined_count=len(declined),
        effective_bucket_shares=computed.effective_bucket_shares,
        burn_fraction=computed.burn_fraction,
        effective_burn_bps=computed.effective_burn_bps,
        bucket_utilization=computed.bucket_utilization,
        top_miners=computed.rows[:25],
        shadow_vs_live_diff=diff_entries,
        shadow_l1_distance=l1,
        recent_audit=[
            PopiSettingsAuditRow(
                id=a.id,
                version=a.version,
                actor=a.actor,
                reason=a.reason,
                before=a.before,
                after=a.after,
                created_at=a.created_at,
            )
            for a in audit_rows
        ],
        security_track_policy=build_security_track_policy(values),
        council_loop=council_loop,
        sla_auto_credit_loop=sla_auto_credit_loop,
    )


_TRACK_BUCKET_META: Final[dict[PopiTrack, tuple[str, str]]] = {
    "agent": ("agent_popi", "agent_popi_share_bps"),
    "generator": ("generator_pobi", "generator_pobi_share_bps"),
    "mac_runner_security": ("security_popi", "security_popi_share_bps"),
}
_DEFAULT_PUBLIC_API_ORIGIN: Final = "https://platform-api.heyditto.ai"


async def build_public_tracks(
    session: AsyncSession,
    *,
    as_of: datetime | None = None,
    settings: PopiSettingsValues | None = None,
) -> PopiPublicTracksResponse:
    """Build the self-describing public per-track discovery manifest."""
    ts = as_of or datetime.now(UTC)
    values = settings if settings is not None else (await load_settings(session))[0]
    active_receipts = (
        await session.scalars(
            select(PopiReceipt).where(PopiReceipt.revoked_at.is_(None))
        )
    ).all()
    window_start = ts - timedelta(days=values.gate_window_days)
    gate_evals = await load_active_gate_evaluations(session, window_start=window_start)
    computed = compute_popi_weights(
        receipts=active_receipts,
        gate_evaluations=gate_evals,
        settings=values,
        links=await paid_contributor_links(session, values),
        as_of=ts,
    )

    receipt_counts: dict[str, int] = dict.fromkeys(POPI_TRACKS, 0)
    for r in active_receipts:
        if r.track in receipt_counts:
            receipt_counts[r.track] += 1

    tracks_list: list[PopiPublicTrackManifest] = []
    tracks_by_id: dict[PopiTrack, PopiPublicTrackManifest] = {}
    for track in POPI_TRACKS:
        bucket_key, share_attr = _TRACK_BUCKET_META[track]
        share_bps = int(getattr(values, share_attr))
        util = computed.bucket_utilization[bucket_key]
        instr = values.track_instructions[track]
        is_security = track == "mac_runner_security"
        manifest = PopiPublicTrackManifest(
            track=track,
            bucket_key=bucket_key,
            title=instr.title,
            summary=instr.summary,
            share_bps=share_bps,
            active_load=util.active_load,
            target_credits=util.target,
            utilization=util.utilization,
            paid_bps=util.paid_bps,
            burned_bps=util.burned_bps,
            active_receipts=receipt_counts[track],
            target_repos=list(values.security_target_repos) if is_security else [],
            tier_credits=dict(values.tier_credits),
            disclosure_channel=(
                PRIVATE_DISCLOSURE_CHANNEL if is_security else "public"
            ),
            reproducible_poc_required=is_security,
            submission_channel=instr.submission_channel,
            submission_url=instr.submission_url,
            skill_url=f"/api/v1/public/popi/tracks/{track}/SKILL.md",
            skill_repo_url=instr.skill_repo_url,
            capabilities_url=f"/api/v1/public/popi/capabilities?track={track}",
            receipts_url=f"/api/v1/public/popi/receipts?track={track}",
            how_to_submit=list(instr.how_to_submit),
            focus_areas=list(instr.focus_areas),
            instructions_markdown=instr.instructions_markdown,
        )
        tracks_list.append(manifest)
        tracks_by_id[track] = manifest

    return PopiPublicTracksResponse(
        mode=values.mode,
        as_of=ts,
        taper_curve=values.taper_curve,
        taper_tau_days=values.taper_tau_days,
        taper_power_p=values.taper_power_p,
        taper_half_life_days=values.taper_half_life_days,
        burn_fraction=computed.burn_fraction,
        effective_burn_bps=computed.effective_burn_bps,
        tier_credits=dict(values.tier_credits),
        impact_thresholds=values.impact_thresholds,
        agent_gate_quality_floor=values.agent_gate_quality_floor,
        generator_gate_discrimination_floor=values.generator_gate_discrimination_floor,
        gate_window_days=values.gate_window_days,
        tracks=tracks_list,
        tracks_by_id=tracks_by_id,
    )


def _yaml_scalar(value: str | None) -> str:
    if value is None:
        return "null"
    return json.dumps(value, ensure_ascii=False)


def render_track_skill_markdown(
    tracks_response: PopiPublicTracksResponse,
    track: PopiTrack,
    *,
    settings: PopiSettingsValues,
    api_origin: str = _DEFAULT_PUBLIC_API_ORIGIN,
) -> str:
    """Render a live, valid ``SKILL.md`` document with YAML frontmatter."""
    origin = api_origin.rstrip("/")
    manifest = tracks_response.tracks_by_id[track]
    skill_name = f"sn118-popi-{track.replace('_', '-')}"

    tracks_ep = f"{origin}/api/v1/public/popi/tracks"
    skill_ep = f"{origin}{manifest.skill_url}"
    caps_ep = f"{origin}{manifest.capabilities_url}"
    receipts_ep = f"{origin}{manifest.receipts_url}"
    lb_ep = f"{origin}{tracks_response.leaderboard_url}"
    evals_ep = f"{origin}{tracks_response.evaluations_url_template}"
    sec_pol_ep = f"{origin}{tracks_response.security_policy_url}"

    frontmatter_lines = [
        "---",
        f"name: {_yaml_scalar(skill_name)}",
        f"description: {_yaml_scalar(manifest.summary)}",
        f"track: {_yaml_scalar(manifest.track)}",
        f"mode: {_yaml_scalar(tracks_response.mode)}",
        f"share_bps: {manifest.share_bps}",
        f"submission_channel: {_yaml_scalar(manifest.submission_channel)}",
        f"submission_url: {_yaml_scalar(manifest.submission_url)}",
    ]
    if manifest.target_repos:
        frontmatter_lines.append("target_repos:")
        for repo in manifest.target_repos:
            frontmatter_lines.append(f"  - {_yaml_scalar(repo)}")
    else:
        frontmatter_lines.append("target_repos: []")
    frontmatter_lines.extend(
        [
            "api_endpoints:",
            f"  tracks: {_yaml_scalar(tracks_ep)}",
            f"  skill: {_yaml_scalar(skill_ep)}",
            f"  capabilities: {_yaml_scalar(caps_ep)}",
            f"  receipts: {_yaml_scalar(receipts_ep)}",
            f"  leaderboard: {_yaml_scalar(lb_ep)}",
            f"  evaluations: {_yaml_scalar(evals_ep)}",
            f"  security_policy: {_yaml_scalar(sec_pol_ep)}",
            f"  github_link: {_yaml_scalar(tracks_response.github_link_url)}",
            "---",
        ]
    )

    taper_desc = (
        f"exponential (half_life={tracks_response.taper_half_life_days:g}d)"
        if tracks_response.taper_curve == "exponential"
        else (
            f"power_law (tau={tracks_response.taper_tau_days:g}d, "
            f"p={tracks_response.taper_power_p:g})"
        )
    )
    share_pct = manifest.share_bps / 100.0
    paid_pct = manifest.paid_bps / 100.0
    burned_pct = manifest.burned_bps / 100.0
    util_pct = manifest.utilization * 100.0
    as_of_iso = tracks_response.as_of.isoformat()
    poc_str = str(manifest.reproducible_poc_required).lower()

    body_lines: list[str] = [
        f"# {manifest.title} (`{manifest.track}`)",
        "",
        manifest.summary,
        "",
        "## Live Competition Parameters",
        "",
        f"- **PoPI mode:** `{tracks_response.mode}` (as of `{as_of_iso}`)",
        f"- **Pool share:** `{manifest.share_bps}` bps ({share_pct:.1f}%)",
        (
            f"- **Bucket utilization:** `{manifest.active_load:.2f}` / "
            f"`{manifest.target_credits:g}` credits ({util_pct:.1f}%) "
            f"— paid `{manifest.paid_bps}` bps ({paid_pct:.1f}%), "
            f"burned `{manifest.burned_bps}` bps ({burned_pct:.1f}%)"
        ),
        f"- **Active receipts in track:** `{manifest.active_receipts}`",
        f"- **Royalty taper:** {taper_desc}",
        f"- **Submission channel:** `{manifest.submission_channel}`",
    ]
    if manifest.submission_url:
        body_lines.append(f"- **Submission URL:** {manifest.submission_url}")
    if manifest.skill_repo_url:
        body_lines.append(f"- **Repository skill doc:** {manifest.skill_repo_url}")
    if manifest.target_repos:
        repos_md = ", ".join(f"`{r}`" for r in manifest.target_repos)
        body_lines.append(f"- **Allowed target repos:** {repos_md}")
    if manifest.track == "mac_runner_security":
        body_lines.append(
            f"- **Disclosure channel:** `{manifest.disclosure_channel}` "
            f"(reproducible PoC required: `{poc_str}`)"
        )

    body_lines.extend(["", "## Live Tier Rubric", ""])
    if manifest.track == "mac_runner_security":
        sec_policy = build_security_track_policy(settings)
        for item in sec_policy.tier_rubric:
            body_lines.append(
                f"- **{item.tier} ({item.credits:g} credits — {item.severity}):** "
                f"{item.summary}"
            )
    else:
        body_lines.append(
            f"- **T1 ({manifest.tier_credits['T1']:g} credits):** "
            "Incremental / targeted generalizable product improvement."
        )
        body_lines.append(
            f"- **T2 ({manifest.tier_credits['T2']:g} credits):** "
            "Substantial multi-component improvement."
        )
        body_lines.append(
            f"- **T3 ({manifest.tier_credits['T3']:g} credits):** "
            "Breakthrough architectural capability."
        )

    if manifest.track == "agent":
        t = settings.impact_thresholds
        body_lines.extend(
            [
                "",
                "## Measured Impact Before a Receipt",
                "",
                "A new agent receipt needs an on/off test of the feature. Current "
                "thresholds:",
                "",
                f"- **Gain:** at least {t.min_gain * 100:g} points better, and the "
                "interval excludes zero.",
                f"- **No measurable drop:** a drop of more than "
                f"{t.max_neutral_drop * 100:g} points is ruled out, and at least "
                f"{t.min_blind_preference * 100:g}% prefer the feature across "
                f"{t.min_blind_comparisons} or more blind comparisons.",
                f"- **Enough data:** at least {t.min_sample_size} questions, with "
                f"{t.min_confidence_level * 100:g}% intervals or stricter. A smaller "
                "test counts as not measured.",
            ]
        )
        if not t.owner_confirmed:
            body_lines.extend(["", "These thresholds are proposed and may change."])

    if manifest.focus_areas:
        body_lines.extend(["", "## Active Focus Areas", ""])
        for area in manifest.focus_areas:
            body_lines.append(f"- {area}")

    if manifest.how_to_submit:
        body_lines.extend(["", "## How to Submit", ""])
        for idx, step in enumerate(manifest.how_to_submit, start=1):
            body_lines.append(f"{idx}. {step}")

    if manifest.instructions_markdown.strip():
        body_lines.extend(["", manifest.instructions_markdown.strip()])

    eval_example_url = f"{origin}/api/v1/public/popi/evaluations/<submission_id>"
    jq_track_filter = f".tracks_by_id.{manifest.track}"
    body_lines.extend(
        [
            "",
            "## Quick API Commands",
            "",
            "```bash",
            "# Check shipped and already rewarded features before building",
            f"curl -fsSL '{caps_ep}&include_unshipped=true' | jq .",
            "",
            "# Inspect live track manifest (JSON)",
            f"curl -fsSL '{tracks_ep}' | jq '{jq_track_filter}'",
            "",
            "# Inspect live PoPI leaderboard & burn utilization",
            f"curl -fsSL '{lb_ep}' | jq .",
            "",
            "# Check active receipts for this track",
            f"curl -fsSL '{receipts_ep}' | jq .",
            "",
            "# Inspect your submission evaluation & rejection code",
            f"curl -fsSL '{eval_example_url}' | jq .",
        ]
    )
    if manifest.track == "mac_runner_security":
        body_lines.extend(
            [
                "",
                "# Verify live allowed security target repos and disclosure policy",
                f"curl -fsSL '{sec_pol_ep}' | jq .",
            ]
        )
    body_lines.append("```")
    body_lines.append("")

    return "\n".join(frontmatter_lines) + "\n\n" + "\n".join(body_lines)
