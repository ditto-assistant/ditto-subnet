"""KOTH + ATH-gate weight function: map the score ledger to a weight vector.

The incentive mechanism (``docs/VALIDATOR.md``): the reigning
all-time-high holder is the **champion** and takes ~all emissions; a challenger
only dethrones it by clearing a versioned **composite-point indifference band**;
ties and sub-margin gains keep the incumbent, so **first-to-submit wins** and a
downloaded copy — which at best ties — never earns. A small **participation
tail** (35% distributed by rank over the next four miners) keeps the subnet
populated without reopening the copy hole.

This is a *deterministic* fold over the platform's
best-score-per-payment-coldkey ledger
(``GET /scoring/scores``): every validator runs this identical function on the
identical pool, so Yuma consensus converges and clips any deviator. It must stay
pure — no I/O, no clock, no rounding (compare the raw reported doubles) — or two
validators could disagree. It lives here so the mechanism is a one-function
change, mirroring the platform's ledger read.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from ditto.validator.config import (
    BASIS_POINT_SCALE,
    KOTH_BAND_DECAY_MIN_BENCH_VERSION,
    KOTH_BAND_DECAY_RATE,
    KOTH_BAND_DECAY_START_COMPOSITE,
    KOTH_CEILING_HEADROOM_SHARE,
    KOTH_STATISTICAL_BAND_CAP_MULTIPLE,
    TOP5_MAX_CONFIRMATION_SEEDS,
    TOP5_MIN_CONFIRMATION_SEEDS,
)
from ditto.validator.crn import confirmation_seeds, crn_block_binding_active
from ditto_screening_protocol.bench_v9 import CONFIRMATION_BENCH_VERSIONS
from ditto_screening_protocol.dueling import (
    DuelingReport,
    is_dueling_bench_version,
)
from ditto_screening_protocol.title_duel import (
    DuelStatistic,
    collapse_records,
    duel_pairs,
    duel_required_lead,
    duel_statistic,
    season_seed_key,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ditto.api_models.generator_ledger import GeneratorLedgerEntry
    from ditto.api_models.model_context_ledger import ModelContextLedgerEntry
    from ditto.api_models.model_training_ledger import ModelTrainingLedgerEntry
    from ditto.api_models.router_ledger import RouterLedgerEntry
    from ditto.api_models.validator import LedgerEntry, LedgerResponse

# ``bench_version`` is retained for telemetry and re-score scheduling. The
# platform is the authority that selects exactly one score per agent: desired
# version at quorum, otherwise the active-version fallback. The resulting ledger
# may intentionally mix versions during a gradual rollout and every validator
# must fold that full, identical pool. Entries from older platform releases that
# omit the field remain a safe baseline for compatibility.
DEFAULT_BENCH_VERSION = 1

# A run must administer the *full* benchmark to earn emissions. The dittobench-api
# run-size profiles are small = 12 cases (6 tool + 6 memory), medium ~= 42, full =
# 60 tool + 50 memory + 4 isolation ~= 114 (dittobench-api internal/gen/gen.go). A
# smaller profile omits the hard anti-overfit memory categories entirely and its
# tiny memory suite is trivially aced, so its composite is neither comparable nor
# discriminative — folding it into weights would pay emissions for a smoke run. So
# entries below this floor are dropped from the fold (they may still appear on the
# leaderboard, marked provisional). Keep in sync with the platform's
# MIN_ELIGIBLE_CASES (ditto-platform ditto/db/queries/scores.py).
MIN_ELIGIBLE_CASES = 100

# Key under which :func:`compute_weights` reports every share it folded to a
# provisional incumbent (protocol 28). Not an SS58 address, so it can never
# collide with a miner, and :func:`split_unpaid_share` strips it before the
# vector meets :func:`apply_miner_emission_cap`.
UNPAID_SHARE_KEY = "<unpaid>"


@dataclass(frozen=True)
class CrownGate:
    """Protocol-34 crown rules served as ``LedgerResponse.crown_gate``.

    ``min_shared_seeds``: a challenger takes the crown only on the paired
    shared-seed statistic, and only once it holds at least this many
    confirmation seeds in common with the reigning champion. An unpaired or
    shallow comparison can never move the crown.

    ``standing_rank``: only an entry inside the top ``standing_rank`` of the
    fold's ranking (quality-first, the board's official order) may hold or
    take the crown. A champion that falls below it is replaced by the
    highest-ranked standing entry with ``min_shared_seeds`` shared seeds
    against it, or by the rank-1 entry when none qualifies.

    ``None`` everywhere this is accepted is the exact pre-34 fold.

    ``duel_window`` (protocol 35, ``docs/title-duels.md``) replaces, for two
    bench >= 16 rows, the single-season paired test with the sequential title
    duel: the newest ``duel_window`` pair-masked ``(season, seed)`` pairs of
    ``LedgerEntry.duel_history`` across dueling seasons, dethroning only past
    the frozen boundary (:mod:`ditto_screening_protocol.title_duel`).
    ``min_shared_seeds`` then counts those pairs. ``None`` is the protocol-34
    gate unchanged.
    """

    min_shared_seeds: int
    standing_rank: int
    duel_window: int | None = None


def resolve_miner_emission_share(
    ledger: LedgerResponse, *, default_share: float
) -> float:
    """The miner share this epoch: ``1 - burn_share`` from the platform ledger.

    The burn used to be the frozen ``MINER_EMISSION_SHARE`` constant, so moving
    it meant shipping a validator release and waiting for the fleet to take it.
    The platform now owns it and serves it on the same ledger read that already
    decides who is eligible at all — which is the argument for trusting it: a
    platform that wanted to stop emissions could already do it by serving an
    empty ledger (``apply_miner_emission_cap`` routes 100% to burn on an empty
    pool). A burn share is that same authority expressed continuously, not new
    authority.

    What this function refuses to do is fold a value that is not a share. A
    missing field, a NaN, or anything outside ``[0, 1]`` falls back to
    ``default_share`` — the compiled-in constant — so a malformed or truncated
    ledger degrades to the shipped behaviour rather than to an arbitrary split.
    Older platforms omit the field entirely, and pydantic defaults it to ``0.0``
    (no burn), which is exactly what the deployed constant already does; a
    validator running against one folds byte-identically to before.

    Note the field is *not* a schedule: the platform resolves it, so every
    validator polling the ledger reads the same number and the fleet never has
    to agree about clocks. It is still not instantaneous — a validator that
    submitted just before a change keeps its vector until its next epoch.
    """
    burn_share = getattr(ledger, "burn_share", None)
    if not isinstance(burn_share, (int, float)) or isinstance(burn_share, bool):
        return default_share
    burn_share = float(burn_share)
    if not math.isfinite(burn_share) or not 0.0 <= burn_share <= 1.0:
        return default_share
    return 1.0 - burn_share


def apply_miner_emission_cap(
    weights: dict[str, float], *, miner_share: float, burn_hotkey: str
) -> dict[str, float]:
    """Reserve ``1 - miner_share`` for Subtensor's subnet-owner burn path.

    Pylon normalizes every submitted vector, so merely scaling miner weights to
    sum to ``miner_share`` would still pay miners 100%. A residual share must
    therefore be routed to the subnet owner's registered hotkey: Subtensor
    withholds and burns miner incentive sent to an owner-associated hotkey. The
    eligible miner vector is normalized before receiving its share so a lone
    champion receives exactly ``miner_share`` rather than its raw KOTH share.

    At the deployed ``miner_share`` of ``1.0`` there is no residual and the burn
    hotkey does not appear in the vector at all — miners take the full emission.

    With no positive eligible miner weights, route the whole vector to burn
    (the safe idle vector, at any ``miner_share``). The burn hotkey is excluded
    from the miner pool defensively.
    """
    if not 0.0 <= miner_share <= 1.0:
        raise ValueError(f"miner_share must be in [0, 1], got {miner_share}")

    miners = {
        hotkey: weight
        for hotkey, weight in weights.items()
        if hotkey != burn_hotkey and weight > 0.0
    }
    total = sum(miners.values())
    if (total <= 0.0 or miner_share < 1.0) and not burn_hotkey:
        raise ValueError("burn_hotkey must be non-empty")
    if total <= 0.0:
        return {burn_hotkey: 1.0}

    capped = {
        hotkey: (weight / total) * miner_share for hotkey, weight in miners.items()
    }
    burn_share = 1.0 - miner_share
    if burn_share > 0.0:
        capped[burn_hotkey] = burn_share
    return capped


def owner_burn_destination_required(
    weights: Mapping[str, float],
    *,
    miner_share: float,
    paid_miner_fraction: float = 1.0,
    service_bps: int = 0,
) -> bool:
    """Whether the submitted vector will contain the subnet-owner burn hotkey.

    ``miner_share`` is the non-burn fraction (``1 - burn_share``).
    ``paid_miner_fraction`` is how much of that fraction is actually paid:
    track allocation times the provisional incumbent's paid fraction.
    ``service_bps`` is zero outside an enforcing treasury fold. A value this
    function cannot interpret requires the destination, so the caller resolves
    the owner hotkey instead of submitting a vector that drops a residual.
    """
    if (
        isinstance(miner_share, bool)
        or isinstance(paid_miner_fraction, bool)
        or not math.isfinite(miner_share)
        or not math.isfinite(paid_miner_fraction)
        or not 0.0 <= miner_share <= 1.0
        or not 0.0 <= paid_miner_fraction <= 1.0
        or type(service_bps) is not int
        or not 0 <= service_bps <= 10000
    ):
        return True
    positive = any(
        isinstance(weight, (int, float))
        and not isinstance(weight, bool)
        and weight > 0.0
        for weight in weights.values()
    )
    service = service_bps / 10_000
    paid = (1.0 - service) * miner_share * paid_miner_fraction if positive else 0.0
    return (1.0 - service - paid) > 0.0


def resolve_track_shares(
    ledger: LedgerResponse, *, default: Mapping[str, int]
) -> dict[str, int]:
    """The per-track basis-point split this epoch, from the platform ledger.

    Mirrors :func:`resolve_miner_emission_share`: the platform *may* serve a
    ``track_shares_bps`` governance field, but this fold refuses to trust
    anything that is not a coherent ``{track_id: bps}`` map. A missing field, a
    non-``str`` id, a non-``int`` (or ``bool``) bps, a value outside
    ``[0, BASIS_POINT_SCALE]``, or an eligible sum exceeding
    ``BASIS_POINT_SCALE`` all fall back to the compiled ``default`` — so a
    malformed or truncated ledger degrades to the shipped split rather than an
    arbitrary one, and every validator folds the same integer bps with no
    rounding disagreement. v1 ships on the compiled default only (no platform
    dependency); older platforms omit the field and fold byte-identically.
    """
    raw = getattr(ledger, "track_shares_bps", None)
    if not isinstance(raw, Mapping) or not raw:
        return dict(default)
    resolved: dict[str, int] = {}
    for track_id, bps in raw.items():
        if (
            not isinstance(track_id, str)
            or not track_id
            or isinstance(bps, bool)
            or not isinstance(bps, int)
            or not 0 <= bps <= BASIS_POINT_SCALE
        ):
            return dict(default)
        resolved[track_id] = bps
    if sum(resolved.values()) > BASIS_POINT_SCALE:
        return dict(default)
    return resolved


def compute_router_weights(
    entries: Sequence[RouterLedgerEntry], *, rank_shares: Sequence[float]
) -> dict[str, float]:
    """Rank floor-clearing router miners by the scorer's ``combined_score``.

    The centralized router scorer has already gated on the correctness floor and
    folded token-dominant efficiency into ``combined_score`` (see
    :mod:`ditto.api_models.router_ledger`); this validator-side fold only ranks
    the published pool and assigns the frozen ``rank_shares`` by position, using
    the same ``first_seen`` then ``agent_id`` tie-break as the memory fold so
    every validator folds identical bytes off the identical ledger. Only entries
    the scorer marked ``weight_eligible`` with a positive ``combined_score`` earn
    anything; an empty pool folds to ``{}`` (zero router emission — exactly the
    shadow state). The returned vector is a *relative* allocation;
    :func:`blend_track_weights` normalizes it to the track's basis-point share,
    so ``rank_shares`` need only be finite and positive, not sum to one.

    This runs inside ``Track.fold`` on the consensus ``put_weights`` path, so it
    must never raise: malformed ``rank_shares`` (empty, non-finite, or ≤ 0)
    **degrade to ``{}``** (router earns nothing → its bps burn) rather than
    crashing the whole fold. A genuine misconfiguration is caught loudly at boot
    by :meth:`ditto.validator.config.ValidatorConfig.__post_init__`; this is the
    fail-closed runtime backstop.
    """
    if not rank_shares:
        return {}
    if any(not math.isfinite(share) or share <= 0.0 for share in rank_shares):
        return {}
    scored = [
        entry
        for entry in entries
        if entry.weight_eligible and entry.combined_score > 0.0
    ]
    if not scored:
        return {}
    ranked = sorted(
        scored,
        key=lambda entry: (-entry.combined_score, entry.first_seen, entry.agent_id),
    )
    distinct: list[RouterLedgerEntry] = []
    seen_hotkeys: set[str] = set()
    for entry in ranked:
        if entry.miner_hotkey in seen_hotkeys:
            continue
        seen_hotkeys.add(entry.miner_hotkey)
        distinct.append(entry)
    recipients = distinct[: len(rank_shares)]
    return {
        entry.miner_hotkey: rank_shares[index] for index, entry in enumerate(recipients)
    }


def compute_generator_weights(
    entries: Sequence[GeneratorLedgerEntry], *, rank_shares: Sequence[float]
) -> dict[str, float]:
    """Rank generator-competition miners by their latest fresh run score.

    Platform has already run each generator on secret seeds against a
    top-agent panel and folded every hotkey to its latest run scored inside the
    freshness window (see :mod:`ditto.api_models.generator_ledger`). This fold
    only ranks that pool and assigns ``rank_shares`` by position, tie-breaking
    on ``first_seen`` then ``submission_id`` so every validator folds identical bytes.
    Only entries marked ``weight_eligible`` with a positive score earn anything,
    and
    malformed ``rank_shares`` degrade to ``{}``: like the router fold, this
    runs on the consensus ``put_weights`` path and must never raise.
    """
    if not rank_shares:
        return {}
    if any(not math.isfinite(share) or share <= 0.0 for share in rank_shares):
        return {}
    scored = [
        entry
        for entry in entries
        if entry.weight_eligible and math.isfinite(entry.score) and entry.score > 0.0
    ]
    ranked = sorted(
        scored,
        key=lambda entry: (-entry.score, entry.first_seen, str(entry.submission_id)),
    )
    distinct: list[GeneratorLedgerEntry] = []
    seen_hotkeys: set[str] = set()
    for entry in ranked:
        if entry.miner_hotkey in seen_hotkeys:
            continue
        seen_hotkeys.add(entry.miner_hotkey)
        distinct.append(entry)
    return {
        entry.miner_hotkey: rank_shares[index]
        for index, entry in enumerate(distinct[: len(rank_shares)])
    }


def resolve_model_context_rank_shares(
    served: Sequence[float] | None, *, default: Sequence[float]
) -> tuple[float, ...]:
    """The model_context payout curve: the ledger's when usable, else ``default``.

    Platform's settings allow ``rank_shares`` in ``[0, 1]`` that sum to at
    most one and never increase with rank, so a served zero is a deliberate
    "this rank earns nothing". A curve the fold could not use (empty,
    non-finite, negative, or all zero) is ignored rather than raised: every
    validator ignores it identically and folds ``default``.
    """
    if not served:
        return tuple(default)
    try:
        shares = tuple(float(share) for share in served)
    except (TypeError, ValueError):
        return tuple(default)
    if any(not math.isfinite(share) or share < 0.0 for share in shares) or not any(
        share > 0.0 for share in shares
    ):
        return tuple(default)
    return shares


def compute_model_context_weights(
    entries: Sequence[ModelContextLedgerEntry], *, rank_shares: Sequence[float]
) -> dict[str, float]:
    """Rank model_context (CPM) submissions by the scorer's season score.

    Platform has already scored every active submission on the season's seeds
    and marked ``eligible`` the ones that clear their base's floor plus
    ``floor_margin`` (contract ``docs/research/cpm/competition-v1.md`` section
    4.5). This fold ranks only eligible entries with a positive score, by
    score descending, then ``commitment_block`` ascending (the earlier
    on-chain commitment wins a tie, contract section 3.1), then
    ``submission_id``, keeps one slot per hotkey, and assigns ``rank_shares``
    by position. A rank whose share is zero gets no entry.

    Like the router and generator folds it runs on the consensus
    ``put_weights`` path and must never raise: malformed ``rank_shares`` fold
    to ``{}``.
    """
    if not rank_shares or any(
        not math.isfinite(share) or share < 0.0 for share in rank_shares
    ):
        return {}
    scored = [
        entry
        for entry in entries
        if entry.eligible and math.isfinite(entry.score) and entry.score > 0.0
    ]
    ranked = sorted(
        scored,
        key=lambda entry: (
            -entry.score,
            entry.commitment_block,
            str(entry.submission_id),
        ),
    )
    distinct: list[ModelContextLedgerEntry] = []
    seen_hotkeys: set[str] = set()
    for entry in ranked:
        if entry.hotkey in seen_hotkeys:
            continue
        seen_hotkeys.add(entry.hotkey)
        distinct.append(entry)
    return {
        entry.hotkey: rank_shares[index]
        for index, entry in enumerate(distinct[: len(rank_shares)])
        if rank_shares[index] > 0.0
    }


def resolve_model_training_rank_shares(
    served: Sequence[float] | None, *, default: Sequence[float]
) -> tuple[float, ...]:
    """The model_training payout curve: the ledger's when usable, else ``default``."""
    return resolve_model_context_rank_shares(served, default=default)


def compute_model_training_weights(
    entries: Sequence[ModelTrainingLedgerEntry], *, rank_shares: Sequence[float]
) -> dict[str, float]:
    """Rank model_training submissions by season score, commitment_block, submission_id.

    Pure consensus fold: never raises on malformed inputs; ranks only eligible
    entries with finite positive scores; keeps one slot per hotkey.
    """
    if not rank_shares or any(
        not math.isfinite(share) or share < 0.0 for share in rank_shares
    ):
        return {}
    scored = [
        entry
        for entry in entries
        if entry.eligible and math.isfinite(entry.score) and entry.score > 0.0
    ]
    ranked = sorted(
        scored,
        key=lambda entry: (
            -entry.score,
            entry.commitment_block,
            str(entry.submission_id),
        ),
    )
    distinct: list[ModelTrainingLedgerEntry] = []
    seen_hotkeys: set[str] = set()
    for entry in ranked:
        if entry.hotkey in seen_hotkeys:
            continue
        seen_hotkeys.add(entry.hotkey)
        distinct.append(entry)
    return {
        entry.hotkey: rank_shares[index]
        for index, entry in enumerate(distinct[: len(rank_shares)])
        if rank_shares[index] > 0.0
    }


def _has_positive_weight(vector: Mapping[str, float]) -> bool:
    """Whether a track vector carries any payable (strictly positive) weight.

    The single predicate shared by :func:`blend_track_weights` (what actually
    contributes to the fold) and :func:`track_allocated_share` (what counts as
    allocated so its bps are *not* burned). A ``{hotkey: 0.0}`` vector is truthy
    yet pays nobody; folding it as "allocated" would leak its share onto other
    tracks' miners instead of burning it, so both call sites must agree here.
    """
    return any(weight > 0.0 for weight in vector.values())


def blend_track_weights(
    vectors: Mapping[str, Mapping[str, float]],
    shares_bps: Mapping[str, int],
) -> dict[str, float]:
    """Blend independent per-track weight vectors into one by emission share.

    Each track folds its own vector, but the chain accepts exactly one vector per
    validator, so tracks are combined here by their configured basis-point share.

    A single fully-allocated track (``BASIS_POINT_SCALE`` bps) passes through
    byte-for-byte: this is the regression guard that a one-track memory registry
    reproduces today's fold exactly (the vector then meets the unchanged
    :func:`apply_miner_emission_cap` just as before). Otherwise each track's
    positive weights are normalized within the track and scaled by
    ``bps / BASIS_POINT_SCALE``, so a hotkey ranked in two tracks accrues both
    slices. A track with an empty vector or a non-positive share contributes
    nothing; its share becomes a shortfall that :func:`track_allocated_share`
    routes to burn. All-empty folds to ``{}`` (the caller then routes the whole
    vector to burn).
    """
    contributing = {
        track_id: vector
        for track_id, vector in vectors.items()
        if _has_positive_weight(vector) and shares_bps.get(track_id, 0) > 0
    }
    if not contributing:
        return {}
    if len(contributing) == 1:
        ((only_id, only_vector),) = contributing.items()
        if shares_bps.get(only_id, 0) == BASIS_POINT_SCALE:
            return {
                hotkey: weight for hotkey, weight in only_vector.items() if weight > 0.0
            }
    combined: dict[str, float] = {}
    for track_id, vector in contributing.items():
        positives = {
            hotkey: weight for hotkey, weight in vector.items() if weight > 0.0
        }
        total = math.fsum(positives.values())
        if total <= 0.0:
            continue
        scale = (shares_bps[track_id] / BASIS_POINT_SCALE) / total
        for hotkey, weight in positives.items():
            combined[hotkey] = combined.get(hotkey, 0.0) + weight * scale
    return combined


def track_allocated_share(
    shares_bps: Mapping[str, int],
    vectors: Mapping[str, Mapping[str, float]],
) -> float:
    """Fraction of the miner pool actually claimed by non-empty tracks.

    :func:`apply_miner_emission_cap` renormalizes the blended miner vector to
    ``miner_share``, so an empty track's basis points do **not** burn on their
    own. To make a track's shortfall burn while leaving the cap untouched, the
    caller passes ``miner_share * track_allocated_share(...)`` — the summed bps of
    every track that produced a positive-weight vector (the same
    :func:`_has_positive_weight` predicate the blend uses), over
    ``BASIS_POINT_SCALE``. A zero-only vector counts as unallocated, so its share
    burns instead of leaking onto other tracks.
    With a single fully-allocated non-empty track the result is exactly ``1.0``,
    so ``miner_share`` is unchanged and the fold stays byte-identical to the
    pre-track pipeline; the multi-track shortfall-to-burn only bites once a
    second track is eligible.
    """
    allocated = sum(
        bps
        for track_id, bps in shares_bps.items()
        if bps > 0 and _has_positive_weight(vectors.get(track_id, {}))
    )
    return allocated / BASIS_POINT_SCALE


def reassign_unclaimed_shares(
    shares_bps: Mapping[str, int],
    vectors: Mapping[str, Mapping[str, float]],
    *,
    fallbacks: Mapping[str, str],
) -> dict[str, int]:
    """Move an empty track's bps to its declared fallback track.

    By default an eligible track that folds no payable miner leaves its share
    unclaimed and :func:`track_allocated_share` burns it. A track may instead
    name a fallback (``fallbacks[track_id]``, e.g. ``generator -> memory``):
    when the track produced no positive weight and the fallback is itself a
    paying track with a positive share, the track's bps are added to the
    fallback's and the track drops out of the map. The generator track
    declares memory so a governed generator share with no weight-eligible
    generator (Platform still in shadow, an empty round window) pays agent
    miners rather than burning, which also keeps that state byte-identical
    to the memory-only fold: with
    ``{memory: 9000, generator: 1000}`` and no eligible generator, memory
    folds at the full ``BASIS_POINT_SCALE`` and passes through unchanged.

    One hop only, in a deterministic order, so the result never depends on
    dict iteration: a fallback that is itself empty keeps the moved bps
    unclaimed, and they burn exactly as its own would. Integer bps in, integer
    bps out, so every validator folds the same split.
    """
    original = {track_id: bps for track_id, bps in shares_bps.items() if bps > 0}
    resolved = dict(original)
    for track_id in sorted(original):
        target = fallbacks.get(track_id)
        if (
            target is None
            or target == track_id
            # A fallback governance holds at 0 bps is not paying: the share
            # stays unclaimed and burns rather than funding a zeroed track.
            or target not in original
            or _has_positive_weight(vectors.get(track_id, {}))
        ):
            continue
        # Move only the track's own configured bps (never bps it received),
        # so a chain of fallbacks is still a single hop.
        resolved[track_id] -= original[track_id]
        resolved[target] = resolved.get(target, 0) + original[track_id]
    return {track_id: bps for track_id, bps in resolved.items() if bps > 0}


def split_unpaid_share(weights: Mapping[str, float]) -> tuple[dict[str, float], float]:
    """Separate a provisional incumbent's unpaid share from a blended vector.

    Returns the payable vector and the fraction of the vector's positive weight
    that is payable. The caller scales ``miner_share`` by that fraction exactly
    as it does for an empty track's shortfall (:func:`track_allocated_share`),
    so the unpaid share burns through the unchanged
    :func:`apply_miner_emission_cap` instead of being renormalized onto the
    miners who are paid: each keeps precisely the share it would hold had the
    incumbent been paid. Without :data:`UNPAID_SHARE_KEY` the vector comes back
    unchanged with a fraction of exactly ``1.0``, so the cap input is
    byte-identical to the protocol-27 pipeline.
    """
    if UNPAID_SHARE_KEY not in weights:
        return dict(weights), 1.0
    paid = {
        hotkey: weight
        for hotkey, weight in weights.items()
        if hotkey != UNPAID_SHARE_KEY
    }
    total = math.fsum(weight for weight in weights.values() if weight > 0.0)
    if total <= 0.0:
        return paid, 0.0
    return paid, math.fsum(weight for weight in paid.values() if weight > 0.0) / total


def _entry_version(entry: LedgerEntry) -> int:
    """The entry's bench_version, or DEFAULT_BENCH_VERSION when the platform
    ledger does not carry one. Read via getattr so the wire model can stay
    untouched; the platform surfacing bench_version on the ledger is optional,
    and until then this is a safe no-op)."""
    v = getattr(entry, "bench_version", None)
    return v if isinstance(v, int) and v > 0 else DEFAULT_BENCH_VERSION


def _dethrone_band_scale(
    challenger: LedgerEntry, champion: LedgerEntry, champion_composite: float
) -> float:
    """Return the versioned high-score scale applied to the dethrone band.

    Bench v6 and later progressively shrink the full indifference band once the
    incumbent exceeds ``KOTH_BAND_DECAY_START_COMPOSITE``.  This keeps the crown
    movable near the benchmark ceiling, where a fixed uncertainty band consumes
    an increasingly large fraction of the remaining attainable score.  The
    exponent is bounded at a perfect score so malformed out-of-range ledger data
    cannot collapse the band toward zero.

    Both entries must explicitly opt into the v6+ rule.  Missing or pre-v6
    versions retain the legacy band byte-for-byte, which keeps historical folds
    and mixed-version rollout data safe.
    """
    comparison_version = min(_entry_version(challenger), _entry_version(champion))
    if comparison_version < KOTH_BAND_DECAY_MIN_BENCH_VERSION:
        return 1.0
    bounded_champion = min(
        max(champion_composite, KOTH_BAND_DECAY_START_COMPOSITE), 1.0
    )
    return math.exp(
        -KOTH_BAND_DECAY_RATE * (bounded_champion - KOTH_BAND_DECAY_START_COMPOSITE)
    )


def _ceiling_capped_band(
    band: float,
    challenger: LedgerEntry,
    champion: LedgerEntry,
    champion_score: float,
    *,
    active: bool,
) -> float:
    """Cap the dethrone band at the share of the score still left to win.

    :func:`_dethrone_band_scale` decays the band against an assumed perfect
    score of 1.0, which is open-loop: it never reads what the challenger can
    actually reach.  On a saturated benchmark the decayed band therefore still
    exceeds the whole attainable remainder, and the required dethrone score
    lands at or above the challenger's ceiling -- the crown becomes unwinnable
    at any level of skill rather than merely hard to take.

    Capping at ``KOTH_CEILING_HEADROOM_SHARE`` of the remaining headroom makes
    the required score strictly lower than the ceiling whenever any headroom
    exists, so a perfect run always dethrones.  A champion already at or above
    the challenger's ceiling keeps a zero band: no positive band is clearable
    there, and the honest remedy for an indistinguishable top is
    :func:`_score_ceiling_cohort`, not a band this side can shrink further.

    The cap only ever lowers a band, and rides the same v6+ opt-in as the decay
    it corrects, so legacy and mixed-version comparisons stay byte-identical.
    ``active`` is the platform's fleet-synchronized activation marker
    (``LedgerResponse.dethrone_band_mode``): every validator must switch on the
    same fold in the same epoch or the fleet submits two different crowns.
    """
    if not active:
        return band
    comparison_version = min(_entry_version(challenger), _entry_version(champion))
    if comparison_version < KOTH_BAND_DECAY_MIN_BENCH_VERSION:
        return band
    quality_primary = _quality_primary_efficiency_active((challenger, champion))
    ceiling = 1.0 if quality_primary else _effective_score_ceiling(challenger)
    headroom = ceiling - champion_score
    if headroom <= 0.0:
        return 0.0
    return min(band, KOTH_CEILING_HEADROOM_SHARE * headroom)


def max_bench_version(entries: Sequence[LedgerEntry]) -> int:
    """The newest bench_version present in the ledger."""
    return max((_entry_version(e) for e in entries), default=DEFAULT_BENCH_VERSION)


def _entry_eligible(entry: LedgerEntry) -> bool:
    """Whether the entry's run administered the full benchmark and may earn
    emissions (``n >= MIN_ELIGIBLE_CASES``). Read via getattr so the wire model
    can stay untouched; an entry that carries **no** case count at all is treated
    as eligible (fail open — mirrors :func:`_entry_version`'s handling of a missing
    bench_version, so a ledger that does not surface ``n`` leaves the fold
    unchanged). The real ``LedgerEntry`` always carries ``n`` (a required wire
    field), so in production this drops exactly the runs that report ``n`` below
    the floor — the smoke/practice profiles."""
    n = getattr(entry, "n", None)
    return not isinstance(n, int) or n >= MIN_ELIGIBLE_CASES


def filter_eligible(entries: Sequence[LedgerEntry]) -> list[LedgerEntry]:
    """Keep only full-benchmark entries — the only runs that may rank or earn
    emissions. A **deterministic, consensus-safe** filter (keys off the per-entry
    case count in the shared ledger), mirroring :func:`filter_to_latest_version`,
    so every validator folds the same subset. A bench >= 16 row without its
    season and aggregates is dropped too (:func:`_dueling_fold_ready`)."""
    return [e for e in entries if _entry_eligible(e) and _dueling_fold_ready(e)]


# --- Dueling bench (bench_version >= 16) -------------------------------------
#
# A v16 composite is a datagen half plus five generator columns, each owned by
# a miner (``research/dittobench-datagen/docs/dueling-bench.md`` sections 1, 3
# and 7.7). Two consequences for the fold, both inert below v16:
#
# - Scores from different generator sets are incomparable, so two v16 rows
#   compare only inside one ``(bench_version, season_id)``.
# - Owner neutrality: the paired dethrone test (and the adjacent top-five
#   order) recomputes every shared seed's composite for BOTH agents with the
#   columns either owner contributed masked out, then runs the unchanged paired
#   z-test. The self-masked reported composite still drives everything else.
#
# A v16 row without a season or without aggregates fails closed: it never
# ranks or pays (approved fallback). :func:`dueling_fold_dropped` names them so
# the worker can log the count.


def _is_dueling_entry(entry: LedgerEntry) -> bool:
    return is_dueling_bench_version(_entry_version(entry))


def _entry_dueling(entry: LedgerEntry) -> DuelingReport | None:
    """The row's signed ``details.dueling`` aggregates, when served."""
    report = getattr(entry, "dueling", None)
    return report if isinstance(report, DuelingReport) else None


def _entry_season(entry: LedgerEntry) -> str | None:
    """The dueling season a v16 row was scored in, or ``None`` when unknown.

    Read from the ledger row's ``dueling_season_id`` (Platform's
    ``scores.dueling_season_id``) and cross-checked against the season the
    scorer reported in ``details.dueling`` (``LedgerEntry.dueling``). A row
    without the aggregates, or whose two sources disagree, has no usable
    season. A row with aggregates but no column falls back to the report's
    own season.
    """
    report = _entry_dueling(entry)
    if report is None:
        return None
    season = getattr(entry, "dueling_season_id", None)
    if season is None:
        return report.season_id
    return season if season == report.season_id else None


def _dueling_fold_ready(entry: LedgerEntry) -> bool:
    """Pre-16 rows always; a v16 row only with its season and aggregates."""
    return not _is_dueling_entry(entry) or _entry_season(entry) is not None


def dueling_fold_dropped(entries: Sequence[LedgerEntry]) -> list[LedgerEntry]:
    """The v16 rows the fold drops for a missing season or aggregates."""
    return [e for e in entries if not _dueling_fold_ready(e)]


# --- Cathedral-attested entries (heartbeat protocol 38) -----------------------
#
# In canary/cutover Platform scores an agent in Cathedral SEV-SNP rooms and the
# ledger entry names the attestation bundles its score came from
# (``LedgerEntry.cathedral_bundle_sha256s``). Under
# ``VALIDATOR_CATHEDRAL_VERIFY_MODE=enforce`` such an entry folds only if every
# named bundle verified locally for that entry's agent; a missing or rejected
# bundle drops the entry, exactly as a v16 row without its season is dropped.
# Every honest validator runs the same offline verifier over the same bundles,
# so they all drop the same rows (docs/design/cathedral-eval-offload.md §5).
# Entries without the field, and every entry in ``off``/``shadow``, fold as
# before.

CathedralBundleCheck = Callable[["LedgerEntry", str], bool]
"""``(entry, bundle_sha256) -> verified locally for this entry``."""


def cathedral_bundle_refs(entry: LedgerEntry) -> list[str] | None:
    """The bundles a Cathedral-scored entry names, or ``None`` for others."""
    refs = getattr(entry, "cathedral_bundle_sha256s", None)
    return list(refs) if isinstance(refs, list | tuple) else None


def _cathedral_fold_ready(entry: LedgerEntry, check: CathedralBundleCheck) -> bool:
    refs = cathedral_bundle_refs(entry)
    if refs is None:
        return True
    # No bundle, no fold: an entry that claims Cathedral scoring with an empty
    # list has nothing to verify and fails closed.
    return bool(refs) and all(check(entry, sha) for sha in refs)


def cathedral_fold_dropped(
    entries: Sequence[LedgerEntry], check: CathedralBundleCheck
) -> list[LedgerEntry]:
    """The Cathedral-scored rows enforce drops for a missing/rejected bundle."""
    return [e for e in entries if not _cathedral_fold_ready(e, check)]


def filter_cathedral_verified(
    entries: Sequence[LedgerEntry], check: CathedralBundleCheck
) -> list[LedgerEntry]:
    """Keep rows that are not Cathedral-scored or whose bundles all verified.

    Deterministic in its inputs and order-preserving, like
    :func:`filter_eligible`; only applied under ``enforce``."""
    return [e for e in entries if _cathedral_fold_ready(e, check)]


def _dueling_incomparable(a: LedgerEntry, b: LedgerEntry) -> bool:
    """Whether two rows may not be compared at all: both are v16+ and they do
    not share one ``(bench_version, season_id)``. A pre-16 row against a v16
    row keeps the legacy cross-version comparison of reported composites."""
    if not (_is_dueling_entry(a) and _is_dueling_entry(b)):
        return False
    season_a = _entry_season(a)
    return (
        season_a is None
        or season_a != _entry_season(b)
        or _entry_version(a) != _entry_version(b)
    )


def _dueling_pair_mask(a: LedgerEntry, b: LedgerEntry) -> frozenset[str] | None:
    """``{owner(A), owner(B)}`` for two comparable v16 rows, else ``None``."""
    if not (_is_dueling_entry(a) and _is_dueling_entry(b)):
        return None
    if _dueling_incomparable(a, b):
        return None
    report_a = _entry_dueling(a)
    report_b = _entry_dueling(b)
    if report_a is None or report_b is None:
        return None
    return frozenset({report_a.owner_key, report_b.owner_key})


def _record_masked_composite(
    entry: LedgerEntry, record: object, mask: frozenset[str]
) -> float | None:
    """One confirmation record's composite with ``mask``'s columns removed.

    The record must carry its own ``details.dueling`` from the row's season
    and bench version, scored for the row's owner; anything else is not
    evidence for this pairing (a consensus-safe drop, never a guess).
    """
    report = getattr(record, "dueling", None)
    entry_report = _entry_dueling(entry)
    if not isinstance(report, DuelingReport) or entry_report is None:
        return None
    if (
        report.season_id != _entry_season(entry)
        or report.owner_key != entry_report.owner_key
        or getattr(record, "bench_version", None) != _entry_version(entry)
    ):
        return None
    value = report.composite(mask)
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        return None
    return value


def _dueling_seed_composites(
    entry: LedgerEntry, mask: frozenset[str]
) -> dict[int, float] | None:
    """Per-seed pair-masked composites over the same seeds the unmasked map
    keeps (:func:`_entry_confirmation_history`'s bounded window), each the
    median over that seed's records. Seeds with no record carrying aggregates
    drop out; ``None`` when nothing survives."""
    window = _entry_confirmation_history(entry)
    records = getattr(entry, "confirmation_history", None)
    if window is None or not isinstance(records, (list, tuple)):
        return None
    grouped: dict[int, list[float]] = {}
    for record in records:
        seed = getattr(record, "seed", None)
        if isinstance(seed, bool) or not isinstance(seed, int) or seed not in window:
            continue
        value = _record_masked_composite(entry, record, mask)
        if value is not None:
            grouped.setdefault(seed, []).append(value)
    if not grouped:
        return None
    return {seed: _median(values) for seed, values in sorted(grouped.items())}


# Versions that carry a full-confirmation receipt contract, and may therefore
# have their ordinary quorum withheld when the Platform serves an enforce marker.
#
# Derived from the shared protocol package, never retyped: a version has a
# receipt contract exactly when its scores carry the signed base-evidence stack
# the confirmation lane projects (``CONFIRMATION_BENCH_VERSIONS``, itself derived
# from the one ``V9EvidenceBenchVersion`` alias). This used to be a hand-written
# ``{9}`` with a note to "add 12 later"; the lane then followed the live bench
# (#894) while this pin did not, so an enforce marker on a v12 ledger would have
# withheld nothing at all -- the receipt system stranded at v9 for a second time,
# this time at the fold. Whether enforce is *served* remains the Platform's
# decision (``set_confirmation_bundle_settings``), taken only after qualified
# shadow bundles exist at the live version; this constant only says which
# versions that marker can act on.
#
# This set fails OPEN: a version absent from it pays on its ordinary quorum, and
# a present one pays unless the Platform explicitly serves enforce. Do not
# confuse it with a payable-version allowlist, which must never be enumerated —
# see :func:`filter_weight_confirmed`.
RECEIPT_CONTRACT_VERSIONS = frozenset(CONFIRMATION_BENCH_VERSIONS)


def filter_weight_confirmed(
    entries: Sequence[LedgerEntry], *, enforce: bool = True
) -> list[LedgerEntry]:
    """Keep entries whose score contract is payable under the served policy.

    An entry is withheld only when its version has a receipt contract
    (:data:`RECEIPT_CONTRACT_VERSIONS`), the Platform served an explicit
    ``v9_confirmation_mode=enforce`` marker, and the receipt is missing. A v9
    ordinary quorum is reward authority while confirmation is off or shadowing;
    treating the mere presence of v9 as enforce used to drop the whole
    post-rollout ledger, build an empty weight vector, and leave the previous
    100% burn visible on-chain. The default preserves the stricter behavior for
    callers that do not possess the signed ledger-level mode.

    **Every other version is payable on its ordinary quorum, including versions
    newer than this binary knows about.** This deliberately does not fail closed
    on an unrecognized future version, for the same reason
    :func:`compute_weights` refuses a global maximum-version filter: the pool is
    served by the Platform, older validators ignore the additive ``bench_version``
    field entirely, and a version gate here diverges the fleet from them. The
    entry only exists because a quorum of validators that *could* execute that
    contract signed it, so this layer has nothing to add by second-guessing it.

    Enumerating the *payable* set is a live outage. Bench v11 activated on
    2026-08-16 with the executable pin (``SUPPORTED_BENCH_VERSIONS``) updated but
    this predicate still enumerating ``{<9, 9, 10}``: the whole v11 ledger was
    dropped, every validator took the "no weight-confirmed entries" early return
    in ``worker.py``, and the fleet stopped calling ``put_weights`` for ~11.7h
    while a stale v10 vector stayed frozen on-chain paying the wrong champion.
    Withholding is now opt-in per version; payability never is.
    """
    return [
        entry
        for entry in entries
        if _entry_version(entry) not in RECEIPT_CONTRACT_VERSIONS
        or not enforce
        or getattr(entry, "v9_confirmation", None) is not None
    ]


def filter_to_latest_version(entries: Sequence[LedgerEntry]) -> list[LedgerEntry]:
    """Return only entries at the maximum version for diagnostic callers.

    The weight fold deliberately does *not* use this helper: the platform decides
    which version is authoritative and serves the ledger accordingly. Keeping the
    helper supports version inventory and focused tests without inviting a second
    selection policy into consensus.
    """
    latest = max_bench_version(entries)
    return [e for e in entries if _entry_version(e) == latest]


def compute_weights(
    entries: Sequence[LedgerEntry],
    *,
    margin: float,
    tail_size: int,
    rank_shares: Sequence[float],
    dethrone_z: float = 0.0,
    tie_pooling: bool = False,
    ceiling_band_clamp: bool = False,
    statistical_band_cap: bool = False,
    incumbent_agent_id: UUID | None = None,
    unpaid_agent_id: UUID | None = None,
    crown_gate: CrownGate | None = None,
    unpaid_fractions: Mapping[UUID, float] | None = None,
) -> dict[str, float]:
    """Return ``{miner_hotkey: weight}`` for the KOTH+ATH mechanism.

    ``entries`` is the ledger: one best-scoring generation per payment-time
    coldkey. The selected entry still carries a hotkey, which is the exact
    on-chain weight destination. The validator deliberately does not repeat
    ownership resolution: every validator must fold the identical canonical
    platform ledger, and coldkey ownership can change after upload. The champion is
    found by folding entries in **first-seen order** (``first_seen`` then
    ``agent_id`` to break timestamp ties) and dethroning the running champion
    only when a later entry's composite clears the **indifference band**
    (:func:`_beats`): the larger of the fixed composite-point ``margin`` and, when the
    ledger surfaces per-entry ``composite_stderr`` and ``dethrone_z > 0``, the
    statistical band ``dethrone_z * sqrt(se_c² + se_champ²)`` — so a challenger
    inside the measurement noise cannot flip the crown. With no stderr the
    band is exactly ``margin`` composite points. When ``ceiling_band_clamp`` is
    active the band is additionally capped at a share of the score the
    challenger can still gain, so a saturated benchmark cannot leave the crown
    mathematically unreachable (:func:`_ceiling_capped_band`). The champion and next
    ``tail_size`` miners receive the corresponding frozen
    ``rank_shares`` in order. When ``tie_pooling`` is active, contiguous
    recipients that the evidence cannot distinguish pool the shares of the slots
    they occupy and receive the arithmetic mean. If the incumbent's required
    dethrone score is at or above the challenger's attainable score ceiling, the
    fixed crown is mathematically deadlocked: every distinct-hotkey member of the
    highest evidence-tied cohort shares the full miner pool equally, including
    members beyond the normal tail cutoff. Exact effective-score ties always
    pool. A non-exact tie requires at least two aligned shared-seed confirmations
    and must remain inside the paired ``dethrone_z`` band; missing evidence
    therefore never widens a group. Pylon normalizes a short recipient prefix, so
    only these ratios matter when fewer than five eligible miners exist.

    The platform first selects one authoritative row per agent, then one best
    eligible generation per payment-time coldkey, and the whole ledger
    sits on a single ``bench_version`` at a time: the authority switch is
    threshold-gated, flipping to a new version only once the full emission
    recipient set (the champion plus ``tail_size`` runners-up — five agents at
    the deployed ``tail_size`` of 4) holds a complete ranked 3/3 quorum on it. A
    per-agent hybrid pool was rejected because ranking composites from two
    benchmark versions in one fold compares incomparable scales. Mixed versions
    are therefore not expected from the current platform, but the fold still
    takes the pool as served and must not apply a global maximum version of its
    own: old validators ignore the additive ``bench_version`` field, so a version
    filter here would diverge from them. Entries below the full-benchmark case
    floor (:func:`filter_eligible`) are dropped: a smoke/practice run omits the
    hard memory categories and is trivially aced, so it must never become
    champion or take a tail slot.

    Non-positive composites are dropped (a zero-scoring miner earns nothing).
    Returns an empty dict when no miner scored above zero — the caller then skips
    ``put_weights`` rather than zeroing the chain. Pylon/Subtensor normalizes the
    returned vector, so only the ratios matter; when there is no tail the champion
    is the whole vector.

    ``unpaid_agent_id`` names a provisional incumbent (protocol 28): an entry
    that takes part in the fold -- crown, rank, tie pooling, score-ceiling
    cohort -- exactly like any other, but whose shares are reported under
    :data:`UNPAID_SHARE_KEY` instead of its hotkey so the caller burns them
    (:func:`split_unpaid_share`). ``None`` leaves the vector exactly as before.

    ``unpaid_fractions`` (protocol 36, #2911) generalises that to part of a slot:
    a recipient whose ``agent_id`` maps to ``f`` reports ``share * (1 - f)``
    under its hotkey and ``share * f`` under :data:`UNPAID_SHARE_KEY`, so the
    caller burns that part. ``f >= 1`` is exactly the provisional incumbent's
    treatment, and ``unpaid_agent_id`` always counts as ``f = 1``. The fold never
    reads the map before choosing recipients, so crown, rank, tie pooling and the
    score-ceiling cohort are the same with or without it, and an empty map
    reproduces the protocol-35 vector byte for byte.
    """
    eligible = filter_eligible(entries)
    scored = [e for e in eligible if _effective_composite(e) > 0.0]
    if not scored:
        return {}

    # Champion: fold in creation order; a later entry must beat the running
    # champion by the fixed composite-point margin to take the crown.
    # Order-independent of when each agent happened to be scored — only creation
    # order matters.
    champion = _champion(
        scored,
        margin,
        dethrone_z,
        ceiling_band_clamp=ceiling_band_clamp,
        statistical_band_cap=statistical_band_cap,
        incumbent_agent_id=incumbent_agent_id,
        crown_gate=crown_gate,
    )
    if len(rank_shares) != tail_size + 1:
        raise ValueError("rank_shares must contain champion plus tail_size entries")
    if any(not math.isfinite(share) or share <= 0.0 for share in rank_shares):
        raise ValueError("rank_shares must contain only finite positive values")
    if not math.isclose(sum(rank_shares), 1.0, rel_tol=0.0, abs_tol=1e-12):
        raise ValueError("rank_shares must sum to 1")

    ceiling_cohort = (
        _score_ceiling_cohort(
            scored,
            champion,
            margin=margin,
            dethrone_z=dethrone_z,
            ceiling_band_clamp=ceiling_band_clamp,
            statistical_band_cap=statistical_band_cap,
        )
        if tie_pooling
        else []
    )
    if ceiling_cohort:
        recipients = ceiling_cohort
        recipient_shares = [1.0 / len(recipients)] * len(recipients)
    else:
        recipients = [
            champion,
            *_tail(
                scored,
                champion,
                tail_size,
                distinct_hotkeys=tie_pooling,
            ),
        ]
        recipient_shares = list(rank_shares[: len(recipients)])
    if tie_pooling and not ceiling_cohort:
        recipient_shares = _pool_tied_rank_shares(
            recipients,
            recipient_shares,
            margin=margin,
            dethrone_z=dethrone_z,
            statistical_band_cap=statistical_band_cap,
        )
    fractions = unpaid_fractions or {}
    # A hotkey's paid share is assigned, not summed, exactly as the protocol-35
    # comprehension did: Platform's ledger is owner-deduplicated, so a repeated
    # destination is an invariant breach, and summing here would make an empty
    # map fold differently from protocol 35 on it. Burned parts always add up,
    # as the provisional incumbent's did.
    weights: dict[str, float] = {}
    for index, entry in enumerate(recipients):
        share = recipient_shares[index]
        unpaid = (
            1.0
            if entry.agent_id == unpaid_agent_id
            else fractions.get(entry.agent_id, 0.0)
        )
        if unpaid >= 1.0:
            weights[UNPAID_SHARE_KEY] = weights.get(UNPAID_SHARE_KEY, 0.0) + share
        elif unpaid > 0.0:
            weights[entry.miner_hotkey] = share * (1.0 - unpaid)
            weights[UNPAID_SHARE_KEY] = weights.get(UNPAID_SHARE_KEY, 0.0) + (
                share * unpaid
            )
        else:
            weights[entry.miner_hotkey] = share

    return weights


def _pool_tied_rank_shares(
    recipients: Sequence[LedgerEntry],
    shares: Sequence[float],
    *,
    margin: float,
    dethrone_z: float,
    statistical_band_cap: bool = False,
) -> list[float]:
    """Average the occupied rank shares inside deterministic tie groups.

    Groups are contiguous in emission order and anchored on their first member;
    comparing every candidate to that fixed anchor prevents a staircase of
    individually-close scores from chaining into one broad pool. The caller has
    already deduplicated owners through the Platform ledger and selected at most
    one slot per miner hotkey through :func:`_tail`.
    """
    pooled = list(shares)
    if len(recipients) != len(pooled):
        raise ValueError("recipients and shares must have the same length")
    start = 0
    while start < len(recipients):
        anchor = recipients[start]
        end = start + 1
        while end < len(recipients) and _weight_tied(
            recipients[end],
            anchor,
            margin=margin,
            dethrone_z=dethrone_z,
            statistical_band_cap=statistical_band_cap,
        ):
            end += 1
        if end - start > 1:
            average = sum(pooled[start:end]) / (end - start)
            pooled[start:end] = [average] * (end - start)
        start = end
    return pooled


def _weight_tied(
    candidate: LedgerEntry,
    anchor: LedgerEntry,
    *,
    margin: float,
    dethrone_z: float,
    statistical_band_cap: bool = False,
) -> bool:
    """Whether two occupied slots may share weight without inventing evidence."""
    if _dueling_incomparable(candidate, anchor):
        return False
    if _quality_primary_efficiency_active((candidate, anchor)):
        return _quality_composite(candidate) == _quality_composite(
            anchor
        ) and _effective_composite(candidate) == _effective_composite(anchor)
    if _effective_composite(candidate) == _effective_composite(anchor):
        return True
    paired = _paired_dethrone(candidate, anchor, dethrone_z)
    if paired is None:
        return False
    mean_diff, _anchor_ref, se_diff = paired
    if not statistical_band_cap:
        return abs(mean_diff) <= dethrone_z * se_diff
    return abs(mean_diff) <= _capped_statistical_band(margin, dethrone_z * se_diff)


def _score_ceiling_cohort(
    entries: Sequence[LedgerEntry],
    champion: LedgerEntry,
    *,
    margin: float,
    dethrone_z: float,
    ceiling_band_clamp: bool = False,
    statistical_band_cap: bool = False,
) -> list[LedgerEntry]:
    """Return the uncapped best-score cohort when KOTH cannot be dethroned.

    The deadlock check uses the highest distinct-hotkey challenger against the
    folded incumbent. Membership is then anchored on the raw score leader and
    stops at the first distinguishable score, preventing both arbitrary rank
    cutoffs and transitive staircase grouping.
    """
    if _quality_primary_efficiency_active(entries):
        return []
    ranked = _distinct_ranked(entries)
    challenger = next(
        (entry for entry in ranked if entry.miner_hotkey != champion.miner_hotkey),
        None,
    )
    if challenger is None or not _score_ceiling_deadlocked(
        challenger,
        champion,
        margin=margin,
        dethrone_z=dethrone_z,
        ceiling_band_clamp=ceiling_band_clamp,
        statistical_band_cap=statistical_band_cap,
    ):
        return []

    anchor = ranked[0]
    cohort = [anchor]
    for entry in ranked[1:]:
        if not _weight_tied(
            entry,
            anchor,
            margin=margin,
            dethrone_z=dethrone_z,
            statistical_band_cap=statistical_band_cap,
        ):
            break
        cohort.append(entry)
    return cohort if len(cohort) > 1 else []


def _distinct_ranked(entries: Sequence[LedgerEntry]) -> list[LedgerEntry]:
    """Rank positive entries and retain one position per destination hotkey."""
    quality_primary = _quality_primary_efficiency_active(entries)
    ranked = sorted(
        entries,
        key=lambda entry: _ranking_key(entry, quality_primary=quality_primary),
    )
    distinct: list[LedgerEntry] = []
    seen_hotkeys: set[str] = set()
    for entry in ranked:
        if entry.miner_hotkey in seen_hotkeys:
            continue
        seen_hotkeys.add(entry.miner_hotkey)
        distinct.append(entry)
    return distinct


def select_champion(
    entries: Sequence[LedgerEntry],
    *,
    margin: float,
    dethrone_z: float = 0.0,
    ceiling_band_clamp: bool = False,
    statistical_band_cap: bool = False,
    incumbent_agent_id: UUID | None = None,
    crown_gate: CrownGate | None = None,
) -> LedgerEntry | None:
    """Return the deterministic KOTH champion, or ``None`` for an empty pool."""
    scored = [e for e in filter_eligible(entries) if _effective_composite(e) > 0.0]
    return (
        _champion(
            scored,
            margin,
            dethrone_z,
            ceiling_band_clamp=ceiling_band_clamp,
            statistical_band_cap=statistical_band_cap,
            incumbent_agent_id=incumbent_agent_id,
            crown_gate=crown_gate,
        )
        if scored
        else None
    )


def _entry_confirmations(entry: LedgerEntry) -> list[float] | None:
    """The entry's per-seed confirmation composites, or None when the ledger
    does not carry them (prod hardening P4). Read via getattr so the wire model
    can stay untouched — until the platform surfaces ``confirmation_composites``
    this is inert and the fold uses the raw composite, byte-identical to today.
    Requires at least two finite values in the composite range [0, 1].
    Anything else is treated as
    absent (a consensus-safe guard: one validator must never fold a different
    effective composite than another off a malformed list)."""
    v = getattr(entry, "confirmation_composites", None)
    if not isinstance(v, (list, tuple)) or len(v) < 2:
        return None
    out: list[float] = []
    for x in v:
        if (
            not isinstance(x, (int, float))
            or not math.isfinite(x)
            or not 0.0 <= x <= 1.0
        ):
            return None
        out.append(float(x))
    return out


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _entry_confirmation_history(entry: LedgerEntry) -> dict[int, float] | None:
    """Collapse append-only confirmation rows to a median composite per seed."""
    records = getattr(entry, "confirmation_history", None)
    if not isinstance(records, (list, tuple)) or not records:
        return None
    grouped: dict[int, list[float]] = {}
    for record in records:
        seed = getattr(record, "seed", None)
        composite = getattr(record, "composite", None)
        if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
            continue
        if (
            not isinstance(composite, (int, float))
            or not math.isfinite(composite)
            or not 0.0 <= composite <= 1.0
        ):
            continue
        grouped.setdefault(seed, []).append(float(composite))
    if not grouped:
        return None
    collapsed = {seed: _median(values) for seed, values in grouped.items()}
    # Platform normally serves only its active bounded window. Enforce the
    # compiled ceiling independently so a stale or malformed platform cannot
    # make one validator fold a legacy 32-seed history while current peers fold
    # at most 15. The database rows remain untouched and publicly auditable.
    return dict(sorted(collapsed.items())[:TOP5_MAX_CONFIRMATION_SEEDS])


def _efficiency_curve_version(entry: LedgerEntry) -> int:
    """Frozen curve that produced this entry's factor, defaulting to v3."""
    version = getattr(entry, "efficiency_curve_version", None)
    if isinstance(version, int) and version >= 3:
        return version
    return 3


def _bounded_efficiency_factor(entry: LedgerEntry) -> float | None:
    """Return a surfaced factor, neutralizing malformed values.

    Frozen v3 rows stay inside ``[0.85, 1.10]``. Curve v4 accepts any finite
    positive factor. Bench v10+ inherits the same quality-primary tie-break
    as v9; requiring an exact version here would neutralize every live
    factor and fall through to ``first_seen``.
    """
    factor = getattr(entry, "efficiency_factor", None)
    if factor is None:
        return None
    if _entry_version(entry) < 9:
        return 1.0
    # Deliberately v9-only, unlike the receipt reads in ``_quality_composite``
    # and ``_entry_seed_composites``. Bench v9 tied its bounded factor to the
    # receipt from #675 on. Bench v10+ never did: Platform's KOTH projection
    # (``koth._bounded_efficiency_factor``) honours the factor whether or not a
    # receipt is served. Widening this would neutralize every live v10+ factor
    # while confirmation is off or shadowing (no receipts are served then) and
    # split the validator from the Platform pin on efficiency tie-breaks. Under
    # enforce, every served confirmation-capable row carries a receipt, so the
    # branch could not fire for v10+ anyway (#2989).
    if _entry_version(entry) == 9 and getattr(entry, "v9_confirmation", None) is None:
        return 1.0
    if (
        isinstance(factor, bool)
        or not isinstance(factor, (int, float))
        or not math.isfinite(factor)
        or factor <= 0.0
    ):
        return 1.0
    if _efficiency_curve_version(entry) < 4 and not 0.85 <= factor <= 1.1:
        return 1.0
    return float(factor)


def _efficiency_multiplier(entry: LedgerEntry) -> float:
    """Return the bounded, platform-awarded relative-efficiency multiplier.

    Curve v3 exposes a signed factor in [0.85, 1.10], allowing a bounded penalty
    or bonus.  It supersedes the legacy upside-only ``efficiency_bonus`` when
    present.  The platform omits both fields until the operator activates the
    fold, so missing or malformed values preserve the pre-efficiency fold
    byte-for-byte.
    """
    factor = _bounded_efficiency_factor(entry)
    if factor is not None:
        return factor

    bonus = getattr(entry, "efficiency_bonus", None)
    if (
        isinstance(bonus, bool)
        or not isinstance(bonus, (int, float))
        or not math.isfinite(bonus)
        or not 0.0 <= bonus <= 0.1
    ):
        return 1.0
    return 1.0 + float(bonus)


def _efficiency_adjusted_composite(entry: LedgerEntry, quality: float) -> float:
    """Apply the frozen adjustment without exceeding the score domain.

    Curve v3 is a two-sided factor, but Bench-v9 scores remain probabilities in
    ``[0, 1]``. Its upside closes a bounded share of the remaining headroom;
    legacy v1/v2 bonuses retain their frozen historical arithmetic for replay
    compatibility.
    """
    factor = _bounded_efficiency_factor(entry)
    if factor is not None:
        if factor <= 1.0:
            return quality * factor
        if _efficiency_curve_version(entry) >= 4:
            return quality + (1.0 - quality) * (1.0 - 1.0 / factor)
        return quality + (factor - 1.0) * (1.0 - quality)
    return quality * _efficiency_multiplier(entry)


def _effective_score_ceiling(entry: LedgerEntry) -> float:
    """Highest score this entry's frozen efficiency transform can attain."""
    factor = _bounded_efficiency_factor(entry)
    if factor is not None:
        return factor if factor <= 1.0 else 1.0
    return _efficiency_multiplier(entry)


def _efficiency_stderr_scale(entry: LedgerEntry) -> float:
    """Return the score transform's slope on the entry's quality scale.

    ``composite_stderr`` is measured before relative efficiency is applied, so
    its first-order propagation uses the derivative of the frozen transform.
    Curve-v3 downside has slope ``factor`` and remaining-headroom upside has
    slope ``2 - factor``. Legacy v1/v2 bonuses stay multiplicative, preserving
    their historical ``1 + bonus`` uncertainty scaling.
    """
    factor = _bounded_efficiency_factor(entry)
    if factor is not None:
        if factor <= 1.0:
            return factor
        if _efficiency_curve_version(entry) >= 4:
            return 1.0 / factor
        return 2.0 - factor
    return _efficiency_multiplier(entry)


def _continual_composite(entry: LedgerEntry) -> float:
    """Return the platform-activated continual score before efficiency.

    Protocol v14 starts with the three signed quorum observations and, after a
    per-agent seed result is accepted, appends exactly one median aggregate for
    that seed. The arithmetic mean therefore moves once per retained sample.
    Scheduling cohort membership is irrelevant to accepted evidence: the
    platform serves the current bounded window selected from the append-only
    history. Cross-agent decisions stay paired because :func:`_paired_dethrone`
    separately intersects the two agents' seed maps.

    Before the platform sends the additive activation marker, retain the legacy
    confirmation median byte-for-byte. This makes the client-first v14 rollout
    inert until the full fleet is upgraded and the platform contract deploys.
    """
    history = _entry_confirmation_history(entry)
    if getattr(entry, "continual_aggregate_method", None) == "mean_after_quorum":
        proofs = getattr(entry, "score_proofs", None)
        if isinstance(proofs, (list, tuple)) and len(proofs) == 3 and history:
            quorum: list[float] = []
            for proof in proofs:
                value = getattr(proof, "composite", None)
                if (
                    not isinstance(value, (int, float))
                    or not math.isfinite(value)
                    or not 0.0 <= value <= 1.0
                ):
                    quorum = []
                    break
                quorum.append(float(value))
            if len(quorum) == 3:
                waves = [history[seed] for seed in sorted(history)]
                samples = [*quorum, *waves]
                return math.fsum(samples) / len(samples)

    vals = (
        sorted(history.values()) if history is not None else _entry_confirmations(entry)
    )
    if vals is None or len(vals) < 2:
        return entry.composite
    return _median(vals)


def _effective_composite(entry: LedgerEntry) -> float:
    """Return the frozen efficiency projection used by the weight fold.

    Authoritative quality evidence is selected first: the verified full receipt
    for Bench v9, otherwise the continual aggregate. The platform's frozen
    relative-efficiency adjustment then transforms that quality score. Protocol
    21 considers the projection only after exact quality equality; legacy bonus
    eras retain it as their primary score.
    """
    return _efficiency_adjusted_composite(entry, _quality_composite(entry))


def _quality_composite(entry: LedgerEntry) -> float:
    """Return authoritative quality before relative efficiency is applied.

    A verified full-confirmation receipt is the quality authority for every
    version with a receipt contract (:data:`RECEIPT_CONTRACT_VERSIONS`), not
    only Bench v9. Platform crowns on ``full_effective_micros`` for each
    confirmation-capable version (``koth_entries_from_ledger``); reading the
    raw quorum composite here for v10+ crowned a different champion under
    enforce and every weight receipt then failed ``ledger_pin_mismatch``
    (#2989). Platform serves receipts only alongside an explicit enforce
    marker, so a ledger served while confirmation is off or shadowing has no
    receipt and still pays its continual aggregate, unchanged.
    """
    receipt = getattr(entry, "v9_confirmation", None)
    if _entry_version(entry) in RECEIPT_CONTRACT_VERSIONS and receipt is not None:
        value = getattr(receipt, "full_effective_micros", None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value / 1_000_000
        return 0.0
    return _continual_composite(entry)


def _quality_primary_efficiency_active(entries: Sequence[LedgerEntry]) -> bool:
    """Whether protocol-21 curve-v3 ordering is present in this ledger."""
    return any(_bounded_efficiency_factor(entry) is not None for entry in entries)


def _capped_statistical_band(margin: float, statistical: float) -> float:
    """Cap uncertainty without adding the dethrone margin to tie membership."""
    return min(statistical, KOTH_STATISTICAL_BAND_CAP_MULTIPLE * margin)


def _indifference_band(
    margin: float, statistical: float | None, *, capped: bool = True
) -> float:
    """``max(margin, statistical)``; cap when that fold branch calls for it.

    A 3-shared-seed paired SE can explode from one outlier and ask for a
    0.03 lead on a 0.92-vs-0.88 board. The cap keeps uncertainty able to
    raise the flat 0.007 gate without letting a thin sample set the bar.
    """
    if statistical is None:
        return margin
    if capped:
        statistical = _capped_statistical_band(margin, statistical)
    return max(margin, statistical)


def _unpaired_statistical_band(
    challenger: LedgerEntry, champion: LedgerEntry, dethrone_z: float
) -> float | None:
    """Statistical term on the comparison score scale, when both SEs exist."""
    if dethrone_z <= 0.0:
        return None
    se_c = _entry_stderr(challenger)
    se_champ = _entry_stderr(champion)
    if se_c is None or se_champ is None:
        return None
    if not _quality_primary_efficiency_active((challenger, champion)):
        se_c *= _efficiency_stderr_scale(challenger)
        se_champ *= _efficiency_stderr_scale(champion)
    return dethrone_z * math.sqrt(se_c * se_c + se_champ * se_champ)


def _dethrone_composite(entry: LedgerEntry, *, quality_primary: bool) -> float:
    """Score the hysteresis comparison uses for one entry.

    Quality-primary ledgers dethrone on authoritative quality so efficiency
    remains an exact-quality ranking tiebreak. Legacy ledgers keep the
    efficiency-adjusted composite as their continuous score.
    """
    return _quality_composite(entry) if quality_primary else _effective_composite(entry)


def _ranking_key(
    entry: LedgerEntry, *, quality_primary: bool
) -> tuple[float, float, object, object]:
    """Quality-first curve-v3 key; legacy folds retain adjusted-score order."""
    effective = _effective_composite(entry)
    primary = _quality_composite(entry) if quality_primary else effective
    return (-primary, -effective, entry.first_seen, entry.agent_id)


def _entry_stderr(entry: LedgerEntry) -> float | None:
    """The entry's composite standard error, or None when the platform ledger
    does not carry one. Read via getattr so the wire model can stay untouched
    (the platform surfacing ``composite_stderr`` is optional; until then the
    statistical band is inert and the fold uses the fixed composite-point
    margin). Non-finite or
    negative values are treated as absent (a consensus-safe guard)."""
    v = getattr(entry, "composite_stderr", None)
    if isinstance(v, (int, float)) and math.isfinite(v) and v >= 0.0:
        return float(v)
    return None


def _entry_seed_composites(
    entry: LedgerEntry, mask: frozenset[str] | None = None
) -> dict[int, float] | None:
    """The entry's per-seed confirmation composites keyed by their CRN seed, or
    None when the ledger does not carry an aligned ``confirmation_seeds`` +
    ``confirmation_composites`` pair (prod hardening P5). Read via getattr so the
    wire model can stay untouched — inert until the platform surfaces
    ``confirmation_seeds``, byte-identical to today. Requires equal-length lists
    of at least two validated composites (:func:`_entry_confirmations`) and
    non-negative int seeds with no duplicate; anything else is treated as absent
    (a consensus-safe guard so two validators never pair off a differently-parsed
    map).

    ``mask`` (bench >= 16 only, from :func:`_dueling_pair_mask`) recomputes
    every seed's composite from its records' ``details.dueling`` aggregates
    with those owners' columns removed (:func:`_dueling_seed_composites`)."""
    # A full-confirmation receipt is a separate signed score authority for
    # every version with a receipt contract. Its KOTH comparison must use that
    # verified receipt, never legacy continual histories that the receipt does
    # not bind and an untrusted Platform could otherwise attach to recreate the
    # pre-v9 paired-dethrone path. Platform already omits those histories from
    # any row it serves with a receipt (#2989).
    if (
        _entry_version(entry) in RECEIPT_CONTRACT_VERSIONS
        and getattr(entry, "v9_confirmation", None) is not None
    ):
        return None
    if mask is not None:
        return _dueling_seed_composites(entry, mask)
    history = _entry_confirmation_history(entry)
    if history is not None:
        return history
    comps = _entry_confirmations(entry)
    if comps is None:
        return None
    seeds = getattr(entry, "confirmation_seeds", None)
    if not isinstance(seeds, (list, tuple)) or len(seeds) != len(comps):
        return None
    out: dict[int, float] = {}
    for s, c in zip(seeds, comps, strict=True):
        if isinstance(s, bool) or not isinstance(s, int) or s < 0 or s in out:
            return None
        out[s] = c
    return out


@dataclass(frozen=True)
class Top5Member:
    entry: LedgerEntry
    seeds_to_score: tuple[int, ...]


@dataclass(frozen=True)
class Top5ConfirmationPlan:
    champion: LedgerEntry
    anchor_seeds: tuple[int, ...]
    members: tuple[Top5Member, ...]
    emission_member_ids: frozenset[UUID]
    """Emission members whose claims settle before spare-capacity work.

    ``members`` omits entries that already cover the current target seed set,
    so the validator cannot recover this boundary by slicing planned work.
    Keep the authoritative emission membership alongside the plan instead.
    """


def _elastic_confirmation_seed_ceiling(
    entries: Sequence[LedgerEntry],
    *,
    margin: float,
    z: float,
    maximum: int,
) -> int:
    """Mirror Platform's variance-sized target over the emission set."""
    floor = max(2, TOP5_MIN_CONFIRMATION_SEEDS)
    cap = max(floor, int(maximum))
    if margin <= 0.0 or z <= 0.0:
        return cap
    max_variance = 0.0
    measured = False
    for entry in entries:
        history = _entry_seed_composites(entry)
        if history is None or len(history) < 2:
            continue
        values = list(history.values())
        measured = True
        mean = sum(values) / len(values)
        variance = sum((value - mean) ** 2 for value in values) / (len(values) - 1)
        max_variance = max(max_variance, variance)
    if not measured:
        return floor
    required = math.ceil(max_variance * (z / margin) ** 2)
    return min(cap, max(floor, required))


def reign_seed_planning(
    anchors: Iterable[object] | None,
    *,
    champion_agent_id: UUID,
    version: int,
) -> tuple[str | None, bool]:
    """``(block_hash, allow_fresh_seeds)`` for one reign, from the ledger's pins.

    Mirrors Platform's ``reign_seed_planning``: below the binding floor the
    legacy unbound derivation with fresh seeds allowed; at or above it the
    finalized block hash Platform pinned for this champion
    (``LedgerResponse.confirmation_seed_anchors``), or -- with no matching pin
    -- **no fresh seeds**, so a validator never introduces a confirmation seed
    a miner could have computed from public ids. Every input is ledger data,
    so the whole fleet plans the same family.
    """
    if not crn_block_binding_active(version):
        return (None, True)
    for anchor in anchors or ():
        if (
            getattr(anchor, "champion_agent_id", None) == champion_agent_id
            and getattr(anchor, "bench_version", None) == version
        ):
            block_hash = getattr(anchor, "anchor_block_hash", None)
            if isinstance(block_hash, str) and block_hash:
                return (block_hash, True)
    return (None, False)


def version_seed_planning(
    anchors: Iterable[object] | None, *, version: int
) -> tuple[str | None, bool]:
    """``(block_hash, allow_fresh_seeds)`` for a comparison not keyed on a champion.

    The version-bump re-score sweep hashes the whole stale set rather than one
    champion, so it binds to the version's **oldest pinned reign anchor** (the
    ledger serves them oldest first). Any finalized block nobody could know at
    submission time gives the unpredictability; agreeing on *which* one is what
    the ledger order buys. Below the floor: legacy, unbound.
    """
    if not crn_block_binding_active(version):
        return (None, True)
    for anchor in anchors or ():
        if getattr(anchor, "bench_version", None) != version:
            continue
        block_hash = getattr(anchor, "anchor_block_hash", None)
        if isinstance(block_hash, str) and block_hash:
            return (block_hash, True)
    return (None, False)


def _bounded_continual_seed_set(
    champion: LedgerEntry,
    entries: Sequence[LedgerEntry],
    *,
    current_version: int,
    ceiling: int,
    block_hash: str | None = None,
    allow_fresh_seeds: bool = True,
) -> tuple[int, ...]:
    """Most-shared durable seeds first, then fresh champion-anchored CRNs.

    ``block_hash`` / ``allow_fresh_seeds`` come from :func:`reign_seed_planning`:
    a bound reign plans fresh bound seeds, an unpinned bench v13+ reign plans
    recorded coverage only.
    """
    anchor = (
        confirmation_seeds(
            [str(champion.agent_id)],
            version=current_version,
            count=ceiling,
            block_hash=block_hash,
        )
        if allow_fresh_seeds
        else []
    )
    anchor_order = {seed: index for index, seed in enumerate(anchor)}
    coverage: dict[int, int] = {}
    for entry in entries:
        history = _entry_seed_composites(entry) or {}
        for seed in history:
            coverage[seed] = coverage.get(seed, 0) + 1
    targets = sorted(
        coverage,
        key=lambda seed: (-coverage[seed], anchor_order.get(seed, ceiling), seed),
    )[:ceiling]
    if len(targets) < ceiling:
        selected = set(targets)
        for seed in anchor:
            if seed in selected:
                continue
            targets.append(seed)
            selected.add(seed)
            if len(targets) == ceiling:
                break
    return tuple(targets)


def top5_confirmation_set(
    entries: Sequence[LedgerEntry],
    *,
    current_version: int,
    margin: float,
    dethrone_z: float,
    tail_size: int,
    baseline_seeds: int,
    max_seeds: int,
    catch_up_rate: int = 2,
    cohort_size: int | None = None,
    max_cohort_size: int = 25,
    ceiling_band_clamp: bool = False,
    statistical_band_cap: bool = False,
    confirmation_seed_anchors: Iterable[object] | None = None,
) -> Top5ConfirmationPlan | None:
    """Plan one continual champion-anchored shared-seed round.

    ``confirmation_seed_anchors`` is ``LedgerResponse.confirmation_seed_anchors``:
    at bench v13+ the champion's family is derived from its pinned finalized
    block, and with no pin yet the plan covers recorded seeds only.

    ``cohort_size`` is how many ranked agents the *platform's operator* wants
    rescored (``LedgerResponse.continual_retest_cohort_size``). ``None`` --- an
    older platform, or a stale last-known-good ledger --- plans the emission set,
    which is what this lane has always done.

    It is deliberately separate from ``tail_size``. ``tail_size`` is a frozen
    consensus constant: it sizes the participation tail that splits emissions,
    and widening it would change the weight fold on one validator only. This
    changes nothing but which agents get rescored, and the platform re-derives
    membership before it grants any lease, so a validator planning a wider round
    than the operator asked for is refused rather than obeyed.

    Ordering carries the priority the platform enforces: the champion first, then
    strict rank order, so the emission set is always claimed before the extended
    members and a 409 on rank 12 never costs the top five a slot.
    """
    scored = [
        entry
        for entry in entries
        if _effective_composite(entry) > 0.0
        and _entry_version(entry) == current_version
    ]
    if not scored:
        return None
    champion = _champion(
        scored,
        margin,
        dethrone_z,
        ceiling_band_clamp=ceiling_band_clamp,
        statistical_band_cap=statistical_band_cap,
    )
    # Never below the emission set, never above the cap: a platform that
    # reported something absurd (or a hostile one) cannot make this validator
    # spend its whole cycle on rescores, and cannot shrink the round below the
    # five members whose comparability the lane exists to maintain.
    requested = tail_size if cohort_size is None else int(cohort_size) - 1
    cohort_tail = min(max(requested, tail_size), max(1, int(max_cohort_size)) - 1)
    members = [champion, *_tail(scored, champion, cohort_tail)]
    # Size one shared target from the noisiest emission member. The extended
    # cohort consumes spare capacity but cannot inflate the statistical budget.
    emission_members = members[: tail_size + 1]
    cap = _elastic_confirmation_seed_ceiling(
        emission_members,
        margin=margin,
        z=dethrone_z,
        maximum=max_seeds,
    )
    block_hash, allow_fresh_seeds = reign_seed_planning(
        confirmation_seed_anchors,
        champion_agent_id=champion.agent_id,
        version=current_version,
    )
    full = _bounded_continual_seed_set(
        champion,
        emission_members,
        current_version=current_version,
        ceiling=cap,
        block_hash=block_hash,
        allow_fresh_seeds=allow_fresh_seeds,
    )
    champion_map = _entry_seed_composites(champion) or {}
    covered = 0
    for seed in full:
        if seed not in champion_map:
            break
        covered += 1
    target_depth = min(cap, max(covered + 1, int(baseline_seeds)))
    anchor = tuple(full[:target_depth])

    planned: list[Top5Member] = []
    rate = max(1, int(catch_up_rate))
    for member in members:
        member_map = _entry_seed_composites(member) or {}
        missing = [seed for seed in anchor if seed not in member_map]
        if not missing:
            continue
        if member.agent_id == champion.agent_id:
            seeds_to_score = missing
        else:
            member_depth = sum(1 for seed in anchor if seed in member_map)
            seeds_to_score = (
                missing if member_depth >= target_depth - 1 else missing[:rate]
            )
        planned.append(Top5Member(entry=member, seeds_to_score=tuple(seeds_to_score)))
    if not planned:
        return None
    return Top5ConfirmationPlan(
        champion=champion,
        anchor_seeds=anchor,
        members=tuple(planned),
        emission_member_ids=frozenset(member.agent_id for member in emission_members),
    )


def _paired_dethrone(
    challenger: LedgerEntry, champion: LedgerEntry, dethrone_z: float
) -> tuple[float, float, float] | None:
    """Paired dethrone statistic over the two entries' SHARED CRN seeds (P5), or
    None when they do not share at least two confirmation seeds (or ``dethrone_z
    <= 0``). Returns ``(mean_diff, champ_ref, se_diff)``:

        mean_diff = mean over shared seeds of (challenger − champion)
        champ_ref = mean of the champion's composite over those seeds
        se_diff   = SEM of the per-seed differences

    Because the confirmation sweep scores both agents on the SAME common seeds,
    the per-seed composites are paired: differencing them on each shared seed
    cancels that seed's dataset difficulty, so ``se_diff`` is strictly smaller
    than the independent-sum band ``sqrt(se_c² + se_champ²)`` whenever the two
    agents' scores are positively correlated across seeds (the norm under CRN) —
    a tighter band at the SAME confidence, without more seeds. The variance term
    also absorbs a lucky single-seed outlier (it inflates both mean_diff and
    se_diff), so the paired mean is safe here where P4 needed the median. Pure
    and deterministic: sorted shared seeds, explicit float arithmetic.

    Two bench >= 16 rows pair on composites recomputed with both owners'
    columns masked (:func:`_paired_seed_maps`); the z-test is unchanged."""
    if dethrone_z <= 0.0:
        return None
    return _paired_statistic(challenger, champion)


def _paired_seed_maps(
    a: LedgerEntry, b: LedgerEntry
) -> tuple[dict[int, float], dict[int, float]] | None:
    """The two per-seed composite maps a pairing compares, or ``None``.

    Below v16 (or for a pre-16 row against a v16 row) these are the rows' own
    confirmation maps. Two v16 rows pair only inside one
    ``(bench_version, season_id)`` and on composites recomputed with the mask
    ``{owner(A), owner(B)}`` (``dueling-bench.md`` section 3), so neither
    agent is scored on a column its own owner, or its rival's, contributed.
    """
    mask: frozenset[str] | None = None
    if _is_dueling_entry(a) and _is_dueling_entry(b):
        mask = _dueling_pair_mask(a, b)
        if mask is None:
            return None
    a_map = _entry_seed_composites(a, mask)
    b_map = _entry_seed_composites(b, mask)
    if a_map is None or b_map is None:
        return None
    return a_map, b_map


def _paired_statistic(
    challenger: LedgerEntry, champion: LedgerEntry
) -> tuple[float, float, float] | None:
    """``(mean_diff, champ_ref, se_diff)`` over at least two shared seeds."""
    maps = _paired_seed_maps(challenger, champion)
    if maps is None:
        return None
    chall_map, champ_map = maps
    common = sorted(set(chall_map) & set(champ_map))
    if len(common) < 2:
        return None
    quality_primary = _quality_primary_efficiency_active((challenger, champion))

    def _seed_score(entry: LedgerEntry, quality: float) -> float:
        if quality_primary:
            return quality
        return _efficiency_adjusted_composite(entry, quality)

    diffs = [
        _seed_score(challenger, chall_map[s]) - _seed_score(champion, champ_map[s])
        for s in common
    ]
    n = len(diffs)
    mean_diff = sum(diffs) / n
    champ_ref = sum(_seed_score(champion, champ_map[s]) for s in common) / n
    var = sum((d - mean_diff) ** 2 for d in diffs) / (n - 1)
    se_diff = math.sqrt(var / n)
    return mean_diff, champ_ref, se_diff


def _beats(
    challenger: LedgerEntry,
    champion: LedgerEntry,
    margin: float,
    dethrone_z: float,
    *,
    ceiling_band_clamp: bool = False,
    statistical_band_cap: bool = False,
    crown_gate: CrownGate | None = None,
) -> bool:
    """Whether ``challenger`` dethrones ``champion``. The lead must exceed the
    **indifference band** = max(fixed composite-point margin, statistical band).

    When both entries carry aligned per-seed confirmation composites over at
    least two SHARED CRN seeds (P5) and ``dethrone_z > 0``, the statistical term
    is a **paired** z-test (:func:`_paired_dethrone`): the lead is the mean
    per-seed difference and the statistical term is ``dethrone_z * se_diff``,
    where se_diff is the SEM of the paired differences. Pairing cancels shared
    dataset difficulty, so the band is tighter at the same confidence.

    Otherwise the **unpaired** rule applies:

        band = max(margin, min(dethrone_z * sqrt(se_challenger² + se_champion²),
                               KOTH_STATISTICAL_BAND_CAP_MULTIPLE * margin))

    a two-sample z-test that engages only when BOTH entries carry a
    ``composite_stderr`` and ``dethrone_z > 0``; with no stderr (or z=0) the band
    is exactly the fixed composite-point margin. Both statistical terms use
    :func:`_indifference_band` before version decay and the optional ceiling
    clamp. Both sides use
    :func:`_effective_composite` (the MEDIAN over confirmation seeds when present,
    else the raw composite). Pure and deterministic (consensus-safe).

    Either band is finally capped by :func:`_ceiling_capped_band` when the
    platform has activated ``ceiling_band_clamp`` for the whole fleet, so a
    near-perfect incumbent cannot demand more than the challenger can win.

    Protocol-21 quality-primary compares authoritative quality, not the
    efficiency-adjusted projection, so a 0.001 official lead cannot skip
    hysteresis merely because a factor is present.

    Under a protocol-34 ``crown_gate`` only the paired branch can dethrone,
    and only with ``crown_gate.min_shared_seeds`` shared seeds: an incumbent's
    retest-folded score is never compared with a newcomer's unretested
    three-seed canonical.

    Two bench >= 16 rows from different ``(bench_version, season_id)`` never
    dethrone each other: the crown carries over until a same-season challenger
    beats it."""
    if _dueling_incomparable(challenger, champion):
        return False
    if _duel_governs(challenger, champion, crown_gate):
        assert crown_gate is not None
        return _duel_beats(
            challenger,
            champion,
            margin,
            crown_gate=crown_gate,
            ceiling_band_clamp=ceiling_band_clamp,
        )
    if crown_gate is not None and (
        _shared_seed_count(challenger, champion) < crown_gate.min_shared_seeds
        or _paired_dethrone(challenger, champion, dethrone_z) is None
    ):
        return False
    observed_score, required_score = _dethrone_scores(
        challenger,
        champion,
        margin,
        dethrone_z,
        ceiling_band_clamp=ceiling_band_clamp,
        statistical_band_cap=statistical_band_cap,
    )
    return observed_score > required_score


def _dethrone_scores(
    challenger: LedgerEntry,
    champion: LedgerEntry,
    margin: float,
    dethrone_z: float,
    *,
    ceiling_band_clamp: bool = False,
    statistical_band_cap: bool = False,
) -> tuple[float, float]:
    """Return the observed and strictly-exceeded required challenger scores."""
    quality_primary = _quality_primary_efficiency_active((challenger, champion))
    paired = _paired_dethrone(challenger, champion, dethrone_z)
    if paired is not None:
        mean_diff, champ_ref, se_diff = paired
        base_band = _indifference_band(margin, dethrone_z * se_diff)
        band = base_band * _dethrone_band_scale(challenger, champion, champ_ref)
        band = _ceiling_capped_band(
            band, challenger, champion, champ_ref, active=ceiling_band_clamp
        )
        return champ_ref + mean_diff, champ_ref + band

    chall = _dethrone_composite(challenger, quality_primary=quality_primary)
    champ = _dethrone_composite(champion, quality_primary=quality_primary)
    band = _indifference_band(
        margin,
        _unpaired_statistical_band(challenger, champion, dethrone_z),
        capped=statistical_band_cap,
    )
    band *= _dethrone_band_scale(challenger, champion, champ)
    band = _ceiling_capped_band(
        band, challenger, champion, champ, active=ceiling_band_clamp
    )
    # Compare scores against the threshold rather than subtracting first. For
    # decimal wire values such as 0.935 and 0.930, subtraction can round an exact
    # 0.005 boundary infinitesimally upward and incorrectly defeat first-seen.
    return chall, champ + band


def _score_ceiling_deadlocked(
    challenger: LedgerEntry,
    champion: LedgerEntry,
    *,
    margin: float,
    dethrone_z: float,
    ceiling_band_clamp: bool = False,
    statistical_band_cap: bool = False,
) -> bool:
    """Whether even the challenger's maximum score cannot clear the crown."""
    observed_score, required_score = _dethrone_scores(
        challenger,
        champion,
        margin,
        dethrone_z,
        ceiling_band_clamp=ceiling_band_clamp,
        statistical_band_cap=statistical_band_cap,
    )
    quality_primary = _quality_primary_efficiency_active((challenger, champion))
    ceiling = 1.0 if quality_primary else _effective_score_ceiling(challenger)
    return observed_score <= required_score and required_score >= ceiling


def _champion(
    entries: Sequence[LedgerEntry],
    margin: float,
    dethrone_z: float = 0.0,
    *,
    ceiling_band_clamp: bool = False,
    statistical_band_cap: bool = False,
    incumbent_agent_id: UUID | None = None,
    crown_gate: CrownGate | None = None,
) -> LedgerEntry:
    """The KOTH champion of a positive-composite entry set: fold in first-seen
    order, dethroning only when a later entry clears the indifference band
    (:func:`_beats`).

    ``first_seen`` is the platform's lineage anchor — when this miner first
    reached the score the entry defends — not the winning submission's upload
    time. The distinction is invisible here and deliberately so: the validator
    folds the ledger exactly as served, and resolving an owner's family is the
    platform's job. It matters only in that a tied miner keeps its crown across
    a resubmission, which is the whole reason the anchor is served that way.

    Protocol-21 efficiency does not skip this loop. Ranking stays quality-first
    with efficiency as an exact-quality tiebreak; the crown still requires the
    challenger to clear the indifference band on authoritative quality. A
    0.001 official lead is not a dethrone.

    A protocol-34 ``crown_gate`` (:class:`CrownGate`) first enforces champion
    standing -- an opener outside the top ``standing_rank`` hands the crown to
    the best-qualified standing entry -- and then walks only standing
    challengers, each of which must win the paired comparison on at least
    ``min_shared_seeds`` shared seeds. The result is always a standing entry.
    """
    ordered = sorted(entries, key=lambda e: (e.first_seen, e.agent_id))
    # Crown incumbency (``LedgerResponse.crown_mode == "incumbent"``): the
    # previous epoch pin's champion, resolved into this pool by the platform,
    # opens the walk instead of the earliest lineage. Without it a senior
    # claimant sitting inside the band retakes the crown on every read as the
    # continual mean wobbles by a score quantum -- and clips every validator
    # that read the other side of the flip. Every other entry still has to
    # clear the band over the running champion, in the same first-seen order,
    # so ``first_seen`` keeps breaking ties among non-incumbents. An incumbent
    # that is not in the pool (bootstrap, lineage gone) is simply absent and
    # the classic walk runs; the platform never serves the id without the
    # marker, and the worker never passes it without the marker.
    incumbent = next((e for e in entries if e.agent_id == incumbent_agent_id), None)
    if incumbent is not None:
        champ = incumbent
        challengers = [e for e in ordered if e.agent_id != incumbent.agent_id]
    else:
        champ = ordered[0]
        challengers = ordered[1:]
    if crown_gate is not None:
        quality_primary = _quality_primary_efficiency_active(entries)
        ranked = sorted(
            entries,
            key=lambda e: _ranking_key(e, quality_primary=quality_primary),
        )
        standing = ranked[: max(1, crown_gate.standing_rank)]
        standing_ids = {e.agent_id for e in standing}
        if champ.agent_id not in standing_ids:
            outgoing = champ
            champ = next(
                (
                    e
                    for e in standing
                    if _crown_evidence_count(e, outgoing, crown_gate)
                    >= crown_gate.min_shared_seeds
                ),
                standing[0],
            )
        challengers = [
            e
            for e in ordered
            if e.agent_id in standing_ids and e.agent_id != champ.agent_id
        ]
    for e in challengers:
        if _beats(
            e,
            champ,
            margin,
            dethrone_z,
            ceiling_band_clamp=ceiling_band_clamp,
            statistical_band_cap=statistical_band_cap,
            crown_gate=crown_gate,
        ):
            champ = e
    return champ


def _tail(
    entries: Sequence[LedgerEntry],
    champion: LedgerEntry,
    tail_size: int,
    *,
    distinct_hotkeys: bool = False,
) -> list[LedgerEntry]:
    """The next ranked entries, optionally limited to distinct hotkeys.

    The historical fold assumes Platform's owner-deduplicated ledger cannot
    repeat a destination. Tie pooling makes that invariant defensive too, but
    only behind its activation marker so a pre-protocol-21 rollout is byte-identical
    until the operator enables the new fold.
    """
    if tail_size <= 0:
        return []
    quality_primary = _quality_primary_efficiency_active(entries)
    ranked = sorted(
        (e for e in entries if e.miner_hotkey != champion.miner_hotkey),
        key=lambda e: _ranking_key(e, quality_primary=quality_primary),
    )
    if not distinct_hotkeys:
        return _dueling_adjacent_order(ranked[:tail_size])
    distinct: list[LedgerEntry] = []
    seen_hotkeys = {champion.miner_hotkey}
    for entry in ranked:
        if entry.miner_hotkey in seen_hotkeys:
            continue
        seen_hotkeys.add(entry.miner_hotkey)
        distinct.append(entry)
        if len(distinct) == tail_size:
            break
    return _dueling_adjacent_order(distinct)


def _dueling_adjacent_order(ranked: Sequence[LedgerEntry]) -> list[LedgerEntry]:
    """Order paid tail slots by the pair-masked comparison between neighbours.

    Membership is unchanged (the reported, self-masked composite picks who is
    in the top five); only the order among the selected slots moves. Each
    adjacent pair of same-season v16 rows that share at least two pair-masked
    seeds swaps when the lower row's mean paired lead is strictly positive.
    Pairwise masks are not transitive, so the passes are bounded by the
    list length: deterministic and terminating. A list without a v16 row is
    returned exactly as given.
    """
    ordered = list(ranked)
    if not any(_is_dueling_entry(entry) for entry in ordered):
        return ordered
    for _ in range(len(ordered)):
        swapped = False
        for index in range(len(ordered) - 1):
            upper, lower = ordered[index], ordered[index + 1]
            if _dueling_pair_mask(lower, upper) is None:
                continue
            paired = _paired_statistic(lower, upper)
            if paired is not None and paired[0] > 0.0:
                ordered[index], ordered[index + 1] = lower, upper
                swapped = True
        if not swapped:
            break
    return ordered


def agents_needing_rescore(
    entries: Sequence[LedgerEntry],
    *,
    current_version: int,
    margin: float,
    tail_size: int,
    dethrone_z: float = 0.0,
    ceiling_band_clamp: bool = False,
    statistical_band_cap: bool = False,
    incumbent_agent_id: UUID | None = None,
    crown_gate: CrownGate | None = None,
) -> list[LedgerEntry]:
    """The champion + participation-tail entries scored under an **older**
    bench_version than ``current_version`` — they must be re-evaluated before the
    fold can compare them at the new version.

    Selection uses the same champion/tail logic as :func:`compute_weights`, but
    over the FULL positive-composite set (not the version filter) — on a fresh
    bump every ledger entry may be stale, and it is exactly the reigning
    champion + tail whose scores must be refreshed first so weight-setting does
    not strand on an empty current-version subset. Returns the ledger entries
    (with ``agent_id``) so the caller can request their re-evaluation.
    """
    scored = [
        e for e in entries if _effective_composite(e) > 0.0 and _dueling_fold_ready(e)
    ]
    if not scored:
        return []
    champion = _champion(
        scored,
        margin,
        dethrone_z,
        ceiling_band_clamp=ceiling_band_clamp,
        statistical_band_cap=statistical_band_cap,
        incumbent_agent_id=incumbent_agent_id,
        crown_gate=crown_gate,
    )
    rewarded = [champion, *_tail(scored, champion, tail_size)]
    return [e for e in rewarded if _entry_version(e) < current_version]


def _unpaired_band(
    challenger: LedgerEntry,
    champion: LedgerEntry,
    margin: float,
    dethrone_z: float,
    *,
    ceiling_band_clamp: bool = False,
    statistical_band_cap: bool = False,
) -> float:
    """The unpaired indifference band :func:`_beats` applies to this pair:
    ``max(margin, statistical)``, capped at the consensus multiple of margin.
    The statistical term engages only when both entries carry a stderr."""
    band = _indifference_band(
        margin,
        _unpaired_statistical_band(challenger, champion, dethrone_z),
        capped=statistical_band_cap,
    )
    champ = _dethrone_composite(
        champion,
        quality_primary=_quality_primary_efficiency_active((challenger, champion)),
    )
    return _ceiling_capped_band(
        band * _dethrone_band_scale(challenger, champion, champ),
        challenger,
        champion,
        champ,
        active=ceiling_band_clamp,
    )


def _entry_has_seeds(entry: LedgerEntry, seeds: Sequence[int]) -> bool:
    """Whether ``entry`` already carries confirmation composites for every seed
    in ``seeds`` — i.e. it has been confirmed on that exact seed set and does
    not need re-scoring. Used to keep the champion from being re-scored on its
    own anchored seeds once it already holds them."""
    have = _entry_seed_composites(entry)
    if have is None:
        return False
    return set(seeds).issubset(have.keys())


def _shares_confirmation_seeds(
    a: LedgerEntry, b: LedgerEntry, *, minimum: int = 2
) -> bool:
    """Whether the paired dethrone statistic can already decide this pair:
    both entries carry per-seed confirmation composites over at least
    ``minimum`` shared CRN seeds (two is the :func:`_paired_dethrone`
    precondition; a protocol-34 crown gate raises it)."""
    return _shared_seed_count(a, b) >= minimum


def _shared_seed_count(a: LedgerEntry, b: LedgerEntry) -> int:
    """Confirmation seeds both entries carry a validated composite for (for
    two v16 rows: a pair-masked one, inside one season)."""
    maps = _paired_seed_maps(a, b)
    if maps is None:
        return 0
    a_map, b_map = maps
    return len(set(a_map) & set(b_map))


def _duel_governs(
    challenger: LedgerEntry, champion: LedgerEntry, crown_gate: CrownGate | None
) -> bool:
    """Whether the protocol-35 title duel decides this comparison."""
    return (
        crown_gate is not None
        and crown_gate.duel_window is not None
        and _is_dueling_entry(challenger)
        and _is_dueling_entry(champion)
    )


def _entry_duel_records(
    entry: LedgerEntry, mask: frozenset[str]
) -> dict[tuple[str, int], tuple[int, float]] | None:
    """``(season_id, seed) -> (season_index, pair-masked median)`` from the
    entry's served ``duel_history``.

    A record is evidence only when it carries its own ``details.dueling``,
    scored for this entry's owner at this entry's bench version; it may come
    from any served season (the title duel accumulates across seasons).
    Anything else is dropped, never guessed.
    """
    records = getattr(entry, "duel_history", None)
    entry_report = _entry_dueling(entry)
    if not isinstance(records, (list, tuple)) or not records or entry_report is None:
        return None
    values: list[tuple[tuple[str, int, int], float]] = []
    for record in records:
        seed = getattr(record, "seed", None)
        report = getattr(record, "dueling", None)
        if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
            continue
        if not isinstance(report, DuelingReport):
            continue
        if report.owner_key != entry_report.owner_key or getattr(
            record, "bench_version", None
        ) != _entry_version(entry):
            continue
        value = report.composite(mask)
        if not math.isfinite(value) or not 0.0 <= value <= 1.0:
            continue
        values.append(
            (season_seed_key(report.season_id, report.season_index, seed), value)
        )
    collapsed = collapse_records(values)
    return collapsed or None


def _duel_statistic(
    challenger: LedgerEntry, champion: LedgerEntry, *, window: int
) -> DuelStatistic | None:
    """The windowed cross-season paired statistic for two v16 rows."""
    mask = _dueling_pair_mask(challenger, champion)
    if mask is None:
        return None
    chall = _entry_duel_records(challenger, mask)
    champ = _entry_duel_records(champion, mask)
    if chall is None or champ is None:
        return None
    quality_primary = _quality_primary_efficiency_active((challenger, champion))

    def _scored(
        entry: LedgerEntry, records: dict[tuple[str, int], tuple[int, float]]
    ) -> dict[tuple[str, int], tuple[int, float]]:
        if quality_primary:
            return records
        return {
            key: (index, _efficiency_adjusted_composite(entry, value))
            for key, (index, value) in records.items()
        }

    return duel_statistic(
        duel_pairs(_scored(challenger, chall), _scored(champion, champ), window=window)
    )


def _duel_beats(
    challenger: LedgerEntry,
    champion: LedgerEntry,
    margin: float,
    *,
    crown_gate: CrownGate,
    ceiling_band_clamp: bool = False,
) -> bool:
    """The protocol-35 title duel: ``mean_d`` must strictly exceed
    ``max(margin x decay, c(n) x se_d)`` over at least ``min_shared_seeds``
    pairs. The statistical term is never capped; the served ceiling clamp
    still bounds the whole lead, exactly as on the paired branch."""
    assert crown_gate.duel_window is not None
    stat = _duel_statistic(challenger, champion, window=crown_gate.duel_window)
    if stat is None or stat.count < crown_gate.min_shared_seeds:
        return False
    reference = stat.champion_reference
    floor = margin * _dethrone_band_scale(challenger, champion, reference)
    lead = duel_required_lead(stat, margin_floor=floor)
    if lead is None:
        return False
    lead = _ceiling_capped_band(
        lead, challenger, champion, reference, active=ceiling_band_clamp
    )
    return reference + stat.mean_difference > reference + lead


def _crown_evidence_count(a: LedgerEntry, b: LedgerEntry, crown_gate: CrownGate) -> int:
    """What ``min_shared_seeds`` counts: duel pairs under a served title duel,
    else shared confirmation seeds."""
    if _duel_governs(a, b, crown_gate):
        assert crown_gate.duel_window is not None
        stat = _duel_statistic(a, b, window=crown_gate.duel_window)
        return 0 if stat is None else stat.count
    return _shared_seed_count(a, b)


def contested_confirmation_set(
    entries: Sequence[LedgerEntry],
    *,
    current_version: int,
    margin: float,
    dethrone_z: float = 0.0,
    ceiling_band_clamp: bool = False,
    statistical_band_cap: bool = False,
    incumbent_agent_id: UUID | None = None,
    crown_gate: CrownGate | None = None,
) -> list[LedgerEntry]:
    """The champion plus the current-version challengers whose crown decision
    sits INSIDE the unpaired indifference band (the seed-luck zone) and cannot
    yet be decided by the paired statistic. Empty when no contest needs
    confirmation.

    A dethrone resolved inside the band on unpaired data can ride dataset
    difficulty: the champion's confirmation composites are a frozen draw (they
    only refresh on a bench_version bump) while a new challenger holds one
    commit-reveal seed, so neither side's luck cancels. Re-scoring both on a
    common CRN seed set gives :func:`_paired_dethrone` the shared-seed data
    that cancels difficulty, and the crown then moves (or holds) on the paired
    statistic instead of the draw.

    Selection, all over the public ledger so every validator derives the same
    set (consensus-safe):

    - champion: the fold's champion (:func:`_champion` over the full
      positive-composite set);
    - challengers: every other current-version entry whose effective composite
      sits within the unpaired band of the champion on either side
      (``|eff(challenger) − eff(champion)| <= band``) AND that does not yet
      share >= 2 confirmation seeds with the champion. Clear wins, clear
      losses, and already-settled pairs are excluded. Stale entries are
      excluded too, since refreshing them is
      :func:`agents_needing_rescore`'s job and runs first.

    Returns the champion followed by the unsettled in-band challengers
    (deterministic first-seen order), or ``[]`` when no challenger needs
    confirmation. The caller anchors the CRN seed set to the CHAMPION's agent
    id alone, not the contested set, so a newly appearing challenger is scored
    once on the champion's unchanged seeds while already-settled challengers
    keep sharing them and are never re-scored: cost is O(1) per new
    challenger, not O(cohort) per sweep.
    """
    scored = [
        e for e in entries if _effective_composite(e) > 0.0 and _dueling_fold_ready(e)
    ]
    if len(scored) < 2:
        return []
    champion = _champion(
        scored,
        margin,
        dethrone_z,
        ceiling_band_clamp=ceiling_band_clamp,
        statistical_band_cap=statistical_band_cap,
        incumbent_agent_id=incumbent_agent_id,
        crown_gate=crown_gate,
    )
    if _entry_version(champion) != current_version:
        return []
    contested = [
        e
        for e in sorted(scored, key=lambda e: (e.first_seen, e.agent_id))
        if e.agent_id != champion.agent_id
        and _entry_version(e) == current_version
        and not _dueling_incomparable(e, champion)
        and abs(
            _dethrone_composite(
                e,
                quality_primary=_quality_primary_efficiency_active((e, champion)),
            )
            - _dethrone_composite(
                champion,
                quality_primary=_quality_primary_efficiency_active((e, champion)),
            )
        )
        <= _unpaired_band(
            e,
            champion,
            margin,
            dethrone_z,
            ceiling_band_clamp=ceiling_band_clamp,
            statistical_band_cap=statistical_band_cap,
        )
        and not _shares_confirmation_seeds(
            e,
            champion,
            minimum=2 if crown_gate is None else crown_gate.min_shared_seeds,
        )
    ]
    if not contested:
        return []
    return [champion, *contested]


def apply_popi_weight_envelope(
    legacy_weights: Mapping[str, float],
    envelope: object | None,
    *,
    registered_hotkeys: Iterable[str] | None = None,
) -> tuple[dict[str, float], str, float, float]:
    """Apply Platform's ``PopiWeightEnvelope`` onto the legacy miner weight vector.

    Returns ``(resolved_weights, effective_mode, l1_diff, popi_burn_fraction)``:
    - ``envelope is None`` or ``mode == "off"``: returns ``legacy_weights``
      unchanged with ``popi_burn_fraction == 0.0``.
    - ``mode == "shadow"``: returns ``legacy_weights`` unchanged with
      ``popi_burn_fraction == 0.0`` and reports the L1 distance against the
      PoPI vector for shadow telemetry.
    - ``mode == "hybrid"``: blends ``p * popi + (1 - p) * legacy`` where
      ``p = hybrid_popi_share_bps / 10000``. Any PoPI dynamic burn
      (``envelope.burn_fraction`` or empty PoPI pool) accrues to
      ``popi_burn_fraction`` rather than overpaying miners.
    - ``mode == "enforce"``: replaces ``legacy_weights`` with the PoPI weight
      vector (filtered to ``registered_hotkeys`` when provided) and surfaces
      ``envelope.burn_fraction`` (or ``1.0`` when no registered PoPI miners
      exist) so unused emission capacity routes to the burn UID.
    """
    legacy = {
        hk: float(w)
        for hk, w in legacy_weights.items()
        if isinstance(w, (int, float))
        and not isinstance(w, bool)
        and math.isfinite(w)
        and w > 0.0
    }
    if envelope is None:
        return legacy, "off", 0.0, 0.0

    mode = getattr(envelope, "mode", "off")
    if mode not in ("off", "shadow", "hybrid", "enforce") or mode == "off":
        return legacy, "off", 0.0, 0.0

    raw_burn = getattr(envelope, "burn_fraction", 0.0)
    if (
        isinstance(raw_burn, (int, float))
        and not isinstance(raw_burn, bool)
        and math.isfinite(raw_burn)
        and 0.0 <= float(raw_burn) <= 1.0
    ):
        env_burn = float(raw_burn)
    else:
        env_burn = 0.0

    raw_popi = getattr(envelope, "weights", None)
    if not isinstance(raw_popi, Mapping):
        raw_popi = {}
    allowed = set(registered_hotkeys) if registered_hotkeys is not None else None
    popi_clean = {
        str(hk): float(w)
        for hk, w in raw_popi.items()
        if isinstance(hk, str)
        and hk
        and (allowed is None or hk in allowed)
        and isinstance(w, (int, float))
        and not isinstance(w, bool)
        and math.isfinite(w)
        and w > 0.0
    }
    popi_total = sum(popi_clean.values())
    popi_norm = (
        {hk: w / popi_total for hk, w in popi_clean.items()} if popi_total > 0.0 else {}
    )
    popi_paid_share = 1.0 - env_burn if (popi_total > 0.0 and env_burn < 1.0) else 0.0

    legacy_total = sum(legacy.values())
    legacy_norm = (
        {hk: w / legacy_total for hk, w in legacy.items()} if legacy_total > 0.0 else {}
    )
    all_keys = set(legacy_norm) | set(popi_norm)
    l1_diff = sum(
        abs(popi_norm.get(hk, 0.0) - legacy_norm.get(hk, 0.0)) for hk in all_keys
    )

    if mode == "shadow":
        return legacy, "shadow", l1_diff, 0.0

    if mode == "enforce":
        if not popi_norm or popi_paid_share <= 0.0:
            return {}, "enforce", l1_diff, 1.0
        return popi_norm, "enforce", l1_diff, env_burn

    # mode == "hybrid"
    bps = getattr(envelope, "hybrid_popi_share_bps", 5000)
    if (
        not isinstance(bps, int)
        or isinstance(bps, bool)
        or not 0 <= bps <= BASIS_POINT_SCALE
    ):
        bps = 5000
    popi_frac = bps / BASIS_POINT_SCALE
    legacy_frac = 1.0 - popi_frac

    if not legacy_norm:
        if popi_frac > 0.0 and popi_norm and popi_paid_share > 0.0:
            return popi_norm, "hybrid", l1_diff, env_burn
        return {}, "hybrid", l1_diff, 1.0

    popi_paid = popi_frac * popi_paid_share if popi_norm else 0.0
    legacy_paid = legacy_frac
    total_paid = legacy_paid + popi_paid
    if total_paid <= 0.0:
        return {}, "hybrid", l1_diff, 1.0

    blended: dict[str, float] = {}
    for hk in sorted(all_keys):
        val = (
            popi_paid * popi_norm.get(hk, 0.0) + legacy_paid * legacy_norm.get(hk, 0.0)
        ) / total_paid
        if val > 0.0:
            blended[hk] = val

    effective_burn = min(1.0, max(0.0, 1.0 - total_paid))
    return blended, "hybrid", l1_diff, effective_burn
