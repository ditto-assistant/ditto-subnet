"""Scoring-pool endpoint — the validator best-score ledger used for weights.

``GET /scoring/scores`` returns one entry per active miner: that miner's best
*eligible* score (status ``scored``), highest composite first. This is the
persistent ledger that fixes the one-epoch-weight bug — the validator computes
KOTH+ATH weights from this pool every epoch instead of from the transient
``evaluating`` sweep, so a scored agent keeps its weight until genuinely
dethroned rather than being zeroed the moment it leaves the queue.

**The weight fold is NOT here.** Per the repo boundary (CLAUDE.md) and PROJECT.md
D3, weights are computed validator-side: every validator reads this identical
pool and runs the same deterministic function, so Yuma consensus clips any
deviator. The platform only exposes the raw, signed scores.

The raw pool remains validator-only even though public projections expose a safe
subset of benchmark results. Reads require a fresh signature from a
chain-registered, validator-permitted hotkey; a public hotkey is an identity, not
proof that the caller controls it.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import re
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models import ConfirmationScoreRecord, LedgerEntry, LedgerResponse
from ditto.api_models.burn_settings import RANK_SHARES_PROTOCOL, BurnSettings
from ditto.api_models.clean_board import CLEAN_BOARD_PROTOCOL, CleanBoardSettings
from ditto.api_models.continual_retest_settings import (
    CROWN_DUEL_PROTOCOL,
    CROWN_DUEL_SEASONS,
    CROWN_GATE_PROTOCOL,
    CROWN_INCUMBENT_PROTOCOL,
    PROVISIONAL_INCUMBENT_PROTOCOL,
    ContinualRetestSettings,
)
from ditto.api_models.emission_eligibility import AgentEmissionEligibility
from ditto.api_models.generator_ledger import GeneratorLedgerResponse
from ditto.api_models.model_context import ModelContextLedgerResponse
from ditto.api_models.model_training import ModelTrainingLedgerResponse
from ditto.api_models.popi import PopiWeightEnvelope
from ditto.api_models.router_ledger import RouterLedgerResponse
from ditto.api_models.track_share_settings import (
    TRACK_SHARES_PROTOCOL,
    TrackShareSettings,
)
from ditto.api_models.upload import _SS58_PATTERN
from ditto.api_models.validator import (
    ConfirmationSeedAnchorPin,
    LedgerScoreProof,
    V9BaseEvidence,
    V9ConfirmationReceipt,
)
from ditto.api_server import popi as popi_lane
from ditto.api_server.cathedral_eval import ledger_bundle_refs
from ditto.api_server.clean_board import unpaid_fractions as clean_board_fractions
from ditto.api_server.config import EfficiencyBonusConfig
from ditto.api_server.confirmation_seed_anchor import list_reign_seed_anchors
from ditto.api_server.continual_retest_settings import (
    aggregate_is_active,
    crown_gate_for,
    crown_incumbent_is_active,
    statistical_band_cap_is_active,
    tie_weighting_is_active,
)
from ditto.api_server.efficiency import ensure_current_efficiency_state
from ditto.api_server.efficiency_projection import (
    EfficiencyProjectionUnavailable,
    FrozenEfficiencyProjection,
    project_frozen_efficiency,
)
from ditto.api_server.emission_allocation import overlay_served
from ditto.api_server.emission_eligibility import (
    DEFAULT_POLICY,
    ResolvedEligibilityPolicy,
    effective_policy,
    evaluate_ledger,
    shadow_rows,
)
from ditto.api_server.endpoints.validator import (
    ChainDep,
    SessionDep,
    ValidatorAuthError,
    _assert_validator_permitted,
    _verify_signature,
)
from ditto.api_server.generator_competition import (
    build_ledger as build_generator_ledger,
)
from ditto.api_server.generator_competition import (
    load_settings as load_generator_settings,
)
from ditto.api_server.koth import (
    CrownGate,
    crown_gate_marker,
    koth_entries_from_ledger,
    should_retain_incumbent_champion,
)
from ditto.api_server.model_context_competition import (
    build_ledger as build_model_context_ledger,
)
from ditto.api_server.model_context_competition import (
    load_settings as load_model_context_settings,
)
from ditto.api_server.model_training_competition import (
    build_ledger as build_model_training_ledger,
)
from ditto.api_server.model_training_competition import (
    load_settings as load_model_training_settings,
)
from ditto.api_server.treasury_read_diagnostics import treasury_read_failure_kind
from ditto.api_server.validator_request_outcomes import (
    ledger_outcome,
    track_request_outcomes,
)
from ditto.chain.errors import (
    ChainTreasuryActivationReadError,
)
from ditto.db.models import Score, ValidatorHeartbeat
from ditto.db.queries.benchmark_rollout import active_bench_version
from ditto.db.queries.clean_board import load_clean_board_facts
from ditto.db.queries.confirmation_scores import (
    confirmation_composites_by_seed,
    confirmation_history_by_agent,
    duel_history_by_agent,
)
from ditto.db.queries.emission_eligibility import (
    load_review_postures,
    record_shadow_exclusions,
)
from ditto.db.queries.heartbeats import (
    live_validator_fleet_supports_protocol,
    live_weight_setter_fleet_supports_protocol,
)
from ditto.db.queries.score_ranking import (
    VALIDATOR_STALE_WINDOW,
    EfficiencyFactorRequesterNotReady,
    completed_wave_data,
    dedupe_owner_rows,
    efficiency_tiebreak_composites,
    official_composites,
    resolve_efficiency_adjustments,
    retain_owner_member,
)
from ditto.db.queries.scores import (
    SCORING_QUORUM,
    LedgerRow,
    LedgerScoreProofRow,
    get_score_counts,
    list_eligible_ledger,
    quorum_composites,
    quorum_ledger_proof_rows,
    v9_confirmation_enforcement_active,
)
from ditto.db.queries.validator_auth import (
    ValidatorRequestReplayError,
    consume_validator_nonce,
    nonce_expires_at,
)
from ditto_screening_protocol.dueling import DuelingReport
from ditto_screening_protocol.treasury_enforcement import (
    EnforcingTreasuryPin,
    TreasuryPin,
)

logger = logging.getLogger(__name__)

# Same budget the public board uses for this read. A stalled metagraph lookup
# must not hold ledger materialization open until the chain client's own
# request timeout; expiry keeps the score-only owner collapse.
_REGISTRATION_LOOKUP_TIMEOUT_SECONDS = 3.0

router = APIRouter(prefix="/scoring", tags=["scoring"])

# Serve-last-known staleness policy: how long the cached ledger may be served
# after a live DB read fails before it is refused as too stale (503). The ledger
# moves slowly (only when a sweep records a new best) and the validator's fold is
# resilient to a missed epoch, so a few minutes of last-known-good is safe and
# far better than zeroing every miner on a transient DB blip. Beyond this the
# snapshot could hide a genuine change, so we stop vouching for it.
_MAX_STALE_SECONDS = 300
# Validators sweep every 30 seconds and make several sequential reads while
# planning weights, stale-version work, and continual confirmations. Reusing
# one successful materialization for that bounded window turns those reads into
# cheap authenticated replays instead of rebuilding the full score/quorum/
# confirmation ledger each time. Dynamic operator policy is compared separately
# on every request, so this does not extend the settings resolvers' 5s TTL.
_FRESH_SNAPSHOT_SECONDS = 30
_LEDGER_REQUEST_MAX_AGE = timedelta(minutes=2)
_CONTINUAL_MEAN_PROTOCOL = 14
_TIE_WEIGHTING_PROTOCOL = 20
# The first validator protocol that understands the curve-v3 downside/upside
# factor.  Older validators ignore the additive field, so exposing it to a
# mixed active-benchmark fleet would produce different KOTH/weight folds.
_BOUNDED_EFFICIENCY_FACTOR_PROTOCOL = 21
_UNBOUNDED_EFFICIENCY_FACTOR_PROTOCOL = 25
# The first validator protocol that caps the KOTH indifference band at a share
# of the score a challenger can still gain. Older validators ignore the additive
# marker and would keep defending the crown with the uncapped decayed band, so a
# mixed fleet would fold two different champions and submit two weight vectors.
_DETHRONE_BAND_CLAMP_PROTOCOL = 24
# The first validator protocol whose fold reads ``crown_mode: incumbent`` and
# defends the crown from the served incumbent instead of re-deriving it from
# the earliest lineage on every read. Withheld until the whole live
# weight-setting fleet reports it, or a mixed fleet folds two champions.
_CROWN_INCUMBENT_PROTOCOL = CROWN_INCUMBENT_PROTOCOL
# The first validator protocol whose fold reads ``provisional_incumbent``. An
# enforcing eligibility gate filters the pool only once the whole live
# weight-setting fleet reports it; until then ``enforce`` rehearses as shadow,
# or an older validator would crown and pay the held incumbent's runner-up.
_PROVISIONAL_INCUMBENT_PROTOCOL = PROVISIONAL_INCUMBENT_PROTOCOL
_STATISTICAL_BAND_CAP_PROTOCOL = 29
# Protocol 34 gates the crown on shared-seed evidence and official standing.
# Served only once every recently-live weight setter reports it; a v33
# validator would ignore the marker and walk the crown ungated.
_CROWN_GATE_PROTOCOL = CROWN_GATE_PROTOCOL
_CROWN_DUEL_PROTOCOL = CROWN_DUEL_PROTOCOL
# The first validator protocol whose fold reads the served ``rank_shares``
# payout curve. Withheld until every recently-live weight setter reports it, or
# a mixed fleet would fold two curves in one epoch.
_RANK_SHARES_PROTOCOL = RANK_SHARES_PROTOCOL
# The first validator protocol that pays the generator track a served
# ``track_shares_bps`` share. A protocol-32 validator folds the generator in
# shadow and would burn that share, so the map is withheld until every
# recently-live weight setter reports it.
_TRACK_SHARES_PROTOCOL = TRACK_SHARES_PROTOCOL
# The first validator protocol whose fold reads ``unpaid_fractions`` (#2911).
# Withheld until every recently-live weight setter reports it: an older
# validator would pay the full slot and the fleet would submit two vectors.
_CLEAN_BOARD_PROTOCOL = CLEAN_BOARD_PROTOCOL


def _fleet_safe_efficiency_adjustments(
    legacy_bonuses: dict[UUID, float],
    bounded_factors: dict[UUID, float],
    *,
    factor_fleet_ready: bool,
) -> tuple[dict[UUID, float], dict[UUID, float]]:
    """Fail curve-v3 exposure closed without changing legacy bonus policy."""
    return legacy_bonuses, bounded_factors if factor_fleet_ready else {}


def _ledger_signing_message(
    validator_hotkey: str, nonce: UUID, requested_at: datetime
) -> bytes:
    """Canonical proof-of-possession bytes for one scoring-ledger read."""
    requested = requested_at.astimezone(UTC).isoformat(timespec="microseconds")
    return f"validator-ledger:v1:{validator_hotkey}:{nonce}:{requested}".encode()


@dataclass
class _LedgerSnapshot:
    """The last successfully-read ledger, kept per-process for serve-last-known."""

    entries: list[LedgerEntry]
    generated_at: datetime
    active_bench_version: int
    burn_share: float = 0.0
    """The burn share that was current when this snapshot was taken.

    Carried on the snapshot rather than re-resolved on the stale path: the
    resolver reads the same database that just failed, and defaulting the field
    instead would silently hand the fleet a 0% burn for as long as the outage
    lasts. Replaying the last known share is the only answer that does not move
    emissions because of a database problem."""
    v9_confirmation_mode: Literal["enforce"] | None = None
    reward_eligibility_mode: Literal["enforce"] | None = None
    """Whether the terminal-review emission gate withheld anything from this
    snapshot's entries. ``None`` under ``off``/``shadow``, where the pool is
    byte-identical to the pre-gate ledger."""
    tie_weighting_mode: Literal["pool"] | None = None
    dethrone_band_mode: Literal["headroom_capped"] | None = None
    statistical_band_mode: Literal["capped"] | None = None
    crown_gate: CrownGate | None = None
    """The protocol-34 crown rules served to the fleet, or ``None`` for the
    ungated walk. Replayed on the stale path like ``burn_share``."""
    rank_shares: tuple[float, ...] | None = None
    """The operator payout curve served to the fleet, or ``None`` for the frozen
    curve. Replayed on the stale path like ``burn_share``."""
    track_shares_bps: dict[str, int] | None = None
    """The operator per-track split served to the fleet, or ``None`` to omit it
    (validators fold their compiled memory-only split). Replayed on the stale
    path like ``burn_share``."""
    continual_retest_cohort_size: int = 5
    unpaid_fractions: dict[UUID, float] | None = None
    """The clean-board fractions served to the fleet (#2911), or ``None`` while
    the policy is disabled or the fleet is not on protocol 36. Replayed on the
    stale path like ``burn_share``."""
    clean_board_fractions: dict[UUID, float] | None = None
    """What the policy computes for this pool whether or not it is served: the
    shadow rehearsal. Internal; frozen with a pin for public reads only."""
    requesting_validator_hotkey: str | None = None
    context: _LedgerContext | None = None
    crown_mode: Literal["incumbent"] | None = None
    """Whether the fleet may defend the crown from a served incumbent. Only the
    epoch pin carries the incumbent itself; a live read never does."""
    owner_roots: dict[UUID, str | None] | None = None
    popi_weight_envelope: PopiWeightEnvelope | None = None
    """Internal owner family per entry, for carrying the crown across pins.
    Never serialized onto any wire."""
    withheld_entries: list[LedgerEntry] | None = None
    """Each withheld owner's best generation under an enforcing eligibility
    gate, built exactly like ``entries``. Internal: the pin serves one only as
    ``provisional_incumbent``, when it is the crown incumbent."""
    reward_eligibility_records: dict[UUID, AgentEmissionEligibility] | None = None
    """The exact review verdicts used to filter this snapshot. Frozen with an
    epoch pin for public and operator reads; absent while the gate is off."""
    reward_eligibility_enforcement: str | None = None
    fleet_readiness: dict[str, bool] | None = None
    treasury_pin: TreasuryPin | None = None
    """Default-off; populated only by a future reviewed finalized producer."""
    efficiency_context: str | None = None
    efficiency_values_digest: str | None = None
    confirmation_seed_anchors: tuple[ConfirmationSeedAnchorPin, ...] = ()
    """Pinned finalized-block anchors of the active version's seed families.

    Durable chain facts, so the stale path replays them unchanged."""


@dataclass(frozen=True)
class _LedgerPolicy:
    """Dynamic policy whose wire effects must invalidate a fresh snapshot."""

    efficiency: EfficiencyBonusConfig
    continual_retest: ContinualRetestSettings
    burn: BurnSettings
    reward_eligibility: ResolvedEligibilityPolicy
    """Part of the snapshot-reuse key: a posture flip must rebuild the pool
    rather than be answered from a snapshot taken under the previous one. The
    whole resolved policy, not just the settings, so the revision and checksum a
    withheld artifact's record is bound to come from the same read."""
    track_shares: TrackShareSettings = TrackShareSettings()
    clean_board: CleanBoardSettings = CleanBoardSettings()
    allocation_revision: int = 0
    """The emission allocation that supplied ``burn_share`` and the track map
    (0: the legacy settings did). The epoch pin refuses to insert if it moved,
    so a pin never pairs an old burn share with a new Gamma bucket."""


@dataclass(frozen=True)
class _LedgerContext:
    """All cheap live state that can change the materialized wire response."""

    policy: _LedgerPolicy
    active_bench_version: int
    continual_fleet_ready: bool
    tie_weighting_fleet_ready: bool
    factor_fleet_ready: bool
    unbounded_factor_fleet_ready: bool = False
    dethrone_band_clamp_fleet_ready: bool = False
    statistical_band_cap_fleet_ready: bool = False
    crown_gate_fleet_ready: bool = False
    crown_duel_fleet_ready: bool = False
    crown_incumbent_fleet_ready: bool = False
    reward_eligibility_fleet_ready: bool = False
    rank_shares_fleet_ready: bool = False
    track_shares_fleet_ready: bool = False
    clean_board_fleet_ready: bool = False


def _composite_stderr(details: dict | None) -> float | None:
    """Read the composite standard error stashed in a score's details blob
    (mirroring how bench_version is surfaced). Returns None when absent or not a
    finite non-negative number, so a malformed value degrades to the flat-margin
    fold rather than corrupting the indifference band."""
    if not isinstance(details, dict):
        return None
    v = details.get("composite_stderr")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        f = float(v)
        if f >= 0.0 and f == f and f != float("inf"):
            return f
    return None


def _score_proof(score: Score | LedgerScoreProofRow) -> LedgerScoreProof:
    details = score.details
    details = details if isinstance(details, dict) else {}
    deadline = details.get("ticket_deadline")
    try:
        parsed_deadline = (
            datetime.fromisoformat(deadline) if isinstance(deadline, str) else None
        )
    except ValueError:
        parsed_deadline = None
    transcript = details.get("transcript_sha256")
    base_evidence = details.get("base_evidence_sha256")
    base_evidence_root = details.get("v9_base")
    return LedgerScoreProof(
        validator_hotkey=score.validator_hotkey,
        run_id=score.run_id,
        composite=score.composite,
        seed=score.seed,
        bench_version=score.bench_version,
        ticket_deadline=parsed_deadline,
        transcript_sha256=transcript if isinstance(transcript, str) else None,
        base_evidence_sha256=(
            base_evidence if isinstance(base_evidence, str) else None
        ),
        base_evidence=(
            V9BaseEvidence.model_validate(base_evidence_root)
            if isinstance(base_evidence_root, dict)
            else None
        ),
        signature=score.signature,
        # #2661: a payout receipt and the n it binds travel together. A proof
        # without a receipt serves neither, so the ledger, and every pin built
        # from it, stays byte-identical until validators send receipts (both
        # fields are dropped from JSON when absent).
        n=score.n if score.payout_signature else None,
        payout_signature=score.payout_signature or None,
    )


def _confirmation_composites(details: dict | None) -> list[float] | None:
    """Read the P4 per-seed confirmation composites stashed in a score's details
    blob (mirroring :func:`_composite_stderr`). Returns None unless the value is a
    list of finite floats in [0, 1], so a malformed value degrades to the raw-
    composite fold rather than corrupting the dethrone comparison. Surfaced
    as-is (any length); the validator ignores lists shorter than two."""
    if not isinstance(details, dict):
        return None
    v = details.get("confirmation_composites")
    if not isinstance(v, list) or not v:
        return None
    out: list[float] = []
    for x in v:
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            return None
        f = float(x)
        if not (0.0 <= f <= 1.0) or f != f:
            return None
        out.append(f)
    return out


def _confirmation_seeds(details: dict | None) -> list[int] | None:
    """Read the P4 confirmation CRN seeds stashed in a score's details blob,
    aligned 1:1 with :func:`_confirmation_composites`. Returns None unless the
    value is a non-empty list of non-negative ints, so a malformed value degrades
    to the unpaired dethrone band rather than corrupting the paired comparison.
    Surfaced as-is (any length); the validator pairs only over shared seeds."""
    if not isinstance(details, dict):
        return None
    v = details.get("confirmation_seeds")
    if not isinstance(v, list) or not v:
        return None
    out: list[int] = []
    for x in v:
        if isinstance(x, bool) or not isinstance(x, int) or x < 0:
            return None
        out.append(x)
    return out


def _quorum_stderr(composites: list[float]) -> float | None:
    """The standard error of an agent's composite from its k=3 quorum spread:
    ``stdev(composites) / sqrt(n)`` over the validators' composites, or None with
    fewer than two scores. This turns data the platform ALREADY collects (the
    quorum) into the KOTH z-band's measurement-uncertainty estimate with no
    re-score, so a plain quorum-scored champion still gets a noise-aware dethrone
    band. Only finite composites contribute; a degenerate (identical) quorum
    yields 0.0 (the band collapses to the flat margin, which is correct)."""
    xs = [c for c in composites if isinstance(c, (int, float)) and c == c]
    n = len(xs)
    if n < 2:
        return None
    mean = sum(xs) / n
    var = sum((c - mean) ** 2 for c in xs) / (n - 1)
    return math.sqrt(var / n)


def _ledger_stderr(details: dict | None, quorum: list[float]) -> float | None:
    """The composite standard error to surface on a ledger entry. Prefer the
    run's own stashed ``composite_stderr`` (e.g. a confirmation re-score's pooled
    between-seed SE); else fall back to the between-validator SEM of the k=3
    quorum (:func:`_quorum_stderr`), so the KOTH z-band has an uncertainty
    estimate even for a plain quorum-scored agent, from data already collected."""
    stashed = _composite_stderr(details)
    if stashed is not None:
        return stashed
    return _quorum_stderr(quorum)


def _cached_snapshot(request: Request) -> _LedgerSnapshot | None:
    return getattr(request.app.state, "ledger_snapshot", None)


def _store_snapshot(request: Request, snapshot: _LedgerSnapshot) -> None:
    request.app.state.ledger_snapshot = snapshot


async def _resolve_ledger_policy(app_state: Any) -> _LedgerPolicy:
    """Resolve the short-TTL operator policy before considering snapshot reuse."""
    session_maker = getattr(app_state, "session_maker", None)
    efficiency = await app_state.efficiency_settings.resolve(session_maker)
    continual_retest = await app_state.continual_retest_settings.resolve(session_maker)
    burn = await app_state.burn_settings.resolve(session_maker)
    track_share_resolver = getattr(app_state, "track_share_settings", None)
    track_shares = (
        await track_share_resolver.resolve(session_maker)
        if track_share_resolver is not None
        else TrackShareSettings()
    )
    # Once an emission allocation exists, burn_share and the track map come
    # from its single cached row, so a live read never pairs the halves of two
    # different splits. Until then the legacy settings pass through untouched.
    allocation_resolver = getattr(app_state, "emission_allocation", None)
    allocation = (
        await allocation_resolver.resolve(session_maker)
        if allocation_resolver is not None
        else None
    )
    burn, track_shares = overlay_served(
        allocation, burn=burn, track_shares=track_shares
    )
    resolver = getattr(app_state, "emission_eligibility", None)
    eligibility = (
        await resolver.resolve(session_maker)
        if resolver is not None
        else DEFAULT_POLICY
    )
    clean_board_resolver = getattr(app_state, "clean_board_settings", None)
    clean_board = (
        await clean_board_resolver.resolve(session_maker)
        if clean_board_resolver is not None
        else CleanBoardSettings()
    )
    return _LedgerPolicy(
        efficiency=efficiency,
        continual_retest=continual_retest,
        burn=burn,
        reward_eligibility=eligibility,
        track_shares=track_shares,
        clean_board=clean_board,
        allocation_revision=allocation.revision if allocation is not None else 0,
    )


async def resolve_ledger_context(
    app_state: Any,
    session: AsyncSession,
    *,
    now: datetime,
) -> _LedgerContext:
    """Read the small policy/fleet keys that guard bounded snapshot reuse.

    Shared with the epoch pin builder (:mod:`ditto.api_server.ledger_pin`), so
    a pin freezes exactly the context a live read at that instant would have.
    """
    policy = await _resolve_ledger_policy(app_state)
    bench_version = await active_bench_version(session)
    continual_fleet_ready = await live_validator_fleet_supports_protocol(
        session,
        minimum_protocol=_CONTINUAL_MEAN_PROTOCOL,
        bench_version=bench_version,
        now=now,
    )
    tie_weighting_fleet_ready = await live_validator_fleet_supports_protocol(
        session,
        minimum_protocol=_TIE_WEIGHTING_PROTOCOL,
        bench_version=bench_version,
        now=now,
    )
    factor_fleet_ready = await live_validator_fleet_supports_protocol(
        session,
        minimum_protocol=_BOUNDED_EFFICIENCY_FACTOR_PROTOCOL,
        bench_version=bench_version,
        now=now,
    )
    unbounded_factor_fleet_ready = await live_validator_fleet_supports_protocol(
        session,
        minimum_protocol=_UNBOUNDED_EFFICIENCY_FACTOR_PROTOCOL,
        bench_version=bench_version,
        now=now,
    )
    dethrone_band_clamp_fleet_ready = await live_validator_fleet_supports_protocol(
        session,
        minimum_protocol=_DETHRONE_BAND_CLAMP_PROTOCOL,
        bench_version=bench_version,
        now=now,
    )
    statistical_band_cap_fleet_ready = await live_weight_setter_fleet_supports_protocol(
        session, minimum_protocol=_STATISTICAL_BAND_CAP_PROTOCOL, now=now
    )
    crown_gate_fleet_ready = await live_weight_setter_fleet_supports_protocol(
        session, minimum_protocol=_CROWN_GATE_PROTOCOL, now=now
    )
    crown_duel_fleet_ready = await live_weight_setter_fleet_supports_protocol(
        session, minimum_protocol=_CROWN_DUEL_PROTOCOL, now=now
    )
    rank_shares_fleet_ready = await live_weight_setter_fleet_supports_protocol(
        session, minimum_protocol=_RANK_SHARES_PROTOCOL, now=now
    )
    # Read only while a split is configured: unset is the default and serves
    # nothing whatever the fleet runs.
    track_shares_fleet_ready = (
        policy.track_shares.track_shares_bps is not None
        and await live_weight_setter_fleet_supports_protocol(
            session, minimum_protocol=_TRACK_SHARES_PROTOCOL, now=now
        )
    )
    # Read only while the policy is enabled: disabled is the default and
    # serves nothing whatever the fleet runs.
    clean_board_fleet_ready = (
        policy.clean_board.enabled
        and await live_weight_setter_fleet_supports_protocol(
            session, minimum_protocol=_CLEAN_BOARD_PROTOCOL, now=now
        )
    )
    crown_incumbent_fleet_ready = await live_validator_fleet_supports_protocol(
        session,
        minimum_protocol=_CROWN_INCUMBENT_PROTOCOL,
        bench_version=bench_version,
        now=now,
    )
    # An unreachable scorer does not stop its validator from folding weights.
    reward_eligibility_fleet_ready = await live_weight_setter_fleet_supports_protocol(
        session,
        minimum_protocol=_PROVISIONAL_INCUMBENT_PROTOCOL,
        now=now,
    )
    return _LedgerContext(
        policy=policy,
        active_bench_version=bench_version,
        continual_fleet_ready=continual_fleet_ready,
        tie_weighting_fleet_ready=tie_weighting_fleet_ready,
        factor_fleet_ready=factor_fleet_ready,
        unbounded_factor_fleet_ready=unbounded_factor_fleet_ready,
        dethrone_band_clamp_fleet_ready=dethrone_band_clamp_fleet_ready,
        statistical_band_cap_fleet_ready=statistical_band_cap_fleet_ready,
        crown_gate_fleet_ready=crown_gate_fleet_ready,
        crown_duel_fleet_ready=crown_duel_fleet_ready,
        crown_incumbent_fleet_ready=crown_incumbent_fleet_ready,
        reward_eligibility_fleet_ready=reward_eligibility_fleet_ready,
        rank_shares_fleet_ready=rank_shares_fleet_ready,
        track_shares_fleet_ready=track_shares_fleet_ready,
        clean_board_fleet_ready=clean_board_fleet_ready,
    )


def _snapshot_is_fresh(
    snapshot: _LedgerSnapshot,
    *,
    context: _LedgerContext,
    now: datetime,
) -> bool:
    age = (now - snapshot.generated_at).total_seconds()
    return snapshot.context == context and 0.0 <= age <= float(_FRESH_SNAPSHOT_SECONDS)


async def _snapshot_can_be_shared(
    request: Request,
    snapshot: _LedgerSnapshot,
    validator_hotkey: str,
    *,
    now: datetime,
) -> bool:
    """Whether one successful materialization is safe for this requester.

    Curve-v3 efficiency factors can depend on the requesting validator's
    protocol readiness. Factor-free snapshots are fleet-wide. Factor-bearing
    snapshots are also fleet-wide after a cheap requester heartbeat check
    proves the waiter belongs to the factor-capable fleet.
    """
    if snapshot.requesting_validator_hotkey == validator_hotkey or not any(
        entry.efficiency_factor is not None for entry in snapshot.entries
    ):
        return True

    # The resolver exposes factors only after every fresh active-benchmark
    # validator satisfies the protocol floor, so the payload is otherwise
    # identical across that fleet. Preserve its requester-specific fail-closed
    # edge without rebuilding the entire ledger: a stale or older waiter does
    # not share and rematerializes to the resolver's normal neutral/428 result.
    session_maker = getattr(request.app.state, "session_maker", None)
    if session_maker is None:
        return False
    async with session_maker() as share_session:
        requester = await share_session.get(ValidatorHeartbeat, validator_hotkey)
    if requester is None:
        return False
    seen_at = requester.seen_at
    if seen_at.tzinfo is None:
        seen_at = seen_at.replace(tzinfo=UTC)
    curve_versions = [
        getattr(entry, "efficiency_curve_version", None)
        for entry in snapshot.entries
        if entry.efficiency_factor is not None
    ]
    resolved_versions = [
        version for version in curve_versions if isinstance(version, int)
    ]
    if len(resolved_versions) != len(curve_versions):
        # Missing curve metadata cannot prove the payload is v3-safe.
        return False
    required_protocol = (
        _UNBOUNDED_EFFICIENCY_FACTOR_PROTOCOL
        if any(version >= 4 for version in resolved_versions)
        else _BOUNDED_EFFICIENCY_FACTOR_PROTOCOL
    )
    return (
        seen_at >= now - VALIDATOR_STALE_WINDOW
        and requester.protocol_version >= required_protocol
    )


def _fresh_response_from_snapshot(snapshot: _LedgerSnapshot) -> LedgerResponse:
    """Rebuild a successful response joined through the in-flight read."""
    return LedgerResponse(
        entries=snapshot.entries,
        active_bench_version=snapshot.active_bench_version,
        v9_confirmation_mode=snapshot.v9_confirmation_mode,
        reward_eligibility_mode=snapshot.reward_eligibility_mode,
        tie_weighting_mode=snapshot.tie_weighting_mode,
        dethrone_band_mode=snapshot.dethrone_band_mode,
        statistical_band_mode=snapshot.statistical_band_mode,
        crown_gate=crown_gate_marker(snapshot.crown_gate),
        rank_shares=(
            list(snapshot.rank_shares) if snapshot.rank_shares is not None else None
        ),
        count=len(snapshot.entries),
        generated_at=snapshot.generated_at,
        stale=False,
        age_seconds=max(
            0, int((datetime.now(UTC) - snapshot.generated_at).total_seconds())
        ),
        continual_retest_cohort_size=snapshot.continual_retest_cohort_size,
        burn_share=snapshot.burn_share,
        track_shares_bps=dict(snapshot.track_shares_bps or {}),
        unpaid_fractions=dict(snapshot.unpaid_fractions or {}),
        # A live read carries the fleet's crown mode so the marker's readiness
        # is visible, but never an incumbent: only a pin has a previous epoch.
        crown_mode=None,
        confirmation_seed_anchors=list(snapshot.confirmation_seed_anchors),
        popi_weight_envelope=snapshot.popi_weight_envelope,
    )


async def _join_ledger_materialization(
    request: Request,
    validator_hotkey: str,
    *,
    context: _LedgerContext,
) -> tuple[_LedgerSnapshot | None, asyncio.Event | None]:
    """Reuse a fresh ledger, join a concurrent read, or claim materialization.

    Authentication and nonce consumption happen before this function. Snapshot
    reuse is bounded to one validator sweep and requires current dynamic policy
    equality plus the requester's factor-protocol safety check.
    """
    state = request.app.state
    while True:
        snapshot_before = _cached_snapshot(request)
        inflight: asyncio.Event | None = getattr(
            state, "ledger_materialization_inflight", None
        )
        if inflight is None:
            share_now = datetime.now(UTC)
            if (
                snapshot_before is not None
                and _snapshot_is_fresh(snapshot_before, context=context, now=share_now)
                and await _snapshot_can_be_shared(
                    request, snapshot_before, validator_hotkey, now=share_now
                )
            ):
                return snapshot_before, None

            # The requester-readiness check above may yield. Recheck ownership
            # before claiming so two factor-gated callers cannot both become
            # materializers after observing the slot as empty.
            if getattr(state, "ledger_materialization_inflight", None) is not None:
                continue
            owned = asyncio.Event()
            state.ledger_materialization_inflight = owned
            task = asyncio.current_task()
            if task is not None:
                task.add_done_callback(
                    partial(_finish_ledger_materialization_when_done, request, owned)
                )
            return None, owned

        await inflight.wait()
        snapshot_after = _cached_snapshot(request)
        share_now = datetime.now(UTC)
        if (
            snapshot_after is not None
            and snapshot_after is not snapshot_before
            and _snapshot_is_fresh(snapshot_after, context=context, now=share_now)
            and await _snapshot_can_be_shared(
                request, snapshot_after, validator_hotkey, now=share_now
            )
        ):
            return snapshot_after, inflight


def _finish_ledger_materialization(request: Request, owned: asyncio.Event) -> None:
    """Release this process's single-flight slot and wake its waiters."""
    state = request.app.state
    if getattr(state, "ledger_materialization_inflight", None) is owned:
        state.ledger_materialization_inflight = None
    owned.set()


def _finish_ledger_materialization_when_done(
    request: Request, owned: asyncio.Event, _task: asyncio.Task[object]
) -> None:
    """Fail-safe release if materialization exits through an unexpected error."""
    _finish_ledger_materialization(request, owned)


async def _record_eligibility_rehearsal(app_state: Any, evaluation: Any) -> None:
    """Append the withheld set for this window, best effort.

    On its own session, never the ledger's: the ledger read must not be able to
    fail because a rehearsal insert did, and it must not inherit this write's
    transaction. ``ON CONFLICT DO NOTHING`` on the per-window key makes the
    second and later validator polls of the same window free.

    A failure here is logged and swallowed. Losing a rehearsal row is an
    observability loss; failing the ledger read would zero every miner.
    """
    rows = shadow_rows(evaluation)
    if not rows:
        return
    session_maker = getattr(app_state, "session_maker", None)
    if session_maker is None:
        return
    try:
        async with session_maker() as write_session, write_session.begin():
            inserted = await record_shadow_exclusions(write_session, rows=rows)
        if inserted:
            logger.warning(
                "recorded %d new emission-eligibility exclusion(s) for window %s",
                inserted,
                rows[0]["window_start"],
            )
    except SQLAlchemyError:
        logger.warning(
            "could not record emission-eligibility rehearsal rows", exc_info=True
        )


async def _ledger_entries(
    session: AsyncSession,
    rows: list[LedgerRow],
    *,
    canonical_version: int,
    continual_mean_active: bool,
    efficiency_config: EfficiencyBonusConfig,
    now: datetime,
    requesting_validator_hotkey: str | None,
    emit: Callable[[LedgerRow], bool] | None = None,
    registered_hotkeys: AbstractSet[str] | None = None,
    efficiency_projection: FrozenEfficiencyProjection | None = None,
    duel_active: bool = False,
    incumbent_champion_agent_id: UUID | None = None,
    crown_gate: CrownGate | None = None,
    ceiling_band_clamp: bool = False,
    statistical_band_cap: bool = False,
) -> tuple[list[LedgerRow], list[LedgerEntry]]:
    """Build the fold's ``LedgerEntry`` list from materialized rows.

    Every per-agent input -- quorum spread, continual history, the active
    confirmation seed window, efficiency adjustments, official composites -- is
    derived over ``rows``, then one representative per owner is selected from
    the rows ``emit`` keeps (all of them by default). The payable pool calls this
    with exactly the rows it pays. Withheld rows are built through this same
    path over the whole unfiltered ledger, so a provisional incumbent's entry is
    the one it would carry if the gate were off.
    """
    # The k=3 quorum spread per agent -> composite_stderr when the run itself
    # did not stash one, so the KOTH z-band is noise-aware with no re-score.
    quorum = await quorum_composites(
        session,
        [r.agent_id for r in rows],
        bench_versions={r.agent_id: r.bench_version for r in rows},
    )
    history = await confirmation_history_by_agent(
        session,
        agent_ids=[r.agent_id for r in rows],
        bench_version=canonical_version,
    )
    # Protocol 35: cross-season title-duel evidence, read only while the duel
    # is served so every other ledger stays byte-identical.
    duel_history = (
        await duel_history_by_agent(
            session,
            agent_ids=[r.agent_id for r in rows],
            bench_version=canonical_version,
            seasons=CROWN_DUEL_SEASONS,
        )
        if duel_active
        else {}
    )
    confirmation_by_seed = await confirmation_composites_by_seed(
        session,
        agent_ids=[r.agent_id for r in rows],
        bench_version=canonical_version,
    )
    _, active_confirmation_by_seed, _ = completed_wave_data(
        rows,
        stderrs={},
        confirmation_by_seed=confirmation_by_seed,
    )
    proof_rows = await quorum_ledger_proof_rows(
        session,
        [r.agent_id for r in rows],
        bench_versions={r.agent_id: r.bench_version for r in rows},
    )
    # Frozen relative token-efficiency bonuses (bench_version >= 7) are
    # surfaced to validators only behind the fold flag; with it off the
    # ledger is byte-identical to the pre-bonus wire shape, and the
    # subnet's weight fold must ship its own consensus change before any
    # validator may consume these advisory fields. The enabled/fold state is
    # read at compute time from the hot-swappable policy (latest revision,
    # short TTL) so a backroom flip lands here with no restart; the
    # `fold requires enabled` invariant is enforced by the resolver.
    (
        efficiency_bonuses,
        efficiency_factors,
        efficiency_curve_versions,
    ) = await resolve_efficiency_adjustments(
        session,
        rows=rows,
        efficiency_config=efficiency_config,
        now=now,
        requesting_validator_hotkey=requesting_validator_hotkey,
        diagnostic_assignments=(
            efficiency_projection.assignments
            if efficiency_projection is not None
            else None
        ),
    )
    ranking_scores = official_composites(
        rows,
        quorum=quorum,
        completed_waves=active_confirmation_by_seed,
        continual_mean_active=continual_mean_active,
        efficiency_bonuses=efficiency_bonuses,
        efficiency_factors=efficiency_factors,
        efficiency_curve_versions=efficiency_curve_versions,
        efficiency_fold_active=bool(efficiency_bonuses or efficiency_factors),
    )
    efficiency_tiebreaks = efficiency_tiebreak_composites(
        rows,
        official=ranking_scores,
        efficiency_factors=efficiency_factors,
        efficiency_curve_versions=efficiency_curve_versions,
    )
    pool = rows if emit is None else [r for r in rows if emit(r)]
    # Registration before collapse on this pool, payable or withheld. ``emit``
    # still keeps every withheld generation in the pool; registration then
    # picks the registered one, so a deregistered row cannot hold the unpaid
    # crown. Unknown registration leaves the score-only representative.
    rows = dedupe_owner_rows(
        pool,
        scores=ranking_scores,
        secondary_scores=efficiency_tiebreaks,
        registered_hotkeys=registered_hotkeys,
        omit_unregistered_families=registered_hotkeys is not None,
    )

    def _build_entry(
        r: LedgerRow, *, bundle_refs: list[str] | None = None
    ) -> LedgerEntry:
        return LedgerEntry(
            miner_hotkey=r.miner_hotkey,
            agent_id=r.agent_id,
            composite=r.composite,
            n=r.n,
            # The fold anchor, not this tarball's upload time: the wire field is
            # read by exactly one thing, the validator's champion fold, and that
            # fold must anchor on the lineage. See LedgerRow.crown_first_seen.
            first_seen=r.fold_first_seen,
            sha256=r.sha256,
            size_bytes=r.size_bytes,
            run_id=r.run_id,
            seed=r.seed,
            validator_hotkey=r.validator_hotkey,
            bench_version=r.bench_version,
            signature=r.signature,
            score_proofs=[_score_proof(s) for s in proof_rows.get(r.agent_id, [])],
            composite_stderr=(
                r.v9_confirmation["full_stderr_micros"] / 1_000_000
                if r.v9_confirmation is not None
                else _ledger_stderr(r.details, quorum.get(r.agent_id, []))
            ),
            confirmation_composites=(
                _confirmation_composites(r.details)
                if continual_mean_active and r.v9_confirmation is None
                else None
            ),
            confirmation_seeds=(
                _confirmation_seeds(r.details)
                if continual_mean_active and r.v9_confirmation is None
                else None
            ),
            confirmation_history=(
                [
                    ConfirmationScoreRecord(
                        seed=row.seed,
                        composite=row.composite,
                        validator_hotkey=row.validator_hotkey,
                        bench_version=row.bench_version,
                        signature=row.signature,
                        dueling=_dueling_report(row.dueling),
                    )
                    for row in history[r.agent_id]
                    if row.seed in active_confirmation_by_seed.get(r.agent_id, {})
                ]
                if continual_mean_active
                and r.v9_confirmation is None
                and r.agent_id in history
                else None
            ),
            duel_history=(
                [
                    ConfirmationScoreRecord(
                        seed=row.seed,
                        composite=row.composite,
                        validator_hotkey=row.validator_hotkey,
                        bench_version=row.bench_version,
                        signature=row.signature,
                        dueling=_dueling_report(row.dueling),
                    )
                    for row in duel_history[r.agent_id]
                ]
                if r.v9_confirmation is None and duel_history.get(r.agent_id)
                else None
            ),
            continual_aggregate_method=(
                "mean_after_quorum"
                if continual_mean_active and r.v9_confirmation is None
                else None
            ),
            efficiency_bonus=(efficiency_bonuses.get(r.agent_id)),
            efficiency_factor=efficiency_factors.get(r.agent_id),
            efficiency_curve_version=efficiency_curve_versions.get(r.agent_id),
            effective_composite=(
                efficiency_tiebreaks[r.agent_id]
                if r.agent_id in efficiency_factors
                else ranking_scores[r.agent_id]
                if r.agent_id in efficiency_bonuses
                else None
            ),
            v9_confirmation=(
                V9ConfirmationReceipt.model_validate(r.v9_confirmation)
                if r.v9_confirmation is not None
                else None
            ),
            dueling_season_id=(
                str(season)
                if (season := getattr(r, "dueling_season_id", None)) is not None
                else None
            ),
            dueling=_dueling_report(getattr(r, "dueling", None)),
            cathedral_bundle_sha256s=bundle_refs,
            status=r.status,
        )

    if (
        incumbent_champion_agent_id is not None
        and crown_gate is not None
        and not any(r.agent_id == incumbent_champion_agent_id for r in rows)
    ):
        incumbent_row = next(
            (
                r
                for r in pool
                if r.agent_id == incumbent_champion_agent_id
                and (registered_hotkeys is None or r.miner_hotkey in registered_hotkeys)
            ),
            None,
        )
        if incumbent_row is not None:
            incumbent_owner = str(
                getattr(incumbent_row, "emission_owner_root", None)
                or f"agent:{incumbent_row.agent_id}"
            )
            candidate_row = next(
                (
                    r
                    for r in rows
                    if str(
                        getattr(r, "emission_owner_root", None) or f"agent:{r.agent_id}"
                    )
                    == incumbent_owner
                ),
                None,
            )
            if (
                candidate_row is not None
                and candidate_row.agent_id != incumbent_row.agent_id
            ):
                retained_rows = retain_owner_member(
                    rows,
                    pool=pool,
                    retain_agent_id=incumbent_row.agent_id,
                    scores=ranking_scores,
                    secondary_scores=efficiency_tiebreaks,
                )
                retained_incumbent = next(
                    r for r in retained_rows if r.agent_id == incumbent_row.agent_id
                )
                other_rows = [r for r in rows if r.agent_id != candidate_row.agent_id]
                lifted = {
                    entry.agent_id: entry
                    for entry in koth_entries_from_ledger(
                        [
                            _build_entry(r)
                            for r in (retained_incumbent, candidate_row, *other_rows)
                        ]
                    )
                }
                if should_retain_incumbent_champion(
                    incumbent=lifted[retained_incumbent.agent_id],
                    candidate=lifted[candidate_row.agent_id],
                    candidate_first_seen=candidate_row.first_seen,
                    other_entries=[lifted[r.agent_id] for r in other_rows],
                    crown_gate=crown_gate,
                    ceiling_band_clamp=ceiling_band_clamp,
                    statistical_band_cap=statistical_band_cap,
                ):
                    rows = retained_rows

    # Cathedral eval offload: verified replicate bundles behind each entry in
    # canary/cutover; one primary-key read and nothing served while off/shadow.
    cathedral_refs = await ledger_bundle_refs(
        session, {r.agent_id: (r.miner_hotkey, r.bench_version) for r in rows}
    )
    entries = [
        _build_entry(r, bundle_refs=cathedral_refs.get(r.agent_id)) for r in rows
    ]
    return rows, entries


def _dueling_report(raw: dict | None) -> DuelingReport | None:
    """A stored bench v16+ ``details.dueling`` as its wire model, or None.

    Ingestion validated it; a row that no longer validates is served without
    it, which the fold treats as no dueling evidence (it never pays)."""
    if raw is None:
        return None
    try:
        return DuelingReport.model_validate(raw)
    except ValidationError:
        logger.warning("stored details.dueling no longer validates; withheld")
        return None


async def _registered_miner_hotkeys(app_state: Any) -> set[str] | None:
    """Hotkeys that currently have a neuron, or None when that is unknown.

    Unknown is not an empty metagraph. A missing client or a failed read keeps
    the score-only owner collapse so a chain hiccup cannot empty the ledger.
    """
    chain = getattr(app_state, "chain", None)
    config = getattr(app_state, "config", None)
    netuid = getattr(getattr(config, "chain", None), "netuid", None)
    read = getattr(chain, "get_recent_neurons", None)
    # ``bool`` is an ``int``, and ``True`` would be sent as subnet 1.
    if read is None or isinstance(netuid, bool) or not isinstance(netuid, int):
        return None
    try:
        async with asyncio.timeout(_REGISTRATION_LOOKUP_TIMEOUT_SECONDS):
            result = read(netuid)
            neurons = await result if inspect.isawaitable(result) else result
    except Exception:
        logger.warning(
            "miner registration read failed; owner collapse stays score-only",
            exc_info=True,
        )
        return None
    if neurons is None:
        return None
    hotkeys: set[str] = set()
    for neuron in neurons:
        hotkey = getattr(neuron, "hotkey", None)
        if isinstance(hotkey, str) and hotkey:
            hotkeys.add(hotkey)
    return hotkeys


async def materialize_ledger_snapshot(
    app_state: Any,
    session: AsyncSession,
    *,
    context: _LedgerContext,
    now: datetime,
    requesting_validator_hotkey: str | None,
    diagnostic_read_only: bool = False,
    diagnostic_scored_agent_ids: frozenset[UUID] = frozenset(),
    diagnostic_excluded_agent_ids: frozenset[UUID] = frozenset(),
    incumbent_champion_agent_id: UUID | None = None,
) -> _LedgerSnapshot:
    """Build the ledger the validator fold consumes, at this instant.

    Shared by the live route and the epoch pin builder so a pin is exactly what
    a live read at that moment would have served. ``requesting_validator_hotkey``
    is ``None`` for a pin: factors then ride purely on fleet readiness and are
    identical for every validator that reads the pin. Raises
    :class:`EfficiencyFactorRequesterNotReady` and ``SQLAlchemyError`` to the
    caller, which owns the HTTP or retry semantics.

    The court's diagnostic mode uses existing state only, never rolls back
    the caller or writes efficiency/rehearsal rows. Membership overrides are
    available only in that mode; its output is never stored as an authority
    snapshot or epoch pin.
    """
    ledger_context = context
    if diagnostic_read_only and (session.new or session.dirty or session.deleted):
        raise ValueError("diagnostic ledger requires a clean read-only session")
    if (
        diagnostic_scored_agent_ids or diagnostic_excluded_agent_ids
    ) and not diagnostic_read_only:
        raise ValueError(
            "hypothetical ledger membership requires diagnostic read-only mode"
        )
    if not diagnostic_read_only and session.in_transaction():
        await session.rollback()
    # The validator ledger is an authority path, not a dependent of the
    # public leaderboard. Materialize this epoch before reading either the
    # ledger or its adjustment rows so a quiet dashboard cannot leave every
    # validator folding an old/missing efficiency epoch. The resolver uses
    # its independent session and the nonce transaction above is complete,
    # leaving this session clean for ensure_efficiency_state's transaction.
    efficiency_config = ledger_context.policy.efficiency
    if efficiency_config.enabled and not diagnostic_read_only:
        await ensure_current_efficiency_state(
            app_state, session, efficiency_config, now=now
        )
    rows = await list_eligible_ledger(
        session,
        include_fingerprints=False,
        details_keys=(
            "composite_stderr",
            "confirmation_composites",
            "confirmation_seeds",
        ),
        dedupe_owners=False,
        active_version=(
            ledger_context.active_bench_version if diagnostic_read_only else None
        ),
        diagnostic_scored_agent_ids=diagnostic_scored_agent_ids,
        diagnostic_excluded_agent_ids=diagnostic_excluded_agent_ids,
    )
    # A shadow submission is graded for feedback only. ``LedgerEntry`` carries
    # no ``eligible`` field and the validator's own filter checks only the case
    # count and season data, so a shadow row served here could rank and earn.
    # Dropped before owner dedupe and every shared input derived from the pool.
    rows = [row for row in rows if not row.shadow]
    if diagnostic_read_only:
        # Match the public finalized pool before computing shared seed windows.
        # Unranked finalized histories still inform that window; exclude their
        # entries only after _ledger_entries has derived the common inputs.
        counts = await get_score_counts(
            session,
            [row.agent_id for row in rows],
            bench_versions={row.agent_id: row.bench_version for row in rows},
        )
        rows = [row for row in rows if counts.get(row.agent_id, 0) >= SCORING_QUORUM]
    efficiency_projection = None
    if diagnostic_read_only:
        try:
            efficiency_projection = await project_frozen_efficiency(
                session,
                config=efficiency_config,
                rows=rows,
                bench_version=ledger_context.active_bench_version,
                now=now,
                restored_ids=diagnostic_scored_agent_ids,
            )
        except EfficiencyProjectionUnavailable as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
    v9_confirmation_mode: Literal["enforce"] | None = (
        "enforce" if await v9_confirmation_enforcement_active(session) else None
    )
    # ── Terminal-review emission eligibility (ditto-subnet #2041) ───────────
    # The gate runs here, on the rows the ledger just materialized, rather than
    # inside ``list_eligible_ledger``: the public board reads that same query
    # and must keep publishing a withheld artifact's score and rank. Filtering
    # in the query would delete the score from the board, which is the one thing
    # the issue says not to do.
    configured_policy = ledger_context.policy.reward_eligibility
    eligibility_policy = effective_policy(
        configured_policy,
        fleet_ready=ledger_context.reward_eligibility_fleet_ready,
    )
    if diagnostic_scored_agent_ids and eligibility_policy.enforcing:
        raise HTTPException(
            status_code=409,
            detail="court restoration unsupported with enforcing reward eligibility",
        )
    if eligibility_policy is not configured_policy:
        logger.warning(
            "emission eligibility revision %d is set to enforce, but the live "
            "weight-setting fleet does not report protocol %d yet; rehearsing it "
            "as shadow and paying the unfiltered pool",
            configured_policy.revision,
            _PROVISIONAL_INCUMBENT_PROTOCOL,
        )
    eligibility = evaluate_ledger(
        rows,
        await load_review_postures(session, [r.agent_id for r in rows])
        if eligibility_policy.evaluating
        else {},
        policy=eligibility_policy,
        now=now,
    )
    reward_eligibility_mode: Literal["enforce"] | None = (
        "enforce" if eligibility_policy.enforcing else None
    )
    ledger_rows = rows
    if eligibility_policy.evaluating:
        withheld = eligibility.withheld
        if withheld:
            logger.warning(
                "emission eligibility (%s, revision %d) %s %d artifact(s) for "
                "window %s: %s",
                eligibility_policy.settings.enforcement,
                eligibility_policy.revision,
                "withheld" if eligibility_policy.enforcing else "would withhold",
                len(withheld),
                eligibility.window_start.isoformat(),
                ", ".join(
                    f"{record.agent_id}:{record.state}" for record in withheld[:10]
                ),
            )
        if not diagnostic_read_only:
            await _record_eligibility_rehearsal(app_state, eligibility)
            rows = eligibility.filter_rows(rows)
    fleet_protocol_ready = ledger_context.continual_fleet_ready
    continual_settings = ledger_context.policy.continual_retest
    burn_settings = ledger_context.policy.burn
    continual_mean_active = aggregate_is_active(
        continual_settings, fleet_protocol_ready=fleet_protocol_ready
    )
    tie_weighting_fleet_ready = ledger_context.tie_weighting_fleet_ready
    tie_weighting_active = tie_weighting_is_active(
        continual_settings, fleet_protocol_ready=tie_weighting_fleet_ready
    )
    # The ceiling-aware dethrone band needs no operator switch: it only ever
    # narrows a band that the benchmark has already made unwinnable, and
    # leaving it off is the state miners are complaining about. Fleet
    # readiness is the whole gate, exactly as it is for curve-v3 factors.
    dethrone_band_clamp_active = ledger_context.dethrone_band_clamp_fleet_ready
    canonical_version = ledger_context.active_bench_version
    # Bench v13+: the pinned finalized-block anchors every validator needs
    # to re-derive the champion-anchored confirmation family fleet-wide.
    confirmation_seed_anchors = tuple(
        ConfirmationSeedAnchorPin(
            champion_agent_id=anchor.champion_agent_id,
            bench_version=anchor.bench_version,
            anchor_block=anchor.anchor_block,
            anchor_block_hash=anchor.block_hash or "",
        )
        # Bench v16+: the current dueling season's anchors only. The validator
        # plans a reign from the FIRST served anchor matching its champion
        # (oldest first), so serving the previous season's anchor too would
        # plan the old family. A leased seed carries its own binding
        # (bind_confirmation_seed searches every season), so no in-flight
        # lease needs a previous-season pin here.
        for anchor in await list_reign_seed_anchors(
            session, bench_version=canonical_version, current_season_only=True
        )
        if anchor.block_hash is not None
    )
    registered_hotkeys = await _registered_miner_hotkeys(app_state)
    # The crown gate this ledger serves, title duel (protocol 35) included.
    served_gate = crown_gate_for(
        continual_settings,
        fleet_protocol_ready=ledger_context.crown_gate_fleet_ready,
        duel_fleet_ready=ledger_context.crown_duel_fleet_ready,
    )
    duel_active = served_gate is not None and served_gate.duel_window is not None
    crown_mode: Literal["incumbent"] | None = (
        "incumbent"
        if crown_incumbent_is_active(
            continual_settings,
            fleet_protocol_ready=ledger_context.crown_incumbent_fleet_ready,
        )
        else None
    )
    statistical_band_cap_active = statistical_band_cap_is_active(
        continual_settings,
        fleet_protocol_ready=ledger_context.statistical_band_cap_fleet_ready,
    )
    rows, entries = await _ledger_entries(
        session,
        rows,
        canonical_version=canonical_version,
        continual_mean_active=continual_mean_active,
        efficiency_config=efficiency_config,
        now=now,
        requesting_validator_hotkey=requesting_validator_hotkey,
        registered_hotkeys=registered_hotkeys,
        efficiency_projection=efficiency_projection,
        duel_active=duel_active,
        incumbent_champion_agent_id=(
            incumbent_champion_agent_id if crown_mode == "incumbent" else None
        ),
        crown_gate=served_gate,
        ceiling_band_clamp=dethrone_band_clamp_active,
        statistical_band_cap=statistical_band_cap_active,
        emit=(
            lambda row: (
                row.eligible
                and row.composite > 0.0
                and not (
                    eligibility_policy.enforcing and eligibility.withholds(row.agent_id)
                )
            )
        )
        if diagnostic_read_only
        else None,
    )
    # ── Clean-board partial burn (#2911) ────────────────────────────────────
    # Computed on the payable pool only (a provisional incumbent is unpaid
    # whole). Always computed, so shadow publishes the same numbers enforce
    # would serve; served only while enabled and the fleet folds protocol 36.
    clean_board_settings = ledger_context.policy.clean_board
    computed_fractions = clean_board_fractions(
        (entry.agent_id for entry in entries),
        await load_clean_board_facts(
            session, [entry.agent_id for entry in entries], quorum=SCORING_QUORUM
        ),
        clean_board_settings,
        now=now,
    )
    served_fractions = (
        computed_fractions if ledger_context.clean_board_fleet_ready else {}
    )
    if computed_fractions:
        # The map names every unattested ledger entry past grace; only those
        # the fold pays actually burn anything.
        logger.info(
            "clean board (%s): %d unattested ledger entr(ies) past grace at %.4f; "
            "those among the paid slots %s: %s",
            "enforce" if served_fractions else "shadow",
            len(computed_fractions),
            clean_board_settings.unattested_slot_burn_share,
            "burn that part" if served_fractions else "would burn that part",
            ", ".join(str(agent_id) for agent_id in list(computed_fractions)[:10]),
        )
    generated_at = datetime.now(UTC)
    # A held incumbent keeps the crown unpaid (protocol 28), so the pin needs
    # each withheld owner's best registered generation to find it. The same
    # registration snapshot as the payable pool, so a deregistered generation
    # cannot hold that unpaid crown. Kept internal: only the pin's
    # ``provisional_incumbent`` ever serves one, and only when it is the
    # incumbent. Built only for a pin (no requesting validator) with something
    # to find, so a live read and an unfiltered pool materialize exactly as
    # before.
    withheld_rows: list[LedgerRow] = []
    withheld_entries: list[LedgerEntry] = []
    if (
        requesting_validator_hotkey is None
        and crown_mode == "incumbent"
        and any(eligibility.withholds(r.agent_id) for r in ledger_rows)
    ):
        withheld_rows, withheld_entries = await _ledger_entries(
            session,
            ledger_rows,
            canonical_version=canonical_version,
            continual_mean_active=continual_mean_active,
            efficiency_config=efficiency_config,
            now=now,
            requesting_validator_hotkey=requesting_validator_hotkey,
            emit=lambda row: (
                eligibility.withholds(row.agent_id)
                and (not diagnostic_read_only or (row.eligible and row.composite > 0.0))
            ),
            registered_hotkeys=registered_hotkeys,
            efficiency_projection=efficiency_projection,
            duel_active=duel_active,
        )
    popi_envelope = await popi_lane.build_weight_envelope(session, as_of=generated_at)
    return _LedgerSnapshot(
        efficiency_context=(
            efficiency_projection.context if efficiency_projection else None
        ),
        efficiency_values_digest=(
            efficiency_projection.values_digest if efficiency_projection else None
        ),
        entries=entries,
        generated_at=generated_at,
        active_bench_version=canonical_version,
        burn_share=burn_settings.burn_share,
        v9_confirmation_mode=v9_confirmation_mode,
        reward_eligibility_mode=reward_eligibility_mode,
        tie_weighting_mode="pool" if tie_weighting_active else None,
        dethrone_band_mode=("headroom_capped" if dethrone_band_clamp_active else None),
        statistical_band_mode="capped" if statistical_band_cap_active else None,
        crown_gate=served_gate,
        rank_shares=(
            burn_settings.rank_shares
            if ledger_context.rank_shares_fleet_ready
            else None
        ),
        track_shares_bps=(
            dict(ledger_context.policy.track_shares.track_shares_bps)
            if ledger_context.track_shares_fleet_ready
            and ledger_context.policy.track_shares.track_shares_bps is not None
            else None
        ),
        continual_retest_cohort_size=continual_settings.retest_cohort_size,
        unpaid_fractions=served_fractions or None,
        clean_board_fractions=computed_fractions,
        requesting_validator_hotkey=requesting_validator_hotkey,
        context=ledger_context,
        confirmation_seed_anchors=confirmation_seed_anchors,
        crown_mode=crown_mode,
        owner_roots={
            r.agent_id: r.emission_owner_root for r in (*rows, *withheld_rows)
        },
        popi_weight_envelope=popi_envelope,
        withheld_entries=withheld_entries,
        reward_eligibility_records=(
            eligibility.records if eligibility_policy.evaluating else None
        ),
        reward_eligibility_enforcement=(
            eligibility_policy.settings.enforcement
            if eligibility_policy.evaluating
            else None
        ),
        fleet_readiness={
            "continual_mean": ledger_context.continual_fleet_ready,
            "tie_weighting": ledger_context.tie_weighting_fleet_ready,
            "bounded_factor": ledger_context.factor_fleet_ready,
            "unbounded_factor": ledger_context.unbounded_factor_fleet_ready,
            "dethrone_band_clamp": ledger_context.dethrone_band_clamp_fleet_ready,
            "statistical_band_cap": ledger_context.statistical_band_cap_fleet_ready,
            "crown_gate": ledger_context.crown_gate_fleet_ready,
            "crown_duel": ledger_context.crown_duel_fleet_ready,
            "crown_incumbent": ledger_context.crown_incumbent_fleet_ready,
            "reward_eligibility": ledger_context.reward_eligibility_fleet_ready,
            "rank_shares": ledger_context.rank_shares_fleet_ready,
            "track_shares": ledger_context.track_shares_fleet_ready,
            "clean_board": ledger_context.clean_board_fleet_ready,
        },
    )


async def _gamma_runtime_or_503(session: AsyncSession, app_state: Any):
    from ditto.api_server.treasury_runtime import treasury_runtime

    try:
        return await treasury_runtime(session, app_state.config)
    except (SQLAlchemyError, ValueError):
        raise HTTPException(503, "Gamma control verification unavailable") from None


async def _serve_epoch_pin(
    request: Request,
    session: AsyncSession,
    validator_hotkey: str,
    *,
    context: _LedgerContext,
    now: datetime,
) -> LedgerResponse | None:
    """Serve the current epoch's pin, or the previous one flagged stale.

    Returns ``None`` only when pinning is switched off or no pin has ever been
    taken (bootstrap), in which case the caller falls through to the live
    time-based read. Within one epoch every validator receives the same answer:
    the pin, or the same stale predecessor. Live and pinned are never mixed.
    """
    if context.policy.continual_retest.ledger_pin_mode != "epoch":
        runtime = await _gamma_runtime_or_503(session, request.app.state)
        if runtime.treasury_weight_enforcement:
            raise HTTPException(
                status_code=503, detail="treasury requires epoch pinning"
            )
        return None
    runtime = await _gamma_runtime_or_503(session, request.app.state)
    materializer = getattr(request.app.state, "ledger_pin_materializer", None)
    session_maker = getattr(request.app.state, "session_maker", None)
    if materializer is None or session_maker is None:
        if runtime.treasury_weight_enforcement:
            raise HTTPException(
                status_code=503, detail="treasury epoch pin unavailable"
            )
        return None
    # Imported here: ledger_pin imports this module's materializer.
    from ditto.api_server.ledger_pin import response_from_pin

    if session.in_transaction():
        await session.rollback()
    pin = await materializer.ensure(request.app.state, session_maker, now=now)
    runtime = await _gamma_runtime_or_503(session, request.app.state)
    from ditto.api_server.treasury_runtime import runtime_requires_enforcing_pin

    if runtime_requires_enforcing_pin(runtime) and (
        pin is None
        or not isinstance(
            response_from_pin(pin, stale=False, now=now).treasury_pin,
            EnforcingTreasuryPin,
        )
    ):
        raise HTTPException(
            status_code=503, detail="enforcing treasury epoch unavailable"
        )
    if pin is not None:
        logger.info(
            "validator=%s read pinned scoring ledger: epoch %d, %d miner(s)",
            validator_hotkey,
            pin.epoch_index,
            len(pin.entries),
        )
        return response_from_pin(pin, stale=False, now=now)
    netuid = request.app.state.config.chain.netuid
    previous = await materializer.latest(session_maker, netuid=netuid)
    if previous is None:
        return None
    logger.warning(
        "validator=%s: current epoch pin unavailable; serving pin for epoch %d "
        "flagged stale",
        validator_hotkey,
        previous.epoch_index,
    )
    return response_from_pin(previous, stale=True, now=now)


async def _require_statistical_cap_requester(
    session: AsyncSession,
    validator_hotkey: str,
    ledger: LedgerResponse,
    *,
    now: datetime,
    app_state: Any = None,
) -> LedgerResponse:
    """Refuse a v28 rejoiner while a pinned v29 fold remains active."""
    if app_state is not None:
        from ditto.api_server.treasury_runtime import runtime_requires_enforcing_pin

        runtime = await _gamma_runtime_or_503(session, app_state)
        if runtime_requires_enforcing_pin(runtime) and not isinstance(
            ledger.treasury_pin, EnforcingTreasuryPin
        ):
            raise HTTPException(
                status_code=503, detail="Gamma requires a verified enforcing epoch"
            )
    if isinstance(ledger.treasury_pin, EnforcingTreasuryPin):
        from ditto.api_server.treasury_weights import require_enforcing_requester

        if ledger.stale:
            raise HTTPException(
                status_code=503, detail="enforcing treasury ledger is stale"
            )
        try:
            await require_enforcing_requester(
                session,
                ledger.treasury_pin,
                validator_hotkey,
                app_state=app_state,
            )
        except ChainTreasuryActivationReadError as error:
            kind = treasury_read_failure_kind(error.read_error)
            if kind in ("timeout", "connection"):
                raise HTTPException(
                    status_code=503,
                    detail="treasury chain read unavailable",
                    headers={"Retry-After": "5"},
                ) from error
            if kind == "invalid_evidence":
                raise HTTPException(
                    status_code=428, detail="treasury chain evidence invalid"
                ) from error
            raise
        except ValueError as error:
            raise HTTPException(
                status_code=428, detail="treasury weight-setting fleet not ready"
            ) from error
    capped = ledger.statistical_band_mode == "capped"
    # A pinned curve must only reach validators that fold it: a sub-31
    # rejoiner would ignore the field and fold the frozen curve, and dropping
    # the curve on replay would mix curves inside the v31 fleet mid-epoch.
    curved = ledger.rank_shares is not None
    # Likewise a served track split: a sub-33 rejoiner folds the generator in
    # shadow and would burn its share instead of paying generators or memory.
    split = bool(ledger.track_shares_bps)
    # And the crown gate: a sub-34 rejoiner walks the crown ungated.
    gated = ledger.crown_gate is not None
    # And the title duel: a sub-35 rejoiner folds one season's capped z-test.
    dueled = (
        ledger.crown_gate is not None
        and ledger.crown_gate.duel_window_pairs is not None
    )
    # And the clean-board burn: a sub-36 rejoiner pays every slot in full.
    unpaid = bool(ledger.unpaid_fractions)
    if not capped and not curved and not split and not gated and not unpaid:
        return ledger
    heartbeat = await session.get(ValidatorHeartbeat, validator_hotkey)
    seen_at = heartbeat.seen_at if heartbeat is not None else None
    if seen_at is not None and seen_at.tzinfo is None:
        seen_at = seen_at.replace(tzinfo=UTC)
    live = (
        heartbeat is not None
        and seen_at is not None
        and seen_at >= now - VALIDATOR_STALE_WINDOW
    )
    protocol = heartbeat.protocol_version if live and heartbeat is not None else -1
    if capped and protocol < _STATISTICAL_BAND_CAP_PROTOCOL:
        raise HTTPException(
            status_code=428,
            detail="validator protocol 29 is required for the pinned statistical band",
        )
    if curved and protocol < _RANK_SHARES_PROTOCOL:
        raise HTTPException(
            status_code=428,
            detail="validator protocol 31 is required for the pinned payout curve",
        )
    if split and protocol < _TRACK_SHARES_PROTOCOL:
        raise HTTPException(
            status_code=428,
            detail="validator protocol 33 is required for the pinned track split",
        )
    if gated and protocol < _CROWN_GATE_PROTOCOL:
        raise HTTPException(
            status_code=428,
            detail="validator protocol 34 is required for the pinned crown gate",
        )
    if dueled and protocol < _CROWN_DUEL_PROTOCOL:
        raise HTTPException(
            status_code=428,
            detail="validator protocol 35 is required for the pinned title duel",
        )
    if unpaid and protocol < _CLEAN_BOARD_PROTOCOL:
        raise HTTPException(
            status_code=428,
            detail="validator protocol 36 is required for the pinned clean-board burn",
        )
    return ledger


@router.get(
    "/scores",
    response_model=LedgerResponse,
    responses={
        401: {"description": "Missing/invalid validator auth."},
        503: {"description": "Chain unavailable, or no fresh/recent ledger to serve."},
    },
)
@track_request_outcomes(
    "scoring_ledger", unauthenticated=(ValidatorAuthError,), classify=ledger_outcome
)
async def scores(
    request: Request,
    response: Response,
    chain: ChainDep,
    session: SessionDep,
    x_validator_hotkey: Annotated[str | None, Header()] = None,
    x_validator_ledger_nonce: Annotated[UUID | None, Header()] = None,
    x_validator_ledger_requested_at: Annotated[datetime | None, Header()] = None,
    x_validator_ledger_signature: Annotated[str | None, Header()] = None,
) -> LedgerResponse:
    """Return the best eligible score per payment-time coldkey.

    Different names and hotkeys owned by one coldkey compete for one position;
    the highest eligible canonical score wins and its hotkey is returned.

    Serve-last-known: on a transient DB failure the last successfully-read ledger
    is served (flagged ``stale`` with its ``age_seconds``) rather than erroring,
    since zeroing every miner on a blip is the worse failure. Past
    :data:`_MAX_STALE_SECONDS` the cache is refused with 503 so a consumer never
    silently folds a dangerously old pool.
    """
    response.headers["Cache-Control"] = "no-store"
    if (
        x_validator_hotkey is None
        or not re.fullmatch(_SS58_PATTERN, x_validator_hotkey)
        or x_validator_ledger_nonce is None
        or x_validator_ledger_requested_at is None
        or x_validator_ledger_signature is None
        or x_validator_ledger_requested_at.tzinfo is None
    ):
        raise ValidatorAuthError("ledger request proof is missing or malformed")
    signed = _ledger_signing_message(
        x_validator_hotkey,
        x_validator_ledger_nonce,
        x_validator_ledger_requested_at,
    )
    if not _verify_signature(x_validator_hotkey, signed, x_validator_ledger_signature):
        raise ValidatorAuthError("ledger request signature did not verify")
    auth_now = datetime.now(UTC)
    if (
        abs(auth_now - x_validator_ledger_requested_at.astimezone(UTC))
        > _LEDGER_REQUEST_MAX_AGE
    ):
        raise HTTPException(status_code=409, detail="ledger request timestamp is stale")
    await _assert_validator_permitted(
        chain,
        request.app.state.config.chain.netuid,
        x_validator_hotkey,
        network=request.app.state.config.chain.subtensor_network,
    )
    async with session.begin():
        try:
            await consume_validator_nonce(
                session,
                nonce=x_validator_ledger_nonce,
                validator_hotkey=x_validator_hotkey,
                now=auth_now,
                expires_at=nonce_expires_at(
                    now=auth_now,
                    requested_at=x_validator_ledger_requested_at,
                    max_age=_LEDGER_REQUEST_MAX_AGE,
                ),
            )
        except ValidatorRequestReplayError as exc:
            raise HTTPException(
                status_code=409, detail="ledger request nonce has already been used"
            ) from exc
        except SQLAlchemyError as exc:
            # Never serve cached ledger data when replay protection cannot record
            # this proof. Failing closed preserves one-time nonce semantics.
            raise HTTPException(
                status_code=503,
                detail="scoring ledger authorization temporarily unavailable",
            ) from exc
    # Cross-process control must remain readable before cached-ledger fallback.
    request.state.treasury_runtime = await _gamma_runtime_or_503(
        session, request.app.state
    )
    try:
        ledger_context = await resolve_ledger_context(
            request.app.state, session, now=auth_now
        )
    except SQLAlchemyError as exc:
        return _serve_last_known(request, x_validator_hotkey, exc)
    pinned = await _serve_epoch_pin(
        request, session, x_validator_hotkey, context=ledger_context, now=auth_now
    )
    if pinned is not None:
        return await _require_statistical_cap_requester(
            session,
            x_validator_hotkey,
            pinned,
            now=auth_now,
            app_state=request.app.state,
        )
    joined_snapshot, materialization = await _join_ledger_materialization(
        request, x_validator_hotkey, context=ledger_context
    )
    if joined_snapshot is not None:
        logger.info(
            "validator=%s reused fresh scoring ledger: %d miner(s)",
            x_validator_hotkey,
            len(joined_snapshot.entries),
        )
        return await _require_statistical_cap_requester(
            session,
            x_validator_hotkey,
            _fresh_response_from_snapshot(joined_snapshot),
            now=auth_now,
            app_state=request.app.state,
        )
    assert materialization is not None
    try:
        snapshot = await materialize_ledger_snapshot(
            request.app.state,
            session,
            context=ledger_context,
            now=auth_now,
            requesting_validator_hotkey=x_validator_hotkey,
        )
    except EfficiencyFactorRequesterNotReady as exc:
        _finish_ledger_materialization(request, materialization)
        raise HTTPException(status_code=428, detail=str(exc)) from exc
    except SQLAlchemyError as e:
        _finish_ledger_materialization(request, materialization)
        return _serve_last_known(request, x_validator_hotkey, e)
    _store_snapshot(request, snapshot)
    logger.info(
        "validator=%s read scoring ledger: %d miner(s)",
        x_validator_hotkey,
        len(snapshot.entries),
    )
    ledger_response = _fresh_response_from_snapshot(snapshot)
    _finish_ledger_materialization(request, materialization)
    return await _require_statistical_cap_requester(
        session,
        x_validator_hotkey,
        ledger_response,
        now=auth_now,
        app_state=request.app.state,
    )


async def _authorize_ledger_request(
    request: Request,
    chain: ChainDep,
    session: SessionDep,
    *,
    x_validator_hotkey: str | None,
    x_validator_ledger_nonce: UUID | None,
    x_validator_ledger_requested_at: datetime | None,
    x_validator_ledger_signature: str | None,
) -> datetime:
    """Verify one validator ledger-read proof and burn its nonce.

    Factored out of :func:`scores` so a second ledger read (the shadow router
    ledger) is guarded by the identical proof-of-possession: SS58 shape,
    sr25519 signature over the canonical ``validator-ledger:v1`` string, a
    bounded request-age window, an on-chain validator permit, and one-time nonce
    consumption. Returns the verified ``now`` used for the freshness window and
    the nonce expiry. Raises the same errors :func:`scores` does; every failure
    path rejects rather than admitting the caller.
    """
    if (
        x_validator_hotkey is None
        or not re.fullmatch(_SS58_PATTERN, x_validator_hotkey)
        or x_validator_ledger_nonce is None
        or x_validator_ledger_requested_at is None
        or x_validator_ledger_signature is None
        or x_validator_ledger_requested_at.tzinfo is None
    ):
        raise ValidatorAuthError("ledger request proof is missing or malformed")
    signed = _ledger_signing_message(
        x_validator_hotkey,
        x_validator_ledger_nonce,
        x_validator_ledger_requested_at,
    )
    if not _verify_signature(x_validator_hotkey, signed, x_validator_ledger_signature):
        raise ValidatorAuthError("ledger request signature did not verify")
    auth_now = datetime.now(UTC)
    if (
        abs(auth_now - x_validator_ledger_requested_at.astimezone(UTC))
        > _LEDGER_REQUEST_MAX_AGE
    ):
        raise HTTPException(status_code=409, detail="ledger request timestamp is stale")
    await _assert_validator_permitted(
        chain,
        request.app.state.config.chain.netuid,
        x_validator_hotkey,
        network=request.app.state.config.chain.subtensor_network,
    )
    async with session.begin():
        try:
            await consume_validator_nonce(
                session,
                nonce=x_validator_ledger_nonce,
                validator_hotkey=x_validator_hotkey,
                now=auth_now,
                expires_at=nonce_expires_at(
                    now=auth_now,
                    requested_at=x_validator_ledger_requested_at,
                    max_age=_LEDGER_REQUEST_MAX_AGE,
                ),
            )
        except ValidatorRequestReplayError as exc:
            raise HTTPException(
                status_code=409, detail="ledger request nonce has already been used"
            ) from exc
        except SQLAlchemyError as exc:
            raise HTTPException(
                status_code=503,
                detail="scoring ledger authorization temporarily unavailable",
            ) from exc
    return auth_now


@router.get(
    "/generator-ledger",
    response_model=GeneratorLedgerResponse,
    responses={
        401: {"description": "Missing/invalid validator auth."},
        409: {"description": "Stale or replayed ledger request proof."},
        503: {"description": "Chain unavailable, or nonce store unavailable."},
    },
)
async def generator_ledger(
    request: Request,
    response: Response,
    chain: ChainDep,
    session: SessionDep,
    x_validator_hotkey: Annotated[str | None, Header()] = None,
    x_validator_ledger_nonce: Annotated[UUID | None, Header()] = None,
    x_validator_ledger_requested_at: Annotated[datetime | None, Header()] = None,
    x_validator_ledger_signature: Annotated[str | None, Header()] = None,
) -> GeneratorLedgerResponse:
    """The shadow generator-track ledger, behind the memory ledger's proof.

    Platform is the generator competition's system of record, so unlike the
    router relay this is a direct read: each hotkey's latest run scored within
    the freshness window. Every entry is ``weight_eligible=False`` and the
    validator registers the track in ``SHADOW``, so a served ledger contributes
    zero emission. ``mode=off`` serves an empty ledger.
    """
    response.headers["Cache-Control"] = "no-store"
    await _authorize_ledger_request(
        request,
        chain,
        session,
        x_validator_hotkey=x_validator_hotkey,
        x_validator_ledger_nonce=x_validator_ledger_nonce,
        x_validator_ledger_requested_at=x_validator_ledger_requested_at,
        x_validator_ledger_signature=x_validator_ledger_signature,
    )
    resolved = await load_generator_settings(session)
    return await build_generator_ledger(
        session, resolved=resolved, now=datetime.now(UTC)
    )


@router.get(
    "/model-context-ledger",
    response_model=ModelContextLedgerResponse,
    responses={
        401: {"description": "Missing/invalid validator auth."},
        409: {"description": "Stale or replayed ledger request proof."},
        503: {"description": "Chain unavailable, or nonce store unavailable."},
    },
)
async def model_context_ledger(
    request: Request,
    response: Response,
    chain: ChainDep,
    session: SessionDep,
    x_validator_hotkey: Annotated[str | None, Header()] = None,
    x_validator_ledger_nonce: Annotated[UUID | None, Header()] = None,
    x_validator_ledger_requested_at: Annotated[datetime | None, Header()] = None,
    x_validator_ledger_signature: Annotated[str | None, Header()] = None,
) -> ModelContextLedgerResponse:
    """The model_context (CPM) ledger, behind the memory ledger's proof.

    Platform is the competition's system of record, so this is a direct read
    of the open season: each active submission's latest scored run, with
    ``eligible`` when it clears its base's floor plus ``floor_margin``
    (contract section 4.5), ranked by score then commitment block. The track
    is not payable, so validators fold it in shadow; ``mode=off`` or no open
    season serves an empty ledger.
    """
    response.headers["Cache-Control"] = "no-store"
    await _authorize_ledger_request(
        request,
        chain,
        session,
        x_validator_hotkey=x_validator_hotkey,
        x_validator_ledger_nonce=x_validator_ledger_nonce,
        x_validator_ledger_requested_at=x_validator_ledger_requested_at,
        x_validator_ledger_signature=x_validator_ledger_signature,
    )
    resolved = await load_model_context_settings(session)
    return await build_model_context_ledger(
        session, resolved=resolved, now=datetime.now(UTC)
    )


@router.get(
    "/model-training-ledger",
    response_model=ModelTrainingLedgerResponse,
    responses={
        401: {"description": "Missing/invalid validator auth."},
        409: {"description": "Stale or replayed ledger request proof."},
        503: {"description": "Chain unavailable, or nonce store unavailable."},
    },
)
async def model_training_ledger(
    request: Request,
    response: Response,
    chain: ChainDep,
    session: SessionDep,
    x_validator_hotkey: Annotated[str | None, Header()] = None,
    x_validator_ledger_nonce: Annotated[UUID | None, Header()] = None,
    x_validator_ledger_requested_at: Annotated[datetime | None, Header()] = None,
    x_validator_ledger_signature: Annotated[str | None, Header()] = None,
) -> ModelTrainingLedgerResponse:
    """The model_training (Data + Methodology + Weights) shadow ledger."""
    response.headers["Cache-Control"] = "no-store"
    await _authorize_ledger_request(
        request,
        chain,
        session,
        x_validator_hotkey=x_validator_hotkey,
        x_validator_ledger_nonce=x_validator_ledger_nonce,
        x_validator_ledger_requested_at=x_validator_ledger_requested_at,
        x_validator_ledger_signature=x_validator_ledger_signature,
    )
    resolved = await load_model_training_settings(session)
    return await build_model_training_ledger(
        session, resolved=resolved, now=datetime.now(UTC)
    )


@router.get(
    "/router-ledger",
    response_model=RouterLedgerResponse,
    responses={
        401: {"description": "Missing/invalid validator auth."},
        409: {"description": "Stale or replayed ledger request proof."},
        503: {"description": "Chain unavailable, or nonce store unavailable."},
    },
)
async def router_ledger(
    request: Request,
    response: Response,
    chain: ChainDep,
    session: SessionDep,
    x_validator_hotkey: Annotated[str | None, Header()] = None,
    x_validator_ledger_nonce: Annotated[UUID | None, Header()] = None,
    x_validator_ledger_requested_at: Annotated[datetime | None, Header()] = None,
    x_validator_ledger_signature: Annotated[str | None, Header()] = None,
) -> RouterLedgerResponse:
    """Relay the shadow router-track ledger the offloaded scorer publishes.

    The router eval never runs on a validator: one trusted ``dittobench-api``
    scorer drives the coding harnesses against each miner's router, scores it,
    and publishes a ledger; this endpoint relays that published ledger to any
    permitted validator behind the same signed proof-of-possession as
    :func:`scores`. The validator only reads and folds it, so no provider secret
    or harness container ever touches a validator.

    Shadow-only: every relayed entry stays ``weight_eligible=False`` with folded
    ``combined_score=0`` (the real measurement rides ``shadow_composite``), so a
    served ledger contributes zero emission — identical to the empty default.

    Fail-closed to empty: when no scorer feed is configured, or a live read
    fails with no fresh last-known snapshot, an **empty** ledger is served
    (``count=0``), which folds to zero router emission. The validator's
    :class:`PlatformRouterLedgerSource` also degrades any error here to empty, so
    the two layers agree: a router-track problem can never distort the memory
    fold or the on-chain weight vector.
    """
    response.headers["Cache-Control"] = "no-store"
    await _authorize_ledger_request(
        request,
        chain,
        session,
        x_validator_hotkey=x_validator_hotkey,
        x_validator_ledger_nonce=x_validator_ledger_nonce,
        x_validator_ledger_requested_at=x_validator_ledger_requested_at,
        x_validator_ledger_signature=x_validator_ledger_signature,
    )
    reader = getattr(request.app.state, "router_ledger_reader", None)
    if reader is None:
        # No scorer feed wired: the shadow default is an empty ledger, which
        # folds to zero router emission — byte-identical to folding no router
        # track at all.
        return RouterLedgerResponse()
    try:
        ledger = await reader.read()
    except Exception:
        # A router-track read failure must never fail the validator's fold. Serve
        # empty (zero emission) and let the operator see it in the reader's own
        # logs; no secret or scorer detail is echoed onto the wire.
        logger.warning("router ledger read failed; serving empty ledger", exc_info=True)
        return RouterLedgerResponse()
    return _clamp_router_ledger_to_shadow(ledger)


def _clamp_router_ledger_to_shadow(
    ledger: RouterLedgerResponse,
) -> RouterLedgerResponse:
    """Defensively force every relayed entry back to the shadow invariant.

    The scorer is trusted, but the relay is the last place before a validator
    folds these numbers, so it never vouches for a weight-bearing router entry:
    ``weight_eligible`` is cleared and the folded ``combined_score`` zeroed on
    every entry regardless of what the feed returned. The real measured number
    rides ``shadow_composite`` untouched, so the dashboard still shows it while
    the fold stays zero-emission.
    """
    if not ledger.entries:
        return ledger
    clamped = [
        entry.model_copy(update={"weight_eligible": False, "combined_score": 0.0})
        for entry in ledger.entries
    ]
    return ledger.model_copy(update={"entries": clamped})


def _serve_last_known(
    request: Request, validator_hotkey: str, error: Exception
) -> LedgerResponse:
    """Serve the cached ledger on a DB failure, or 503 if there is none / too old."""
    snapshot = _cached_snapshot(request)
    config = getattr(request.app.state, "config", None)
    control = getattr(getattr(request, "state", None), "treasury_runtime", None)
    if (
        getattr(control, "revision", 0)
        or getattr(config, "treasury_weight_enforcement", False)
        or (
            snapshot is not None
            and isinstance(snapshot.treasury_pin, EnforcingTreasuryPin)
        )
    ):
        raise HTTPException(
            status_code=503, detail="treasury ledger verification unavailable"
        ) from error
    if (
        snapshot is not None
        and getattr(snapshot, "statistical_band_mode", None) == "capped"
    ):
        raise HTTPException(
            status_code=503,
            detail="scoring ledger unavailable; cannot verify protocol-29 requester",
        ) from error
    if snapshot is not None and getattr(snapshot, "crown_gate", None) is not None:
        raise HTTPException(
            status_code=503,
            detail="scoring ledger unavailable; cannot verify protocol-34 requester",
        ) from error
    if snapshot is not None and getattr(snapshot, "rank_shares", None) is not None:
        raise HTTPException(
            status_code=503,
            detail="scoring ledger unavailable; cannot verify protocol-31 requester",
        ) from error
    if snapshot is not None and getattr(snapshot, "track_shares_bps", None):
        raise HTTPException(
            status_code=503,
            detail="scoring ledger unavailable; cannot verify protocol-33 requester",
        ) from error
    if snapshot is not None and getattr(snapshot, "unpaid_fractions", None):
        raise HTTPException(
            status_code=503,
            detail="scoring ledger unavailable; cannot verify protocol-36 requester",
        ) from error
    if snapshot is None:
        logger.warning(
            "validator=%s ledger read failed and no cached snapshot to serve: %s",
            validator_hotkey,
            error,
        )
        raise HTTPException(
            status_code=503, detail="scoring ledger temporarily unavailable"
        ) from error
    age = int((datetime.now(UTC) - snapshot.generated_at).total_seconds())
    if age > _MAX_STALE_SECONDS:
        logger.warning(
            "validator=%s ledger read failed; cached snapshot is %ds old "
            "(> %ds max), refusing to serve stale: %s",
            validator_hotkey,
            age,
            _MAX_STALE_SECONDS,
            error,
        )
        raise HTTPException(
            status_code=503,
            detail=f"scoring ledger unavailable; last snapshot {age}s old exceeds "
            f"the {_MAX_STALE_SECONDS}s staleness limit",
        ) from error
    logger.warning(
        "validator=%s ledger read failed; serving last-known-good (%ds old, "
        "%d miner(s)): %s",
        validator_hotkey,
        age,
        len(snapshot.entries),
        error,
    )
    # Capability truth lives in the same database that just failed.  Strip the
    # additive markers rather than replaying an active snapshot into a fleet
    # that may have regressed to a legacy protocol while the database was
    # unavailable.  Preserve the established v1/v2 bonus behavior; only the new
    # protocol-19 factor and its projection fail closed here.
    entries = []
    for entry in snapshot.entries:
        had_factor = entry.efficiency_factor is not None
        entries.append(
            entry.model_copy(
                update={
                    "continual_aggregate_method": None,
                    "confirmation_composites": None,
                    "confirmation_seeds": None,
                    "confirmation_history": None,
                    "duel_history": None,
                    "efficiency_factor": None,
                    "effective_composite": (
                        None if had_factor else entry.effective_composite
                    ),
                }
            )
        )
    return LedgerResponse(
        entries=entries,
        # Replayed from the same last-known-good snapshot as the rows. Never
        # infer rollout authority from the highest row while the DB is down.
        active_bench_version=snapshot.active_bench_version,
        v9_confirmation_mode=snapshot.v9_confirmation_mode,
        # Replayed, not re-resolved. The snapshot's entries were already
        # filtered under this posture; serving them while claiming the gate is
        # off would misreport a pool that IS gated.
        reward_eligibility_mode=snapshot.reward_eligibility_mode,
        tie_weighting_mode=snapshot.tie_weighting_mode,
        dethrone_band_mode=snapshot.dethrone_band_mode,
        statistical_band_mode=snapshot.statistical_band_mode,
        crown_gate=None,
        rank_shares=(
            list(snapshot.rank_shares) if snapshot.rank_shares is not None else None
        ),
        count=len(entries),
        generated_at=snapshot.generated_at,
        stale=True,
        age_seconds=max(0, age),
        # Replayed, not re-resolved: see _LedgerSnapshot.burn_share.
        burn_share=snapshot.burn_share,
        track_shares_bps=dict(snapshot.track_shares_bps or {}),
        # Chain facts pinned once per reign; replaying them cannot go stale.
        confirmation_seed_anchors=list(snapshot.confirmation_seed_anchors),
        popi_weight_envelope=snapshot.popi_weight_envelope,
    )
