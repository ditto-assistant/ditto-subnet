"""The validator epoch loop: queue -> score -> weights.

One sweep: pull agents in ``evaluating`` from the platform, score each through
dittobench-api (by presigned tarball URL), and report the signed score back.
Weight-setting is **decoupled** from that sweep: weights are recomputed from the
platform's persistent best-score *ledger* (``/scoring/scores``) and set every
epoch — even when nothing new was scored — via the KOTH+ATH mechanism. This is
the fix for the one-epoch-weight bug: the old loop built weights only from the
current ``evaluating`` set, so a scored agent (which leaves that queue) was
zeroed the next epoch. Failures scoring one agent are logged and skipped — one
bad submission must not stall the sweep or block weight-setting for everyone.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import logging
import math
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable
from uuid import UUID, uuid4

from ditto.api_models.benchmark_capacity import (
    ActiveBenchmarkSlot,
    BenchmarkAdmission,
    BenchmarkCapacity,
)
from ditto.api_models.benchmark_progress import (
    BenchmarkProgress,
    BenchmarkProgressStage,
)
from ditto.api_models.confirmation_progress import (
    ConfirmationProgress,
    ConfirmationProgressStage,
)
from ditto.api_models.generator_ledger import GeneratorLedgerResponse
from ditto.api_models.generator_round_validator import (
    GENERATOR_ROUND_BENCH_VERSIONS,
    LEGACY_SCORER_ROUND_BENCH_VERSIONS,
    GeneratorRoundCaseResult,
    GeneratorRoundJobResponse,
)
from ditto.api_models.model_context_ledger import ModelContextLedgerResponse
from ditto.api_models.model_training_ledger import ModelTrainingLedgerResponse
from ditto.api_models.router_ledger import RouterLedgerResponse
from ditto.api_models.stack_health import ValidatorStackHealth
from ditto.api_models.system_health import HostSpecs
from ditto.api_models.validator import (
    BenchmarkRuntimeSettings as BenchmarkRuntimeSettingsModel,
)
from ditto.api_models.validator import (
    ConfirmationDatasetPin,
    HarnessMemoryTelemetry,
    ValidatorHeartbeatRequest,
    ValidatorHeartbeatResponse,
    ValidatorRuntimeState,
)
from ditto.api_models.validator import (
    JobResponse as JobResponseModel,
)
from ditto.api_models.validator_capabilities import (
    ScorerBenchmarkCapability,
    ScorerLivenessProbe,
)
from ditto.api_models.validator_confirmation import (
    V9ConfirmationCompletionReport,
    V9ConfirmationJobResponse,
    V9ConfirmationLongMemDiagnostics,
    V9ConfirmationScorerReadiness,
)
from ditto.api_models.validator_weights_fold import (
    WeightsFold,
    weights_vector_digest,
)
from ditto.chain import ChainError
from ditto.validator.build_info import validator_build_info
from ditto.validator.cathedral_verify import (
    CathedralVerifier,
    parse_cathedral_verify_mode,
)
from ditto.validator.config import TOP5_MAX_CONFIRMATION_SEEDS, lease_budget_seconds
from ditto.validator.crn import (
    confirmation_seeds,
    crn_block_binding_active,
    crn_seed,
)
from ditto.validator.dittobench import (
    SUPPORTED_BENCH_VERSIONS,
    DuelingSlice,
    DuelingSliceError,
    dueling_slice_from_lease,
)
from ditto.validator.errors import (
    DittobenchError,
    LeaseDeadlineError,
    LeaseRevokedError,
    PlatformError,
    PlatformHeartbeatRequiredError,
    PlatformInfrastructureError,
    PlatformRetryLaterError,
    PlatformTransientError,
    SandboxOomError,
    ScoreSubmissionUnresolvedError,
    ValidatorInfrastructureError,
    WeightSubmissionError,
    container_log_tail,
    failure_detail,
    harness_memory_of,
)
from ditto.validator.lease_roster import (
    RosterUnknown,
    plan_cancellations,
    read_roster,
)
from ditto.validator.onchain_seed import seed_matches
from ditto.validator.resource_gate import (
    DEFAULT_RESOURCE_CEILINGS,
    ConstrainedResource,
    ResourceCeilings,
)
from ditto.validator.round_commitments import RoundCommitmentPublisher
from ditto.validator.signing import (
    rebuild_v9_confirmation_evidence_root,
    sign_heartbeat,
    sign_score,
    sign_score_payout,
    sign_v9_confirmation_bundle,
)
from ditto.validator.stack_health import fallback_stack_health
from ditto.validator.stack_identity import (
    bind_observed_scorer_identity,
    validator_capabilities_and_stack,
)
from ditto.validator.telemetry import (
    ConfirmationFailureStat,
    ConfirmationLongMemDiagnosticsStat,
    ScoredAgentStat,
    SweepStats,
    TelemetryConfig,
    ValidatorTelemetry,
    scored_agent_stat,
)
from ditto.validator.tracks import (
    TRACK_GENERATOR,
    TRACK_MEMORY,
    TRACK_MODEL_CONTEXT,
    TRACK_MODEL_TRAINING,
    MemoryFoldParams,
    TrackFoldInputs,
    TrackRegistry,
    TrackState,
    build_default_registry,
)
from ditto.validator.transform_audit import (
    ALPHA,
    brittleness_pvalue,
    brittleness_signature,
    pool_audit_pairs,
)
from ditto.validator.treasury_weights import (
    TreasuryWeightAuthority,
    configured_treasury_approval,
    fold_treasury_weights,
)
from ditto.validator.update_control import write_update_state
from ditto.validator.updater_status import collect_updater_status
from ditto.validator.weights import (
    DEFAULT_BENCH_VERSION,
    CrownGate,
    _entry_has_seeds,
    agents_needing_rescore,
    apply_miner_emission_cap,
    apply_popi_weight_envelope,
    blend_track_weights,
    cathedral_bundle_refs,
    cathedral_fold_dropped,
    contested_confirmation_set,
    dueling_fold_dropped,
    filter_cathedral_verified,
    filter_weight_confirmed,
    owner_burn_destination_required,
    reign_seed_planning,
    resolve_miner_emission_share,
    resolve_model_context_rank_shares,
    resolve_model_training_rank_shares,
    resolve_track_shares,
    select_champion,
    split_unpaid_share,
    track_allocated_share,
    version_seed_planning,
)
from ditto_screening_protocol.bench_v9 import supports_confirmation
from ditto_screening_protocol.confirmation import CAPABILITY_ORDER
from ditto_screening_protocol.confirmation_transport import (
    CONFIRMATION_FAILURE_CLASS_VALUES,
    CONFIRMATION_SCORER_FAILURE_CLASS_VALUES,
)
from ditto_screening_protocol.dueling import is_dueling_bench_version
from ditto_screening_protocol.runtime_envelope import runtime_envelope
from ditto_screening_protocol.treasury import TreasuryLedgerPin
from ditto_screening_protocol.treasury_approval import (
    verify_follower_policy_approval,
)
from ditto_screening_protocol.treasury_enforcement import (
    EnforcingTreasuryPin,
    TreasuryFleetMember,
    TreasuryWeightCapability,
    require_treasury_weight_authority,
    treasury_follower_capability,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ditto.api_models.system_health import SystemMetrics
    from ditto.api_models.validator import (
        BenchmarkRuntimeSettings,
        FailJobReason,
        JobResponse,
        LedgerEntry,
        LedgerResponse,
        ScoreReport,
    )
    from ditto.chain import ChainClient
    from ditto.system_health import SystemMetricsCollector
    from ditto.validator.config import ValidatorConfig
    from ditto.validator.dittobench import (
        DittobenchClient,
        DittobenchProgressSnapshot,
        InferenceBrokerSession,
        ProgressCallback,
    )
    from ditto.validator.platform import PlatformClient
    from ditto.validator.stack_health import StackHealthCollector

from ditto.validator.platform import last_job_decline_reason
from ditto.validator.weight_receipts import WeightReceiptRelay

logger = logging.getLogger(__name__)


def _supports_bench_version(bench_version: int | None) -> bool:
    """Return whether this validator can execute a platform-issued contract."""

    return bench_version in SUPPORTED_BENCH_VERSIONS


def _runs_generator_round_version(
    bench_version: int | None,
    scorer_round_versions: tuple[int, ...] = LEGACY_SCORER_ROUND_BENCH_VERSIONS,
) -> bool:
    """Whether a round job at ``bench_version`` is executable here: a round
    contract (the pack grading policies) this validator supports and its
    scorer's round mode runs (``generator-round-bench-<n>``; a scorer that
    advertises none runs only v13 rounds)."""

    return (
        bench_version in GENERATOR_ROUND_BENCH_VERSIONS
        and bench_version in scorer_round_versions
        and _supports_bench_version(bench_version)
    )


def _ledger_ceiling_band_clamp(ledger: LedgerResponse) -> bool:
    """Whether Platform has activated the ceiling-aware dethrone band fleet-wide.

    Absent on an older Platform, and withheld until every recently-live weight
    setter reports protocol 24, so the whole fleet folds the same band in the
    same epoch. Fails closed to the historical uncapped band.
    """
    return getattr(ledger, "dethrone_band_mode", None) == "headroom_capped"


def _ledger_statistical_band_cap(ledger: LedgerResponse) -> bool:
    """Use the protocol-29 cap only when the served pin activates it."""
    return getattr(ledger, "statistical_band_mode", None) == "capped"


def _ledger_crown_gate(ledger: LedgerResponse) -> CrownGate | None:
    """The protocol-34 crown rules when the served ledger carries them.

    Platform withholds ``crown_gate`` until the operator selects it and every
    recently-live weight setter reports v34, so the whole fleet starts gating
    the crown in the same epoch. A missing or out-of-range marker is treated
    as absent by every validator identically and folds the pre-34 walk.
    """
    served = getattr(ledger, "crown_gate", None)
    if served is None:
        return None
    min_seeds = getattr(served, "min_dethrone_confirmations", None)
    standing = getattr(served, "champion_standing_rank", None)
    if (
        isinstance(min_seeds, bool)
        or isinstance(standing, bool)
        or not isinstance(min_seeds, int)
        or not isinstance(standing, int)
        or not 2 <= min_seeds <= TOP5_MAX_CONFIRMATION_SEEDS
        or not 1 <= standing <= 5
    ):
        return None
    # Protocol 35: a served title-duel window. Out of range reads as absent, so
    # every validator falls back to the protocol-34 gate identically.
    window = getattr(served, "duel_window_pairs", None)
    duel_window = (
        window
        if isinstance(window, int)
        and not isinstance(window, bool)
        and 2 <= window <= TOP5_MAX_CONFIRMATION_SEEDS
        else None
    )
    return CrownGate(
        min_shared_seeds=min_seeds, standing_rank=standing, duel_window=duel_window
    )


def _ledger_rank_shares(
    ledger: LedgerResponse, legacy: tuple[float, ...]
) -> tuple[float, ...]:
    """The protocol-31 operator payout curve when the served ledger carries one.

    Platform withholds ``rank_shares`` until every recently-live weight setter
    reports v31, so the whole fleet switches curves in the same epoch. A curve
    the fold could not use (wrong length, non-positive, or not summing to one)
    is ignored rather than raised: every validator ignores it identically and
    keeps folding ``legacy``.
    """
    served = getattr(ledger, "rank_shares", None)
    if not served:
        return legacy
    shares = tuple(float(share) for share in served)
    if (
        len(shares) != len(legacy)
        or any(not math.isfinite(share) or share <= 0.0 for share in shares)
        or not math.isclose(sum(shares), 1.0, rel_tol=0.0, abs_tol=1e-12)
    ):
        return legacy
    return shares


def _ledger_crown_incumbent(ledger: LedgerResponse) -> UUID | None:
    """The served incumbent the fold defends, or ``None`` for the classic walk.

    Present only on an epoch-pinned ledger whose ``crown_mode`` is
    ``incumbent`` -- withheld until every recently-live weight setter reports
    protocol 27 and the operator has enabled the policy. An id without the
    marker, or a marker without an id, is treated as absent, so a partial or
    older Platform response folds exactly as before.
    """
    if getattr(ledger, "crown_mode", None) != "incumbent":
        return None
    incumbent = getattr(ledger, "crown_incumbent_agent_id", None)
    return incumbent if isinstance(incumbent, UUID) else None


def _ledger_provisional_incumbent(ledger: LedgerResponse) -> LedgerEntry | None:
    """The held incumbent the fold crowns but does not pay, or ``None``.

    Served only on an epoch pin under ``crown_mode: incumbent`` whose incumbent's
    artifact the terminal-review emission gate withholds -- and only once every
    recently-live weight setter reports protocol 28. It must be the served crown
    incumbent and must not also be a payable entry; anything else is treated as
    absent, so a partial or older Platform response folds exactly as protocol 27.
    """
    provisional = getattr(ledger, "provisional_incumbent", None)
    incumbent = _ledger_crown_incumbent(ledger)
    if (
        provisional is None
        or incumbent is None
        or getattr(provisional, "agent_id", None) != incumbent
        or any(entry.agent_id == incumbent for entry in ledger.entries)
    ):
        return None
    return provisional


def _ledger_unpaid_fractions(ledger: LedgerResponse) -> dict[UUID, float]:
    """The protocol-36 unpaid fraction of each named paid slot (#2911).

    Platform serves the map only once every recently-live weight setter reports
    v36, so the whole fleet burns the same fractions in the same epoch. It is
    all-or-nothing: a key that is not a payable entry, or a value that is not a
    finite float in ``(0, 1]``, makes the whole map unusable. Like a malformed
    payout curve (:func:`_ledger_rank_shares`), every validator then ignores it
    identically and folds exactly as protocol 35, paying every slot in full.
    """
    served = getattr(ledger, "unpaid_fractions", None)
    if not served:
        return {}
    payable = {entry.agent_id for entry in ledger.entries}
    fractions: dict[UUID, float] = {}
    for agent_id, fraction in served.items():
        if (
            not isinstance(agent_id, UUID)
            or agent_id not in payable
            or isinstance(fraction, bool)
            or not isinstance(fraction, (int, float))
            or not math.isfinite(fraction)
            or not 0.0 < fraction <= 1.0
        ):
            logger.warning(
                "ledger unpaid_fractions is unusable (%s -> %r); folding every "
                "slot paid in full",
                agent_id,
                fraction,
            )
            return {}
        fractions[agent_id] = float(fraction)
    return fractions


def _receipt_provenance_ready(ledger: Any) -> bool:
    """True when the ledger can take the Pylon receipt path.

    ``submit`` falls back to ordinary ``put_weights`` when any of these is
    missing, and that path is not deduplicated by request id.
    """
    digest = getattr(ledger, "ledger_digest", None)
    return (
        getattr(ledger, "ledger_snapshot_id", None) is not None
        and getattr(ledger, "epoch_index", None) is not None
        and isinstance(digest, str)
        and len(digest) == 64
    )


def _ledger_weight_entries(ledger: LedgerResponse) -> list[LedgerEntry]:
    """The pool the KOTH fold reads: payable entries plus any provisional
    incumbent, through the same confirmation filter."""
    provisional = _ledger_provisional_incumbent(ledger)
    return filter_weight_confirmed(
        [*ledger.entries, provisional] if provisional is not None else ledger.entries,
        enforce=ledger.v9_confirmation_mode == "enforce",
    )


def _ledger_active_bench_version(ledger: LedgerResponse) -> int | None:
    """Return Platform's rollout authority, or fail closed for retest work.

    Older Platform versions omit the additive field. Inferring from ledger rows
    is unsafe during a rollout because the highest row can legitimately remain
    on the previous benchmark until the frozen cohort settles.
    """

    bench_version = ledger.active_bench_version
    if not _supports_bench_version(bench_version):
        logger.warning(
            "ledger omitted or advertised unsupported active benchmark version %r; "
            "skipping version-sensitive autonomous work",
            bench_version,
        )
        return None
    return bench_version


_DRAIN_HEARTBEAT_SECONDS = 5.0
# While a drain waits for in-flight work, keep this hotkey's Platform heartbeat
# fresh. Active runs already heartbeat every _ACTIVE_HEARTBEAT_SECONDS; this
# covers waits with nothing running, such as an unresolved ticket hand-back.
_DRAIN_QUIESCENCE_HEARTBEAT_SECONDS = 30.0
# How often the quiescence wait logs what still holds the drain open.
_DRAIN_QUIESCENCE_REPORT_SECONDS = 300.0
_BOOTSTRAP_SELF_RESUME_SECONDS = 30.0

# A transient chain/Pylon failure setting weights is retried a few times within
# the epoch; the ledger is durable so the next epoch recovers regardless.
# Retries back off exponentially (base * 2**(attempt-1)); a rate-limit
# rejection uses the longer block-time base since retrying inside the same
# block is a guaranteed second rejection.
_WEIGHT_SET_ATTEMPTS = 3
_WEIGHT_SET_RETRY_SECONDS = 2.0
_WEIGHT_SET_RATE_LIMIT_RETRY_SECONDS = 12.0

# Substrate block time; converts the chain's block-denominated
# ``weights_rate_limit`` into the loop's seconds-denominated cadence.
_BLOCK_SECONDS = 12.0
# A commit submitted this close to the epoch boundary can be included on the
# far side of it, where it belongs to the next epoch and the current epoch's
# Pylon task is expired. Defer such a commit to the next anchored window.
_BOUNDARY_INCLUSION_MARGIN_BLOCKS = 6
# Blocks after the chain's LastEpochBlock at which weights are committed, fixed
# for the whole managed fleet on purpose: it is not an operator setting.
#
# Under commit-reveal every commit made in epoch N reveals at the boundary that
# ends N (plus drand's three-block security offset), so *when* inside the epoch
# a validator commits does not change which fold its weights enter. It does
# change which ledger it reads, and because Subtensor stores the commit block
# as LastUpdate, a cadence anchored on LastUpdate plus the tempo drifts a block
# or two later every epoch until it crosses the boundary and skips a fold.
# Anchoring on the boundary gives every managed validator one shared, stable
# phase, so they all sample the ledger at the same point of the epoch. Late in
# the epoch is safer than early: less wall-clock drift accumulates between the
# commit and the boundary pulse, while 90 blocks still leave far more than the
# 100-block rate-limit window for inclusion. Any host-specific value would
# reintroduce exactly the ledger-read skew this exists to remove.
_WEIGHT_COMMIT_OFFSET_BLOCKS = 270
# How long a platform-served last-known-good pin may still be committed.
# Inside the bound, each chain epoch gets its own weight request so LastUpdate
# keeps moving through a multi-hour outage. Past it, the snapshot is too old
# to keep paying from, and weights are left unchanged. ActivityCutoff on SN118
# is about 16.7h, so this stays inside one activity window.
MAX_STALE_LEDGER_AGE_SECONDS = 6 * 60 * 60

# Substrings that identify a chain rate-limit rejection across the surfaces we
# submit through (subtensor's ``SettingWeightsTooFast`` error, SDK / Pylon
# message variants).
_RATE_LIMIT_MARKERS = ("rate limit", "ratelimit", "too fast", "toofast")

# Keep a validator visibly online throughout a long full benchmark. This is a
# protocol cadence, not an operator tuning knob.
_ACTIVE_HEARTBEAT_SECONDS = 10.0
# OpenRouter shortens case latency, so publish aggregate count motion promptly.
# Stage transitions still publish immediately.
_PROGRESS_UPDATE_SECONDS = 5.0
# Active ticket work must never wait on the platform client's normal HTTP timeout.
_ACTIVE_TELEMETRY_TIMEOUT_SECONDS = 2.0
# The caller stops waiting after the short budget above, but that must not cancel
# a signed snapshot already on its way to the platform.  Capability probes and a
# burst of sibling slots can legitimately take longer than two seconds.  Keep
# the send alive in the background under this separate hard bound so telemetry
# remains fail-open without leaking a hung task forever.
_ACTIVE_TELEMETRY_HARD_TIMEOUT_SECONDS = 30.0
# Hard bound on the signed ticket hand-back. It is reached from the lease-abort
# path with only ``LEASE_REPORT_MARGIN_SECONDS`` (120s) left, and it shares that
# margin with the scorer-run cancellation (``_CANCEL_TIMEOUT_SECONDS``, 15s):
# 15 + 30 leaves ~75s of headroom, so the two together cannot exhaust it. There
# is nothing to gain from sizing it above the HTTP client's own 30s
# per-request default, and the platform rejects a signed validator request
# older than two minutes, so a report prepared at the abort point has to land
# well inside that window regardless.
_FAIL_REPORT_TIMEOUT_SECONDS = 30.0
# Bound on the best-effort work behind an accepted score: publishing the signed
# transcript (up to the platform's 32 MiB cap). Once the score is accepted the
# lease budget no longer bounds the slot (#2966), so this is what stops a hung
# upload from holding it. The score already stands; a lost upload only costs
# the public artifact.
_POST_SCORE_TIMEOUT_SECONDS = 300.0
# Bound on everything the slot still does for a lease once its score is
# accepted: the transcript upload above, stopping the run's heartbeat, the
# final ``polling`` heartbeat and closing the inference session. Acceptance
# moves the lease bound here instead of lifting it, so no await after an
# accepted score can hold the slot -- and, through the sweep's
# ``asyncio.gather``, every sibling -- indefinitely. If it fires, the accepted
# score is still returned: nothing is handed back for a scored ticket.
_POST_SCORE_LEASE_SECONDS = _POST_SCORE_TIMEOUT_SECONDS + 60.0
# Hard bound on an in-flight score submission, past the ticket deadline. The
# lease budget ends a reporting margin before the deadline, too early for a
# request Platform may already have committed (#2966), and the per-request HTTP
# timeout never fires for a peer that answers slowly but never finishes.
# ``submit_score`` starts its last replay at least _SCORE_SUBMIT_DEADLINE_MARGIN
# before the deadline, so this grace only absorbs host/Platform clock skew and
# a slow final answer.
_SCORE_SUBMIT_GRACE_SECONDS = 120.0
# Keep a successfully reported generic failure visible through at least one
# progress reporting interval. A new ticket supersedes it immediately.
_FAILED_PROGRESS_MIN_VISIBLE_SECONDS = 60.0

# Allowlisted confirmation failure classes. The protocol hand-back reason is
# deliberately coarse (four values), so a repeatable lane break is invisible
# fleet-wide: the exception survives only in one validator's host logs, which
# nobody can read for a managed or third-party validator. These slugs are the
# smallest thing that localizes the boundary without becoming an error-string
# channel — the exception TYPE only, never its message, and an explicit
# "unclassified" bucket rather than a passthrough of an unknown name.
CONFIRMATION_FAILURE_CLASSES: dict[str, str] = {
    "SandboxOomError": "sandbox_oom",
    "LeaseRevokedError": "lease_revoked",
    "ValidatorInfrastructureError": "validator_infrastructure",
    "PlatformInfrastructureError": "platform_infrastructure",
    "DittobenchError": "dittobench",
    "PlatformError": "platform",
    "ValidatorError": "validator",
    "ValidationError": "evidence_schema",
    "TimeoutError": "timeout",
    "ClientError": "transport",
    "ClientResponseError": "transport",
    "ClientConnectorError": "transport",
    "ServerTimeoutError": "timeout",
}
_UNCLASSIFIED_CONFIRMATION_FAILURE = "unclassified"
_DITTOBENCH_CONFIRMATION_FAILURE = CONFIRMATION_FAILURE_CLASSES["DittobenchError"]

# These slugs are now persisted by Platform and shown to operators, so they are
# a wire contract, not local telemetry. Fail at import if this map ever emits a
# value the shared allowlist does not accept: a drifted slug would be rejected
# by Platform's signature-bound model at the exact moment a failure needed
# reporting, turning one diagnosable break into a silent one.
assert set(CONFIRMATION_FAILURE_CLASSES.values()) | {
    _UNCLASSIFIED_CONFIRMATION_FAILURE
} <= set(CONFIRMATION_FAILURE_CLASS_VALUES)

# The map above classifies an exception TYPE, which is the right instrument for
# a failure raised in this process and the wrong one for a failure raised in the
# scorer: the whole scorer arrives as ``DittobenchError``, so every distinct
# break it reports -- seeding, the harness run, provider accounting -- collapses
# into one slug. The scorer already classifies itself, and
# ``ConfirmationScorerError`` carries that class up from the response headers;
# this set is what the reporter will forward unchanged. Anything outside it
# falls back to the type-derived class rather than widening the wire contract
# from the far side of an HTTP boundary.
_SCORER_CONFIRMATION_FAILURE_CLASSES = frozenset(
    CONFIRMATION_SCORER_FAILURE_CLASS_VALUES
)


def _ledger_seed_anchors(ledger: LedgerResponse) -> list[object]:
    """Platform's pinned finalized-block reign anchors, or ``[]`` on an older
    platform. Read via getattr so a stale last-known-good ledger stays valid."""
    anchors = getattr(ledger, "confirmation_seed_anchors", None)
    return list(anchors) if isinstance(anchors, (list, tuple)) else []


def _binding_enforced(config: object) -> bool:
    """Whether a missing reign pin at a binding version defers a
    validator-derived lane (``enforce``) or falls it back to the legacy
    unbound family with a warning (``observe``, the v13.0 default). Read
    defensively: a config without the field is the observe posture."""
    posture = getattr(config, "crn_block_binding_posture", "observe")
    return isinstance(posture, str) and posture.strip().lower() == "enforce"


def _confirmation_pin_binding_mismatch(
    pins: Sequence[ConfirmationDatasetPin], *, bench_version: int | None
) -> ConfirmationDatasetPin | None:
    """The first pin whose finalized-block binding does not re-derive its seed.

    A bound pin must satisfy ``seed == crn_seed([anchor_agent_id],
    version=bench_version, k=seed_index, block_hash=seed_block_hash)``; a
    partially bound pin (some binding fields, not all) is a mismatch too. A pin
    with no binding fields is legacy and is not checked here. ``None`` means
    every pin re-derives.

    This proves the seed is *consistent with the pin Platform served*, the
    same trust model as the P2 ``derive_validator_seed`` check: the validator
    does not read ``seed_block_hash`` back from the chain, so it agrees with
    Platform's pin, not independently with the chain. Verifying the pin
    against the chain is a separate follow-up (see ``crn.py``).
    """
    for pin in pins:
        fields = (
            pin.anchor_agent_id,
            pin.seed_index,
            pin.seed_block,
            pin.seed_block_hash,
        )
        if all(field is None for field in fields):
            continue
        if any(field is None for field in fields) or bench_version is None:
            return pin
        assert pin.anchor_agent_id is not None
        assert pin.seed_index is not None
        assert pin.seed_block_hash is not None
        expected = crn_seed(
            [str(pin.anchor_agent_id)],
            version=bench_version,
            k=pin.seed_index,
            block_hash=pin.seed_block_hash,
        )
        if expected != pin.seed:
            return pin
    return None


def _season_seed_matches(job: object) -> bool:
    """Whether a season-scoped quorum seed (protocol 35) re-derives.

    A title-duel quorum run scores a dueling season's shared seed, the same
    champion-anchored CRN family a confirmation pin names, so it is verified
    the same way: ``seed == crn_seed([seed_anchor_agent_id],
    version=bench_version, k=seed_index, block_hash=dataset_seed_block_hash)``.
    Any missing binding field is a mismatch: a season seed is never accepted
    unverified, unlike a pre-derivation agent seed.
    """
    seed = getattr(job, "seed", None)
    anchor = getattr(job, "seed_anchor_agent_id", None)
    index = getattr(job, "seed_index", None)
    block_hash = getattr(job, "dataset_seed_block_hash", None)
    version = getattr(job, "bench_version", None)
    if seed is None or anchor is None or index is None or not block_hash:
        return False
    if version is None or not crn_block_binding_active(int(version)):
        return False
    return (
        crn_seed(
            [str(anchor)], version=int(version), k=int(index), block_hash=block_hash
        )
        == seed
    )


def confirmation_failure_class(error: BaseException) -> str:
    """Map an exception to an allowlisted, low-cardinality failure slug.

    Prefers a class the trusted scorer assigned itself, because the alternative
    for those is ``dittobench`` -- true, and true of every scorer failure there
    has ever been, which is why a repeatable lane break stayed invisible outside
    one host's logs. Otherwise walks the MRO so a subclass of a known error
    still classifies, and falls back to ``unclassified`` rather than leaking an
    arbitrary type name.

    The forwarded value is re-checked against the shared allowlist here rather
    than trusted from the header: the admission gate and the thing that gets
    signed must be the same decision, and an unrecognized slug has to degrade to
    the type-derived class instead of failing the hand-back it is attached to.
    """
    scorer_class = getattr(error, "scorer_failure_class", None)
    if (
        isinstance(scorer_class, str)
        and scorer_class in _SCORER_CONFIRMATION_FAILURE_CLASSES
    ):
        return scorer_class
    for klass in type(error).__mro__:
        slug = CONFIRMATION_FAILURE_CLASSES.get(klass.__name__)
        if slug is not None:
            return slug
    return _UNCLASSIFIED_CONFIRMATION_FAILURE


def confirmation_failure_status(error: BaseException) -> int | None:
    """The scorer's bounded status, or ``None`` when it assigned no class.

    Returns ``None`` -- never ``0`` -- for anything the scorer did not classify.
    ``0`` is the scorer's own value for "the boundary broke before a status
    existed", so substituting it for absence would invent a measurement.
    """
    if confirmation_failure_class(error) not in _SCORER_CONFIRMATION_FAILURE_CLASSES:
        return None
    status = getattr(error, "scorer_failure_status", None)
    if isinstance(status, int) and not isinstance(status, bool) and 0 <= status <= 599:
        return status
    return None


_RESOURCE_SLOT_RECOVERY_SECONDS = 10 * 60.0
# How long a slot that found an empty queue waits before polling again, while a
# sibling slot is still executing a lease. It only bounds how quickly free
# capacity notices that the queue refilled; the platform's cap, not this, decides
# how many slots actually receive tickets. Short enough that a quorum opening is
# picked up promptly, long enough that seven idle slots are not a poll storm.
_IDLE_SLOT_REPOLL_SECONDS = 15.0
# Platform refuses ``/validator/job`` once the last accepted heartbeat is older
# than its compatibility window (300s by default). Idle slots re-poll inside one
# sweep without heartbeating, so refresh before a claim once the last accepted
# heartbeat is this old: under half the window, leaving room for a slow request.
_JOB_HEARTBEAT_REFRESH_SECONDS = 120.0
# An idle sweep ends once no lease has run for this long. Idle slots re-poll
# while sibling claims are in flight, and with eight slots and slow polls some
# claim almost always is, so without this bound an idle sweep never ends and
# never re-dispatches its once-per-sweep retest lane. Until the heartbeat refresh
# above, the stale-heartbeat 428 ended these sweeps at about this age.
_IDLE_SWEEP_MAX_SECONDS = 300.0
# How many consecutive transient 503 + ``Retry-After`` job refusals one slot
# rides out before either cooling down (while siblings hold the sweep open) or
# ending an idle sweep. Measured v20 dueling slice builds take 93-262s
# (Retry-After: 15s), so 24 waits (~6 minutes) comfortably outlast a fresh
# slice build instead of stranding free slots at 90s.
_JOB_RETRY_LATER_MAX_CONSECUTIVE = 24
# Tight cap for terminal/operator-review 503 refusals (failed/pruned slices
# that answer with ``Retry-After: 300`` or ``operator review required``) so a
# broken season isolates quickly instead of spinning.
_JOB_OPERATOR_REVIEW_RETRY_LATER_MAX_CONSECUTIVE = 3
_JOB_RETRY_LATER_OPERATOR_REVIEW_THRESHOLD_SECONDS = 300.0
_JOB_RETRY_LATER_OPERATOR_REVIEW_MARKERS = (
    "operator review required",
    "preparation failed",
    "no longer servable",
    "bytes were pruned",
)
# When a slot exhausts transient slice-preparation retries while sibling slots
# are still executing benchmarks (which can keep ``run_once`` open for 35-90m),
# drop into a bounded cooldown woken on sibling lease changes instead of
# permanently isolating the free slot for the rest of the sweep.
_DEFERRED_SLOT_COOLDOWN_SECONDS = 60.0
# A claim Platform never answered (connection refused, 502) is what every slot
# sees while Platform restarts for a deploy. Isolating on it stranded all idle
# slots until the longest sibling benchmark finished, so back off and re-poll:
# 2, 4, 8, 16, 30, 30s (about 90s) covers a rollout. Past that an idle sweep
# ends as before, while a slot beside a running sibling keeps asking at the cap.
_JOB_TRANSIENT_BACKOFF_BASE_SECONDS = 2.0
_JOB_TRANSIENT_BACKOFF_MAX_SECONDS = 30.0
_JOB_TRANSIENT_MAX_CONSECUTIVE = 6


def _is_operator_review_retry_later(error: PlatformRetryLaterError) -> bool:
    """Whether a 503 Retry-After refusal requires operator intervention."""
    if (
        error.raw_retry_after_seconds
        >= _JOB_RETRY_LATER_OPERATOR_REVIEW_THRESHOLD_SECONDS
    ):
        return True
    detail = str(error).lower()
    return any(marker in detail for marker in _JOB_RETRY_LATER_OPERATOR_REVIEW_MARKERS)


def _retry_later_cap(error: PlatformRetryLaterError) -> int:
    return (
        _JOB_OPERATOR_REVIEW_RETRY_LATER_MAX_CONSECUTIVE
        if _is_operator_review_retry_later(error)
        else _JOB_RETRY_LATER_MAX_CONSECUTIVE
    )


# A 204 ``allocator_busy`` means another job transaction held Platform's
# dispatch fence: the queue was never read, and the fence clears in
# milliseconds. Retry the same slot soon, on its own jittered exponential
# backoff, instead of waking every sibling into the same held fence.
_ALLOCATOR_BUSY_BACKOFF_BASE_SECONDS = 1.0
_ALLOCATOR_BUSY_BACKOFF_MAX_SECONDS = 15.0
# After the generator-round lane comes back empty, no slot asks it again for
# one idle repoll interval (``_IDLE_SLOT_REPOLL_SECONDS``). Every empty
# canonical poll could otherwise elect a new round dispatcher, and because each
# empty round poll also woke every waiting sibling, an idle host re-polled
# ``/validator/job`` in a loop bounded only by round-poll latency.
#
# Spread of each idle wait around its nominal interval, and the most a slot
# waits (as a share of that interval) after a sibling's lease change wakes it,
# so a host's idle slots do not reach Platform's one dispatch fence together.
_IDLE_REPOLL_JITTER_FRACTION = 0.25
_WAKE_STAGGER_FRACTION = 1 / 15


def _job_transient_backoff_seconds(streak: int) -> float:
    """Exponential backoff for the ``streak``-th unanswered claim in a row."""
    # Capped before exponentiation, like the allocator backoff below.
    exponent = min(max(0, streak - 1), 32)
    return min(
        _JOB_TRANSIENT_BACKOFF_MAX_SECONDS,
        _JOB_TRANSIENT_BACKOFF_BASE_SECONDS * 2**exponent,
    )


def _allocator_busy_backoff_seconds(streak: int) -> float:
    """Full-jitter exponential backoff for the ``streak``-th busy in a row."""
    # Capped before exponentiation: a long busy streak must not overflow the
    # float conversion (2**1024) and crash the slot.
    exponent = min(max(0, streak - 1), 32)
    ceiling = min(
        _ALLOCATOR_BUSY_BACKOFF_MAX_SECONDS,
        _ALLOCATOR_BUSY_BACKOFF_BASE_SECONDS * 2**exponent,
    )
    return random.uniform(ceiling / 2, ceiling)


def _lease_memory_limit_mib(lease: object) -> int | None:
    """The harness memory cap a lease was issued under, when it names one."""
    runtime = getattr(lease, "benchmark_runtime", None)
    cap = getattr(runtime, "sandbox_memory_limit_mib", None)
    if isinstance(cap, int) and not isinstance(cap, bool) and cap > 0:
        return cap
    return None


def _jittered(seconds: float) -> float:
    spread = seconds * _IDLE_REPOLL_JITTER_FRACTION
    return max(0.0, random.uniform(seconds - spread, seconds + spread))


# Must stay exhaustive over ``BenchmarkProgressStage``: a missing stage raises
# KeyError in ``_publish_benchmark_progress``, which the fail-open telemetry
# handler swallows, silently dropping every update for that stage.
_PROGRESS_STAGE_ORDER: dict[BenchmarkProgressStage, int] = {
    "preparing": 0,
    "building_harness": 1,
    "generating_dataset": 2,
    "starting_harness": 3,
    "running_benchmark": 4,
    # A relay pause is a reversible sub-state of the running stage. Giving both
    # the same rank permits waiting -> running without weakening monotonicity.
    "waiting_for_relay": 4,
    "finalizing": 5,
    "submitting_result": 6,
    "failed_retrying": 7,
}


class _HeartbeatClock:
    """Injectable wall clock for deterministic heartbeat rate-limit tests."""

    def time(self) -> float:
        return time.time()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


def _new_heartbeat_clock() -> _HeartbeatClock:
    return _HeartbeatClock()


def _is_rate_limit_error(error: Exception) -> bool:
    """Whether a weight-submission failure looks like a chain rate-limit."""
    message = str(error).lower()
    return any(marker in message for marker in _RATE_LIMIT_MARKERS)


def _retry_delay_seconds(attempt: int, error: Exception) -> float:
    """Backoff before retry ``attempt + 1``: exponential over the error's base."""
    base = (
        _WEIGHT_SET_RATE_LIMIT_RETRY_SECONDS
        if _is_rate_limit_error(error)
        else _WEIGHT_SET_RETRY_SECONDS
    )
    return base * 2 ** (attempt - 1)


def _attach_transform_audit(
    representative: ScoreReport, reports: Sequence[ScoreReport]
) -> ScoreReport:
    """Record the reproduce-under-transform verdict on the submitted report.

    The platform only ever sees the ONE representative report, so it cannot pool
    the K confirmation runs itself. This sums the audit 2x2 counts across them
    and attaches both the pooled counts and the resulting p-value.

    Pooling is not a refinement, it is what makes a verdict possible at all: a
    single full run yields only a handful of audit pairs and a couple of
    discordant ones, which cannot reach ALPHA however the test is framed.

    The verdict rides ``details``, which is advisory and NOT covered by the
    signature, and never touches the composite. A directional audit result is
    the surface-brittleness signature; it is not evidence about a robust local
    solver, which recomputes correctly under the transform too and was measured
    passing the audit.
    """
    pooled = pool_audit_pairs([r.details for r in reports])
    if (
        pooled["both_correct"]
        + pooled["base_only"]
        + pooled["transform_only"]
        + pooled["both_wrong"]
        == 0
    ):
        return representative  # older scoring engine: nothing measured

    failed = brittleness_signature([r.details for r in reports])
    pvalue = brittleness_pvalue(pooled["base_only"], pooled["transform_only"])
    if failed:
        logger.warning(
            "agent %s: transform-audit brittleness signature — %d base-only vs "
            "%d transform-only discordant pairs over %d run(s), p=%.4f <= %.3f",
            representative.run_id,
            pooled["base_only"],
            pooled["transform_only"],
            len(reports),
            pvalue,
            ALPHA,
        )
    details = dict(representative.details or {})
    details["audit_pairs_pooled"] = pooled
    details["audit_pairs_runs"] = len(reports)
    details["transform_audit_pvalue"] = pvalue
    details["transform_audit_failed"] = failed
    return representative.model_copy(update={"details": details})


def worst_seed_memory(
    measured: Sequence[HarnessMemoryTelemetry],
) -> HarnessMemoryTelemetry | None:
    """The heaviest seed's harness memory: highest P95, then highest peak.

    SN-500: a multi-seed submission reports its worst seed, not the median
    run, so a seed that needed the most memory is the one operators and miners
    see. ``None`` when no seed was measured.
    """
    if not measured:
        return None
    return max(measured, key=lambda memory: (memory.p95_bytes, memory.peak_bytes))


def _pooled_confirmation_stderr(
    composites: Sequence[float], single_run_stderr: float | None
) -> float | None:
    """Standard error of a K-seed confirmation composite, pooling the seeds the
    re-score already runs.

    The KOTH z-band (:func:`ditto.validator.weights._beats`) gates a dethrone on
    ``composite_stderr``. A single run reports only its within-dataset sampling
    error and discards the between-seed spread the K confirmation seeds actually
    measure, so a re-score that runs K seeds still hands the fold a one-run band.
    This returns the LARGER of

      * the between-seed SEM ``stdev(composites) / sqrt(K)`` — the empirical
        reproducibility of the composite across the K common CRN seeds, and
      * a sampling floor ``single_run_stderr / sqrt(K)`` — the precision K pooled
        n-case runs give even when the seeds happen to agree,

    so the band tightens by ~``sqrt(K)`` in the good case but never collapses when
    a small K draws lucky-agreeing composites (which would let a verbatim copy
    dethrone on measurement noise). ``None`` for K < 2 (no between-seed estimate;
    the caller keeps the single run's stderr). Pure and deterministic."""
    k = len(composites)
    if k < 2:
        return None
    mean = sum(composites) / k
    var = sum((c - mean) ** 2 for c in composites) / (k - 1)
    between = math.sqrt(var / k)
    floor = single_run_stderr / math.sqrt(k) if single_run_stderr else 0.0
    return max(between, floor)


@dataclass(frozen=True)
class _WeightOutcome:
    """What :meth:`ValidatorWorker._update_weights` produced, for telemetry."""

    leaderboard: list[tuple[str, float]] = field(default_factory=list)
    weights: dict[str, float] = field(default_factory=dict)
    submitted: bool = False
    fold: WeightsFold | None = None
    """What this fold consumed and produced, echoed on the heartbeat."""


@dataclass(frozen=True)
class _SweepOutcome:
    """Queue depth and whether this sweep completed its requested weight path."""

    queue_depth: int
    weights_ran: bool


@dataclass
class _SlotState:
    slot_id: str
    active_agent_id: UUID | None = None
    bench_version: int | None = None
    ticket_deadline: datetime | None = None
    run_token: str | None = None
    progress: BenchmarkProgress | None = None
    last_progress_heartbeat_monotonic: float | None = None
    last_progress_bucket: int | None = None
    retain_failed_progress_until: float = 0.0
    # The harness memory cap this slot's running lease was issued under. Host
    # memory admission reserves it in full while the lease runs, even after the
    # operator lowers the live cap.
    memory_limit_mib: int | None = None
    # Set when the platform's heartbeat roster stops listing this slot's lease.
    # Only ever *requests* a stop: the scoring path owns the unwind, so the
    # scorer-side container kill and the slot reset keep their single home.
    revoked: asyncio.Event = field(default_factory=asyncio.Event)
    # Set when the running lease's finished score goes to ``submit_score``.
    # From then Platform's own answer decides the lease, not the roster: a
    # submission that committed before its response (or retry) arrived has
    # already left the roster, and cancelling it would lose an accepted score
    # (#2966). A lease Platform really took back is refused with a 409. When
    # the roster already dropped the lease (``revoked`` is set),
    # ``_submit_report`` relabels that refusal as the revocation it was;
    # without that roster evidence the refusal keeps its ordinary
    # ``scoring_error`` hand-back.
    submitting_score: bool = False
    # Set once Platform accepts that score. The ticket is ``SCORED`` and leaves
    # the roster at once, while the slot is still publishing the transcript
    # behind it: the lease is spent, not revoked, and neither a roster answer
    # nor the lease deadline may unwind it.
    score_accepted: bool = False
    # The lease-budget timeout bounding the running lease, so submission can
    # move it and acceptance can lift it for the post-score work.
    lease_timeout: asyncio.Timeout | None = None
    # Set when that timeout cut the score submission itself, whose outcome is
    # then unknown (ScoreSubmissionUnresolvedError).
    submission_unresolved: bool = False
    # The score Platform accepted for the running canonical lease. Unlike
    # ``score_accepted`` it outlives the revocation watchdog, so a lease bound
    # that cuts the post-score cleanup still returns the accepted score instead
    # of handing the scored ticket back.
    accepted_report: ScoreReport | None = None


_CURRENT_SLOT: contextvars.ContextVar[str] = contextvars.ContextVar(
    "validator_benchmark_slot", default="slot-0"
)


def _stack_can_self_resume(
    scorer: ScorerBenchmarkCapability, stack_health: ValidatorStackHealth
) -> bool:
    """Whether one heartbeat proves the reconciled stack is safe to serve."""
    if (
        scorer.status != "fresh_verified"
        or scorer.probe is None
        or scorer.probe.outcome != "served"
    ):
        return False
    components = (
        stack_health.ditto_subnet,
        stack_health.dittobench_api,
        stack_health.sandbox_docker,
        stack_health.model_relay,
        stack_health.pylon,
        stack_health.ollama,
    )
    return all(
        component is None
        or not component.required
        or (component.health == "healthy" and component.ready is True)
        for component in components
    )


@runtime_checkable
class RouterLedgerSource(Protocol):
    """The compute-destination seam for the router ledger the validator folds.

    The validator is never locked to one place the router eval runs: it only
    reads a published ledger and folds it (creds-free, preserving the
    tap->router->relay trust boundary). ``fetch`` returns the router ledger for
    this epoch's fold; an empty ledger contributes zero router emission and is
    exactly the shadow state.
    """

    async def fetch(self) -> RouterLedgerResponse: ...


class EmptyRouterLedgerSource:
    """v1 shadow default: always the empty ledger (zero router emission).

    Keeps the fold pipeline, logging, and tests exercising the router path every
    cycle without any cross-component dependency, and makes v1 behavior
    byte-identical to folding no router track at all.
    """

    async def fetch(self) -> RouterLedgerResponse:
        return RouterLedgerResponse()


class PlatformRouterLedgerSource:
    """Promotion seam: the offloaded scorer publishes, the validator reads+folds.

    The heavy router eval runs on one trusted, offloaded ``dittobench-api``
    scorer that publishes a ledger; this source performs the best-effort read.
    It is fail-closed: any error degrades to an **empty** ledger (zero router
    emission) so a scorer outage or a malformed publish can never crash or
    distort the consensus ``put_weights`` fold. Not wired in v1 (the worker
    defaults to :class:`EmptyRouterLedgerSource`); this is the documented
    implementation the validator swaps in at promotion, keeping the compute
    destination pluggable.
    """

    def __init__(self, read: Callable[[], Awaitable[RouterLedgerResponse]]) -> None:
        self._read = read

    async def fetch(self) -> RouterLedgerResponse:
        try:
            return await self._read()
        except Exception:
            logger.warning(
                "router ledger read failed; folding an empty ledger for this epoch",
                exc_info=True,
            )
            return RouterLedgerResponse()


class PlatformGeneratorLedgerSource:
    """Read of the generator ledger Platform publishes.

    Returns ``None`` when the read fails. The worker decides what that means:
    while the track pays nothing it folds an empty ledger, but once generator
    weights are eligible a failed read skips the epoch's weight submission, so
    this validator never sets a vector that differs from validators whose read
    succeeded.
    """

    def __init__(self, read: Callable[[], Awaitable[GeneratorLedgerResponse]]) -> None:
        self._read = read

    async def fetch(self) -> GeneratorLedgerResponse | None:
        try:
            return await self._read()
        except Exception:
            logger.warning("generator ledger read failed this epoch", exc_info=True)
            return None


class PlatformModelContextLedgerSource:
    """Read of the model_context (CPM) ledger Platform publishes.

    Returns ``None`` when the read fails. The track ships in shadow at 0 bps,
    so the worker folds an empty ledger and the memory weight update proceeds
    unchanged. Only if a later release made the track pay a governed share
    would a failed read skip the epoch, exactly like the generator track.
    """

    def __init__(
        self, read: Callable[[], Awaitable[ModelContextLedgerResponse]]
    ) -> None:
        self._read = read

    async def fetch(self) -> ModelContextLedgerResponse | None:
        try:
            return await self._read()
        except Exception:
            logger.warning(
                "model_context ledger read failed this epoch; folding an empty "
                "ledger (shadow track, no weight change)",
                exc_info=True,
            )
            return None


class PlatformModelTrainingLedgerSource:
    """Read of the model_training shadow ledger Platform publishes."""

    def __init__(
        self, read: Callable[[], Awaitable[ModelTrainingLedgerResponse]]
    ) -> None:
        self._read = read

    async def fetch(self) -> ModelTrainingLedgerResponse | None:
        try:
            return await self._read()
        except Exception:
            logger.warning(
                "model_training ledger read failed this epoch; folding an empty "
                "ledger (shadow track, no weight change)",
                exc_info=True,
            )
            return None


class ValidatorWorker:
    """Owns one scoring sweep and the long-lived loop around it."""

    def __init__(
        self,
        config: ValidatorConfig,
        platform: PlatformClient,
        dittobench: DittobenchClient,
        chain: ChainClient | None,
        keypair: Any,
        weight_setter: Any | None = None,
        telemetry: ValidatorTelemetry | None = None,
        system_metrics: SystemMetricsCollector | None = None,
        stack_health: StackHealthCollector | None = None,
        heartbeat_clock: _HeartbeatClock | None = None,
        after_score: Callable[[UUID, int], None] | None = None,
        router_ledger_source: RouterLedgerSource | None = None,
        generator_ledger_source: PlatformGeneratorLedgerSource | None = None,
        model_context_ledger_source: PlatformModelContextLedgerSource | None = None,
        model_training_ledger_source: PlatformModelTrainingLedgerSource | None = None,
        cathedral_verifier: CathedralVerifier | None = None,
    ) -> None:
        self._config = config
        # Protocol 38: the local Cathedral attestation verifier. ``off`` unless
        # VALIDATOR_CATHEDRAL_VERIFY_MODE says otherwise; a test double config
        # without the attribute gets ``off``.
        configured_cathedral_mode = getattr(config, "cathedral_verify_mode", "off")
        self._cathedral: CathedralVerifier = cathedral_verifier or CathedralVerifier(
            parse_cathedral_verify_mode(
                configured_cathedral_mode
                if isinstance(configured_cathedral_mode, str)
                else "off"
            )
        )
        self._platform = platform
        self._dittobench = dittobench
        self._chain = chain
        # The registered-neuron snapshot must be refreshed for every weight
        # epoch. It supplies both miner eligibility and the burn destination.
        self._registered_neurons: list[Any] | None = None
        self._last_burn_hotkey: str | None = getattr(config, "burn_hotkey", None)
        self._keypair = keypair
        # The weight sink: the Pylon-backed ChainClient by default, or an
        # injected setter (used in tests to substitute a fake).
        # Both expose ``async def put_weights(dict[str, float])``.
        self._weight_setter: Any = weight_setter if weight_setter is not None else chain
        self._weight_receipt_relay = WeightReceiptRelay(
            self._weight_setter, self._platform, config.validator_hotkey, config.netuid
        )
        # Generator-round seed commitments this validator is elected to publish
        # on chain. An independent best-effort lane: it shares no flag or lock
        # with the weight loop and never delays it.
        self._round_commitments = RoundCommitmentPublisher(
            platform, chain, config.validator_hotkey
        )
        # Public telemetry sink. A disabled instance is a cheap no-op, so the
        # sweep can call it unconditionally.
        self._telemetry: ValidatorTelemetry = telemetry or ValidatorTelemetry(
            TelemetryConfig(mode="disabled", project="", entity=None, run_name=None),
            validator_hotkey=config.validator_hotkey,
            netuid=config.netuid,
        )
        self._last_heartbeat_timestamp = 0
        # Heartbeat-clock time at which the newest accepted heartbeat was sent.
        # Platform stamped ``seen_at`` no earlier, so this bounds its age.
        self._last_accepted_heartbeat_sent_at: float | None = None
        self._job_heartbeat_lock = asyncio.Lock()
        # Monotonic time of the newest finished heartbeat attempt. Seeded at
        # construction so startup gets a full watchdog window.
        self._last_heartbeat_attempt_monotonic = time.monotonic()
        self._heartbeat_clock = heartbeat_clock or _new_heartbeat_clock()
        self._pending_heartbeat_state: ValidatorRuntimeState | None = None
        self._pending_heartbeat_progress: dict[str, BenchmarkProgress] = {}
        self._coalesced_heartbeat_task: asyncio.Task[bool] | None = None
        self._background_heartbeat_tasks: set[asyncio.Task[bool]] = set()
        self._after_score = after_score
        # The router ledger's compute-destination seam. v1 defaults to the empty
        # (shadow) source; a promotion swaps in a PlatformRouterLedgerSource that
        # reads the offloaded scorer's published ledger. See RouterLedgerSource.
        self._router_ledger_source: RouterLedgerSource = (
            router_ledger_source or EmptyRouterLedgerSource()
        )
        # None folds an empty generator ledger (the shadow default).
        self._generator_ledger_source = generator_ledger_source
        # None folds an empty model_context ledger (the track is shadow).
        self._model_context_ledger_source = model_context_ledger_source
        # None folds an empty model_training ledger (the track is shadow).
        self._model_training_ledger_source = model_training_ledger_source
        self._platform_accepted = False
        self._bootstrap_resume_ready = False
        # Cooperative updater drains are acknowledged only after both the
        # independent scoring and weight loops have finished their current
        # unit of work. These flags are mutated without an intervening await,
        # so their check/set transitions are atomic within this event loop.
        self._scoring_active = False
        self._weights_active = False
        self._last_weight_attempt_at: float | None = None
        self._last_weights_fold: WeightsFold | None = None
        self._longmem_active = False
        # A failed ticket hand-back is an ambiguous lease transition: local
        # execution is over, but Platform may still own the exact deadline.
        # Keep that lease updater-visible until a later report resolves it or
        # its deadline passes. Otherwise the worker can publish ``drained`` and
        # be replaced while Platform still presents the same retest as live;
        # the replacement then starts the stateless 351-case run from zero.
        self._unresolved_ticket_deadlines: set[tuple[UUID, datetime]] = set()
        configured_slots = int(getattr(config, "benchmark_capacity", 1))
        self._slots = {
            f"slot-{index}": _SlotState(slot_id=f"slot-{index}")
            for index in range(configured_slots)
        }
        configured_longmem_slots = int(
            getattr(config, "longmem_capacity", (configured_slots + 1) // 2)
        )
        self._longmem_slots = tuple(
            f"longmem-{index}" for index in range(configured_longmem_slots)
        )
        self._confirmation_progress: dict[str, ConfirmationProgress] = {}
        self._healthy_slots = set(self._slots)
        self._scorer_narrowing_logged: tuple[int, int] | None = None
        self._scorer_runs_generator_rounds = False
        self._last_generator_round_succeeded = True
        self._scorer_builtin_oracle: int | None = None
        self._scorer_round_bench_versions = LEGACY_SCORER_ROUND_BENCH_VERSIONS
        # Re-zeroed at the top of every sweep; seeded here so a hand-back from
        # outside a sweep (a drain, or a test driving the method directly)
        # cannot raise AttributeError on a pure telemetry counter.
        self._sweep_failures_with_log_tail = 0
        self._resource_blocked_until: dict[str, float] = {}
        self._admission: BenchmarkAdmission = "accepting"
        # The updater's drain request, remembered so every heartbeat -- not just
        # the next sweep boundary -- can stop advertising ``accepting`` the
        # moment a drain is asked for. See ``_note_drain_requested``.
        self._drain_requested: asyncio.Event | None = None
        # Host-resource self-gate. A ``MagicMock`` config (the unit-test double)
        # would otherwise hand us a mock in place of the ceilings and every
        # comparison below would be meaningless, so accept only the real type
        # and fall back to the shipped defaults.
        configured_ceilings = getattr(config, "resource_ceilings", None)
        self._resource_ceilings: ResourceCeilings = (
            configured_ceilings
            if isinstance(configured_ceilings, ResourceCeilings)
            else DEFAULT_RESOURCE_CEILINGS
        )
        self._constrained_resources: tuple[ConstrainedResource, ...] = ()
        # The harness memory cap host-memory admission sizes against: the
        # published envelope until a lease stamps the live Platform value.
        self._sandbox_memory_limit_mib = runtime_envelope().memory_limit_mib
        # (admitted, configured, cap, held) last logged, so the log fires on
        # change, including a change in memory held by higher-cap leases.
        self._memory_admitted_slots_logged: tuple[int, int, int, int] | None = None
        # Opaque per-run token for the active ticket, learned from the first
        # scorer snapshot that carries a run id (None for the pre-run stages).
        # Rides every published BenchmarkProgress so the platform can tell a
        # fresh re-attempt apart from the same still-live lease.
        self._active_heartbeat_lock = asyncio.Lock()
        self._system_metrics = system_metrics
        self._stack_health = stack_health

    def _slot_state(self) -> _SlotState:
        return self._slots[_CURRENT_SLOT.get()]

    @property
    def _active_agent_id(self) -> UUID | None:
        return self._slot_state().active_agent_id

    @_active_agent_id.setter
    def _active_agent_id(self, value: UUID | None) -> None:
        self._slot_state().active_agent_id = value

    @property
    def _active_ticket_deadline(self) -> datetime | None:
        return self._slot_state().ticket_deadline

    @_active_ticket_deadline.setter
    def _active_ticket_deadline(self, value: datetime | None) -> None:
        self._slot_state().ticket_deadline = value

    @property
    def _active_run_token(self) -> str | None:
        return self._slot_state().run_token

    @_active_run_token.setter
    def _active_run_token(self, value: str | None) -> None:
        self._slot_state().run_token = value

    @property
    def _benchmark_progress(self) -> BenchmarkProgress | None:
        return self._slot_state().progress

    @_benchmark_progress.setter
    def _benchmark_progress(self, value: BenchmarkProgress | None) -> None:
        self._slot_state().progress = value

    @property
    def _last_progress_heartbeat_monotonic(self) -> float | None:
        return self._slot_state().last_progress_heartbeat_monotonic

    @_last_progress_heartbeat_monotonic.setter
    def _last_progress_heartbeat_monotonic(self, value: float | None) -> None:
        self._slot_state().last_progress_heartbeat_monotonic = value

    @property
    def _last_progress_bucket(self) -> int | None:
        return self._slot_state().last_progress_bucket

    @_last_progress_bucket.setter
    def _last_progress_bucket(self, value: int | None) -> None:
        self._slot_state().last_progress_bucket = value

    @property
    def _retain_failed_progress_until(self) -> float:
        return self._slot_state().retain_failed_progress_until

    @_retain_failed_progress_until.setter
    def _retain_failed_progress_until(self, value: float) -> None:
        self._slot_state().retain_failed_progress_until = value

    def _collect_host_specs(self, protocol_version: int) -> HostSpecs | None:
        """Return the once-per-boot hardware block for a v32+ heartbeat."""
        if protocol_version < 32 or self._system_metrics is None:
            return None
        try:
            specs = self._system_metrics.host_specs()
        except Exception as e:  # noqa: BLE001 - telemetry must never gate work
            logger.warning("host spec collection failed; omitting them: %s", e)
            return None
        # Signed bytes: anything but a validated block announces nothing.
        return specs if isinstance(specs, HostSpecs) else None

    def _collect_system_metrics(self) -> SystemMetrics | None:
        """Return the cached coarse host sample, or ``None`` if unobservable.

        The collector already caches on its own reporting cadence, so calling
        this per sweep costs nothing beyond the cache read. A collector failure
        is reported as "no observation" rather than as pressure: refusing work
        because psutil hiccuped would be the opposite of protective.
        """
        if self._system_metrics is None:
            return None
        try:
            return self._system_metrics.collect()
        except Exception as e:  # noqa: BLE001 - telemetry must never gate work
            logger.warning(
                "host metric collection failed; the resource gate stays open: %s", e
            )
            return None

    def _refresh_resource_admission(self, metrics: SystemMetrics | None) -> None:
        """Re-evaluate the self-gate and set ``admission`` from one sample.

        Drain and operator pause outrank a resource decline: both are stronger,
        deliberate statements about this worker, and neither should be
        downgraded to "the disk is a bit full" in the fleet view.

        The transition is logged, not the steady state, so a host that sits
        constrained for an hour produces two lines rather than one per sweep.
        """
        if self._admission in ("draining", "paused"):
            return
        exceeded = self._resource_ceilings.exceeded(metrics)
        if exceeded != self._constrained_resources:
            if exceeded:
                logger.warning(
                    "host is resource constrained (%s); declining to claim new "
                    "tickets until it recovers. Active benchmarks continue and "
                    "heartbeats keep reporting, so this is visibly idle-by-"
                    "choice rather than silently absent.",
                    self._resource_ceilings.describe(metrics),
                )
            else:
                logger.info(
                    "host resources recovered (%s); claiming tickets again",
                    self._resource_ceilings.describe(metrics),
                )
            self._constrained_resources = exceeded
        self._admission = "resource_constrained" if exceeded else "accepting"

    def _note_drain_requested(self) -> None:
        """Advertise ``draining`` as soon as the updater asks for a drain.

        Admission was otherwise re-decided only at a sweep boundary and when the
        drain was finally acknowledged. A sweep held open by a long run kept
        heartbeating ``accepting`` while every idle slot had already stopped
        polling for work, so the fleet view showed capacity that would never
        claim anything. The flip back to ``accepting`` stays where it was: the
        next sweep start, or the drain acknowledgement's resume.
        """
        drain = self._drain_requested
        if drain is not None and drain.is_set():
            if self._admission != "paused":
                self._admission = "draining"
        elif self._admission == "draining":
            # The drain was withdrawn mid-sweep: stop advertising it, and fall
            # back to whatever the resource gate last decided.
            self._admission = (
                "resource_constrained" if self._constrained_resources else "accepting"
            )

    def _capacity_snapshot(self) -> BenchmarkCapacity:
        active = []
        for slot in self._slots.values():
            if slot.active_agent_id is None:
                continue
            if slot.bench_version is None:
                raise RuntimeError(
                    f"active benchmark slot {slot.slot_id} has no bench version"
                )
            # `progress is None` is NOT a reason to omit the slot. A leased slot
            # with nothing to report yet is occupied, and the platform cannot
            # tell an omitted slot from a free one -- which is how a live lease
            # got revoked mid-run. Report the claim; the progress catches up.
            active.append(
                ActiveBenchmarkSlot(
                    slot_id=slot.slot_id,
                    agent_id=slot.active_agent_id,
                    bench_version=slot.bench_version,
                    progress=slot.progress,
                    healthy=slot.slot_id in self._healthy_slots,
                )
            )
        return BenchmarkCapacity(
            configured_slots=len(self._slots),
            healthy_slots=(
                sorted(self._healthy_slots) if self._admission == "accepting" else []
            ),
            admission=self._admission,
            active=active,
        )

    async def run_once(
        self,
        *,
        set_weights: bool = True,
        stop_requested: asyncio.Event | None = None,
        drain_requested: asyncio.Event | None = None,
    ) -> _SweepOutcome:
        """Run one sweep and report queue depth plus weight-path completion.

        Every validator does both halves:

        * Scoring: pull the ``evaluating`` queue, score each agent through
          dittobench-api, persist the signed composite, and re-score stale
          champions.
        * Weights (when ``set_weights``): recompute weights from the durable
          ledger and submit them (see :meth:`_update_weights`), so an empty queue
          no longer means "set no weights": the reigning champion keeps its
          emission.

        ``run_forever`` scores every sweep but only sets weights when the epoch
        interval is due, so scoring latency isn't tied to the longer weight
        cadence.
        """
        started = time.monotonic()
        # Per-sweep, so it is reset here rather than in __init__: the telemetry
        # it feeds is published once per sweep alongside failed_count, and a
        # counter that accumulated across sweeps would report every failure the
        # process had ever seen against this sweep's failure total.
        self._sweep_failures_with_log_tail = 0
        # A sweep called without an event still honours the one a previous
        # sweep (or ``run_forever``) remembered: the heartbeat already reads
        # ``self._drain_requested``, so the slot loop must gate on the same
        # event or it would advertise ``draining`` while claiming new work.
        if drain_requested is None:
            drain_requested = self._drain_requested
        else:
            self._drain_requested = drain_requested
        self._admission = (
            "draining"
            if drain_requested is not None and drain_requested.is_set()
            else "accepting"
        )
        # Decide before the first heartbeat of the sweep, so the snapshot the
        # platform receives already says why this validator is about to sit out.
        self._refresh_resource_admission(self._collect_system_metrics())
        await self._report_heartbeat("polling")
        write_update_state(
            "working",
            platform_accepted=self._platform_accepted,
            resume_ready=self._bootstrap_resume_ready,
        )
        scored: list[ScoredAgentStat] = []
        failed = 0
        queue_depth = 0
        scoring_available = await self._scoring_preflight()
        if not scoring_available:
            failed = 1
        # Each signed heartbeat slot owns at most one live lease. Sibling slots
        # execute independently: a sandbox/provider failure drains only that slot
        # while healthy siblings continue. The shared counter keeps the sweep's
        # historical queue_limit bound across the whole worker pool.
        #
        # ``running`` counts the slots currently executing a lease. It is what
        # lets an empty poll tell "this sweep is finished" apart from "the queue
        # had nothing for me *this second*" -- see the ``job is None`` branch in
        # ``run_slot``, which must not retire a slot for the rest of the sweep.
        if scoring_available:
            budget_lock = asyncio.Lock()
            claimed = 0
            running = 0
            pending_claims = 0
            retest_dispatching = False
            retest_work_claimed = False
            retests_dispatched = False
            # Generator rounds have their own dispatcher, independent of the
            # retest lane: a stream of continual retests must not keep an idle
            # slot from ever asking for round work. At most one round dispatch
            # is in flight per host; Platform decides whether a slot may take
            # it (it reserves round capacity per validator).
            round_dispatching = False
            # Monotonic time before which no slot asks the round lane again,
            # set when it last came back empty.
            round_lane_quiet_until = 0.0
            # Set whenever a claim resolves or a slot finishes a lease, so a
            # waiting slot re-polls the instant the pool changes instead of
            # sitting out the interval. Cleared and read under ``budget_lock``
            # together with ``running``, ``pending_claims``, and the retest
            # dispatch state, which makes the wakeup impossible to miss.
            lease_state_changed = asyncio.Event()
            # When this sweep last finished leased work (or started). Bounds
            # how long idle slots keep re-polling one another; see
            # ``_IDLE_SWEEP_MAX_SECONDS``.
            idle_since = started

            async def run_round_dispatch() -> tuple[bool, bool]:
                nonlocal round_dispatching, idle_since, round_lane_quiet_until
                round_claimed = False
                round_succeeded = False
                self._last_generator_round_succeeded = True
                try:
                    round_claimed = (
                        await self._run_generator_round_lane(
                            stop_requested=stop_requested,
                            drain_requested=drain_requested,
                        )
                    ) is True
                    round_succeeded = bool(
                        round_claimed and self._last_generator_round_succeeded
                    )
                finally:
                    async with budget_lock:
                        round_dispatching = False
                        if round_claimed and round_succeeded:
                            idle_since = time.monotonic()
                        else:
                            round_lane_quiet_until = (
                                time.monotonic() + _IDLE_SLOT_REPOLL_SECONDS
                            )
                        # Same rule as the retest lane: an empty round poll
                        # wakes nobody unless it was the last thing in flight.
                        if round_claimed or not (
                            running or pending_claims or retest_dispatching
                        ):
                            lease_state_changed.set()
                return round_claimed, round_succeeded

            async def run_elected_maintenance(
                *, dispatch_retests: bool, dispatch_round: bool
            ) -> tuple[bool, bool]:
                nonlocal retest_work_claimed, retest_dispatching
                nonlocal round_dispatching, idle_since
                if dispatch_retests:
                    retest_claimed = False
                    try:
                        retest_claimed = (
                            await self._run_top5_confirmation_lane(
                                stop_requested=stop_requested,
                                drain_requested=drain_requested,
                            )
                        ) is True
                    finally:
                        async with budget_lock:
                            retest_work_claimed = retest_claimed
                            retest_dispatching = False
                            if retest_claimed:
                                idle_since = time.monotonic()
                            # An empty lane changed nothing a waiting sibling
                            # could claim; waking them all only sends them into
                            # the dispatch fence together. Wake them when work
                            # settled or when this was the last thing keeping
                            # them waiting.
                            if retest_claimed or not (
                                running or pending_claims or round_dispatching
                            ):
                                lease_state_changed.set()
                    if retest_claimed:
                        return True, True
                    # No retest: this slot may still ask for round work, so a
                    # single-slot host is not left without a round dispatcher.
                    if self._new_work_blocked(stop_requested, drain_requested):
                        return False, False
                    async with budget_lock:
                        take_round = (
                            self._scorer_runs_generator_rounds
                            and not round_dispatching
                            and time.monotonic() >= round_lane_quiet_until
                        )
                        if take_round:
                            round_dispatching = True
                    if take_round:
                        return await run_round_dispatch()
                    return False, False
                if dispatch_round:
                    return await run_round_dispatch()
                return False, False

            async def run_slot(slot_id: str) -> tuple[list[ScoredAgentStat], int, int]:
                nonlocal claimed, pending_claims, retest_dispatching
                nonlocal retest_work_claimed, round_dispatching
                nonlocal retests_dispatched, running, idle_since
                nonlocal round_lane_quiet_until
                slot_scored: list[ScoredAgentStat] = []
                slot_failed = 0
                slot_claimed = 0
                retry_laters = 0
                allocator_busy_streak = 0
                transient_failures = 0
                token = _CURRENT_SLOT.set(slot_id)
                try:
                    while not self._new_work_blocked(stop_requested, drain_requested):
                        async with budget_lock:
                            if claimed >= self._config.queue_limit:
                                break
                            claimed += 1
                            pending_claims += 1
                        try:
                            job = await self._request_job_with_fresh_heartbeat(slot_id)
                        except PlatformTransientError as error:
                            transient_failures += 1
                            async with budget_lock:
                                claimed -= 1
                                pending_claims -= 1
                                siblings_active = bool(
                                    running or retest_dispatching or round_dispatching
                                )
                                if not (siblings_active or pending_claims):
                                    # Let a sibling waiting on this last claim
                                    # settle and decide whether to retire.
                                    lease_state_changed.set()
                            if (
                                transient_failures > _JOB_TRANSIENT_MAX_CONSECUTIVE
                                and not siblings_active
                            ):
                                logger.warning(
                                    "job request for %s went unanswered %d times in "
                                    "a row; slot is isolated: %s",
                                    slot_id,
                                    transient_failures,
                                    error,
                                )
                                slot_failed += 1
                                break
                            backoff = _jittered(
                                _job_transient_backoff_seconds(transient_failures)
                            )
                            logger.warning(
                                "job request for %s went unanswered (%d in a row); "
                                "retrying in %.1fs: %s",
                                slot_id,
                                transient_failures,
                                backoff,
                                error,
                            )
                            await self._sleep_or_interrupt(
                                backoff, stop_requested, drain_requested
                            )
                            continue
                        except PlatformRetryLaterError as error:
                            transient_failures = 0
                            blocked = self._new_work_blocked(
                                stop_requested, drain_requested
                            )
                            async with budget_lock:
                                claimed -= 1
                                pending_claims -= 1
                                # Canonical /validator/job deferral (e.g. 503
                                # dueling slice preparation pending) must not
                                # starve host-level confirmation or generator
                                # round lanes. Allow one bounded confirmation
                                # dispatch per sweep (even while sibling slots
                                # are also deferred) so confirmation can pin a
                                # season anchor or serve a ready duel seed, and
                                # allow a single concurrent round dispatch under
                                # the same quiet-window guard as ``job is None``.
                                dispatch_retests = bool(
                                    not blocked
                                    and not retests_dispatched
                                    and not retest_dispatching
                                )
                                if dispatch_retests:
                                    retest_dispatching = True
                                    retests_dispatched = True
                                dispatch_round = bool(
                                    not blocked
                                    and not dispatch_retests
                                    and not round_dispatching
                                    and self._scorer_runs_generator_rounds
                                    and time.monotonic() >= round_lane_quiet_until
                                )
                                if dispatch_round:
                                    round_dispatching = True
                                if blocked or not (
                                    running
                                    or pending_claims
                                    or retest_dispatching
                                    or round_dispatching
                                ):
                                    lease_state_changed.set()
                            if blocked:
                                break
                            claimed_alt_work = False
                            succeeded_alt_work = False
                            if dispatch_retests or dispatch_round:
                                (
                                    claimed_alt_work,
                                    succeeded_alt_work,
                                ) = await run_elected_maintenance(
                                    dispatch_retests=dispatch_retests,
                                    dispatch_round=dispatch_round,
                                )
                            operator_review = _is_operator_review_retry_later(error)
                            retry_cap = _retry_later_cap(error)
                            if claimed_alt_work:
                                # Maintenance work executed and settled; re-poll
                                # canonical work immediately. Only reset the
                                # deferral streak when maintenance actually
                                # succeeded so repeatedly failing round leases
                                # cannot bypass the isolation cap indefinitely.
                                allocator_busy_streak = 0
                                if succeeded_alt_work:
                                    retry_laters = 0
                                    continue
                            if self._new_work_blocked(stop_requested, drain_requested):
                                break
                            retry_laters += 1
                            if retry_laters > retry_cap:
                                async with budget_lock:
                                    siblings_active = bool(
                                        running
                                        or retest_dispatching
                                        or round_dispatching
                                    )
                                    if not operator_review and siblings_active:
                                        lease_state_changed.clear()
                                if operator_review or not siblings_active:
                                    logger.warning(
                                        "job request for %s deferred %d times in a "
                                        "row; slot is isolated: %s",
                                        slot_id,
                                        retry_laters,
                                        error,
                                    )
                                    slot_failed += 1
                                    break
                                cooldown = max(
                                    error.retry_after_seconds,
                                    _DEFERRED_SLOT_COOLDOWN_SECONDS,
                                )
                                logger.warning(
                                    "job request for %s transiently deferred %d "
                                    "times while siblings are running; cooling "
                                    "down %gs instead of isolating: %s",
                                    slot_id,
                                    retry_laters,
                                    cooldown,
                                    error,
                                )
                                retry_laters = 0
                                woken = await self._sleep_or_interrupt(
                                    cooldown,
                                    stop_requested,
                                    drain_requested,
                                    lease_state_changed,
                                )
                                if woken:
                                    await self._sleep_or_interrupt(
                                        random.uniform(
                                            0,
                                            _IDLE_SLOT_REPOLL_SECONDS
                                            * _WAKE_STAGGER_FRACTION,
                                        ),
                                        stop_requested,
                                        drain_requested,
                                    )
                                continue
                            if claimed_alt_work:
                                continue
                            # Not a failure: Platform is preparing what this
                            # claim needs and named when to ask again. Wait on
                            # the same slot (stop/drain cut the wait short and
                            # the loop guard then ends it) instead of idling it
                            # until the longest sibling lease finishes.
                            logger.info(
                                "job request for %s deferred; retrying in %gs "
                                "(%d/%d): %s",
                                slot_id,
                                error.retry_after_seconds,
                                retry_laters,
                                retry_cap,
                                error,
                            )
                            await self._sleep_or_interrupt(
                                error.retry_after_seconds,
                                stop_requested,
                                drain_requested,
                            )
                            continue
                        except PlatformError as error:
                            async with budget_lock:
                                claimed -= 1
                                pending_claims -= 1
                                lease_state_changed.set()
                            logger.warning(
                                "job request failed for %s; slot is isolated: %s",
                                slot_id,
                                error,
                            )
                            slot_failed += 1
                            break
                        retry_laters = 0
                        transient_failures = 0
                        if (
                            job is None
                            and last_job_decline_reason() == "allocator_busy"
                        ):
                            # Platform never read the queue for this poll. It
                            # is neither an empty queue (no retest or round
                            # election) nor a lease change (no sibling wakeup).
                            async with budget_lock:
                                claimed -= 1
                                pending_claims -= 1
                                if not (running or pending_claims):
                                    # Let a sibling waiting on this last claim
                                    # settle and decide whether to retire.
                                    lease_state_changed.set()
                                busy_sweep_expired = bool(
                                    not running
                                    and not retest_dispatching
                                    and not round_dispatching
                                    and time.monotonic() - idle_since
                                    >= _IDLE_SWEEP_MAX_SECONDS
                                )
                            if busy_sweep_expired:
                                break
                            allocator_busy_streak += 1
                            backoff = _allocator_busy_backoff_seconds(
                                allocator_busy_streak
                            )
                            logger.debug(
                                "job request for %s hit a busy allocator (%d in "
                                "a row); retrying in %.2fs",
                                slot_id,
                                allocator_busy_streak,
                                backoff,
                            )
                            await self._sleep_or_interrupt(
                                backoff, stop_requested, drain_requested
                            )
                            continue
                        allocator_busy_streak = 0
                        if job is None:
                            async with budget_lock:
                                claimed -= 1
                                pending_claims -= 1
                                siblings_running = bool(running)
                                dispatch_retests = bool(
                                    not retests_dispatched
                                    and not retest_dispatching
                                    and (siblings_running or pending_claims == 0)
                                )
                                if dispatch_retests:
                                    # Elect the one host-level dispatcher while
                                    # every sibling still agrees this sweep has
                                    # work that may keep the queue changing.
                                    # Without publishing the election under the
                                    # same lock, all empty slots can retire
                                    # before the retest claim resolves.
                                    retest_dispatching = True
                                    retests_dispatched = True
                                # Any other idle slot may dispatch round work
                                # while the retest lane is busy elsewhere.
                                dispatch_round = bool(
                                    not dispatch_retests
                                    and not round_dispatching
                                    and self._scorer_runs_generator_rounds
                                    and time.monotonic() >= round_lane_quiet_until
                                )
                                if dispatch_round:
                                    round_dispatching = True
                                sibling_work_possible = bool(
                                    siblings_running
                                    or pending_claims
                                    or retest_dispatching
                                    or round_dispatching
                                )
                                if sibling_work_possible:
                                    lease_state_changed.clear()
                                else:
                                    # Wake empty siblings that were waiting for
                                    # this last outstanding claim to settle.
                                    lease_state_changed.set()
                            # Canonical work was checked first for this slot.
                            # Give the shared-seed lane one bounded dispatch per
                            # sweep. Keep every other idle slot re-polling while
                            # those retests run: a submission can become
                            # canonical-eligible after this empty poll, and a
                            # maintenance lease on one slot must not strand the
                            # rest of the host until its three-hour deadline.
                            if dispatch_retests or dispatch_round:
                                (
                                    claimed_alt_work,
                                    succeeded_alt_work,
                                ) = await run_elected_maintenance(
                                    dispatch_retests=dispatch_retests,
                                    dispatch_round=dispatch_round,
                                )
                                if claimed_alt_work and succeeded_alt_work:
                                    # The dispatcher itself becomes free only
                                    # after its maintenance work settles. Ask
                                    # for ordinary work immediately before this
                                    # sweep is allowed to end.
                                    continue
                                async with budget_lock:
                                    # A sibling may have started the next round
                                    # dispatch since this one finished.
                                    sibling_work_possible = bool(
                                        running
                                        or pending_claims
                                        or retest_dispatching
                                        or round_dispatching
                                    )
                            if not sibling_work_possible:
                                # Nothing of this worker's is in flight and the
                                # one retest dispatch found no work. End the
                                # sweep and let the ordinary cadence restart it.
                                break
                            # A sibling still holds a lease, and ``asyncio.gather``
                            # below does not return until it does -- up to the
                            # full ninety-minute lease. Breaking here would retire
                            # this slot for that entire time, and the sibling's own
                            # loop keeps re-claiming, so the sweep never ends and
                            # the slots that lost the first poll never poll again.
                            # That is how a host advertising eight slots serves
                            # exactly one benchmark no matter how high the
                            # platform's cap is set. The queue refills constantly
                            # (quorum openings, expiries, new submissions), so wait
                            # and ask again instead of leaving the sweep.
                            woken = await self._sleep_or_interrupt(
                                _jittered(_IDLE_SLOT_REPOLL_SECONDS),
                                stop_requested,
                                drain_requested,
                                lease_state_changed,
                            )
                            if woken:
                                # Every waiting sibling woke on the same event;
                                # stagger them so they do not reach Platform's
                                # one dispatch fence in the same instant.
                                await self._sleep_or_interrupt(
                                    random.uniform(
                                        0,
                                        _IDLE_SLOT_REPOLL_SECONDS
                                        * _WAKE_STAGGER_FRACTION,
                                    ),
                                    stop_requested,
                                    drain_requested,
                                )
                            async with budget_lock:
                                no_retest_work = bool(
                                    retests_dispatched
                                    and not retest_dispatching
                                    and not retest_work_claimed
                                    and not round_dispatching
                                    and not running
                                    and not pending_claims
                                )
                                # Idle siblings' own claims are always in flight
                                # on a slow Platform, so they alone must not keep
                                # an idle sweep alive forever.
                                idle_sweep_expired = bool(
                                    not running
                                    and not retest_dispatching
                                    and not round_dispatching
                                    and time.monotonic() - idle_since
                                    >= _IDLE_SWEEP_MAX_SECONDS
                                )
                            if no_retest_work or idle_sweep_expired:
                                break
                            continue
                        async with budget_lock:
                            pending_claims -= 1
                            lease_state_changed.set()
                        slot_claimed += 1
                        if job.slot_id != slot_id:
                            await self._report_ticket_failed(
                                job, "infrastructure", "ticket_slot_mismatch"
                            )
                            slot_failed += 1
                            break
                        if job.deadline <= datetime.now(UTC):
                            logger.warning(
                                "ticket for agent %s already past deadline %s",
                                job.agent_id,
                                job.deadline.isoformat(),
                            )
                            continue
                        # From here to the ``finally`` this slot is executing a
                        # lease, which is exactly the window that keeps an idle
                        # sibling waiting rather than abandoning the sweep.
                        async with budget_lock:
                            running += 1
                        try:
                            report = await self._score_job_within_lease(job)
                            details = (
                                report.details
                                if isinstance(report.details, dict)
                                else {}
                            )
                            slot_scored.append(
                                scored_agent_stat(job.miner_hotkey, report, details)
                            )
                        except ScoreSubmissionUnresolvedError as error:
                            # A LeaseRevokedError, so silent on the wire for the
                            # same reasons; logged on its own because nothing
                            # revoked the lease.
                            logger.warning(
                                "score submission for agent %s on %s did not "
                                "resolve; leaving the ticket to Platform: %s",
                                job.agent_id,
                                slot_id,
                                error,
                            )
                            self._clear_active_ticket()
                            slot_failed += 1
                        except LeaseRevokedError as error:
                            # Nothing is reported back, and that is the point.
                            # The platform revoked this lease itself, so there
                            # is no ticket left to hand back: `scoring_error`
                            # would consume an attempt the platform already took
                            # away, and `infrastructure` would mint a no-fault
                            # grant and re-lease the submission forever. Silence
                            # here is the correct wire behaviour.
                            #
                            # Listed first, and its own exception hierarchy, so
                            # it can never be reordered into the DittobenchError
                            # branch below the way LeaseDeadlineError can.
                            logger.warning(
                                "lease for agent %s on %s was revoked by the "
                                "platform; slot freed immediately instead of "
                                "at the lease TTL: %s",
                                job.agent_id,
                                slot_id,
                                error,
                            )
                            # The scoring path may have been cut before its own
                            # cleanup ran, so stop advertising a lease this
                            # worker no longer holds.
                            self._clear_active_ticket()
                            slot_failed += 1
                        except LeaseDeadlineError as error:
                            # Reported as scoring_error, never infrastructure.
                            # See LeaseDeadlineError: an artifact that consumed
                            # its whole lease without a verdict must consume the
                            # attempt, or the platform's no-fault infra grant
                            # re-leases it forever and it never resolves.
                            logger.warning(
                                "lease deadline reached for agent %s on %s "
                                "(deadline=%s); handing the ticket back as "
                                "scoring_error rather than letting it expire: "
                                "%s",
                                job.agent_id,
                                slot_id,
                                job.deadline.isoformat(),
                                error,
                            )
                            await self._report_ticket_failed(
                                job,
                                "scoring_error",
                                failure_detail(error),
                                container_log_tail(error),
                                harness_memory_of(error),
                            )
                            slot_failed += 1
                        except SandboxOomError as error:
                            logger.warning(
                                "sandbox out of memory for agent %s on %s; "
                                "deferring harness and continuing: %s",
                                job.agent_id,
                                slot_id,
                                error,
                            )
                            await self._report_ticket_failed(
                                job,
                                "sandbox_oom",
                                failure_detail(error),
                                container_log_tail(error),
                                harness_memory_of(error),
                            )
                            slot_failed += 1
                        except (
                            ValidatorInfrastructureError,
                            PlatformInfrastructureError,
                        ) as error:
                            logger.warning(
                                "validator infrastructure failed for agent %s "
                                "on %s; sibling slots continue: %s",
                                job.agent_id,
                                slot_id,
                                error,
                            )
                            await self._report_ticket_failed(
                                job,
                                "infrastructure",
                                failure_detail(error),
                                container_log_tail(error),
                                harness_memory_of(error),
                            )
                            self._healthy_slots.discard(slot_id)
                            if any(
                                code in str(error)
                                for code in (
                                    "sandbox_oom",
                                    "sandbox_tmpfs_exhausted",
                                    "host_memory_pressure",
                                )
                            ):
                                self._resource_blocked_until[slot_id] = (
                                    time.monotonic() + _RESOURCE_SLOT_RECOVERY_SECONDS
                                )
                            slot_failed += 1
                            break
                        except (DittobenchError, PlatformError) as error:
                            logger.warning(
                                "scoring agent %s failed on %s: %s",
                                job.agent_id,
                                slot_id,
                                error,
                            )
                            await self._report_ticket_failed(
                                job,
                                "scoring_error",
                                failure_detail(error),
                                container_log_tail(error),
                                harness_memory_of(error),
                            )
                            slot_failed += 1
                        finally:
                            async with budget_lock:
                                running -= 1
                                idle_since = time.monotonic()
                                lease_state_changed.set()
                    return slot_scored, slot_failed, slot_claimed
                finally:
                    _CURRENT_SLOT.reset(token)

            results = await asyncio.gather(
                *(run_slot(slot_id) for slot_id in sorted(self._healthy_slots))
            )
            for slot_scored, slot_failed, slot_claimed in results:
                scored.extend(slot_scored)
                failed += slot_failed
                queue_depth += slot_claimed
        outcome = _WeightOutcome()
        weights_ran = False
        onchain_last_update_block: int | None = None
        onchain_observed_block: int | None = None
        if set_weights and not self._new_work_blocked(stop_requested, drain_requested):
            await self._report_heartbeat("updating_weights")
            outcome = await self._update_weights()
            (
                onchain_last_update_block,
                onchain_observed_block,
            ) = await self._observe_onchain_weight_state()
            weights_ran = True
        self._telemetry.record_sweep(
            SweepStats(
                sweep_duration_s=time.monotonic() - started,
                queue_depth=queue_depth,
                failed_count=failed,
                failures_with_log_tail=self._sweep_failures_with_log_tail,
                scored=scored,
                leaderboard=outcome.leaderboard,
                weights=outcome.weights,
                weights_submitted=outcome.submitted,
                weights_fold=outcome.fold,
                weights_due=set_weights,
                burn_hotkey=self._last_burn_hotkey,
                onchain_last_update_block=onchain_last_update_block,
                onchain_observed_block=onchain_observed_block,
            )
        )
        await self._report_heartbeat("idle")
        return _SweepOutcome(queue_depth=queue_depth, weights_ran=weights_ran)

    def _available_slots(self) -> set[str]:
        """Slots this sweep may claim on: unblocked, and within scorer capacity.

        The scorer's advertised full-run capacity is a hard ceiling -- claiming
        past it only earns a 429 from a saturated run-slot channel. The two
        values ride one Compose variable, so they agree on a stack that was
        recreated together; they can disagree only while a targeted update has
        refreshed the worker but not yet the scorer.

        That window is why this narrows instead of refusing. Both are true
        bounds, so the smaller one is the safe answer, and a worker that
        advertises more slots than its scorer can serve degrades to the scorer's
        number rather than stopping. Refusing outright would turn a transient
        update ordering into a validator that scores nothing at all, and a
        three-validator quorum cannot spare one.
        """
        # A host past its own resource ceiling offers nothing this sweep. It
        # keeps heartbeating (with ``admission="resource_constrained"``), and
        # any slot already running a benchmark stays in ``capacity.active``, so
        # a live lease is never mistaken for an abandoned one.
        if self._admission != "accepting":
            return set()
        scorer_capacity = int(getattr(self._dittobench, "full_run_capacity", 1))
        capacity = scorer_capacity
        memory_slots = self._memory_admitted_slots()
        if memory_slots is not None and memory_slots < capacity:
            # Host memory binds; ``_memory_admitted_slots`` already logs it.
            capacity = memory_slots
        unblocked = sorted(
            slot_id
            for slot_id in self._slots
            if self._resource_blocked_until.get(slot_id, 0.0) <= time.monotonic()
        )
        # Keyed on both counts the message names, so a memory change under a
        # steady scorer mismatch still logs the new effective slot count.
        narrowed = (
            (scorer_capacity, capacity) if scorer_capacity < len(self._slots) else None
        )
        # Every heartbeat re-asks this, so log the scorer mismatch when it
        # changes, not once per heartbeat for as long as it lasts.
        if narrowed is not None and narrowed != self._scorer_narrowing_logged:
            logger.warning(
                "configured validator capacity %s exceeds scorer capacity %s; "
                "running %s slot(s) until the stack agrees",
                len(self._slots),
                scorer_capacity,
                capacity,
            )
        self._scorer_narrowing_logged = narrowed
        return set(unblocked[:capacity])

    def _memory_admitted_slots(self) -> int | None:
        """Slots whose harness caps fit in host memory less the reserve.

        ``None`` when the host's memory is unobserved (no collector, or a probe
        failure): absence of evidence never stops a validator from working.
        """
        if self._system_metrics is None:
            return None
        try:
            specs = self._system_metrics.host_specs()
        except Exception:  # noqa: BLE001 - telemetry must never gate work
            return None
        if not isinstance(specs, HostSpecs):
            return None
        cap = self._sandbox_memory_limit_mib
        configured = len(self._slots)
        # A running lease keeps the cap it was issued under. After the operator
        # lowers the live cap, whatever those leases may use beyond it is host
        # memory new slots cannot have, so it comes off the host before sizing.
        over_cap = sum(
            max(0, (slot.memory_limit_mib or cap) - cap)
            for slot in self._slots.values()
            if slot.active_agent_id is not None
        )
        admitted = self._resource_ceilings.memory_admitted_slots(
            specs.memory_total_mib - over_cap, cap
        )
        key = (admitted, configured, cap, over_cap)
        if key != self._memory_admitted_slots_logged:
            self._log_memory_admission(
                admitted=admitted,
                configured=configured,
                cap=cap,
                host_mib=specs.memory_total_mib,
                held_mib=over_cap,
                previously_limited=(
                    self._memory_admitted_slots_logged is not None
                    and self._memory_admitted_slots_logged[0]
                    < self._memory_admitted_slots_logged[1]
                ),
            )
        self._memory_admitted_slots_logged = key
        return admitted

    def _log_memory_admission(
        self,
        *,
        admitted: int,
        configured: int,
        cap: int,
        host_mib: int,
        previously_limited: bool,
        held_mib: int = 0,
    ) -> None:
        """Say how many slots host memory admits, and what would admit them all.

        Logged on change only. The validator's own log is the one place a
        third-party operator is sure to look, so it carries the fix path in
        host memory, not just the count. The figures are what to provision at
        the live cap; ``held_mib`` is memory that running leases issued under a
        higher cap hold until they finish, named separately because it drains
        on its own and needs no new hardware.
        """
        reserve = self._resource_ceilings.host_memory_reserve_mib
        needed_all = self._resource_ceilings.memory_required_mib(configured, cap)
        held = (
            f" A further {held_mib} MiB is held until leases issued under a "
            "higher cap finish."
            if held_mib > 0
            else ""
        )
        if admitted == 0:
            logger.error(
                "host memory admits no benchmark slot at the %s MiB harness "
                "cap (%s MiB host, %s MiB reserve): this validator cannot score. "
                "It keeps heartbeating and setting weights. Needs at least %s "
                "MiB for 1 slot and %s MiB for all %s configured slot(s).%s",
                cap,
                host_mib,
                reserve,
                self._resource_ceilings.memory_required_mib(1, cap),
                needed_all,
                configured,
                held,
            )
        elif admitted < configured:
            logger.warning(
                "host memory admits %s of %s configured slot(s) at the %s MiB "
                "harness cap (%s MiB host, %s MiB reserve); the rest are never "
                "offered. Needs at least %s MiB for all %s.%s",
                admitted,
                configured,
                cap,
                host_mib,
                reserve,
                needed_all,
                configured,
                held,
            )
        elif previously_limited:
            logger.info(
                "host memory now admits all %s configured slot(s) at the %s MiB "
                "harness cap (%s MiB host)",
                configured,
                cap,
                host_mib,
            )

    async def _scoring_preflight(self) -> bool:
        """Functionally probe scorer dependencies before requesting a lease."""
        preflight = getattr(self._dittobench, "preflight", None)
        if preflight is None:
            self._healthy_slots = self._available_slots()
            return True
        try:
            result = preflight()
            if inspect.isawaitable(result):
                await result
            # A successful trusted scorer probe is the recovery signal for
            # capacity dropped by a prior sibling failure or dependency outage.
            self._healthy_slots = self._available_slots()
            return True
        except ValidatorInfrastructureError as e:
            self._healthy_slots.clear()
            logger.warning(
                "validator scoring preflight failed; no ticket will be claimed "
                "this sweep: %s",
                e,
            )
            return False

    async def _refresh_heartbeat_for_job(
        self, *, sent_after: float | None = None
    ) -> None:
        """Send a heartbeat unless Platform already has a fresh enough one.

        Without ``sent_after`` the bar is :data:`_JOB_HEARTBEAT_REFRESH_SECONDS`.
        With it, only a heartbeat accepted after that instant counts, so every
        slot rejected by the same stale gate shares one refresh.
        """
        async with self._job_heartbeat_lock:
            last = self._last_accepted_heartbeat_sent_at
            if last is not None and (
                last > sent_after
                if sent_after is not None
                else self._heartbeat_clock.time() - last
                < _JOB_HEARTBEAT_REFRESH_SECONDS
            ):
                return
            await self._report_heartbeat("polling")

    async def _request_job_with_fresh_heartbeat(
        self, slot_id: str
    ) -> JobResponse | None:
        """Claim canonical work, refreshing a stale heartbeat at most once.

        Platform's compatibility gate refuses a claim (428) when this hotkey's
        last heartbeat is older than its window. An idle sweep can outlive that
        window, so refresh first; if Platform still answers 428, refresh once
        more and retry once. A second refusal propagates and isolates the slot.
        """
        await self._refresh_heartbeat_for_job()
        requested_at = self._heartbeat_clock.time()
        try:
            return await self._platform.request_job(slot_id=slot_id)
        except PlatformHeartbeatRequiredError as error:
            logger.info(
                "job request for %s needs a fresh heartbeat; refreshing and "
                "retrying once: %s",
                slot_id,
                error,
            )
        await self._refresh_heartbeat_for_job(sent_after=requested_at)
        return await self._platform.request_job(slot_id=slot_id)

    async def _report_heartbeat(
        self,
        state: ValidatorRuntimeState,
        *,
        active_snapshot: tuple[UUID | None, BenchmarkProgress | None] | None = None,
    ) -> bool:
        """Coalesce callers and send at most once per wall-clock second."""
        self._weight_receipt_relay.schedule_recovery()
        slot_id = _CURRENT_SLOT.get()
        sent_progress = active_snapshot[1] if active_snapshot is not None else None
        async with self._active_heartbeat_lock:
            if (
                self._coalesced_heartbeat_task is None
                and int(self._heartbeat_clock.time()) > self._last_heartbeat_timestamp
            ):
                delivered = await self._report_heartbeat_unlocked(state)
                if delivered and sent_progress is not None:
                    self._record_delivered_progress(slot_id, sent_progress)
                return delivered
            self._pending_heartbeat_state = state
            if sent_progress is not None:
                self._pending_heartbeat_progress[slot_id] = sent_progress
            if self._coalesced_heartbeat_task is None:
                self._coalesced_heartbeat_task = asyncio.create_task(
                    self._flush_coalesced_heartbeat(),
                    name="validator-heartbeat-coalescer",
                )
            task = self._coalesced_heartbeat_task
        # Bounded callers may time out without cancelling the shared flush for
        # another slot. The next snapshot contains every slot's latest state.
        return await asyncio.shield(task)

    async def _flush_coalesced_heartbeat(self) -> bool:
        """Wait for the next wall second, then publish the newest snapshot."""
        try:
            while True:
                delay = (
                    self._last_heartbeat_timestamp + 1 - self._heartbeat_clock.time()
                )
                if delay > 0:
                    await self._heartbeat_clock.sleep(delay)
                async with self._active_heartbeat_lock:
                    if (
                        int(self._heartbeat_clock.time())
                        <= self._last_heartbeat_timestamp
                    ):
                        continue
                    state = self._pending_heartbeat_state or "idle"
                    self._pending_heartbeat_state = None
                    sent_progress = self._pending_heartbeat_progress
                    self._pending_heartbeat_progress = {}
                    try:
                        delivered = await self._report_heartbeat_unlocked(state)
                        if delivered:
                            for slot_id, progress in sent_progress.items():
                                self._record_delivered_progress(slot_id, progress)
                        return delivered
                    finally:
                        self._coalesced_heartbeat_task = None
        except BaseException:
            async with self._active_heartbeat_lock:
                if self._coalesced_heartbeat_task is asyncio.current_task():
                    self._coalesced_heartbeat_task = None
            raise

    def _record_delivered_progress(
        self, slot_id: str, progress: BenchmarkProgress
    ) -> None:
        slot = self._slots[slot_id]
        slot.last_progress_heartbeat_monotonic = time.monotonic()
        slot.last_progress_bucket = self._progress_bucket(progress)

    def heartbeat_attempt_age_seconds(self) -> float:
        """Seconds since this worker last finished a heartbeat attempt.

        Counts every finished attempt, accepted or not: a Platform outage is not
        a wedged worker. The liveness watchdog reads it from another thread; a
        float read is atomic under the GIL.
        """
        return time.monotonic() - self._last_heartbeat_attempt_monotonic

    async def _report_heartbeat_unlocked(
        self,
        state: ValidatorRuntimeState,
        *,
        active_snapshot: tuple[UUID | None, BenchmarkProgress | None] | None = None,
    ) -> bool:
        """Best-effort signed build + runtime report; never gate validator work."""
        del active_snapshot  # v10+ always signs one atomic all-slot snapshot.
        try:
            return await self._send_heartbeat_unlocked(state)
        finally:
            self._last_heartbeat_attempt_monotonic = time.monotonic()

    async def _send_heartbeat_unlocked(self, state: ValidatorRuntimeState) -> bool:
        self._note_drain_requested()
        capacity = self._capacity_snapshot()
        primary = sorted(capacity.active, key=lambda slot: slot.slot_id)
        active_agent_id = primary[0].agent_id if primary else None
        benchmark_progress = primary[0].progress if primary else None
        if primary:
            state = "running_benchmark"
        if (
            self._admission == "accepting"
            and active_agent_id is None
            and any(
                time.monotonic() < slot.retain_failed_progress_until
                for slot in self._slots.values()
            )
        ):
            return True
        try:
            build = validator_build_info()
            sent_at = self._heartbeat_clock.time()
            timestamp = int(sent_at)
            if timestamp <= self._last_heartbeat_timestamp:
                raise RuntimeError("heartbeat wall-clock rate limit was bypassed")
            self._last_heartbeat_timestamp = timestamp
            system_metrics = self._collect_system_metrics()
            # Every heartbeat re-decides, not just the sweep boundary: a disk
            # that fills during a 90-minute run must show up as constrained on
            # the next heartbeat, not one whole sweep later. Recovery narrows
            # nothing here (``_healthy_slots &=`` below only ever shrinks); the
            # next sweep's preflight is what re-opens the slots.
            self._refresh_resource_admission(system_metrics)
            capabilities, stack = validator_capabilities_and_stack()
            capability_probe = getattr(
                self._dittobench, "scorer_benchmark_capability", None
            )
            # No probe ran (no dittobench client is wired up). The heartbeat
            # says exactly that rather than omitting the field, so "this
            # validator observed nothing" stays distinguishable from "this
            # validator is too old to observe anything".
            scorer_benchmarks = ScorerBenchmarkCapability(
                status="unreachable",
                supported_bench_versions=(),
                probe=ScorerLivenessProbe(outcome="not_probed", observed_at=timestamp),
            )
            if capability_probe is not None:
                observed = capability_probe(stack)
                if inspect.isawaitable(observed):
                    scorer_benchmarks = await observed
            # The freshly probed scorer capacity is a ceiling, not a kill
            # switch: narrow the advertisement to what the scorer can serve so a
            # worker briefly ahead of its scorer keeps offering the slots that
            # do work. See :meth:`_available_slots`.
            self._healthy_slots &= self._available_slots()
            # The scorer probe above is authoritative for capacity. Rebuild the
            # signed snapshot after it so a runtime capacity drop is visible in
            # this heartbeat, not one event later.
            capacity = self._capacity_snapshot()
            primary = sorted(capacity.active, key=lambda slot: slot.slot_id)
            active_agent_id = primary[0].agent_id if primary else None
            benchmark_progress = primary[0].progress if primary else None
            if primary:
                state = "running_benchmark"
            stack = bind_observed_scorer_identity(stack, scorer_benchmarks)
            # The generator-round lane asks for work only once the scorer has
            # been observed serving the round mode.
            self._scorer_runs_generator_rounds = bool(
                scorer_benchmarks.status == "fresh_verified"
                and scorer_benchmarks.generator_rounds
            )
            self._scorer_builtin_oracle = (
                scorer_benchmarks.generator_frontier_oracle_builtin
                if self._scorer_runs_generator_rounds
                else None
            )
            self._scorer_round_bench_versions = (
                scorer_benchmarks.generator_round_bench_versions
                if scorer_benchmarks.generator_round_bench_versions is not None
                else LEGACY_SCORER_ROUND_BENCH_VERSIONS
            )
            capabilities = capabilities.model_copy(
                update={
                    "scorer_benchmarks": scorer_benchmarks,
                    "treasury_weights": await self._treasury_weight_capability(),
                    "round_commitments": self._round_commitments.supported(),
                    "season_commitments": (self._round_commitments.supports_seasons()),
                }
            )
            # v9: per-component runtime health. A collector failure (or no
            # collector, as in older wiring and unit-test doubles) degrades to
            # the conservative all-unknown snapshot rather than blocking the
            # heartbeat or inventing observations.
            stack_health = None
            if self._stack_health is not None:
                try:
                    stack_health = await self._stack_health.collect(
                        stack=stack, scorer=scorer_benchmarks
                    )
                except Exception as probe_error:  # noqa: BLE001 - never gate work
                    logger.warning(
                        "stack-health collection failed; reporting unknown: %s",
                        probe_error,
                    )
            if stack_health is None:
                stack_health = fallback_stack_health()
            updater_status = collect_updater_status(observed_at=timestamp)
            host_specs = self._collect_host_specs(build.protocol_version)
            nonce = uuid4()
            signature = sign_heartbeat(
                self._keypair,
                validator_hotkey=self._config.validator_hotkey,
                software_version=build.software_version,
                protocol_version=build.protocol_version,
                code_digest=build.code_digest,
                state=state,
                active_agent_id=active_agent_id,
                system_metrics=system_metrics,
                benchmark_progress=benchmark_progress,
                capabilities=capabilities,
                stack=stack,
                stack_health=stack_health,
                benchmark_capacity=capacity,
                confirmation_progress=self._confirmation_progress_snapshot(),
                updater_status=updater_status,
                weights_fold=self._last_weights_fold,
                host_specs=host_specs,
                timestamp=timestamp,
                nonce=nonce,
            )
            request = ValidatorHeartbeatRequest(
                validator_hotkey=self._config.validator_hotkey,
                software_version=build.software_version,
                protocol_version=build.protocol_version,
                code_digest=build.code_digest,
                state=state,
                active_agent_id=active_agent_id,
                system_metrics=system_metrics,
                benchmark_progress=benchmark_progress,
                capabilities=capabilities,
                stack=stack,
                stack_health=stack_health,
                benchmark_capacity=capacity,
                confirmation_progress=self._confirmation_progress_snapshot(),
                updater_status=updater_status,
                weights_fold=self._last_weights_fold,
                host_specs=host_specs,
                # Protocol 38, outside the signed bytes like the leases ack.
                cathedral_verifier=self._cathedral.status(),
                nonce=nonce,
                timestamp=timestamp,
                signature=signature,
            )
            response = await self._platform.submit_heartbeat(request)
            if response.accepted:
                self._last_accepted_heartbeat_sent_at = sent_at
            # Update safety requires fresh platform acceptance. A later
            # rejection must revoke an earlier success instead of leaving the
            # updater-visible state permanently sticky.
            self._platform_accepted = response.accepted
            self._bootstrap_resume_ready = response.accepted and _stack_can_self_resume(
                scorer_benchmarks, stack_health
            )
            self._adopt_live_sandbox_cap(response.sandbox_memory_limit_mib)
            self._apply_lease_roster(response, advertised=capacity)
            return response.accepted
        except Exception as e:  # noqa: BLE001 - observability must never gate work
            # Reached when the heartbeat never landed: unreachable platform,
            # rejection, malformed body. Nothing is cancelled from here, and
            # that is structural rather than a rule to remember -- the roster is
            # only ever read from a response that exists.
            self._platform_accepted = False
            self._bootstrap_resume_ready = False
            logger.warning("validator heartbeat failed (scoring continues): %s", e)
            return False

    def _adopt_live_sandbox_cap(self, cap_mib: int | None) -> None:
        """Size host memory admission to the cap Platform says is live.

        A lease also carries the cap, but a host whose memory admits no slot
        never gets a lease, so without this it would judge itself against the
        envelope default forever, whatever the operator set. ``None`` (an older
        Platform, or a cap it could not read) keeps the cap last seen.
        """
        if (
            not isinstance(cap_mib, int)
            or isinstance(cap_mib, bool)
            or cap_mib <= 0
            or cap_mib == self._sandbox_memory_limit_mib
        ):
            return
        logger.info(
            "live harness memory cap is %s MiB (was %s MiB); re-sizing host "
            "memory admission",
            cap_mib,
            self._sandbox_memory_limit_mib,
        )
        self._sandbox_memory_limit_mib = cap_mib

    def _apply_lease_roster(
        self, response: ValidatorHeartbeatResponse, *, advertised: BenchmarkCapacity
    ) -> None:
        """Stop any advertised run whose lease the platform no longer lists.

        ``advertised`` is the capacity this very heartbeat carried, and pairing
        it with that heartbeat's own answer is what makes the diff sound without
        comparing clocks: the platform read its ledger while handling the
        request, hence strictly after this worker had claimed every slot named in
        it. See :mod:`ditto.validator.lease_roster`.

        This is the validator voluntarily standing down because the platform
        told it the lease is gone. It is not the platform inferring idleness from
        silence, which is the thing ditto-platform#496 exists to forbid: a slot
        that has never reported is *more* protected here, not less, because a
        lease the platform still holds is listed whether or not it has heard
        progress on it.
        """
        roster = read_roster(response)
        if isinstance(roster, RosterUnknown):
            logger.debug("heartbeat carried no lease roster: %s", roster.reason)
            return
        for slot_id, agent_id in plan_cancellations(roster, advertised=advertised):
            slot = self._slots.get(slot_id)
            if slot is None or slot.active_agent_id != agent_id:
                # The run finished, or the slot moved on, between building the
                # request and reading its answer. A normal no-op: any score it
                # already produced is refused with a clean 409 if the lease
                # really did go away.
                continue
            if slot.revoked.is_set():
                continue
            if slot.score_accepted:
                # Platform dropped the lease because it accepted this slot's
                # score, not because it took the lease back: the transcript
                # upload behind the accepted score is still running (#2966).
                continue
            if slot.submitting_score:
                # Recorded, not acted on: the in-flight submission's answer
                # decides, and a refusal is then reported as this revocation.
                logger.info(
                    "platform stopped listing the lease for agent %s on %s "
                    "while its score was being submitted; the submission's "
                    "answer decides",
                    agent_id,
                    slot_id,
                )
                slot.revoked.set()
                continue
            logger.warning(
                "platform no longer holds the lease for agent %s on %s; "
                "cancelling the run rather than spending the rest of the lease "
                "on a score it will refuse",
                agent_id,
                slot_id,
            )
            slot.revoked.set()

    async def _heartbeat_while_active(self, stop: asyncio.Event) -> None:
        """Refresh ``running_benchmark`` until the current scorer call ends."""
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=_ACTIVE_HEARTBEAT_SECONDS)
            except TimeoutError:
                await self._emit_active_heartbeat()

    @staticmethod
    def _progress_bucket(progress: BenchmarkProgress) -> int | None:
        """Return the platform-facing five-percent bucket for throttling only."""
        if progress.completed is None or progress.total is None:
            return None
        percent = progress.completed * 100 // progress.total
        return min(100, percent // 5 * 5)

    async def _emit_active_heartbeat(self) -> bool:
        """Attempt one active heartbeat and remember its aggregate progress."""
        sent_progress = self._benchmark_progress
        active_snapshot = (self._active_agent_id, sent_progress)
        task = asyncio.create_task(
            asyncio.wait_for(
                self._report_heartbeat(
                    "running_benchmark", active_snapshot=active_snapshot
                ),
                timeout=_ACTIVE_TELEMETRY_HARD_TIMEOUT_SECONDS,
            ),
            name="validator-active-heartbeat",
        )
        try:
            delivered = await asyncio.wait_for(
                asyncio.shield(task),
                timeout=_ACTIVE_TELEMETRY_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            # ``wait_for`` used to cancel the send here. During a parallel claim
            # burst the heartbeat lock serializes siblings, so a healthy send
            # could cross the two-second caller budget before it even reached
            # the network. Its first ``preparing`` snapshot then vanished until
            # the scorer's later progress loop started, making occupied slots
            # read as "Benchmark progress not reported". Detach the bounded task
            # instead: scoring continues now and the all-slot snapshot still has
            # a chance to land.
            self._background_heartbeat_tasks.add(task)
            task.add_done_callback(self._finish_background_heartbeat)
            logger.warning(
                "validator progress heartbeat exceeded caller budget; "
                "delivery continues in background"
            )
            delivered = False
        except asyncio.CancelledError:
            # Worker shutdown is different from the caller's telemetry budget:
            # do not leave a detached send behind when the owning task is gone.
            task.cancel()
            raise
        return delivered

    def _finish_background_heartbeat(self, task: asyncio.Task[bool]) -> None:
        """Consume one detached heartbeat result and release its strong ref."""
        self._background_heartbeat_tasks.discard(task)
        if task.cancelled():
            return
        try:
            delivered = task.result()
        except TimeoutError:
            logger.warning(
                "validator progress heartbeat reached the background hard "
                "timeout; scoring continues"
            )
        except Exception as error:  # noqa: BLE001 - telemetry remains fail-open
            logger.warning(
                "validator background progress heartbeat failed; scoring continues: %s",
                error,
            )
        else:
            if not delivered:
                logger.warning(
                    "validator background progress heartbeat was not accepted; "
                    "scoring continues"
                )

    async def _report_heartbeat_bounded(
        self,
        state: ValidatorRuntimeState,
        *,
        active_snapshot: tuple[UUID | None, BenchmarkProgress | None] | None = None,
    ) -> bool:
        """Bound telemetry I/O while a ticket is on the submission path."""
        try:
            return await asyncio.wait_for(
                self._report_heartbeat(state, active_snapshot=active_snapshot),
                timeout=_ACTIVE_TELEMETRY_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            logger.warning("validator progress heartbeat timed out; scoring continues")
            return False

    async def _publish_benchmark_progress(
        self,
        stage: BenchmarkProgressStage,
        *,
        completed: int | None = None,
        total: int | None = None,
    ) -> bool:
        """Cache safe progress and publish stage/count changes at bounded cadence."""
        if self._active_ticket_deadline is None or self._active_agent_id is None:
            return False
        try:
            previous = self._benchmark_progress
            if previous is not None:
                # DittoBench can briefly move from ``running`` back through its
                # internal ``seeding``/``generating`` phases. Public progress is
                # one monotonic lifecycle, so never regress a signed stage.
                if _PROGRESS_STAGE_ORDER[stage] < _PROGRESS_STAGE_ORDER[previous.stage]:
                    return False
                # An unstable/malformed same-stage poll must not erase a count
                # already accepted by the platform and later look like a
                # regression. Preserve the last safe aggregate instead.
                if (
                    stage == previous.stage
                    and completed is None
                    and total is None
                    and previous.completed is not None
                ):
                    completed = previous.completed
                    total = previous.total
            progress = BenchmarkProgress(
                stage=stage,
                completed=completed,
                total=total,
                ticket_deadline=self._active_ticket_deadline,
                run_token=self._active_run_token,
            )
            self._benchmark_progress = progress
            bucket = self._progress_bucket(progress)
            stage_changed = previous is None or previous.stage != progress.stage
            count_update_due = (
                not stage_changed
                and bucket is not None
                and bucket != self._last_progress_bucket
                and (
                    self._last_progress_heartbeat_monotonic is None
                    or time.monotonic() - self._last_progress_heartbeat_monotonic
                    >= _PROGRESS_UPDATE_SECONDS
                )
            )
            # The scorer's terminal failed poll is followed immediately by its
            # exception. Retry that one generic heartbeat so the exception path
            # knows whether a failure state was actually accepted before it
            # suppresses the clearing heartbeat for the visibility window.
            if stage_changed or count_update_due or stage == "failed_retrying":
                return await self._emit_active_heartbeat()
            return False
        except Exception:  # noqa: BLE001 - telemetry validation is fail-open
            logger.warning("benchmark progress update dropped; scoring continues")
            return False

    def _confirmation_progress_snapshot(self) -> list[ConfirmationProgress]:
        """Return one atomic, stable-order view of independent LongMem slots."""
        return [
            self._confirmation_progress[slot_id]
            for slot_id in sorted(self._confirmation_progress)
        ]

    def _confirmation_stage(self, slot_id: str) -> str:
        """Last stage this slot published, or ``unknown`` before the first one."""
        progress = self._confirmation_progress.get(slot_id)
        return progress.stage if progress is not None else "unknown"

    def _record_confirmation_longmem_diagnostics(
        self,
        job: V9ConfirmationJobResponse,
        diagnostics: V9ConfirmationLongMemDiagnostics | None,
        case_total: int,
    ) -> None:
        """Surface allowlisted diagnostics behind a completed LongMem run.

        Covers received harness failures (where signed evidence is an official
        zero) and deterministic judge prompt-injection heuristic flags.
        Observational only: it never changes the report.
        """
        if diagnostics is None or (
            diagnostics.received_failures <= 0
            and diagnostics.judge_injection_flagged_cases <= 0
        ):
            return
        kinds = dict(sorted(diagnostics.received_failure_kinds.items()))
        injection_signals = dict(sorted(diagnostics.judge_injection_signals.items()))
        if diagnostics.received_failures > 0:
            logger.warning(
                "v9 confirmation bundle %s: %d/%d LongMem cases were received harness "
                "failures kinds=%s reader_attempts=%d reader_agent_rejections=%d "
                "embedding_dispatches=%d",
                job.bundle_id,
                diagnostics.received_failures,
                case_total,
                kinds,
                diagnostics.received_failure_reader_attempts,
                diagnostics.received_failure_reader_agent_rejections,
                diagnostics.received_failure_embedding_dispatches,
            )
        if diagnostics.judge_injection_flagged_cases > 0:
            logger.warning(
                "v9 confirmation bundle %s: %d/%d LongMem cases triggered judge "
                "prompt-injection heuristic signals=%s",
                job.bundle_id,
                diagnostics.judge_injection_flagged_cases,
                case_total,
                injection_signals,
            )
        try:
            self._telemetry.record_confirmation_longmem_diagnostics(
                ConfirmationLongMemDiagnosticsStat(
                    bundle_id=str(job.bundle_id),
                    case_count=case_total,
                    received_failures=diagnostics.received_failures,
                    received_failure_kinds=kinds,
                    received_failure_reader_attempts=(
                        diagnostics.received_failure_reader_attempts
                    ),
                    received_failure_reader_agent_rejections=(
                        diagnostics.received_failure_reader_agent_rejections
                    ),
                    received_failure_embedding_dispatches=(
                        diagnostics.received_failure_embedding_dispatches
                    ),
                    judge_injection_flagged_cases=(
                        diagnostics.judge_injection_flagged_cases
                    ),
                    judge_injection_signals=injection_signals,
                )
            )
        except Exception as telemetry_error:  # noqa: BLE001 - never break a slot
            # A completed run must never be handed back as execution_failed
            # because its observational side channel could not be published.
            logger.warning(
                "confirmation diagnostics telemetry failed (continuing): %s",
                telemetry_error,
            )

    def _record_confirmation_failure(
        self,
        error: BaseException,
        stage: str,
        hand_back_reason: str,
    ) -> None:
        """Publish an allowlisted failure class. Never raises, never scores."""
        try:
            self._telemetry.record_confirmation_failure(
                ConfirmationFailureStat(
                    failure_class=confirmation_failure_class(error),
                    stage=stage,
                    hand_back_reason=hand_back_reason,
                )
            )
        except Exception as telemetry_error:  # noqa: BLE001 - never break a slot
            logger.warning(
                "confirmation failure telemetry failed (continuing): %s",
                telemetry_error,
            )

    async def _publish_confirmation_progress(
        self,
        job: V9ConfirmationJobResponse,
        stage: ConfirmationProgressStage,
        *,
        completed: int | None = None,
        total: int | None = None,
    ) -> bool:
        """Publish privacy-safe ticket progress without gating confirmation work."""
        try:
            previous = self._confirmation_progress.get(job.slot_id)
            progress = ConfirmationProgress(
                bundle_id=job.bundle_id,
                ticket_id=job.ticket_id,
                agent_id=job.agent_id,
                slot_id=job.slot_id,
                stage=stage,
                completed=completed,
                total=total,
                ticket_deadline=job.deadline,
            )
            self._confirmation_progress[job.slot_id] = progress
            if previous != progress:
                return await self._report_heartbeat_bounded("polling")
        except Exception:  # noqa: BLE001 - progress must never gate execution
            logger.warning(
                "confirmation progress update dropped; execution continues slot=%s",
                job.slot_id,
            )
        return False

    async def _clear_confirmation_progress(self, slot_id: str) -> None:
        """Clear a completed/returned confirmation slot from the next heartbeat."""
        if self._confirmation_progress.pop(slot_id, None) is None:
            return
        try:
            await self._report_heartbeat_bounded("polling")
        except Exception:  # noqa: BLE001 - cleanup telemetry is fail-open
            logger.warning(
                "confirmation progress clear dropped; next heartbeat will reconcile "
                "slot=%s",
                slot_id,
            )

    async def _on_dittobench_progress(
        self, snapshot: DittobenchProgressSnapshot
    ) -> None:
        """Map an already-sanitized scorer snapshot onto the signed heartbeat."""
        # Learn the run identity the moment the scorer first reports it; from
        # here on every progress heartbeat for this ticket carries the token.
        if snapshot.run_token is not None:
            self._active_run_token = snapshot.run_token
        completed = snapshot.completed
        total = snapshot.total
        if snapshot.stage == "finalizing" and (
            completed is None or total is None or completed != total
        ):
            previous = self._benchmark_progress
            if (
                previous is None
                or previous.completed is None
                or previous.completed != previous.total
            ):
                return
            completed = previous.completed
            total = previous.total
        await self._publish_benchmark_progress(
            snapshot.stage, completed=completed, total=total
        )

    async def _begin_active_ticket(
        self,
        agent_id: UUID,
        ticket_deadline: datetime,
        bench_version: int = DEFAULT_BENCH_VERSION,
        memory_limit_mib: int | None = None,
    ) -> None:
        """Reset progress throttling and publish artifact preparation promptly.

        Idempotent per lease. ``_score_job`` claims the slot before handing off
        to inference activation so the slot is never silently occupied, and the
        scoring path then announces the run proper; the second call must not
        re-emit ``preparing`` or discard the progress already published for this
        exact lease.
        """
        slot = self._slot_state()
        if memory_limit_mib is not None:
            slot.memory_limit_mib = memory_limit_mib
        elif slot.memory_limit_mib is None:
            # A lease that names no cap runs at the one this worker believes
            # is live.
            slot.memory_limit_mib = self._sandbox_memory_limit_mib
        if (
            self._active_agent_id == agent_id
            and self._active_ticket_deadline == ticket_deadline
            and self._benchmark_progress is not None
        ):
            return
        self._retain_failed_progress_until = 0.0
        self._active_agent_id = agent_id
        self._active_ticket_deadline = ticket_deadline
        self._slot_state().submitting_score = False
        self._slot_state().score_accepted = False
        self._slot_state().bench_version = bench_version
        self._active_run_token = None
        self._benchmark_progress = None
        self._last_progress_heartbeat_monotonic = None
        self._last_progress_bucket = None
        await self._publish_benchmark_progress("preparing")

    def _clear_active_ticket(self) -> None:
        # ``submitting_score``/``score_accepted`` are left for the lease's
        # revocation watchdog, which resets them once it is gone; the next
        # ``_begin_active_ticket`` resets them too.
        self._active_agent_id = None
        self._active_ticket_deadline = None
        self._active_run_token = None
        self._benchmark_progress = None
        self._last_progress_heartbeat_monotonic = None
        self._last_progress_bucket = None
        self._slot_state().bench_version = None
        self._slot_state().memory_limit_mib = None

    async def _treasury_weight_capability(self) -> TreasuryWeightCapability | None:
        """Advertise only local crypto approval plus the actual queued backend guard."""
        try:
            approval = configured_treasury_approval(self._config)
            read = getattr(self._weight_setter, "get_treasury_weight_capability", None)
            if approval is None or not callable(read):
                return None
            async with asyncio.timeout(3):
                raw = await read()
            if raw is None:
                return None
            capability = TreasuryWeightCapability.model_validate(raw)
            if (
                capability.approved_policy_digest != approval.policy.digest
                or capability.collector_policy_digest
                != approval.policy.collector_policy_digest
            ):
                return None
            return capability
        except Exception as error:  # noqa: BLE001 - absence never grants authority
            logger.warning(
                "treasury guard capability unavailable: %s", type(error).__name__
            )
            return None

    async def _update_weights(self) -> _WeightOutcome:
        """Recompute weights from the durable ledger and submit them.

        Reads the platform's best-score-per-miner ledger and folds it into the
        KOTH+ATH weight vector. On a ledger-read failure it leaves the current
        on-chain weights untouched (rather than zeroing everyone) and lets the
        next epoch retry. Returns what happened (leaderboard + weights + whether
        submitted) for telemetry.
        """
        try:
            ledger = await self._platform.get_ledger()
        except PlatformError as e:
            logger.warning("ledger fetch failed; weights unchanged this epoch: %s", e)
            return _WeightOutcome()

        treasury_pin = getattr(ledger, "treasury_pin", None)
        if treasury_pin is not None:
            try:
                if isinstance(treasury_pin, TreasuryLedgerPin):
                    treasury_pin = TreasuryLedgerPin.model_validate(treasury_pin)
                else:
                    treasury_pin = EnforcingTreasuryPin.model_validate(treasury_pin)
            except (ValueError, TypeError):
                logger.warning("malformed treasury pin; weights refused")
                return _WeightOutcome()
        enforcing = isinstance(treasury_pin, EnforcingTreasuryPin)
        treasury_authority: TreasuryWeightAuthority | None = None
        if isinstance(treasury_pin, EnforcingTreasuryPin):
            try:
                if getattr(ledger, "stale", False) or (
                    ledger.epoch_index != treasury_pin.epoch_index
                    or ledger.pinned_block != treasury_pin.pinned_block
                ):
                    raise ValueError(
                        "enforcing treasury ledger is stale or inconsistent"
                    )
                approval = configured_treasury_approval(self._config)
                if approval is None:
                    verify_follower_policy_approval(treasury_pin.approval)
                managed = any(
                    m.validator_hotkey == self._config.validator_hotkey
                    for m in treasury_pin.fleet
                )
                capability = (
                    await self._treasury_weight_capability() if managed else None
                )
                read = getattr(self._chain, "get_treasury_dispatch_observation", None)
                if (
                    managed and (approval is None or capability is None)
                ) or not callable(read):
                    raise ValueError("treasury consumer or transport proof is missing")
                async with asyncio.timeout(8):
                    observed = await read(treasury_pin.policy)
                member = (
                    TreasuryFleetMember(
                        **capability.model_dump(),
                        validator_hotkey=self._config.validator_hotkey,
                        protocol_version=validator_build_info().protocol_version,
                    )
                    if capability is not None
                    else treasury_follower_capability(
                        treasury_pin,
                        validator_hotkey=self._config.validator_hotkey,
                        protocol_version=validator_build_info().protocol_version,
                    )
                )
                treasury_authority = {
                    "pin": treasury_pin,
                    "expected_policy_digest": approval.policy.digest
                    if approval
                    else treasury_pin.policy_digest,
                    "expected_collector_policy_digest": (
                        approval.policy.collector_policy_digest
                        if approval
                        else treasury_pin.policy.collector_policy_digest
                    ),
                    "local_capability": member,
                    "current_identity": observed.identity,
                    "netuid": self._config.netuid,
                    "current_epoch_index": observed.epoch_index,
                    "current_first_block": observed.first_block,
                    "finalized_block": observed.finalized_block,
                    "finalized_block_hash": observed.finalized_block_hash,
                }
                require_treasury_weight_authority(**treasury_authority)
            except Exception as error:  # noqa: BLE001 - refuse; never legacy fallback
                logger.warning("treasury weights refused: %s", type(error).__name__)
                return _WeightOutcome()

        # The platform serves a last-known-good ledger (flagged stale) when its own
        # DB read fails; folding it is safe (the pool is durable + slow-moving) but
        # worth a loud line so an operator sees the platform is degraded. A pin
        # older than the bound is not folded: recommitting it would keep paying
        # from scores that are no longer current.
        if getattr(ledger, "stale", False):
            age = getattr(ledger, "age_seconds", 0)
            if type(age) is not int or age < 0:
                age = 0
            if age > MAX_STALE_LEDGER_AGE_SECONDS:
                logger.warning(
                    "scoring ledger is STALE and %ss old, past the %ss bound; "
                    "weights unchanged this epoch",
                    age,
                    MAX_STALE_LEDGER_AGE_SECONDS,
                )
                return _WeightOutcome(
                    leaderboard=[(e.miner_hotkey, e.composite) for e in ledger.entries]
                )
            logger.warning(
                "scoring ledger is STALE (platform served a %ss-old snapshot); "
                "folding it but the platform DB read is failing",
                age,
            )

        leaderboard = [(e.miner_hotkey, e.composite) for e in ledger.entries]
        # A provisional incumbent (protocol 28) folds for the crown and every
        # slot it occupies burns; it passes the same confirmation and
        # registration filters as any payable entry.
        provisional = _ledger_provisional_incumbent(ledger)
        # Protocol 36: part of an unattested paid slot burns the same way.
        unpaid_fractions = _ledger_unpaid_fractions(ledger)
        weight_entries = _ledger_weight_entries(ledger)
        dueling_dropped = dueling_fold_dropped(weight_entries)
        if dueling_dropped:
            # Fail closed: a v16 row without its season or aggregates cannot
            # be compared inside one season, so it neither ranks nor pays.
            logger.warning(
                "weight fold dropped %d bench>=16 ledger row(s) without a "
                "dueling season or aggregates: %s",
                len(dueling_dropped),
                sorted(str(entry.agent_id) for entry in dueling_dropped),
            )
        if self._cathedral.enforcing:
            gated = await self._cathedral_fold_gate(weight_entries)
            if gated is None:
                return _WeightOutcome(leaderboard=leaderboard)
            weight_entries = gated
        if isinstance(treasury_pin, EnforcingTreasuryPin):
            weight_entries = [
                e
                for e in weight_entries
                if e.miner_hotkey != treasury_pin.policy.collector_hotkey
            ]
        competitive_entries = [
            e
            for e in ledger.entries
            if not isinstance(treasury_pin, EnforcingTreasuryPin)
            or e.miner_hotkey != treasury_pin.policy.collector_hotkey
        ]
        if competitive_entries and not weight_entries:
            # A non-empty ledger containing only score contracts this layer
            # cannot yet fold is not an empty scoring pool. Preserve the last
            # accepted on-chain vector rather than replacing it with full burn.
            logger.warning(
                "scoring ledger has no weight-confirmed entries; "
                "weights unchanged this epoch"
            )
            return _WeightOutcome(leaderboard=leaderboard)

        # Platform history is intentionally durable across chain deregistration,
        # but only hotkeys that currently have a neuron may participate in the
        # KOTH fold. Pylon also drops missing hotkeys, but doing that *after*
        # champion/tail selection lets an absent miner occupy a paid slot and
        # changes the normalized miner/burn ratio. Filter before the fold so the
        # next registered contender receives the correct role and share.
        self._registered_neurons = None
        self._last_burn_hotkey = self._config.burn_hotkey
        registered_entries = await self._registered_ledger_entries(weight_entries)
        if registered_entries is None:
            # Eligibility is a live-chain fact. On an indeterminate read, leave
            # the last accepted vector untouched instead of either paying an
            # absent hotkey or replacing the vector with 100% burn.
            return _WeightOutcome(
                leaderboard=[(e.miner_hotkey, e.composite) for e in ledger.entries]
            )

        # Version-rollout re-scores are ordinary platform-leased jobs. The fold
        # reads every cryptographically verified contract it supports and skips
        # unconfirmed future contracts per entry during gradual rollout.
        # Fold each competition track independently, then blend by per-track
        # emission share into the single vector the chain accepts. Memory is the
        # only weight-eligible track in v1 (coding/router are shadow), so the
        # blend is a byte-for-byte passthrough of the memory fold — the
        # single-track regression guard in test_track_blend.py. Shadow tracks are
        # still folded and logged so a new track is observable before it pays.
        track_shares_bps = resolve_track_shares(
            ledger, default=self._config.track_shares_bps
        )
        registry = build_default_registry(
            track_shares_bps=track_shares_bps,
            router_state=TrackState(self._config.router_track_state),
            router_weight_eligible=self._config.router_weight_eligible,
            generator_state=TrackState(self._config.generator_track_state),
            generator_weight_eligible=self._config.generator_weight_eligible,
            model_context_state=TrackState(self._config.model_context_track_state),
            model_context_weight_eligible=self._config.model_context_weight_eligible,
            model_training_state=(
                TrackState(self._config.model_training_track_state)
                if isinstance(self._config.model_training_track_state, str)
                else TrackState.SHADOW
            ),
            model_training_weight_eligible=(
                bool(self._config.model_training_weight_eligible)
                if isinstance(self._config.model_training_weight_eligible, bool)
                else False
            ),
        )
        router_ledger = await self._get_router_ledger()
        # None only for chain fakes without a metagraph read; a live read
        # always sets it before the fold.
        registered_hotkeys = (
            {n.hotkey for n in self._registered_neurons}
            if self._registered_neurons is not None
            else None
        )
        generator_ledger = (
            await self._generator_ledger_source.fetch()
            if self._generator_ledger_source is not None
            else GeneratorLedgerResponse(count=0)
        )
        if generator_ledger is None:
            if registry.shares_bps().get(TRACK_GENERATOR, 0) > 0:
                # A governed generator share is in force: folding an empty
                # ledger would hand it to memory while validators that read
                # the ledger pay generators. Keep the last accepted vector.
                logger.warning(
                    "generator ledger unavailable while the generator track "
                    "holds a governed share; weights unchanged this epoch"
                )
                return _WeightOutcome(leaderboard=leaderboard)
            # No generator share (shadow, or the compiled 0 bps default): the
            # track pays nothing, so an empty ledger changes no weight.
            generator_ledger = GeneratorLedgerResponse(count=0)
        model_context_ledger = (
            await self._model_context_ledger_source.fetch()
            if self._model_context_ledger_source is not None
            else ModelContextLedgerResponse()
        )
        if model_context_ledger is None:
            if registry.shares_bps().get(TRACK_MODEL_CONTEXT, 0) > 0:
                # Unreachable while the track is shadow (its effective share
                # is 0 bps whatever Platform serves). Kept so a release that
                # pays the track cannot fold an empty ledger and diverge from
                # validators whose read succeeded.
                logger.warning(
                    "model_context ledger unavailable while the track holds a "
                    "governed share; weights unchanged this epoch"
                )
                return _WeightOutcome(leaderboard=leaderboard)
            # Shadow / 0 bps: the track pays nothing, so the memory weight
            # update goes ahead exactly as if the ledger were empty.
            model_context_ledger = ModelContextLedgerResponse()
        model_training_ledger = (
            await self._model_training_ledger_source.fetch()
            if self._model_training_ledger_source is not None
            else ModelTrainingLedgerResponse()
        )
        if model_training_ledger is None:
            if registry.shares_bps().get(TRACK_MODEL_TRAINING, 0) > 0:
                logger.warning(
                    "model_training ledger unavailable while the track holds a "
                    "governed share; weights unchanged this epoch"
                )
                return _WeightOutcome(leaderboard=leaderboard)
            model_training_ledger = ModelTrainingLedgerResponse()
        fold_inputs = TrackFoldInputs(
            memory_entries=registered_entries,
            memory_params=MemoryFoldParams(
                margin=self._config.koth_margin,
                tail_size=self._config.koth_tail_size,
                rank_shares=_ledger_rank_shares(ledger, self._config.koth_rank_shares),
                dethrone_z=self._config.koth_dethrone_z,
                tie_pooling=ledger.tie_weighting_mode == "pool",
                ceiling_band_clamp=_ledger_ceiling_band_clamp(ledger),
                statistical_band_cap=_ledger_statistical_band_cap(ledger),
                incumbent_agent_id=_ledger_crown_incumbent(ledger),
                crown_gate=_ledger_crown_gate(ledger),
                unpaid_agent_id=(
                    provisional.agent_id if provisional is not None else None
                ),
                unpaid_fractions=unpaid_fractions,
            ),
            router_entries=tuple(
                e
                for e in router_ledger.entries
                if not isinstance(treasury_pin, EnforcingTreasuryPin)
                or e.miner_hotkey != treasury_pin.policy.collector_hotkey
            ),
            router_rank_shares=self._config.router_rank_shares,
            # Like the memory entries, only currently registered hotkeys may
            # take a generator slot, so an absent hotkey's share goes to the
            # next registered generator instead of being dropped by the chain.
            generator_entries=tuple(
                e
                for e in generator_ledger.entries
                if (registered_hotkeys is None or e.miner_hotkey in registered_hotkeys)
                and (
                    not isinstance(treasury_pin, EnforcingTreasuryPin)
                    or e.miner_hotkey != treasury_pin.policy.collector_hotkey
                )
            ),
            generator_rank_shares=self._config.generator_rank_shares,
            model_context_entries=tuple(
                e
                for e in model_context_ledger.entries
                if (registered_hotkeys is None or e.hotkey in registered_hotkeys)
                and (
                    not isinstance(treasury_pin, EnforcingTreasuryPin)
                    or e.hotkey != treasury_pin.policy.collector_hotkey
                )
            ),
            model_context_rank_shares=resolve_model_context_rank_shares(
                model_context_ledger.rank_shares,
                default=self._config.model_context_rank_shares,
            ),
            model_training_entries=tuple(
                e
                for e in model_training_ledger.entries
                if (registered_hotkeys is None or e.hotkey in registered_hotkeys)
                and (
                    not isinstance(treasury_pin, EnforcingTreasuryPin)
                    or e.hotkey != treasury_pin.policy.collector_hotkey
                )
            ),
            model_training_rank_shares=resolve_model_training_rank_shares(
                model_training_ledger.rank_shares,
                default=self._config.model_training_rank_shares,
            ),
        )
        track_vectors = {
            track.track_id: track.fold(fold_inputs) for track in registry.tracks
        }
        # An empty generator vector hands its governed share to memory rather
        # than burning it (``Track.unclaimed_share_to``), so a served
        # ``{memory: 9000, generator: 1000}`` with no weight-eligible generator
        # folds memory at the full pool: byte-identical to the memory-only fold.
        paying_shares_bps = registry.claimed_shares_bps(track_vectors)
        eligible_vectors = {
            track_id: vector
            for track_id, vector in track_vectors.items()
            if track_id in paying_shares_bps
        }
        # The provisional incumbent's shares ride through the blend under their
        # own key, so a multi-track split normalizes them like any other weight,
        # and are then stripped: ``paid_fraction`` scales the cap below exactly
        # like an empty track's shortfall, so they burn. Without a provisional
        # incumbent the vector is unchanged and ``paid_fraction`` is 1.0.
        miner_weights, paid_fraction = split_unpaid_share(
            blend_track_weights(eligible_vectors, paying_shares_bps)
        )
        popi_mode = "off"
        popi_burn_fraction = 0.0
        popi_envelope = getattr(ledger, "popi_weight_envelope", None)
        if popi_envelope is not None:
            miner_weights, popi_mode, popi_l1, popi_burn_fraction = (
                apply_popi_weight_envelope(
                    miner_weights,
                    popi_envelope,
                    registered_hotkeys=registered_hotkeys,
                )
            )
            if popi_mode in ("shadow", "hybrid", "enforce"):
                logger.info(
                    "PoPI weight envelope active (mode=%s l1_vs_legacy=%.4f "
                    "burn=%.4f miners=%d)",
                    popi_mode,
                    popi_l1,
                    popi_burn_fraction,
                    len(miner_weights),
                )
            # Keep paid_fraction from split_unpaid_share: PoPI enforcement
            # composes dynamic innovation-scaled burn with the existing
            # unpaid-incumbent burn policy.
        if paid_fraction < 1.0:
            # The map names every unattested ledger entry past grace, paid or
            # not; only those among the fold's recipients burn anything.
            logger.info(
                "%.2f%% of the miner vector burns instead of being reassigned "
                "(provisional incumbent: %s; unattested ledger entries on the "
                "unpaid-fraction map: %d)",
                (1.0 - paid_fraction) * 100.0,
                provisional.agent_id if provisional is not None else "none",
                len(unpaid_fractions),
            )
        self._log_shadow_tracks(registry, track_vectors, router_ledger)
        # The burn is operator policy served on the ledger, not a compiled-in
        # constant; the config value is the fallback for a platform that does not
        # carry the field and for anything that fails validation.
        miner_share = resolve_miner_emission_share(
            ledger, default_share=self._config.miner_emission_share
        )
        if miner_share != self._config.miner_emission_share:
            logger.info(
                "platform burn policy in effect: %.2f%% of miner emission burned "
                "(compiled default burns %.2f%%)",
                (1.0 - miner_share) * 100.0,
                (1.0 - self._config.miner_emission_share) * 100.0,
            )
        # An eligible track that folded no miners leaves its bps unclaimed; scale
        # miner_share by the allocated fraction so that shortfall burns through
        # the unchanged cap rather than being renormalized back to the other
        # miners. With only memory eligible and non-empty this is exactly 1.0, so
        # the cap input is byte-identical to the pre-track pipeline.
        allocated = track_allocated_share(paying_shares_bps, eligible_vectors)
        empty_eligible = sorted(
            track_id
            for track_id in paying_shares_bps
            if not eligible_vectors.get(track_id)
        )
        if empty_eligible:
            logger.info(
                "eligible tracks with no folded miners; their emission burns: %s",
                empty_eligible,
            )
        # Finney leaves the burn hotkey unset and reads SubnetOwnerHotkey from
        # the public node. That read is required only when the vector will
        # contain the owner: a positive burn, an unpaid incumbent, an empty
        # track, or an empty miner pool. A full miner vector does not, so a
        # failed lookup must not skip the epoch. A previous owner hotkey is
        # not reused: the key rotates, and a stale target can pay the wrong one.
        if enforcing:
            assert isinstance(treasury_pin, EnforcingTreasuryPin)
            service_bps = treasury_pin.service_bps
        else:
            service_bps = 0
        effective_paid_miner_fraction = allocated * paid_fraction
        if popi_mode in ("hybrid", "enforce"):
            effective_paid_miner_fraction *= max(0.0, 1.0 - popi_burn_fraction)
        if self._config.burn_hotkey is not None or owner_burn_destination_required(
            miner_weights,
            miner_share=miner_share,
            paid_miner_fraction=effective_paid_miner_fraction,
            service_bps=service_bps,
        ):
            burn_hotkey = await self._resolve_burn_hotkey()
            if burn_hotkey is None:
                return _WeightOutcome(leaderboard=leaderboard)
            self._last_burn_hotkey = burn_hotkey
        else:
            burn_hotkey = ""
        if enforcing:
            try:
                assert treasury_authority is not None
                weights = fold_treasury_weights(
                    miner_weights,
                    **treasury_authority,
                    burn_share=1 - miner_share,
                    paid_miner_fraction=effective_paid_miner_fraction,
                    burn_hotkey=burn_hotkey,
                )
            except ValueError as error:
                logger.warning("treasury fold refused: %s", type(error).__name__)
                return _WeightOutcome(leaderboard=leaderboard)
        else:
            weights = apply_miner_emission_cap(
                miner_weights,
                miner_share=miner_share * effective_paid_miner_fraction,
                burn_hotkey=burn_hotkey,
            )
        champion = select_champion(
            registered_entries,
            margin=self._config.koth_margin,
            dethrone_z=self._config.koth_dethrone_z,
            ceiling_band_clamp=_ledger_ceiling_band_clamp(ledger),
            statistical_band_cap=_ledger_statistical_band_cap(ledger),
            incumbent_agent_id=_ledger_crown_incumbent(ledger),
            crown_gate=_ledger_crown_gate(ledger),
        )
        if not miner_weights:
            logger.info(
                "ledger has no positive scores; routing 100% of miner emission to burn"
            )
        if not await self._validator_permitted() or not await self._stake_sufficient():
            # No permit / demonstrably short stake → the chain would reject the
            # submission anyway; skip it (loudly) rather than burn an epoch on a
            # guaranteed rejection.
            return _WeightOutcome(
                leaderboard=leaderboard,
                weights=weights,
            )
        await self._log_commit_reveal_mode()
        await self._weight_receipt_relay.recover()
        # A stale pin repeats the previous epoch's provenance, so the receipt
        # request id would too, and Pylon would acknowledge the duplicate
        # without a new commit. Bind LastEpochBlock into that id. Without a
        # readable chain epoch the acknowledgement cannot be told from a
        # duplicate, so leave the last vector in place.
        chain_epoch_block = None
        if getattr(ledger, "stale", False) and _receipt_provenance_ready(ledger):
            chain_epoch_block = await self._read_chain_blocks("get_last_epoch_block")
            if chain_epoch_block is None:
                logger.warning(
                    "stale scoring ledger has no readable chain epoch; "
                    "weights unchanged this epoch"
                )
                return _WeightOutcome(
                    leaderboard=leaderboard,
                    weights=weights,
                )
        submitted = await self._weight_receipt_relay.submit(
            weights, ledger, champion, chain_epoch_block=chain_epoch_block
        )
        if submitted is None:
            if enforcing:
                logger.warning("treasury receipt transport refused; no legacy fallback")
                submitted = False
            else:
                submitted = await self._put_weights_with_retry(weights)
        # The proof of what was folded: the pin identity the ledger carried, the
        # digest of the exact vector handed to Pylon, and the crown derived.
        # Echoed on every heartbeat until the next accepted fold replaces it, so
        # the Platform can show which snapshot each validator's vector came from.
        fold = WeightsFold(
            epoch_index=getattr(ledger, "epoch_index", None),
            ledger_digest=getattr(ledger, "ledger_digest", None),
            vector_digest=weights_vector_digest(weights),
            champion_agent_id=champion.agent_id if champion is not None else None,
            folded_at=int(time.time()),
        )
        if submitted:
            self._last_weights_fold = fold
        return _WeightOutcome(
            leaderboard=leaderboard,
            weights=weights,
            submitted=submitted,
            fold=fold,
        )

    async def _get_router_ledger(self) -> RouterLedgerResponse:
        """The centralized router scorer's ledger for this epoch's router fold.

        Delegates to the injected :class:`RouterLedgerSource` — the
        compute-destination seam. v1 is shadow-only: the default
        :class:`EmptyRouterLedgerSource` folds an **empty** router ledger (zero
        router emission, identical to the shadow state) and never disturbs the
        memory fold. At promotion a :class:`PlatformRouterLedgerSource` is
        injected so the validator reads the offloaded scorer's published ledger
        (best-effort, degrading to empty on failure) without this worker being
        locked to any one compute destination.
        """
        return await self._router_ledger_source.fetch()

    def _log_shadow_tracks(
        self,
        registry: TrackRegistry,
        track_vectors: dict[str, dict[str, float]],
        router_ledger: RouterLedgerResponse,
    ) -> None:
        """Log every non-memory track's folded vector for shadow observability.

        The memory track is the existing, weight-eligible competition and is
        already reflected in the submitted vector; every other track is folded so
        it can be watched before it pays. This makes a ``SHADOW`` router track
        visible (how many floor-clearing miners it would rank, and who) without
        touching emissions.
        """
        if getattr(router_ledger, "stale", False):
            logger.warning(
                "router ledger is STALE (scorer served a last-known-good "
                "snapshot); folding it for shadow observation only"
            )
        for track in registry.tracks:
            if track.track_id == TRACK_MEMORY:
                continue
            vector = track_vectors.get(track.track_id, {})
            paying = track.draws_emission()
            logger.info(
                "track %s [%s]: folded %d miners, %d bps%s",
                track.track_id,
                track.state.value,
                len(vector),
                track.effective_bps(),
                "" if paying else " (shadow/not paying — 0 emission this epoch)",
            )
            if vector:
                leader = max(vector.items(), key=lambda item: item[1])
                logger.info(
                    "track %s shadow leader: %s (%.6f)",
                    track.track_id,
                    leader[0],
                    leader[1],
                )

    async def _registered_ledger_entries(
        self, entries: Sequence[LedgerEntry]
    ) -> list[LedgerEntry] | None:
        """Keep only miners currently registered on this subnet.

        The platform remains the source of durable submissions, screening
        history, and accepted scores. The metagraph is only an epoch-local
        payout-eligibility gate: re-registering the same hotkey automatically
        restores its existing ledger entry, while a different hotkey cannot
        inherit it because matching is by the exact SS58 address.

        ``None`` means the chain read failed and the caller must leave weights
        unchanged. A non-awaitable reader is accepted only for lightweight test
        doubles that predate this method; the production ``ChainClient`` always
        returns an awaitable.
        """
        if self._chain is None:
            logger.warning(
                "cannot resolve miner registration without a chain client; "
                "weights unchanged this epoch"
            )
            return None
        read = getattr(self._chain, "get_recent_neurons", None)
        if read is None:
            logger.warning(
                "chain client has no metagraph reader; weights unchanged this epoch"
            )
            return None
        try:
            result = read(self._config.netuid)
            if not inspect.isawaitable(result):
                # Existing unit-test fakes historically model only put_weights.
                # Real ChainClient.get_recent_neurons is always asynchronous.
                return list(entries)
            neurons = await result
        except Exception as e:  # noqa: BLE001 - every read failure is fail-closed
            logger.warning(
                "miner registration read failed; weights unchanged this epoch: %s",
                e,
            )
            return None

        self._registered_neurons = list(neurons)
        registered = {neuron.hotkey for neuron in neurons}
        kept = [entry for entry in entries if entry.miner_hotkey in registered]
        absent = sorted({entry.miner_hotkey for entry in entries} - registered)
        if absent:
            logger.info(
                "excluding %d deregistered miner hotkey(s) from this epoch's "
                "weight fold: %s",
                len(absent),
                absent,
            )
        return kept

    async def _resolve_burn_hotkey(self) -> str | None:
        """Resolve the chain's registered owner hotkey for this weight epoch.

        Subtensor withholds incentive for the registered SubnetOwnerHotkey,
        not for UID 0. Preserve existing weights if either read is ambiguous.
        Callers skip this when the folded vector has no owner residual.
        """
        if self._config.burn_hotkey is not None:
            return self._config.burn_hotkey
        neurons = self._registered_neurons
        read = getattr(self._chain, "get_subnet_owner_hotkey", None)
        if neurons is None or read is None:
            logger.error(
                "cannot read subnet owner hotkey; weights unchanged this epoch"
            )
            return None
        try:
            owner_hotkey = await read(self._config.netuid)
        except Exception as e:  # noqa: BLE001 - owner read must fail closed
            logger.error("subnet owner hotkey read failed; weights unchanged: %s", e)
            return None
        matches = [n for n in neurons if getattr(n, "hotkey", None) == owner_hotkey]
        if not isinstance(owner_hotkey, str) or not owner_hotkey or len(matches) != 1:
            logger.error(
                "cannot resolve unique registered subnet owner burn target; "
                "weights unchanged this epoch"
            )
            return None
        return owner_hotkey

    async def _run_v9_confirmation_lane(
        self,
        *,
        stop_requested: asyncio.Event | None = None,
        drain_requested: asyncio.Event | None = None,
        slot_ids: Sequence[str] | None = None,
    ) -> None:
        """Run the private Bench v9 confirmation lane on dedicated LongMem slots.

        This lane is deliberately independent from both canonical scoring and
        the v8 continual shared-seed lane.  Its scorer readiness document names
        the exact calibrated execution profile; without that document no claim
        is made.  Each candidate slot receives its own signed Platform claim,
        and a failure on one slot cannot cancel a sibling confirmation.

        The configured pool is disjoint from canonical ``slot-*`` identities.
        Ordinary queue occupancy therefore cannot suppress LongMem work, and a
        slow LongMem bundle can never consume a benchmark slot.
        """
        if self._admission != "accepting" or self._new_work_blocked(
            stop_requested, drain_requested
        ):
            return

        candidates = sorted(
            set(slot_ids if slot_ids is not None else self._longmem_slots)
            & set(self._longmem_slots)
        )
        if not candidates:
            return

        try:
            readiness = await self._dittobench.v9_confirmation_readiness()
        except Exception as error:  # noqa: BLE001 - optional lane stays fail-closed
            logger.warning(
                "v9 confirmation readiness failed; no confirmation work claimed: %s",
                error,
            )
            return
        if readiness is None:
            return
        if not isinstance(readiness, V9ConfirmationScorerReadiness):
            logger.warning(
                "v9 confirmation readiness returned an untyped profile; "
                "no confirmation work claimed"
            )
            return

        async def run_slot(slot_id: str) -> None:
            if self._new_work_blocked(stop_requested, drain_requested):
                return
            job = None
            inference_session = None

            async def hand_back(
                reason: Literal[
                    "execution_failed", "deadline", "cancelled", "infrastructure"
                ],
                error: BaseException | None = None,
            ) -> None:
                if job is None:
                    return
                # Classify against the stage BEFORE publishing progress: the
                # publish below overwrites the slot's stage with
                # "failed_retrying", and the stage at the point of failure is
                # the whole diagnostic value. Both fields are allowlisted and
                # signed, so this is the cause of the failure as the operator
                # will read it in Backroom -- the only place it is readable at
                # all for a managed or third-party validator.
                failure_class = (
                    confirmation_failure_class(error) if error is not None else None
                )
                failure_stage = (
                    self._confirmation_stage(slot_id) if error is not None else None
                )
                failure_status = (
                    confirmation_failure_status(error) if error is not None else None
                )
                await self._publish_confirmation_progress(job, "failed_retrying")

                async def report(
                    reported_class: str | None, reported_status: int | None
                ) -> None:
                    await asyncio.wait_for(
                        asyncio.shield(
                            self._platform.fail_v9_confirmation_job(
                                job,
                                reason=reason,
                                failure_class=reported_class,
                                failure_stage=failure_stage,
                                failure_status=reported_status,
                            )
                        ),
                        timeout=_FAIL_REPORT_TIMEOUT_SECONDS,
                    )

                try:
                    await report(failure_class, failure_status)
                except Exception as hand_back_error:  # noqa: BLE001
                    # A forwarded scorer class is the one part of this report a
                    # Platform predating the widened allowlist will refuse, and
                    # refusing it costs far more than the diagnostic is worth:
                    # the ticket is not handed back at all, so it holds its slot
                    # and its reservation until the deadline hours later. Retry
                    # once with the class that Platform has always accepted. The
                    # ordering is deliberate -- ask for the better diagnostic
                    # first, keep the hand-back either way -- and it also covers
                    # any future allowlist drift, not just this rollout.
                    coarse_class = (
                        _DITTOBENCH_CONFIRMATION_FAILURE
                        if failure_class in _SCORER_CONFIRMATION_FAILURE_CLASSES
                        else None
                    )
                    if coarse_class is None:
                        logger.warning(
                            "v9 confirmation failure hand-back did not land "
                            "bundle=%s ticket=%s: %s",
                            job.bundle_id,
                            job.ticket_id,
                            hand_back_error,
                        )
                        return
                    logger.warning(
                        "v9 confirmation failure hand-back with scorer class %s "
                        "was refused for bundle=%s ticket=%s (%s); retrying as "
                        "%s so the ticket is still handed back",
                        failure_class,
                        job.bundle_id,
                        job.ticket_id,
                        hand_back_error,
                        coarse_class,
                    )
                    try:
                        await report(coarse_class, None)
                    except Exception as retry_error:  # noqa: BLE001
                        logger.warning(
                            "v9 confirmation failure hand-back did not land "
                            "bundle=%s ticket=%s: %s",
                            job.bundle_id,
                            job.ticket_id,
                            retry_error,
                        )

            try:
                # Prepare the trusted broker key before asking Platform for
                # any provider capability.  The signed claim binds every
                # reader, judge, and embedding bearer to this in-memory key;
                # neither the validator process nor the sandbox ever receives
                # its private half.
                inference_session = await self._dittobench.prepare_inference_session()
                job = await self._platform.request_v9_confirmation_job(
                    slot_id=slot_id,
                    profile_revision=readiness.profile_revision,
                    profile_checksum=readiness.profile_checksum,
                    broker_public_key=inference_session.broker_public_key,
                )
                if job is None:
                    return
                # Publish before the identity check so a leftover pin or
                # claim mismatch reports failure_stage=preparing instead of
                # unknown. The lane used to fail closed on bench_version!=9
                # before any progress, which made v10+ issuance look like an
                # opaque platform outage.
                await self._publish_confirmation_progress(job, "preparing")
                if (
                    job.purpose != "v9_confirmation_bundle"
                    or not supports_confirmation(job.bench_version)
                    or job.slot_id != slot_id
                    or job.execution_profile.revision != readiness.profile_revision
                    or job.execution_profile.checksum != readiness.profile_checksum
                ):
                    raise PlatformError(
                        "v9 confirmation lease did not match the signed "
                        "slot/profile claim"
                    )
                if lease_budget_seconds(job.deadline) <= 0:
                    raise LeaseDeadlineError(
                        "v9 confirmation lease cannot preserve its reporting margin"
                    )

                await self._dittobench.activate_confirmation_inference_session(
                    inference_session,
                    job=job,
                )
                artifact = await self._platform.get_v9_confirmation_artifact(job)
                case_total = job.execution_profile.longmem_cases_per_capability * len(
                    CAPABILITY_ORDER
                )
                await self._publish_confirmation_progress(
                    job,
                    "running_confirmation",
                    completed=0,
                    total=case_total,
                )

                async def _on_longmem_case(completed: int, total: int) -> None:
                    await self._publish_confirmation_progress(
                        job,
                        "running_confirmation",
                        completed=completed,
                        total=total,
                    )

                result = await self._dittobench.execute_v9_confirmation(
                    job=job,
                    artifact=artifact,
                    inference_session_id=inference_session.session_id,
                    progress_callback=_on_longmem_case,
                )
                if job.deadline <= datetime.now(UTC):
                    raise LeaseDeadlineError(
                        "v9 confirmation execution finished after its ticket deadline"
                    )
                self._record_confirmation_longmem_diagnostics(
                    job, result.longmem_diagnostics, case_total
                )
                await self._publish_confirmation_progress(
                    job,
                    "finalizing",
                    completed=case_total,
                    total=case_total,
                )
                prepared = await self._platform.prepare_v9_confirmation_report(
                    job, result
                )
                if job.deadline <= datetime.now(UTC):
                    raise LeaseDeadlineError(
                        "v9 confirmation report preparation finished after its "
                        "ticket deadline"
                    )
                _, evidence_sha256 = rebuild_v9_confirmation_evidence_root(
                    job, result, prepared
                )
                report = V9ConfirmationCompletionReport(
                    longmemeval=prepared.longmemeval,
                    inference_ablation=prepared.inference_ablation,
                    embedding_ablation=prepared.embedding_ablation,
                    ablation_coordinator_latency_ms=(
                        prepared.ablation_coordinator_latency_ms
                    ),
                    bundle_signature=sign_v9_confirmation_bundle(
                        self._keypair,
                        reporter_hotkey=self._config.validator_hotkey,
                        bundle_id=job.bundle_id,
                        ticket_id=job.ticket_id,
                        deadline=job.deadline,
                        artifact_sha256=job.artifact_sha256,
                        profile_revision=readiness.profile_revision,
                        profile_checksum=readiness.profile_checksum,
                        settings_revision=job.settings_revision,
                        settings_checksum=job.settings_checksum,
                        retest_generation=job.retest_generation,
                        evidence_sha256=evidence_sha256,
                    ),
                )
                await self._publish_confirmation_progress(
                    job,
                    "submitting_result",
                    completed=case_total,
                    total=case_total,
                )
                await self._platform.submit_v9_confirmation_report(job, report)
            except asyncio.CancelledError:
                await hand_back("cancelled")
                raise
            except LeaseDeadlineError as error:
                # Capture the stage before hand_back overwrites it with
                # "failed_retrying" -- the stage at the point of failure is the
                # whole diagnostic value.
                failed_stage = self._confirmation_stage(slot_id)
                await hand_back("deadline", error)
                self._record_confirmation_failure(error, failed_stage, "deadline")
                logger.warning(
                    "v9 confirmation exhausted its lease on %s at stage %s: %s",
                    slot_id,
                    failed_stage,
                    error,
                )
            except (ValidatorInfrastructureError, PlatformInfrastructureError) as error:
                failed_stage = self._confirmation_stage(slot_id)
                await hand_back("infrastructure", error)
                self._record_confirmation_failure(error, failed_stage, "infrastructure")
                logger.warning(
                    "v9 confirmation infrastructure failed on %s at stage %s: %s",
                    slot_id,
                    failed_stage,
                    error,
                )
            except Exception as error:  # noqa: BLE001 - isolate optional slot work
                failed_stage = self._confirmation_stage(slot_id)
                await hand_back("execution_failed", error)
                self._record_confirmation_failure(
                    error, failed_stage, "execution_failed"
                )
                logger.warning(
                    "v9 confirmation failed on %s at stage %s (class %s); sibling "
                    "slots and canonical scoring continue: %s",
                    slot_id,
                    failed_stage,
                    confirmation_failure_class(error),
                    error,
                )
            finally:
                if inference_session is not None:
                    await self._dittobench.cancel_inference_session(
                        inference_session.session_id
                    )
                await self._clear_confirmation_progress(slot_id)

        heartbeat_stop = asyncio.Event()

        async def keep_validator_visible() -> None:
            # Confirmation occupancy remains absent from ordinary benchmark
            # capacity, but protocol v22 signs its own longmem-slot progress
            # list. Periodic liveness therefore refreshes both independent lanes
            # without letting confirmation work fabricate ordinary occupancy.
            while not heartbeat_stop.is_set():
                try:
                    await asyncio.wait_for(
                        heartbeat_stop.wait(), timeout=_ACTIVE_HEARTBEAT_SECONDS
                    )
                except TimeoutError:
                    await self._report_heartbeat("polling")

        heartbeat_task = asyncio.create_task(
            keep_validator_visible(), name="validator-v9-confirmation-heartbeat"
        )
        try:
            await asyncio.gather(*(run_slot(slot_id) for slot_id in candidates))
        finally:
            heartbeat_stop.set()
            await heartbeat_task

    async def _run_top5_confirmation_lane(
        self,
        *,
        stop_requested: asyncio.Event | None = None,
        drain_requested: asyncio.Event | None = None,
        _slot_id: str | None = None,
        _claim_resolved: asyncio.Event | None = None,
    ) -> bool:
        """Fill locally healthy slots with Platform-routed continual retests.

        Platform chooses the member and seed in the lease transaction. The
        validator supplies only a slot and never routes from its independently
        fetched scoring ledger, which may reflect a different completed fold.
        Claims are staged until each HTTP transaction resolves; accepted jobs
        continue concurrently while the next slot asks for remaining work.
        The return value reports whether any slot accepted a lease, including
        one whose execution later failed, so the canonical sweep knows to poll
        once more after that slot is released.
        """
        if _slot_id is None:
            tasks: list[asyncio.Task[bool]] = []
            for slot_id in sorted(self._healthy_slots):
                if self._new_work_blocked(stop_requested, drain_requested):
                    break
                claim_resolved = asyncio.Event()
                task = asyncio.create_task(
                    self._run_top5_confirmation_lane(
                        stop_requested=stop_requested,
                        drain_requested=drain_requested,
                        _slot_id=slot_id,
                        _claim_resolved=claim_resolved,
                    )
                )
                tasks.append(task)
                await claim_resolved.wait()
            if tasks:
                return any(await asyncio.gather(*tasks))
            return False

        if self._new_work_blocked(stop_requested, drain_requested):
            if _claim_resolved is not None:
                _claim_resolved.set()
            return False
        job = None
        slot_token = None
        ticket_claimed = False
        try:
            retry_laters = 0
            while True:
                try:
                    job = await self._platform.request_top5_confirmation_job(
                        slot_id=_slot_id
                    )
                except PlatformRetryLaterError as error:
                    # Platform is preparing this lease's dueling slice. The
                    # lane runs once per sweep, so giving up here would defer
                    # the retest a whole sweep; wait it out, bounded like the
                    # canonical slot loop. Siblings' claims proceed meanwhile.
                    retry_cap = _retry_later_cap(error)
                    retry_laters += 1
                    if retry_laters > retry_cap:
                        raise
                    if _claim_resolved is not None:
                        _claim_resolved.set()
                    logger.info(
                        "top-five confirmation claim for %s deferred; retrying "
                        "in %gs (%d/%d): %s",
                        _slot_id,
                        error.retry_after_seconds,
                        retry_laters,
                        retry_cap,
                        error,
                    )
                    await self._sleep_or_interrupt(
                        error.retry_after_seconds, stop_requested, drain_requested
                    )
                    if self._new_work_blocked(stop_requested, drain_requested):
                        return False
                    continue
                finally:
                    if _claim_resolved is not None:
                        _claim_resolved.set()
                break
            if job is None:
                return False
            # Mirrors the canonical path's slot-mismatch guard: binding an
            # unserved slot below would raise KeyError out of the lane and take
            # the rest of the sweep's confirmations with it.
            if job.slot_id not in self._slots:
                logger.warning(
                    "top-five confirmation leased unserved slot %s for agent %s; "
                    "this validator serves %s",
                    job.slot_id,
                    job.agent_id,
                    sorted(self._slots),
                )
                await self._report_ticket_failed(
                    job, "infrastructure", "confirmation_slot_not_served"
                )
                return False
            # This lane runs in the sweep body, outside the per-slot context
            # ``run_slot`` establishes, so bind every state write to the slot
            # Platform actually returned.
            slot_token = _CURRENT_SLOT.set(job.slot_id)
            received_seeds = tuple(
                dataset.seed for dataset in job.confirmation_datasets
            )
            if not _supports_bench_version(job.bench_version):
                logger.warning(
                    "top-five confirmation received unsupported benchmark "
                    "version agent=%s version=%r",
                    job.agent_id,
                    job.bench_version,
                )
                await self._report_ticket_failed(
                    job, "infrastructure", "unsupported_bench_version"
                )
                return False
            if not received_seeds:
                logger.warning(
                    "top-five confirmation dataset contract missing pins agent=%s",
                    job.agent_id,
                )
                await self._report_ticket_failed(
                    job, "infrastructure", "confirmation_dataset_pins_missing"
                )
                return False
            if len(received_seeds) != len(set(received_seeds)):
                logger.warning(
                    "top-five confirmation dataset contract contains duplicate "
                    "pins agent=%s received=%s",
                    job.agent_id,
                    received_seeds,
                )
                await self._report_ticket_failed(
                    job, "infrastructure", "confirmation_dataset_pins_duplicated"
                )
                return False
            # A dueling lease carries one season slice, derived from one run
            # seed, so it can pin exactly one confirmation dataset.
            try:
                dueling_slice = dueling_slice_from_lease(job)
            except DuelingSliceError as exc:
                logger.warning(
                    "top-five confirmation dueling slice refused agent=%s: %s",
                    job.agent_id,
                    exc,
                )
                await self._report_ticket_failed(job, "infrastructure", exc.code)
                return False
            if dueling_slice is not None and len(received_seeds) != 1:
                logger.warning(
                    "top-five confirmation dueling lease pins %d seeds for one "
                    "slice agent=%s",
                    len(received_seeds),
                    job.agent_id,
                )
                await self._report_ticket_failed(
                    job, "infrastructure", "dueling_slice_seed_count"
                )
                return False
            # Bench v13+ anti-grind, the confirmation-lane twin of the P2 check
            # in ``_score_job``: a seed Platform says is bound to a finalized
            # block must re-derive from that block here, or the lease is not
            # even consistent with Platform's own pin. Refuse rather than lend
            # it a signature. (Not a posture: an inconsistent pin is a defect.)
            mismatched = _confirmation_pin_binding_mismatch(
                job.confirmation_datasets, bench_version=job.bench_version
            )
            if mismatched is not None:
                logger.warning(
                    "top-five confirmation seed %s for agent %s does not re-derive "
                    "from pinned block hash %r (anchor=%s k=%r); refusing to score",
                    mismatched.seed,
                    job.agent_id,
                    mismatched.seed_block_hash,
                    mismatched.anchor_agent_id,
                    mismatched.seed_index,
                )
                await self._report_ticket_failed(
                    job, "infrastructure", "confirmation_seed_binding_mismatch"
                )
                return False
            if job.bench_version is not None and crn_block_binding_active(
                job.bench_version
            ):
                unbound = [
                    pin.seed
                    for pin in job.confirmation_datasets
                    if pin.seed_block_hash is None
                ]
                if unbound:
                    # Observe posture for v13.0: a binding version handing out a
                    # seed no pinned reign derives is logged, not refused, so a
                    # Platform-side pin gap cannot stall the whole lane.
                    logger.warning(
                        "top-five confirmation issued unbound seed(s) %s for agent "
                        "%s at binding bench_version %d; accepting under the "
                        "observe posture",
                        unbound,
                        job.agent_id,
                        job.bench_version,
                    )
            slot = self._slot_state()
            # A revocation belongs to the lease that provoked it. Cleared before
            # the slot is published as occupied, exactly like the canonical
            # path, so a roster answer that lands while this run starts sticks.
            slot.revoked.clear()
            # Set before the claim, not after: ``_begin_active_ticket`` occupies
            # the slot first, so a partial failure must still clear it below.
            ticket_claimed = True
            await self._begin_active_ticket(
                job.agent_id,
                job.deadline,
                job.bench_version or DEFAULT_BENCH_VERSION,
                memory_limit_mib=_lease_memory_limit_mib(job),
            )
            # Bounded by the lease and by the roster, like canonical scoring. An
            # unwatched retest ignored ``slot.revoked``: an operator reject that
            # force-expired the lease left the run going until its own poll
            # budget, holding the sweep's ``asyncio.gather`` -- and with it every
            # sibling slot's issuance -- for hours.
            leased = job
            report = await self._run_within_lease(
                lambda: self._evaluate_confirmation_lease(leased, dueling_slice),
                job=job,
                slot=slot,
            )
            if report is None:
                await self._report_ticket_failed(
                    job, "scoring_error", "confirmation_run_produced_no_report"
                )
                return True
            await self._submit_within_deadline_grace(
                lambda: self._platform.submit_top5_confirmation_score(
                    job.agent_id,
                    report=report,
                    ticket_deadline=job.deadline,
                ),
                agent_id=job.agent_id,
                deadline=job.deadline,
                slot=slot,
            )
            self._resolve_ticket_deadline(job.agent_id, job.deadline)
        except ScoreSubmissionUnresolvedError as exc:
            # Silent on the wire, like the revocation below, but logged as what
            # it is: nothing revoked the lease (see the canonical lane).
            logger.warning(
                "top-five confirmation submission for agent %s on %s did not "
                "resolve; leaving the ticket to Platform: %s",
                job.agent_id if job is not None else None,
                job.slot_id if job is not None else _slot_id,
                exc,
            )
        except LeaseRevokedError as exc:
            # Same wire rule as the canonical lane: the platform took this lease
            # back itself, so nothing is handed back. ``scoring_error`` would
            # charge an attempt the platform already withdrew and
            # ``infrastructure`` would mint a no-fault re-lease. The ``finally``
            # below frees the slot.
            logger.warning(
                "top-five confirmation lease for agent %s on %s was revoked by "
                "the platform; slot freed immediately instead of at the lease "
                "TTL: %s",
                job.agent_id if job is not None else None,
                job.slot_id if job is not None else _slot_id,
                exc,
            )
        except LeaseDeadlineError as exc:
            logger.warning(
                "top-five confirmation reached the lease deadline agent=%s: %s",
                job.agent_id if job is not None else None,
                exc,
            )
            if job is not None:
                # Same attribution rule as the canonical lane: running out
                # of lease is not this host's infrastructure failing.
                await self._report_ticket_failed(
                    job,
                    "scoring_error",
                    failure_detail(exc),
                    container_log_tail(exc),
                )
        except SandboxOomError as exc:
            logger.warning(
                "top-five confirmation sandbox ran out of memory agent=%s: %s",
                job.agent_id if job is not None else None,
                exc,
            )
            if job is not None:
                await self._report_ticket_failed(
                    job,
                    "sandbox_oom",
                    failure_detail(exc),
                    container_log_tail(exc),
                )
        except (
            ValidatorInfrastructureError,
            PlatformInfrastructureError,
        ) as exc:
            logger.warning(
                "top-five confirmation infrastructure failed agent=%s: %s",
                job.agent_id if job is not None else None,
                exc,
            )
            if job is not None:
                await self._report_ticket_failed(
                    job,
                    "infrastructure",
                    failure_detail(exc),
                    container_log_tail(exc),
                )
                self._healthy_slots.discard(job.slot_id)
        except (PlatformError, DittobenchError) as exc:
            logger.warning(
                "top-five confirmation scoring failed slot=%s agent=%s: %s",
                _slot_id,
                job.agent_id if job is not None else None,
                exc,
            )
            if job is not None:
                await self._report_ticket_failed(
                    job,
                    "scoring_error",
                    failure_detail(exc),
                    container_log_tail(exc),
                )
        finally:
            if _claim_resolved is not None:
                _claim_resolved.set()
            if ticket_claimed:
                self._clear_active_ticket()
                await self._report_heartbeat("polling")
            if slot_token is not None:
                _CURRENT_SLOT.reset(slot_token)
        return ticket_claimed

    async def _run_generator_round_lane(
        self,
        *,
        stop_requested: asyncio.Event | None = None,
        drain_requested: asyncio.Event | None = None,
    ) -> bool:
        """Run at most one generator-round panel run on a free healthy slot.

        A generator round needs every panel agent run on its round dataset;
        Platform routes the next agent (and its own ticket row, purpose
        ``generator_round``) to a slot this host offers. Results go only to
        the round matrix: nothing here signs an agent score, and a failure is
        handed back on the round's own endpoint, never ``/job/fail``, so the
        agent is never charged an attempt. Returns whether a lease was taken.
        """
        if not self._scorer_runs_generator_rounds or self._new_work_blocked(
            stop_requested, drain_requested
        ):
            return False
        busy = {
            slot_id for slot_id, slot in self._slots.items() if slot.active_agent_id
        }
        free = sorted(slot for slot in self._healthy_slots if slot not in busy)
        if not free:
            return False
        try:
            job = await self._platform.request_generator_round_job(slot_id=free[0])
        except PlatformError as exc:
            logger.warning("generator round job request failed: %s", exc)
            return False
        if job is None:
            return False
        requested = free[0]
        # Only the slot this request offered, still healthy and idle, may run
        # the lease; any other slot could already be running work.
        if (
            job.slot_id != requested
            or job.slot_id not in self._healthy_slots
            or self._slots[job.slot_id].active_agent_id
            # The round's frozen contract, issued by Platform per round.
            or not _runs_generator_round_version(
                job.bench_version, self._scorer_round_bench_versions
            )
            or (
                job.builtin_oracle_version is not None
                and job.builtin_oracle_version != self._scorer_builtin_oracle
            )
        ):
            self._last_generator_round_succeeded = False
            await self._platform.fail_generator_round_job(
                job, reason="infrastructure", detail="round_job_not_executable"
            )
            return True
        lease = JobResponseModel(
            agent_id=job.agent_id,
            slot_id=job.slot_id,
            miner_hotkey=job.miner_hotkey,
            sha256=job.sha256,
            deadline=job.deadline,
            seed=job.seed,
            dataset_sha256=job.dataset_sha256,
            run_size=job.run_size,
            bench_version=job.bench_version,
            minimum_screening_policy_version=job.minimum_screening_policy_version,
            requires_screened_image=job.requires_screened_image,
            inference=job.inference,
            benchmark_runtime=(
                BenchmarkRuntimeSettingsModel.model_validate(job.benchmark_runtime)
                if job.benchmark_runtime is not None
                else None
            ),
        )
        if lease.benchmark_runtime is not None:
            # Host-memory admission sizes later claims against the live cap.
            self._sandbox_memory_limit_mib = (
                lease.benchmark_runtime.sandbox_memory_limit_mib
            )
        slot_token = _CURRENT_SLOT.set(job.slot_id)
        slot = self._slot_state()
        slot.revoked.clear()
        # A panel run can hold the slot for most of an epoch. Without this
        # refresh the validator heartbeat goes stale mid-run, and Platform's
        # treasury fleet gate then refuses every validator's ledger read (428)
        # while this managed weight setter looks offline.
        heartbeat_stop = asyncio.Event()
        heartbeat_task: asyncio.Task[None] | None = None
        try:
            await self._begin_active_ticket(
                job.agent_id,
                job.deadline,
                job.bench_version,
                memory_limit_mib=_lease_memory_limit_mib(lease),
            )
            heartbeat_task = asyncio.create_task(
                self._heartbeat_while_active(heartbeat_stop)
            )
            run_id, per_case = await self._run_within_lease(
                lambda: self._execute_generator_round(job, lease),
                job=lease,
                slot=slot,
            )
            results = [
                GeneratorRoundCaseResult(
                    case_id=str(case.get("case_id", "")),
                    score=float(case.get("score") or 0.0),
                    fault=case.get("category") == "generator_round_fault",
                )
                for case in per_case
            ]
            if job.oracle_case_ids is not None and sorted(
                r.case_id for r in results
            ) != sorted(job.oracle_case_ids):
                # The scorer must answer exactly the oracle's cases; anything
                # else (an older scorer running the whole dataset) is refused
                # here rather than posted as an attestation.
                raise DittobenchError("oracle run results do not match the job")
            accepted = await self._submit_within_deadline_grace(
                lambda: self._platform.submit_generator_round_score(
                    job, run_id=run_id, results=results
                ),
                agent_id=job.agent_id,
                deadline=job.deadline,
                slot=slot,
            )
            self._last_generator_round_succeeded = bool(
                accepted.accepted or accepted.duplicate
            )
            logger.info(
                "generator round %s agent %s submitted (%d cases, accepted=%s)",
                job.round_index,
                job.agent_id,
                len(results),
                accepted.accepted,
            )
        except ScoreSubmissionUnresolvedError as exc:
            self._last_generator_round_succeeded = False
            logger.warning(
                "generator round submission for agent %s did not resolve; "
                "leaving it to Platform: %s",
                job.agent_id,
                exc,
            )
        except LeaseRevokedError as exc:
            self._last_generator_round_succeeded = False
            logger.warning(
                "generator round lease for agent %s was revoked: %s", job.agent_id, exc
            )
        except (ValidatorInfrastructureError, PlatformInfrastructureError) as exc:
            self._last_generator_round_succeeded = False
            logger.warning(
                "generator round infrastructure failed agent=%s: %s", job.agent_id, exc
            )
            await self._platform.fail_generator_round_job(
                job, reason="infrastructure", detail=failure_detail(exc)
            )
            self._healthy_slots.discard(job.slot_id)
        except (
            LeaseDeadlineError,
            SandboxOomError,
            PlatformError,
            DittobenchError,
            ValueError,
        ) as exc:
            self._last_generator_round_succeeded = False
            logger.warning("generator round run failed agent=%s: %s", job.agent_id, exc)
            await self._platform.fail_generator_round_job(
                job, reason="scoring_error", detail=failure_detail(exc)
            )
        finally:
            heartbeat_stop.set()
            if heartbeat_task is not None:
                await heartbeat_task
            self._clear_active_ticket()
            await self._report_heartbeat("polling")
            _CURRENT_SLOT.reset(slot_token)
        return True

    async def _execute_generator_round(
        self, job: GeneratorRoundJobResponse, lease: JobResponse
    ) -> tuple[str, list[dict[str, Any]]]:
        """Fetch the artifact and round dataset, then run them in the scorer.
        A frontier oracle run has no artifact: the oracle is in the scorer."""
        artifact = None
        if job.builtin_oracle_version is None:
            artifact = await self._platform.get_artifact(job.agent_id)
            if (
                artifact.sha256.lower() != job.sha256.lower()
                or artifact.bench_version != job.bench_version
            ):
                raise PlatformError(
                    "generator round artifact identity mismatch for agent "
                    f"{job.agent_id}"
                )
            if artifact.screened_image_url is None:
                raise PlatformError(
                    f"generator round agent {job.agent_id} has no verified "
                    "screened image"
                )
        dataset = await self._platform.get_private_dataset(
            job.agent_id, dataset_sha256=job.dataset_sha256, deadline=job.deadline
        )
        broker = await self._activate_ticket_inference(lease)
        try:
            return await self._dittobench.run_generator_round(
                tarball_url=artifact.download_url if artifact else None,
                tarball_sha256=artifact.sha256 if artifact else None,
                dataset_bytes=dataset,
                dataset_sha256=job.dataset_sha256,
                seed=job.seed,
                bench_version=job.bench_version,
                screened_image_url=artifact.screened_image_url if artifact else None,
                screened_image_sha256=(
                    artifact.screened_image_sha256 if artifact else None
                ),
                screened_image_size_bytes=(
                    artifact.screened_image_size_bytes if artifact else None
                ),
                screened_image_id=artifact.screened_image_id if artifact else None,
                screened_image_ref=artifact.screened_image_ref if artifact else None,
                inference_session_id=broker.session_id if broker else None,
                inference_grant_id=(
                    job.inference.grant_id if broker and job.inference else None
                ),
                inference_agent_id=job.agent_id if broker else None,
                inference_slot_id=job.slot_id if broker else None,
                inference_ticket_deadline=job.deadline if broker else None,
                ticket_deadline=job.deadline,
                benchmark_runtime=lease.benchmark_runtime,
                # Without this the slot sat at ``preparing`` for the whole panel
                # run, and Platform flagged every round run longer than its
                # 15-minute early-stage grace as a stalled benchmark. The scorer
                # reports ``running`` with per-column case counts like any run.
                progress_callback=self._on_dittobench_progress,
                oracle_case_ids=job.oracle_case_ids,
                builtin_oracle_version=job.builtin_oracle_version,
            )
        finally:
            if broker is not None:
                await self._dittobench.cancel_inference_session(broker.session_id)

    async def _evaluate_confirmation_lease(
        self, job: JobResponse, dueling_slice: DuelingSlice | None = None
    ) -> ScoreReport | None:
        """Activate the lease's inference grant and evaluate its pinned seeds."""
        broker = await self._activate_ticket_inference(job)
        try:
            return await self._evaluate_confirmation_report(
                job.agent_id,
                job.sha256,
                datasets=job.confirmation_datasets,
                bench_version=job.bench_version,
                inference_session_id=(
                    broker.session_id if broker is not None else None
                ),
                inference_grant_id=(
                    job.inference.grant_id
                    if broker is not None and job.inference is not None
                    else None
                ),
                inference_slot_id=(job.slot_id if broker is not None else None),
                inference_ticket_deadline=(
                    job.deadline if broker is not None else None
                ),
                ticket_deadline=job.deadline,
                benchmark_runtime=job.benchmark_runtime,
                # Decoded and verified before the lease was claimed.
                dueling_slice=dueling_slice,
            )
        finally:
            if broker is not None:
                await self._dittobench.cancel_inference_session(broker.session_id)

    async def _evaluate_confirmation_report(
        self,
        agent_id: UUID,
        expected_sha256: str,
        *,
        datasets: Sequence[ConfirmationDatasetPin],
        bench_version: int | None,
        inference_session_id: str | None = None,
        inference_grant_id: UUID | None = None,
        inference_slot_id: str | None = None,
        inference_ticket_deadline: datetime | None = None,
        ticket_deadline: datetime | None = None,
        benchmark_runtime: BenchmarkRuntimeSettings | None = None,
        dueling_slice: DuelingSlice | None = None,
    ) -> ScoreReport | None:
        """Evaluate fresh seeds and package one signed append-only receipt.

        Every seed is bounded by the same lease, so a seed that hangs cannot
        consume the budget the remaining seeds -- and the hand-back -- need.
        """
        reports: list[ScoreReport] = []
        failures: list[PlatformError | DittobenchError] = []
        for dataset in datasets:
            if (
                ticket_deadline is not None
                and lease_budget_seconds(ticket_deadline) <= 0
            ):
                logger.warning(
                    "top-five confirmation ran out of lease for agent %s before "
                    "seed %s; resolving the ticket with what has been scored",
                    agent_id,
                    dataset.seed,
                )
                break
            try:
                reports.append(
                    await self._evaluate(
                        agent_id,
                        expected_sha256,
                        seed=dataset.seed,
                        dataset_sha256=dataset.dataset_sha256,
                        private_dataset_mode=dataset.private_dataset_mode,
                        run_size=dataset.run_size,
                        bench_version=bench_version,
                        progress_callback=self._on_dittobench_progress,
                        inference_session_id=inference_session_id,
                        inference_grant_id=inference_grant_id,
                        inference_slot_id=inference_slot_id,
                        inference_ticket_deadline=inference_ticket_deadline,
                        ticket_deadline=ticket_deadline,
                        benchmark_runtime=benchmark_runtime,
                        dueling_slice=dueling_slice,
                    )
                )
            except (PlatformError, DittobenchError) as exc:
                failures.append(exc)
                logger.warning(
                    "top-five confirmation seed failed agent=%s seed=%s: %s",
                    agent_id,
                    dataset.seed,
                    exc,
                )
        if not reports:
            if failures:
                # The continual lane currently receives one pinned seed, but
                # keep the legacy multi-seed contract defensible: if every
                # seed failed and any failure was validator-owned, preserve
                # that typed failure instead of charging the miner for an
                # arbitrary sibling error. Successful partial bundles remain
                # valid and are folded below exactly as before.
                infrastructure = next(
                    (
                        error
                        for error in failures
                        if isinstance(
                            error,
                            (
                                ValidatorInfrastructureError,
                                PlatformInfrastructureError,
                            ),
                        )
                    ),
                    None,
                )
                raise infrastructure or failures[0]
            return None
        ordered = sorted(reports, key=lambda report: (report.composite, report.seed))
        representative = ordered[len(ordered) // 2]
        pairs = sorted((report.seed, report.composite) for report in reports)
        pooled_stderr = _pooled_confirmation_stderr(
            [value for _, value in pairs], representative.composite_stderr
        )
        return representative.model_copy(
            update={
                "confirmation_seeds": [seed for seed, _ in pairs],
                "confirmation_composites": [value for _, value in pairs],
                "composite_stderr": (
                    representative.composite_stderr
                    if pooled_stderr is None
                    else pooled_stderr
                ),
            }
        )

    async def _rescore_stale_champions(
        self,
        *,
        stop_requested: asyncio.Event | None = None,
        drain_requested: asyncio.Event | None = None,
    ) -> None:
        """Read the ledger and re-score any champion/tail agents scored under an
        older bench_version than this scorer now produces.

        Run in the scoring sweep so the durable ledger the weight fold reads is
        already refreshed, which keeps re-scoring working once scoring and
        weight-setting live in separate processes. Inert until the platform
        surfaces per-entry versions; one agent failing to re-score is logged and
        skipped. A ledger-read failure is swallowed — the next sweep retries.
        """
        try:
            ledger = await self._platform.get_ledger()
        except PlatformError as e:
            logger.warning("ledger fetch for re-score failed; skipping: %s", e)
            return
        ledger = await self._rescore_stale_champion_and_tail(
            ledger,
            stop_requested=stop_requested,
            drain_requested=drain_requested,
        )
        await self._confirm_contested_dethrone(
            ledger,
            stop_requested=stop_requested,
            drain_requested=drain_requested,
        )

    async def _rescore_stale_champion_and_tail(
        self,
        ledger: LedgerResponse,
        *,
        stop_requested: asyncio.Event | None = None,
        drain_requested: asyncio.Event | None = None,
    ) -> LedgerResponse:
        """Re-evaluate the champion + participation-tail agents whose ledger
        bench_version is older than this validator's current scorer version,
        then re-fetch the ledger so the fold sees the
        refreshed scores. A no-op — with no re-fetch — when the ledger carries no
        per-entry version (the platform surfacing it is optional) or when
        nothing is stale. One agent failing to re-score is logged and skipped; it
        must never stall weight-setting.
        """
        current_version = _ledger_active_bench_version(ledger)
        if current_version is None:
            return ledger
        entries = ledger.entries
        # Only act once the ledger actually distinguishes versions; otherwise we
        # cannot tell stale from current and must not re-score on every epoch.
        if not any(getattr(e, "bench_version", None) is not None for e in entries):
            return ledger
        stale = agents_needing_rescore(
            entries,
            current_version=current_version,
            margin=self._config.koth_margin,
            tail_size=self._config.koth_tail_size,
            dethrone_z=self._config.koth_dethrone_z,
            ceiling_band_clamp=_ledger_ceiling_band_clamp(ledger),
            statistical_band_cap=_ledger_statistical_band_cap(ledger),
            incumbent_agent_id=_ledger_crown_incumbent(ledger),
            crown_gate=_ledger_crown_gate(ledger),
        )
        if not stale:
            return ledger
        # CRN + P4: score the whole stale champion+tail set on K
        # deterministic COMMON seeds so their refreshed composites face identical
        # datasets and become directly comparable. Each seed is a pure hash of the
        # compared agent ids + version (+ replicate index), so every validator
        # derives the same set (consensus-safe) — see ditto/validator/crn.py. With
        # K >= 2 each agent is submitted once as the median over its seeds, so a
        # dethrone must replicate across seeds, not ride one lucky draw.
        # Bench v13+: the seeds also hash the version's oldest Platform-pinned
        # finalized block, so nobody could have named them at submission. With
        # no pin on the ledger yet the posture decides: ``enforce`` waits (an
        # unbound sweep would hand a precomputable dataset to the very agents
        # being compared); ``observe`` -- the v13.0 default -- logs and sweeps
        # the legacy unbound family so a Platform pin gap cannot stall it.
        sweep_block_hash, sweep_allowed = version_seed_planning(
            _ledger_seed_anchors(ledger), version=current_version
        )
        if not sweep_allowed:
            if _binding_enforced(self._config):
                logger.info(
                    "bench_version %d re-score sweep deferred: the ledger carries "
                    "no pinned confirmation seed anchor yet (%d stale agent(s); "
                    "crn_block_binding_posture=enforce)",
                    current_version,
                    len(stale),
                )
                return ledger
            logger.warning(
                "bench_version %d re-score sweep: the ledger carries no pinned "
                "confirmation seed anchor yet; sweeping the legacy unbound "
                "family under the observe posture (%d stale agent(s))",
                current_version,
                len(stale),
            )
            sweep_block_hash = None
        sweep_seeds = confirmation_seeds(
            (str(e.agent_id) for e in stale),
            version=current_version,
            count=self._config.koth_confirmation_seeds,
            block_hash=sweep_block_hash,
        )
        logger.info(
            "bench_version %d re-score sweep: %d stale champion/tail agent(s) "
            "(CRN seeds=%s)",
            current_version,
            len(stale),
            sweep_seeds,
        )
        rescored = 0
        for e in stale:
            if self._new_work_blocked(stop_requested, drain_requested):
                break
            submitted = await self._confirm_and_submit(
                e.agent_id,
                e.sha256,
                e.miner_hotkey,
                bench_version=current_version,
                seeds=sweep_seeds,
            )
            if submitted is not None:
                rescored += 1
            else:
                logger.warning(
                    "re-score of stale agent %s produced no score; "
                    "leaving its ledger score",
                    e.agent_id,
                )
        if rescored == 0:
            return ledger
        try:
            return await self._platform.get_ledger()
        except PlatformError as exc:
            logger.warning(
                "ledger re-fetch after re-score failed; folding pre-re-score: %s",
                exc,
            )
            return ledger

    async def _confirm_contested_dethrone(
        self,
        ledger: LedgerResponse,
        *,
        stop_requested: asyncio.Event | None = None,
        drain_requested: asyncio.Event | None = None,
    ) -> None:
        """Settle a within-band crown contest on the champion-anchored CRN seeds.

        When a current-version challenger's effective composite sits inside the
        unpaired indifference band of the champion, the crown decision is
        inside seed-luck range: the champion's confirmation composites are a
        frozen draw and the challenger holds one commit-reveal seed, so
        neither side's dataset difficulty cancels. Re-score the champion and
        each unsettled in-band challenger
        (:func:`ditto.validator.weights.contested_confirmation_set`) on a
        common seed set derived from the CHAMPION's agent id alone, so the
        fold's next read decides on the PAIRED statistic
        (weights._paired_dethrone), which cancels per-seed difficulty.

        Anchoring the seeds to the champion (not the contested cohort) is what
        bounds the work: the seed set does not move when a new challenger
        appears, so already-settled challengers keep sharing the champion's
        seeds and are never re-scored, and the champion is re-scored only until
        it carries those seeds once. A newly appearing challenger costs one
        confirmation, not a re-run of the whole cohort. Clear wins and clear
        losses never trigger this. One member failing to re-score is logged
        and its ledger score stands.
        """
        current_version = _ledger_active_bench_version(ledger)
        if current_version is None:
            return
        contested = contested_confirmation_set(
            ledger.entries,
            current_version=current_version,
            margin=self._config.koth_margin,
            dethrone_z=self._config.koth_dethrone_z,
            ceiling_band_clamp=_ledger_ceiling_band_clamp(ledger),
            statistical_band_cap=_ledger_statistical_band_cap(ledger),
            incumbent_agent_id=_ledger_crown_incumbent(ledger),
            crown_gate=_ledger_crown_gate(ledger),
        )
        if not contested:
            return
        champion = contested[0]
        challengers = contested[1:]
        # Champion-anchored: a pure function of the champion's identity and the
        # version, so it is stable across sweeps and identical fleet-wide. From
        # bench v13 it also hashes the finalized block Platform pinned for this
        # reign (served on the ledger); without that pin the posture decides:
        # ``enforce`` draws no fresh seed, ``observe`` (the v13.0 default)
        # logs and derives the legacy unbound family.
        block_hash, allowed = reign_seed_planning(
            _ledger_seed_anchors(ledger),
            champion_agent_id=champion.agent_id,
            version=current_version,
        )
        if not allowed:
            if _binding_enforced(self._config):
                logger.info(
                    "contested dethrone deferred: champion %s has no pinned "
                    "confirmation seed anchor on the ledger at bench_version %d "
                    "(%d challenger(s) in band; crn_block_binding_posture=enforce)",
                    champion.agent_id,
                    current_version,
                    len(challengers),
                )
                return
            logger.warning(
                "contested dethrone: champion %s has no pinned confirmation seed "
                "anchor on the ledger at bench_version %d; deriving the legacy "
                "unbound family under the observe posture (%d challenger(s))",
                champion.agent_id,
                current_version,
                len(challengers),
            )
            block_hash = None
        seeds = confirmation_seeds(
            [str(champion.agent_id)],
            version=current_version,
            count=self._config.koth_confirmation_seeds,
            block_hash=block_hash,
        )
        logger.info(
            "contested dethrone: %d challenger(s) inside champion %s's band; "
            "confirming on champion-anchored CRN seeds %s",
            len(challengers),
            champion.agent_id,
            seeds,
        )
        # Score the champion once, only until its entry already carries the
        # anchored seeds (a later sweep with a fresh challenger must not
        # re-run the champion).
        to_score = list(challengers)
        if not _entry_has_seeds(champion, seeds):
            to_score.insert(0, champion)
        for e in to_score:
            if self._new_work_blocked(stop_requested, drain_requested):
                return
            submitted = await self._confirm_and_submit(
                e.agent_id,
                e.sha256,
                e.miner_hotkey,
                bench_version=current_version,
                seeds=seeds,
            )
            if submitted is None:
                logger.warning(
                    "contested-dethrone confirmation of agent %s produced no "
                    "score; leaving its ledger score",
                    e.agent_id,
                )

    async def _validator_permitted(self) -> bool:
        """Best-effort self-check that our hotkey may set weights this epoch.

        Reads the metagraph through whichever weight sink is active (the Pylon
        ``ChainClient`` or the SDK setter — both expose ``has_validator_permit``)
        and skips submission when the validator hotkey demonstrably lacks a
        ``validator_permit``. **Fail-open:** if the check is unavailable or
        errors (undeterminable, transient chain read), proceed and let the chain
        enforce — the goal is a clear log line, not a second gate that can wedge
        weight-setting on a flaky read.
        """
        check = getattr(self._weight_setter, "has_validator_permit", None)
        if check is None:
            return True
        hotkey = self._config.validator_hotkey
        netuid = self._config.netuid
        try:
            result = check(hotkey, netuid)
            if inspect.isawaitable(result):
                result = await result
        except Exception as e:  # noqa: BLE001 - a flaky read must not wedge weights
            logger.warning("validator permit self-check errored (%s); proceeding", e)
            return True
        if result is False:
            logger.warning(
                "validator hotkey %s lacks a validator_permit on netuid %s; "
                "skipping weight submission (stake below the permit threshold?)",
                hotkey,
                netuid,
            )
            return False
        if result is None:
            logger.info(
                "validator hotkey %s not found on netuid %s metagraph; "
                "proceeding (chain enforces)",
                hotkey,
                netuid,
            )
        return True

    async def _stake_sufficient(self) -> bool:
        """Best-effort self-check that our hotkey clears the min-stake bar.

        The companion arm to :meth:`_validator_permitted`: when
        ``VALIDATOR_MIN_STAKE_TAO`` is set (> 0), read our own stake through the
        weight sink and skip submission when it is demonstrably below the
        threshold. Same **fail-open** posture as the permit check — an
        unavailable or failing read proceeds and lets the chain enforce.
        """
        min_stake = self._config.min_stake_tao
        if min_stake <= 0:
            return True
        read = getattr(self._weight_setter, "get_stake_tao", None)
        if read is None:
            return True
        hotkey = self._config.validator_hotkey
        netuid = self._config.netuid
        try:
            stake = read(hotkey, netuid)
            if inspect.isawaitable(stake):
                stake = await stake
        except Exception as e:  # noqa: BLE001 - a flaky read must not wedge weights
            logger.warning("stake self-check errored (%s); proceeding", e)
            return True
        if stake is None:
            logger.info(
                "validator hotkey %s not found on netuid %s metagraph; "
                "proceeding (chain enforces)",
                hotkey,
                netuid,
            )
            return True
        if stake < min_stake:
            logger.warning(
                "validator hotkey %s stake %.4f TAO is below the configured "
                "minimum %.4f TAO on netuid %s; skipping weight submission",
                hotkey,
                stake,
                min_stake,
                netuid,
            )
            return False
        return True

    async def _log_commit_reveal_mode(self) -> None:
        """Observe + log whether this network runs commit-reveal.

        Under commit-reveal v3 the active weight sink (``set_weights`` or Pylon)
        does the timelock commit itself and the chain auto-reveals after
        ``RevealPeriodEpochs`` — there is **no** separate reveal call for the
        worker to make. Commit-reveal is not required: it is off by default, and
        this method only *reports* the mode (both states are logged at info) so a
        cutover can confirm what the network is running. **Fail-open:** any read
        error or a sink without the reader is a silent no-op.
        """
        read_enabled = getattr(self._weight_setter, "get_commit_reveal_enabled", None)
        if read_enabled is None:
            return
        netuid = self._config.netuid
        try:
            enabled = read_enabled(netuid)
            if inspect.isawaitable(enabled):
                enabled = await enabled
        except Exception as e:  # noqa: BLE001 - observability must not wedge weights
            logger.warning("commit-reveal self-check errored (%s); proceeding", e)
            return
        # Real sinks return bool | None; be defensive about anything else.
        if enabled is not None and not isinstance(enabled, bool):
            enabled = None
        if enabled is None:
            logger.warning(
                "commit-reveal state undeterminable on netuid %s; proceeding", netuid
            )
            return
        if enabled:
            period = await self._read_reveal_period(netuid)
            logger.info(
                "commit-reveal ON (netuid %s, reveal period %s epochs): weights are "
                "committed now and revealed on-chain after the reveal window",
                netuid,
                period if period is not None else "?",
            )
        else:
            logger.info(
                "commit-reveal is OFF on netuid %s (not required); submitting "
                "weights directly",
                netuid,
            )

    async def _read_reveal_period(self, netuid: int) -> int | None:
        """Best-effort read of ``RevealPeriodEpochs`` for the mode log (advisory)."""
        read = getattr(self._weight_setter, "get_reveal_period_epochs", None)
        if read is None:
            return None
        try:
            period = read(netuid)
            if inspect.isawaitable(period):
                period = await period
        except Exception:  # noqa: BLE001 - advisory only
            return None
        return period if isinstance(period, int) else None

    async def _put_weights_with_retry(self, weights: dict[str, float]) -> bool:
        """Submit weights, retrying a transient chain failure a few times.

        The ledger is durable, so even if every attempt fails the next epoch
        recomputes and retries from the same persisted scores — a chain blip
        never permanently drops a miner (the failure mode of the old per-sweep
        composite dict).
        """
        for attempt in range(1, _WEIGHT_SET_ATTEMPTS + 1):
            try:
                await self._weight_setter.put_weights(weights)
                logger.info("submitted weights for %d miner(s)", len(weights))
                return True
            except (ChainError, WeightSubmissionError) as e:
                if attempt >= _WEIGHT_SET_ATTEMPTS:
                    logger.error(
                        "put_weights failed after %d attempt(s); next epoch "
                        "retries from the ledger: %s",
                        attempt,
                        e,
                    )
                    return False
                delay = _retry_delay_seconds(attempt, e)
                logger.warning(
                    "put_weights attempt %d/%d failed%s; retrying in %.1fs: %s",
                    attempt,
                    _WEIGHT_SET_ATTEMPTS,
                    " (rate-limited)" if _is_rate_limit_error(e) else "",
                    delay,
                    e,
                )
                await asyncio.sleep(delay)
        return False

    async def _observe_onchain_weight_state(self) -> tuple[int | None, int | None]:
        """Best-effort evidence for the latest weight update visible on-chain.

        Pylon's ``put_weights`` endpoint acknowledges a durable asynchronous
        request. Under commit-reveal that acknowledgement can precede the
        on-chain update by a full reveal window, so W&B must report both facts
        independently. A failed evidence read never blocks the weight loop.
        """
        read_update = getattr(self._weight_setter, "get_last_update_block", None)
        read_head = getattr(self._weight_setter, "get_latest_block", None)
        if read_update is None or read_head is None:
            return None, None
        try:
            last_update = read_update(
                self._config.validator_hotkey,
                self._config.netuid,
            )
            if inspect.isawaitable(last_update):
                last_update = await last_update
            head = read_head()
            if inspect.isawaitable(head):
                head = await head
            observed_block = getattr(head, "number", None)
            return (
                int(last_update) if last_update is not None else None,
                int(observed_block) if observed_block is not None else None,
            )
        except Exception as e:  # noqa: BLE001 - evidence must not wedge weights
            logger.warning("on-chain weight evidence read failed: %s", e)
            return None, None

    async def _report_ticket_failed(
        self,
        job: JobResponse,
        reason: FailJobReason,
        detail: str | None = None,
        log_tail: str | None = None,
        harness_memory: HarnessMemoryTelemetry | None = None,
    ) -> None:
        """Best-effort hand-back of a failed ticket for immediate reissue.

        ``detail`` is the reporter's own code behind ``reason``, from
        :func:`~ditto.validator.errors.failure_detail`. ``reason`` is a
        three-value class chosen to drive the platform's reissue policy, so it
        says how the platform should respond and nothing about what happened;
        ditto-subnet#279 classified twelve dead ``mnemo*`` leases off it and
        still could not name the fault. Optional on both sides of the wire, so
        omitting it is always safe.

        ``log_tail`` is the failing harness's own output, from
        :func:`~ditto.validator.errors.container_log_tail`. Where ``detail``
        carries the code an operator groups by, this carries what they read.
        Also optional on both sides, and travelling separately for that reason:
        folding free-form miner output into ``detail`` would turn the one
        machine-groupable field back into prose.

        Closing the live lease lets the next :meth:`request_job` mint a fresh
        ticket instead of resuming the failed attempt. Strictly best-effort: an
        old platform without ``/validator/job/fail``, or any transport/validation
        error, must never crash the sweep — the ticket then simply expires on its
        own deadline exactly as it did before this endpoint existed.

        Bounded, because "best-effort" must not mean "unbounded". This is the
        call that turns a lease into a resolved ticket, and it is reached from
        the abort path with only the reporting margin left; a platform that
        accepts the connection and then stalls would otherwise spend the margin
        here and produce the silent expiry the abort exists to prevent.
        """
        logger.info(
            "ticket failure agent=%s reason=%s detail=%s",
            job.agent_id,
            reason,
            detail,
        )
        self._telemetry.record_failure_detail(detail)
        # Counted here rather than at the eight call sites because every
        # hand-back funnels through this method, so one increment cannot drift
        # out of step with one of them. Counted BEFORE the send: the question
        # this answers is whether the scorer captured anything, which is already
        # settled by now and stays true whether or not the report lands.
        if log_tail is not None:
            self._sweep_failures_with_log_tail += 1
        try:
            # SN-500 telemetry rides only when measured, so a hand-back without
            # it is unchanged on the wire and for every existing caller.
            telemetry = (
                {"harness_memory": harness_memory} if harness_memory is not None else {}
            )
            await asyncio.wait_for(
                self._platform.report_ticket_failed(
                    job, reason, detail, container_log_tail=log_tail, **telemetry
                ),
                timeout=_FAIL_REPORT_TIMEOUT_SECONDS,
            )
            self._resolve_ticket_deadline(job.agent_id, job.deadline)
        except Exception as e:  # noqa: BLE001 - hand-back is best-effort telemetry
            if job.deadline > datetime.now(UTC):
                self._unresolved_ticket_deadlines.add((job.agent_id, job.deadline))
            logger.warning(
                "handing back failed ticket for agent %s did not land "
                "(ticket will expire on its own): %s",
                job.agent_id,
                e,
            )

    def _resolve_ticket_deadline(self, agent_id: UUID, deadline: datetime) -> None:
        self._unresolved_ticket_deadlines.discard((agent_id, deadline))

    def _unresolved_live_tickets(self) -> bool:
        now = datetime.now(UTC)
        self._unresolved_ticket_deadlines = {
            ticket for ticket in self._unresolved_ticket_deadlines if ticket[1] > now
        }
        return bool(self._unresolved_ticket_deadlines)

    async def _activate_ticket_inference(
        self, job: JobResponse
    ) -> InferenceBrokerSession | None:
        """Exchange and bind inference for an executable benchmark ticket."""
        bench_version = job.bench_version or DEFAULT_BENCH_VERSION
        if not _supports_bench_version(bench_version):
            raise ValidatorInfrastructureError(
                f"unsupported benchmark version {bench_version!r}; "
                f"supported versions are {SUPPORTED_BENCH_VERSIONS}"
            )
        if self._config.dittobench_mock:
            return None
        if job.inference is None:
            raise ValidatorInfrastructureError(
                f"benchmark v{bench_version} requires platform inference "
                "but the ticket carried no capability"
            )

        broker = await self._dittobench.prepare_inference_session()
        try:
            exchange = await self._platform.exchange_inference_grant(
                job.inference.grant_id,
                broker.broker_public_key,
                job.inference.exchange_url,
            )
            route_invalid = (
                exchange.provider is None
                or exchange.profile_revision is None
                or exchange.model is None
                or job.inference.provider is None
                or job.inference.profile_revision is None
                or exchange.provider != job.inference.provider
                or exchange.profile_revision != job.inference.profile_revision
                or exchange.model not in job.inference.allowed_models
                or (
                    exchange.request_budget is not None
                    and exchange.request_budget != job.inference.request_budget
                )
                or (
                    exchange.token_budget is not None
                    and exchange.token_budget != job.inference.token_budget
                )
            )
            if (
                exchange.grant_id != job.inference.grant_id
                or exchange.proxy_url != job.inference.proxy_url
                or exchange.expires_at > job.inference.expires_at
                or exchange.expires_at > job.deadline
                or route_invalid
            ):
                raise PlatformError("inference exchange escaped ticket bounds")
            await self._dittobench.activate_inference_session(
                broker,
                grant_id=exchange.grant_id,
                agent_id=job.agent_id,
                slot_id=job.slot_id,
                ticket_deadline=job.deadline,
                bearer=exchange.bearer,
                proxy_url=exchange.proxy_url,
                generation=exchange.generation,
                expires_at=exchange.expires_at,
                provider=exchange.provider,
                profile_revision=exchange.profile_revision,
                model=exchange.model,
                request_budget=exchange.request_budget,
                token_budget=exchange.token_budget,
                embedding_request_budget=exchange.embedding_request_budget,
                embedding_token_budget=exchange.embedding_token_budget,
                max_output_tokens=exchange.max_output_tokens,
                cost_ceiling_microusd=exchange.cost_ceiling_microusd,
                cost_ceiling_mode=exchange.cost_ceiling_mode,
                seed_model=exchange.seed_model,
                seed_cost_ceiling_microusd=exchange.seed_cost_ceiling_microusd,
                seed_request_budget=exchange.seed_request_budget,
                seed_token_budget=exchange.seed_token_budget,
            )
        except BaseException:
            await self._dittobench.cancel_inference_session(broker.session_id)
            raise
        return broker

    async def _score_job_within_lease(self, job: JobResponse) -> ScoreReport:
        """Score one ticket under a hard bound derived from its own lease.

        The invariant this enforces: **a validator holding a ticket always
        resolves it before the lease expires.** Silence is not a neutral
        outcome — an unresolved ticket reads in the ledger exactly like a
        validator that died, and it holds one of the fleet's few scoring slots
        for the full lease while saying nothing.

        The poll loop is bounded by the same budget (see
        :func:`ditto.validator.config.run_budget_seconds`), so in the ordinary
        case this never fires. It exists because the poll is not the only place a
        ticket can hang: the artifact fetch, the inference grant exchange (this
        module already documents it as "unbounded work ... can hold a slot for
        many minutes"), the submit, and the post-run cancel are all awaits with
        no bound of their own beyond a per-request HTTP timeout that a
        responsive-but-stuck peer never trips. One outer bound covers all of
        them, which is also what keeps a single hanging agent from holding a
        slot for the whole lease while the rest of the queue waits.

        The margin is left deliberately outside the bound so the caller still
        has time to land the failure report.
        """
        slot = self._slot_state()
        # A revocation belongs to the lease that provoked it, never to the next
        # one this slot picks up. If the new lease is also gone the very next
        # heartbeat says so again.
        slot.revoked.clear()
        slot.accepted_report = None
        try:
            return await self._run_within_lease(
                lambda: self._score_job(job), job=job, slot=slot
            )
        except LeaseDeadlineError:
            accepted = slot.accepted_report
            if accepted is None:
                raise
            # The bound fired in the cleanup behind an accepted score (see
            # ``_POST_SCORE_LEASE_SECONDS``). The ticket is scored, so this is
            # the score's outcome, not a lease deadline to hand back.
            logger.warning(
                "cleanup after the accepted score for agent %s on %s did not "
                "finish within %.0fs; the score stands",
                job.agent_id,
                job.slot_id,
                _POST_SCORE_LEASE_SECONDS,
            )
            self._clear_active_ticket()
            return accepted
        finally:
            slot.accepted_report = None

    async def _run_within_lease[T](
        self,
        operation: Callable[[], Awaitable[T]],
        *,
        job: JobResponse,
        slot: _SlotState,
    ) -> T:
        """Bound leased work by its own lease and by the platform's roster.

        Every lane that executes a lease on a slot goes through here: the
        canonical queue and the continual-retest (top-five confirmation) lane.
        The deadline bound converts an over-long run into
        :class:`LeaseDeadlineError`; the revocation watchdog converts a lease
        the platform stopped listing into :class:`LeaseRevokedError`. Callers
        clear ``slot.revoked`` *before* they publish the slot as occupied, so a
        roster answer that lands while the run starts is never lost.
        """
        budget = lease_budget_seconds(job.deadline)
        if budget <= 0:
            raise LeaseDeadlineError(
                f"ticket for agent {job.agent_id} has less than the reporting "
                f"margin left before {job.deadline.isoformat()}; not starting"
            )
        slot.submission_unresolved = False
        try:
            async with asyncio.timeout(budget) as lease_timeout:
                slot.lease_timeout = lease_timeout
                try:
                    return await self._run_until_revoked(operation, job=job, slot=slot)
                finally:
                    slot.lease_timeout = None
        except TimeoutError as error:
            if slot.submission_unresolved:
                slot.submission_unresolved = False
                raise ScoreSubmissionUnresolvedError(
                    f"score submission for agent {job.agent_id} did not resolve "
                    f"within {_SCORE_SUBMIT_GRACE_SECONDS:.0f}s past its ticket "
                    f"deadline {job.deadline.isoformat()}; Platform settles it"
                ) from error
            raise LeaseDeadlineError(
                f"scoring agent {job.agent_id} did not resolve within the "
                f"{budget:.0f}s its lease could fund before "
                f"{job.deadline.isoformat()}"
            ) from error

    async def _run_until_revoked[T](
        self,
        operation: Callable[[], Awaitable[T]],
        *,
        job: JobResponse,
        slot: _SlotState,
    ) -> T:
        """Run leased work, but stop the moment the platform says it is gone.

        Shared by every lane that holds a lease on ``slot``: canonical scoring
        and the continual-retest (top-five confirmation) lane. A lane that runs
        outside this watchdog ignores ``slot.revoked`` and keeps its slot -- and,
        through ``asyncio.gather`` in the sweep, the whole host -- until its own
        poll budget runs out, hours after the platform took the lease back.

        Cancellation works exactly the way ``asyncio.timeout`` already makes it
        work here: a watchdog cancels *this* task, so the ``CancelledError``
        lands on whichever await the run is actually parked on. That is what
        lets ``DittobenchClient._poll``'s own ``except CancelledError`` reach the
        scorer and kill the run's container, and it is why the scoring call stays
        inline -- moving it into a child task would put it outside the reach of
        the enclosing lease-deadline timeout and quietly break ditto-subnet#279.

        The ``CancelledError`` is only re-labelled when the revocation is what
        caused it. If the lease deadline fired too, #279 keeps the attribution:
        that path must still hand the ticket back as ``scoring_error``, and a
        revocation racing in at the very end must not turn it into silence.
        """
        running = asyncio.current_task()
        # ``cancelling()`` just before the watchdog's own cancel, or ``None``
        # while the watchdog has not cancelled.
        cancels_before_watchdog: int | None = None

        async def watch_for_revocation() -> None:
            nonlocal cancels_before_watchdog
            await slot.revoked.wait()
            # Never cancel a submission or what follows it: Platform may already
            # have accepted it (#2966), and its answer resolves the lease. The
            # flags stay set until this watchdog is gone (see ``finally``), so a
            # watchdog woken late, after the run cleared its ticket, still sees
            # them.
            if (
                running is not None
                and not slot.submitting_score
                and not slot.score_accepted
            ):
                cancels_before_watchdog = running.cancelling()
                running.cancel()

        watchdog = asyncio.create_task(watch_for_revocation())
        try:
            return await operation()
        except asyncio.CancelledError:
            # Only the watchdog's own cancel is a revocation. ``slot.revoked``
            # alone is not proof: a revocation seen mid-submission is recorded
            # without cancelling, so a later cancel from an enclosing scope
            # (shutdown, an outer ``wait_for``) must keep propagating.
            if (
                cancels_before_watchdog is None
                or running is None
                or lease_budget_seconds(job.deadline) <= 0
            ):
                raise
            # Balance the watchdog's cancel so an enclosing ``asyncio.timeout``
            # does not later read this as its own expiry. A cancel requested
            # since the watchdog's came from someone else, and wins.
            if running.uncancel() > cancels_before_watchdog:
                raise
            raise LeaseRevokedError(
                f"platform no longer holds the lease for agent {job.agent_id} "
                f"on {job.slot_id}; stopping the run"
            ) from None
        finally:
            # Cancelled, never awaited. The watchdog has no await between
            # observing the event and calling ``cancel``, so cancelling it here
            # provably stops it from firing late into the next lease -- while
            # awaiting it would risk swallowing this task's *own* cancellation
            # and losing the lease-deadline abort it was meant to preserve.
            watchdog.cancel()
            # Only now can no watchdog act on this lease's submission state.
            slot.submitting_score = False
            slot.score_accepted = False

    async def _score_job(self, job: JobResponse) -> ScoreReport:
        """Score one issued ticket against its platform-pinned dataset.

        When the ticket pins the seed's on-chain block hash, the seed is
        re-derived locally first (prod hardening P2): a mismatch means the
        platform issued a seed it could have chosen — refuse to score rather
        than lend the ticket a signature. Tickets without a block hash
        (pre-derivation agents) proceed as before.
        """
        # Both refusals below are Platform/validator disagreements, never the
        # agent's doing, so they hand back as infrastructure exactly as the
        # top-five lane already reports them, not as a spent scoring attempt.
        if not _supports_bench_version(job.bench_version):
            raise ValidatorInfrastructureError(
                f"unsupported benchmark version {job.bench_version!r}; "
                f"supported versions are {SUPPORTED_BENCH_VERSIONS}",
                code="unsupported_bench_version",
            )
        if (
            job.minimum_screening_policy_version != 9
            or job.requires_screened_image is not True
        ):
            raise PlatformError(
                f"benchmark v{job.bench_version} ticket did not declare its "
                "policy-9 screened-image contract"
            )
        if job.seed_scope == "season" and not _season_seed_matches(job):
            raise ValidatorInfrastructureError(
                f"season-scoped ticket seed {job.seed} for agent {job.agent_id} "
                "does not re-derive from its season anchor; refusing to score",
                code="seed_binding_mismatch",
            )
        if (
            job.seed_scope != "season"
            and job.seed is not None
            and job.dataset_seed_block_hash
            and not seed_matches(
                job.dataset_seed_block_hash,
                job.agent_id,
                job.seed,
                validator_hotkey=(
                    self._config.validator_hotkey
                    if job.seed_scope == "validator"
                    else None
                ),
            )
        ):
            raise ValidatorInfrastructureError(
                f"ticket seed {job.seed} for agent {job.agent_id} does not "
                f"re-derive from pinned block hash "
                f"{job.dataset_seed_block_hash!r}; refusing to score",
                code="seed_binding_mismatch",
            )
        try:
            dueling_slice = dueling_slice_from_lease(job)
        except DuelingSliceError as exc:
            raise ValidatorInfrastructureError(
                f"{exc}; refusing to score", code=exc.code
            ) from exc
        # Claim the slot publicly BEFORE activating inference. Exchanging the
        # grant and standing up the broker session is unbounded work -- with
        # several slots contending for inference it can hold a slot for many
        # minutes -- and until this ran the slot published nothing at all. The
        # platform then had a live lease with no progress against it, which
        # renders as "Benchmark progress not reported" and, worse, reads to the
        # lease-liveness gate as a slot sitting idle. ``_evaluate_and_submit``
        # re-announces ``preparing`` for the run proper; re-announcing the first
        # stage of a lease is explicitly allowed and simply rebaselines.
        await self._begin_active_ticket(
            job.agent_id,
            job.deadline,
            job.bench_version or DEFAULT_BENCH_VERSION,
            memory_limit_mib=_lease_memory_limit_mib(job),
        )
        try:
            broker = await self._activate_ticket_inference(job)
        except Exception:
            # Nothing downstream will clear the slot we just claimed.
            self._clear_active_ticket()
            raise
        inference_session_id = broker.session_id if broker is not None else None
        inference_grant_id = (
            job.inference.grant_id
            if broker is not None and job.inference is not None
            else None
        )
        try:
            return await self._evaluate_and_submit(
                job.agent_id,
                job.sha256,
                job.miner_hotkey,
                seed=job.seed,
                dataset_sha256=job.dataset_sha256,
                private_dataset_mode=job.private_dataset_mode,
                run_size=job.run_size,
                bench_version=job.bench_version,
                ticket_deadline=job.deadline,
                inference_session_id=inference_session_id,
                inference_grant_id=inference_grant_id,
                inference_slot_id=(
                    job.slot_id if inference_session_id is not None else None
                ),
                benchmark_runtime=job.benchmark_runtime,
                dueling_slice=dueling_slice,
            )
        finally:
            if broker is not None:
                await self._dittobench.cancel_inference_session(broker.session_id)

    async def _evaluate(
        self,
        agent_id: UUID,
        expected_sha256: str,
        *,
        seed: int | None = None,
        dataset_sha256: str | None = None,
        private_dataset_mode: str | None = None,
        run_size: str | None = None,
        bench_version: int | None = None,
        progress_callback: ProgressCallback | None = None,
        inference_session_id: str | None = None,
        inference_grant_id: UUID | None = None,
        inference_slot_id: str | None = None,
        inference_ticket_deadline: datetime | None = None,
        ticket_deadline: datetime | None = None,
        benchmark_runtime: BenchmarkRuntimeSettings | None = None,
        dueling_slice: DuelingSlice | None = None,
    ) -> ScoreReport:
        """Run one re-score while managing its benchmark heartbeat.

        ``seed`` and ``dataset_sha256`` pin the v8 dataset. The scorer regenerates
        that exact dataset and fails on a hash mismatch (tamper-evidence).
        """
        await self._report_heartbeat("running_benchmark")
        heartbeat_stop = asyncio.Event()
        heartbeat_task = asyncio.create_task(
            self._heartbeat_while_active(heartbeat_stop)
        )
        try:
            return await self._evaluate_artifact(
                agent_id,
                expected_sha256,
                seed=seed,
                dataset_sha256=dataset_sha256,
                private_dataset_mode=private_dataset_mode,
                run_size=run_size,
                bench_version=bench_version,
                progress_callback=progress_callback,
                inference_session_id=inference_session_id,
                inference_grant_id=inference_grant_id,
                inference_slot_id=inference_slot_id,
                inference_ticket_deadline=inference_ticket_deadline,
                ticket_deadline=ticket_deadline,
                benchmark_runtime=benchmark_runtime,
                dueling_slice=dueling_slice,
            )
        finally:
            heartbeat_stop.set()
            await heartbeat_task
            await self._report_heartbeat(
                "running_benchmark" if self._active_agent_id == agent_id else "polling"
            )

    async def _evaluate_artifact(
        self,
        agent_id: UUID,
        expected_sha256: str,
        *,
        seed: int | None = None,
        dataset_sha256: str | None = None,
        private_dataset_mode: str | None = None,
        run_size: str | None = None,
        bench_version: int | None = None,
        progress_callback: ProgressCallback | None = None,
        inference_session_id: str | None = None,
        inference_grant_id: UUID | None = None,
        inference_slot_id: str | None = None,
        inference_ticket_deadline: datetime | None = None,
        ticket_deadline: datetime | None = None,
        benchmark_runtime: BenchmarkRuntimeSettings | None = None,
        dueling_slice: DuelingSlice | None = None,
    ) -> ScoreReport:
        """Fetch, verify, and score one artifact without managing heartbeats."""
        if not _supports_bench_version(bench_version):
            raise PlatformError(
                f"unsupported benchmark version {bench_version!r}; "
                f"supported versions are {SUPPORTED_BENCH_VERSIONS}"
            )
        artifact = await self._platform.get_artifact(agent_id)
        # The caller and the artifact response both carry the registered digest; a
        # mismatch means the platform is inconsistent about which blob this agent
        # is, so refuse to score rather than sign a score for an ambiguous
        # artifact. (The scorer re-verifies the bytes too — this is the cheap
        # cross-check before we even hand off the URL.)
        if expected_sha256.lower() != artifact.sha256.lower():
            raise PlatformError(
                f"sha256 mismatch for agent {agent_id}: "
                f"expected={expected_sha256} artifact={artifact.sha256}"
            )
        if artifact.bench_version != bench_version:
            raise PlatformError(
                f"benchmark version mismatch for agent {agent_id}: "
                f"ticket={bench_version!r} artifact={artifact.bench_version!r}"
            )
        if (
            artifact.screening_policy_version is None
            or artifact.screening_policy_version < 9
            or artifact.screened_image_url is None
        ):
            raise PlatformError(
                f"benchmark v{bench_version} artifact for agent {agent_id} is "
                "not backed by screening policy 9 and a verified image"
            )
        private_dataset_bytes = None
        if private_dataset_mode is not None:
            if (
                private_dataset_mode != "platform-private-v1"
                or bench_version != 13
                or not dataset_sha256
                or ticket_deadline is None
            ):
                raise PlatformError("private dataset lease identity is incomplete")
            private_dataset_bytes = await self._platform.get_private_dataset(
                agent_id, dataset_sha256=dataset_sha256, deadline=ticket_deadline
            )
        report = await self._dittobench.score_tarball(
            tarball_url=artifact.download_url,
            tarball_sha256=artifact.sha256,
            private_dataset_bytes=private_dataset_bytes,
            seed=seed,
            dataset_sha256=dataset_sha256,
            private_dataset_mode=private_dataset_mode,
            run_size=run_size,
            bench_version=bench_version,
            progress_callback=progress_callback,
            screened_image_url=artifact.screened_image_url,
            screened_image_sha256=artifact.screened_image_sha256,
            screened_image_size_bytes=artifact.screened_image_size_bytes,
            screened_image_id=artifact.screened_image_id,
            screened_image_ref=artifact.screened_image_ref,
            inference_session_id=inference_session_id,
            inference_grant_id=inference_grant_id,
            inference_agent_id=agent_id if inference_session_id is not None else None,
            inference_slot_id=inference_slot_id,
            inference_ticket_deadline=inference_ticket_deadline,
            ticket_deadline=ticket_deadline,
            benchmark_runtime=benchmark_runtime,
            dueling_slice=dueling_slice,
        )
        return report

    def _take_harness_memory(self, run_id: str) -> HarnessMemoryTelemetry | None:
        """Consume the scorer's memory for ``run_id``, when the client keeps it."""
        take = getattr(self._dittobench, "take_harness_memory", None)
        memory = take(run_id) if callable(take) else None
        return memory if isinstance(memory, HarnessMemoryTelemetry) else None

    async def _submit_report(
        self,
        agent_id: UUID,
        miner_hotkey: str,
        report: ScoreReport,
        *,
        ticket_deadline: datetime | None = None,
        harness_memory: HarnessMemoryTelemetry | None = None,
    ) -> ScoreReport:
        """Sign and submit an already-scored :class:`ScoreReport`. The signature
        binds ``(validator_hotkey, agent_id, ticket_deadline, run_id, composite,
        seed)`` of this exact run. The ticket deadline is the lease identity, so
        a late result cannot be replayed after reissue. Advisory
        ``confirmation_composites`` rides unsigned (like ``composite_stderr``).

        ``harness_memory`` overrides the run's own measurement: a multi-seed
        caller passes its worst seed's memory (SN-500)."""
        if (
            ticket_deadline is not None
            and ticket_deadline.tzinfo is not None
            and ticket_deadline <= datetime.now(UTC)
        ):
            raise PlatformError(
                f"ticket for agent {agent_id} expired before score submission; "
                "leaving it to reopen"
            )
        # Offline reproducibility: a transcript digest in the report details is
        # bound into the signature, so the artifact published below cannot be
        # swapped after the fact.
        transcript_sha256 = (
            report.details.get("transcript_sha256")
            if isinstance(report.details, dict)
            else None
        )
        if not isinstance(transcript_sha256, str) or not transcript_sha256:
            transcript_sha256 = None
        base_evidence_sha256 = report.base_evidence_sha256
        signature = sign_score(
            self._keypair,
            validator_hotkey=self._config.validator_hotkey,
            agent_id=agent_id,
            ticket_deadline=ticket_deadline,
            run_id=report.run_id,
            composite=report.composite,
            seed=report.seed,
            bench_version=report.bench_version,
            transcript_sha256=transcript_sha256,
            base_evidence_sha256=base_evidence_sha256,
        )
        # The payout receipt (#2661) binds the hotkey this score pays and the
        # case count it scored, which the score signature above does not.
        # Platform checks it against the agent row; readers check it on the
        # ledger once MIN_PAYOUT_RECEIPT_BENCH_VERSION is set. A lease without a
        # deadline cannot be bound, and Platform refuses that score anyway. The
        # receipt is optional on the wire, so a field it cannot bind costs only
        # the receipt, never the finished run.
        payout_signature: str | None = None
        if ticket_deadline is not None:
            try:
                payout_signature = sign_score_payout(
                    self._keypair,
                    netuid=self._config.netuid,
                    validator_hotkey=self._config.validator_hotkey,
                    agent_id=agent_id,
                    ticket_deadline=ticket_deadline,
                    run_id=report.run_id,
                    miner_hotkey=miner_hotkey,
                    n=report.n,
                )
            except ValueError as error:
                logger.warning(
                    "score for agent %s submitted without a payout receipt: %s",
                    agent_id,
                    error,
                )
        own_memory = self._take_harness_memory(report.run_id)
        if harness_memory is None:
            harness_memory = own_memory
        lease_slot = self._running_lease_slot(agent_id, ticket_deadline)
        if lease_slot is not None and ticket_deadline is not None:
            lease_slot.submitting_score = True
            self._bound_submission_past_deadline(lease_slot, ticket_deadline)
        try:
            await self._platform.submit_score(
                agent_id,
                signature=signature,
                report=report,
                ticket_deadline=ticket_deadline,
                payout_signature=payout_signature,
                # SN-500 telemetry, unsigned and only when the scorer measured it.
                **(
                    {"harness_memory": harness_memory}
                    if isinstance(harness_memory, HarnessMemoryTelemetry)
                    else {}
                ),
            )
        except asyncio.CancelledError:
            # The submission's own bound fired mid-request: Platform may have
            # committed the score, so this must not read as a lease deadline.
            if (
                lease_slot is not None
                and lease_slot.lease_timeout is not None
                and lease_slot.lease_timeout.expired()
            ):
                lease_slot.submission_unresolved = True
            raise
        except PlatformError as error:
            if (
                lease_slot is not None
                and lease_slot.revoked.is_set()
                and not isinstance(error, PlatformInfrastructureError)
            ):
                # The roster dropped this lease mid-submission and Platform then
                # refused the score (a definitive 4xx): a revocation, which
                # hands nothing back, as if the watchdog had cancelled the run
                # before it submitted. A 5xx/transport failure that outlasted
                # ``submit_score``'s retries, or an answer that did not parse,
                # says nothing about why the roster dropped the lease -- an
                # accepted score drops it too -- so it keeps its ordinary
                # handling. That hand-back is safe either way: ``fail_job``
                # finds no open ticket for a withdrawn or scored lease and
                # charges nothing.
                raise LeaseRevokedError(
                    f"platform no longer holds the lease for agent {agent_id} "
                    f"on {lease_slot.slot_id}; score refused: {error}"
                ) from error
            raise
        if ticket_deadline is not None:
            self._resolve_ticket_deadline(agent_id, ticket_deadline)
        if lease_slot is not None:
            self._mark_score_accepted(lease_slot, report)
        logger.info(
            "scored agent %s (miner=%s composite=%.3f seed=%d)",
            agent_id,
            miner_hotkey,
            report.composite,
            report.seed,
        )
        upload_bound = asyncio.timeout(_POST_SCORE_TIMEOUT_SECONDS)
        try:
            async with upload_bound:
                await self._publish_transcript(agent_id, report, transcript_sha256)
        except TimeoutError:
            if not upload_bound.expired():
                # Raised inside the upload, not this bound: an ordinary failure.
                logger.warning(
                    "transcript publication failed for agent %s (run=%s)",
                    agent_id,
                    report.run_id,
                    exc_info=True,
                )
            else:
                logger.warning(
                    "transcript publication for agent %s (run=%s) did not "
                    "finish within %.0fs; the accepted score stands without it",
                    agent_id,
                    report.run_id,
                    _POST_SCORE_TIMEOUT_SECONDS,
                )
        except Exception:
            # Nothing after acceptance may reach a lane's hand-back handler.
            logger.warning(
                "transcript publication failed for agent %s (run=%s)",
                agent_id,
                report.run_id,
                exc_info=True,
            )
        if self._after_score is not None and report.bench_version is not None:
            try:
                self._after_score(agent_id, report.bench_version)
            except Exception:
                logger.warning(
                    "coding canary offer failed agent=%s",
                    agent_id,
                    exc_info=True,
                )
        return report

    def _running_lease_slot(
        self, agent_id: UUID, ticket_deadline: datetime | None
    ) -> _SlotState | None:
        """The current slot, when it is running exactly this lease.

        An unleased re-score shares the slot context but must never mark
        whatever lease the slot happens to hold.
        """
        slot = self._slot_state()
        if (
            ticket_deadline is None
            or slot.active_agent_id != agent_id
            or slot.ticket_deadline != ticket_deadline
        ):
            return None
        return slot

    @staticmethod
    def _bound_submission_past_deadline(
        slot: _SlotState, ticket_deadline: datetime
    ) -> None:
        """Bound the submission by its ticket deadline plus a grace.

        The lease budget ends a reporting margin before the deadline, and even
        a cut at the deadline itself would cancel a score Platform committed
        just before it, or under host/Platform clock skew, and hand back
        ``scoring_error`` for a scored ticket (#2966). The per-request HTTP
        timeout does not bound a peer that answers slowly but never finishes,
        so the slot keeps a hard bound ``_SCORE_SUBMIT_GRACE_SECONDS`` past the
        deadline. If that fires mid-request the outcome is unknown and nothing
        is handed back (:class:`ScoreSubmissionUnresolvedError`). Acceptance
        moves the bound to the post-score cleanup (:meth:`_mark_score_accepted`).
        """
        lease_timeout = slot.lease_timeout
        if lease_timeout is None or lease_timeout.expired():
            return
        current = lease_timeout.when()
        if current is None:
            return
        deadline = (
            ticket_deadline
            if ticket_deadline.tzinfo is not None
            else ticket_deadline.replace(tzinfo=UTC)
        )
        remaining = (deadline - datetime.now(UTC)).total_seconds()
        at = asyncio.get_running_loop().time() + remaining + _SCORE_SUBMIT_GRACE_SECONDS
        if at > current:
            lease_timeout.reschedule(at)

    @staticmethod
    async def _submit_within_deadline_grace[T](
        submit: Callable[[], Awaitable[T]],
        *,
        agent_id: UUID,
        deadline: datetime,
        slot: _SlotState | None = None,
    ) -> T:
        """Bound a submission made after its lease work, like the canonical one.

        The top-five confirmation and generator-round lanes submit after
        ``_run_within_lease`` returns, so neither the lease timeout nor the
        per-request HTTP timeout bounds a peer that answers slowly but never
        finishes. The bound matches :meth:`_bound_submission_past_deadline`: the
        ticket deadline plus ``_SCORE_SUBMIT_GRACE_SECONDS``. Cut there, the
        outcome is unknown, so it raises
        :class:`ScoreSubmissionUnresolvedError` and nothing is handed back.

        A bound already spent before the request leaves is not an unresolved
        submission: nothing was sent, so it is refused as the expired ticket it
        is, exactly like the canonical lane's pre-submission check.

        ``slot`` is marked as submitting while the request is in flight, so a
        roster drop then (Platform committed the score) is recorded rather than
        logged as a run being cancelled: these lanes have no run left to cancel.
        """
        aware = (
            deadline if deadline.tzinfo is not None else deadline.replace(tzinfo=UTC)
        )
        budget = (
            aware - datetime.now(UTC)
        ).total_seconds() + _SCORE_SUBMIT_GRACE_SECONDS
        if budget <= 0:
            raise PlatformError(
                f"ticket for agent {agent_id} expired before score submission "
                f"({aware.isoformat()}); leaving it to reopen"
            )
        bound = asyncio.timeout(budget)
        if slot is not None:
            slot.submitting_score = True
        try:
            async with bound:
                return await submit()
        except TimeoutError as error:
            # Only this bound's own expiry is an unresolved submission.
            if not bound.expired():
                raise
            raise ScoreSubmissionUnresolvedError(
                f"score submission for agent {agent_id} did not resolve within "
                f"{_SCORE_SUBMIT_GRACE_SECONDS:.0f}s past its ticket deadline "
                f"{aware.isoformat()}; Platform settles it"
            ) from error
        finally:
            if slot is not None:
                slot.submitting_score = False

    @staticmethod
    def _mark_score_accepted(slot: _SlotState, report: ScoreReport) -> None:
        """Mark the slot's running lease as spent by its own accepted score.

        Platform has made the ticket ``SCORED`` and stops listing it in the
        roster at once, so from here a heartbeat would read as a revocation and
        the lease budget would turn a slow transcript upload into a
        ``scoring_error`` hand-back for a ticket that is already scored (#2966).
        The lease bound moves to ``_POST_SCORE_LEASE_SECONDS`` from now rather
        than lifting, so the cleanup behind the score stays bounded; if it
        fires, ``_score_job_within_lease`` returns ``report`` regardless.
        """
        slot.score_accepted = True
        slot.accepted_report = report
        lease_timeout = slot.lease_timeout
        if lease_timeout is not None and not lease_timeout.expired():
            lease_timeout.reschedule(
                asyncio.get_running_loop().time() + _POST_SCORE_LEASE_SECONDS
            )

    async def _publish_transcript(
        self, agent_id: UUID, report: ScoreReport, transcript_sha256: str | None
    ) -> None:
        """Best-effort publication of the signed score's transcript artifact.

        The digest is already inside the accepted, signed score; the platform
        verifies the bytes hash to it before storing them content-addressed.
        Failure logs and never unwinds the score — the artifact can be
        re-published, the score cannot be lost."""
        if transcript_sha256 is None:
            return
        take_transcript = getattr(self._dittobench, "take_transcript", None)
        transcript = (
            take_transcript(report.run_id) if callable(take_transcript) else None
        )
        if not isinstance(transcript, bytes) or not transcript:
            logger.warning(
                "agent %s declared transcript %s but no bytes are held; "
                "skipping publication",
                agent_id,
                transcript_sha256,
            )
            return
        try:
            await self._platform.submit_transcript(
                agent_id, run_id=report.run_id, body=transcript
            )
            logger.info(
                "published transcript for agent %s (run=%s sha256=%s bytes=%d)",
                agent_id,
                report.run_id,
                transcript_sha256,
                len(transcript),
            )
        except PlatformError as e:
            logger.warning(
                "transcript publication failed for agent %s: %s", agent_id, e
            )

    async def _evaluate_and_submit(
        self,
        agent_id: UUID,
        expected_sha256: str,
        miner_hotkey: str,
        *,
        seed: int | None = None,
        dataset_sha256: str | None = None,
        private_dataset_mode: str | None = None,
        run_size: str | None = None,
        bench_version: int | None = None,
        ticket_deadline: datetime | None = None,
        inference_session_id: str | None = None,
        inference_grant_id: UUID | None = None,
        inference_slot_id: str | None = None,
        benchmark_runtime: BenchmarkRuntimeSettings | None = None,
        dueling_slice: DuelingSlice | None = None,
    ) -> ScoreReport:
        """Fetch an agent's artifact, score it, sign, and submit. The single-seed
        path used by the ticket sweep (:meth:`_score_job`)."""
        if ticket_deadline is None:
            report = await self._evaluate(
                agent_id,
                expected_sha256,
                seed=seed,
                dataset_sha256=dataset_sha256,
                private_dataset_mode=private_dataset_mode,
                run_size=run_size,
                bench_version=bench_version,
                dueling_slice=dueling_slice,
            )
            return await self._submit_report(agent_id, miner_hotkey, report)

        await self._begin_active_ticket(
            agent_id, ticket_deadline, bench_version or DEFAULT_BENCH_VERSION
        )
        heartbeat_stop = asyncio.Event()
        heartbeat_task = asyncio.create_task(
            self._heartbeat_while_active(heartbeat_stop)
        )
        failure_reported = False
        try:
            report = await self._evaluate_artifact(
                agent_id,
                expected_sha256,
                seed=seed,
                dataset_sha256=dataset_sha256,
                private_dataset_mode=private_dataset_mode,
                run_size=run_size,
                bench_version=bench_version,
                progress_callback=self._on_dittobench_progress,
                inference_session_id=inference_session_id,
                inference_grant_id=inference_grant_id,
                inference_slot_id=inference_slot_id,
                inference_ticket_deadline=(
                    ticket_deadline if inference_session_id is not None else None
                ),
                ticket_deadline=ticket_deadline,
                benchmark_runtime=benchmark_runtime,
                dueling_slice=dueling_slice,
            )
            await self._publish_benchmark_progress(
                "finalizing", completed=report.n, total=report.n
            )
            await self._publish_benchmark_progress(
                "submitting_result", completed=report.n, total=report.n
            )
            return await self._submit_report(
                agent_id,
                miner_hotkey,
                report,
                ticket_deadline=ticket_deadline,
            )
        except LeaseRevokedError:
            # A refused submission on a lease the roster already dropped: the
            # same silence as a watchdog revocation, with no failure progress.
            raise
        except Exception:
            previous = self._benchmark_progress
            completed = previous.completed if previous is not None else None
            total = previous.total if previous is not None else None
            with contextlib.suppress(Exception):
                failure_reported = await self._publish_benchmark_progress(
                    "failed_retrying", completed=completed, total=total
                )
            if failure_reported:
                self._retain_failed_progress_until = (
                    time.monotonic() + _FAILED_PROGRESS_MIN_VISIBLE_SECONDS
                )
            raise
        finally:
            heartbeat_stop.set()
            await heartbeat_task
            self._clear_active_ticket()
            if not failure_reported:
                await self._report_heartbeat_bounded("polling")

    async def _confirm_and_submit(
        self,
        agent_id: UUID,
        expected_sha256: str,
        miner_hotkey: str,
        *,
        bench_version: int,
        seeds: Sequence[int],
    ) -> ScoreReport | None:
        """P4 re-score of one stale agent over ``seeds`` (K common CRN seeds).

        Evaluates the agent on each seed, then submits a SINGLE signed score: the
        median-composite run (a real run, so its signed composite/seed/run_id are
        genuine), enriched with ``confirmation_composites`` + ``confirmation_seeds``
        = the per-seed composites and their CRN seeds, aligned 1:1 and seed-sorted
        so the fold can pair a later challenger on shared seeds, plus a
        ``composite_stderr`` pooled over those seeds
        (:func:`_pooled_confirmation_stderr`) so the fold's z-band sees the
        between-seed reproducibility, not one run's within-dataset error. The KOTH
        fold then dethrones on the median over seeds
        (:func:`ditto.validator.weights._effective_composite`), so a crown flip
        must replicate across seeds and not ride one lucky common-seed draw, with
        no per-seed rows on the platform. Seeds that fail to score are skipped;
        with one survivor this degrades to the plain single-seed submission and
        with none returns ``None`` (the caller keeps the stale ledger score).

        A bench >= 16 run needs its season slice, which only a Platform lease
        carries (:func:`dueling_slice_from_lease`). This unleased lane has no
        slice, so it does not run a dueling version at all: the re-score is
        left to the leased continual lane instead of submitting runs the
        scorer would refuse."""
        if is_dueling_bench_version(bench_version):
            logger.info(
                "skipping unleased CRN re-score of agent %s at bench_version %d: "
                "a dueling run needs a leased season slice",
                agent_id,
                bench_version,
            )
            return None
        reports: list[ScoreReport] = []
        # SN-500: every seed's measured memory, including a seed that failed,
        # so the submission carries the worst seed rather than the median run.
        seed_memory: list[HarnessMemoryTelemetry] = []
        for s in seeds:
            try:
                report = await self._evaluate(
                    agent_id,
                    expected_sha256,
                    seed=s,
                    bench_version=bench_version,
                )
            except (PlatformError, DittobenchError) as exc:
                failed_memory = harness_memory_of(exc)
                if failed_memory is not None:
                    seed_memory.append(failed_memory)
                logger.warning(
                    "re-score of stale agent %s (seed %d) failed; skipping seed: %s",
                    agent_id,
                    s,
                    exc,
                )
                continue
            reports.append(report)
            measured = self._take_harness_memory(report.run_id)
            if measured is not None:
                seed_memory.append(measured)
        if not reports:
            return None
        # Representative = the middle run by composite (a real run, so the signed
        # composite/seed/run_id stay genuine); ties broken by seed for
        # determinism. With K odd this is the median run; the full per-seed list
        # rides in confirmation_composites so the fold takes the true median.
        ordered = sorted(reports, key=lambda r: (r.composite, r.seed))
        representative = ordered[len(ordered) // 2]
        if len(reports) >= 2:
            # Seed-aligned pairs, sorted by seed for a deterministic wire order,
            # so a later PAIRED dethrone (weights._paired_dethrone) can intersect
            # challenger vs champion on their shared seeds.
            pairs = sorted((r.seed, r.composite) for r in reports)
            seeds = [s for s, _ in pairs]
            composites = [c for _, c in pairs]
            # Report the pooled between-seed SE, not the median run's one-dataset
            # error: the K seeds are already run, so the fold's z-band should see
            # the reproducibility they measure (band tightens ~sqrt(K)).
            representative = representative.model_copy(
                update={
                    "confirmation_composites": composites,
                    "confirmation_seeds": seeds,
                    "composite_stderr": _pooled_confirmation_stderr(
                        composites, representative.composite_stderr
                    ),
                }
            )
        representative = _attach_transform_audit(representative, reports)
        return await self._submit_report(
            agent_id,
            miner_hotkey,
            representative,
            harness_memory=worst_seed_memory(seed_memory),
        )

    async def run_forever(
        self,
        stop: asyncio.Event,
        *,
        drain_requested: asyncio.Event | None = None,
        bootstrap_resume: Callable[[], bool] | None = None,
        extra_busy: Callable[[], bool] | None = None,
    ) -> None:
        """Run independent scoring and weight loops until ``stop`` is set.

        A scoring sweep can spend hours on its bounded batch of full benchmark
        runs. Weight cadence therefore cannot be a flag checked before that
        sweep and acted on afterward: doing so starves chain updates whenever
        the queue is busy. The dedicated weight task starts immediately and
        then follows the greater of the configured and on-chain intervals. A
        cooperative updater drain stops both loops from starting new work and
        is acknowledged only after their current work has completed.
        """
        if drain_requested is not None:
            self._drain_requested = drain_requested
        write_update_state(
            "ready",
            platform_accepted=self._platform_accepted,
            resume_ready=self._bootstrap_resume_ready,
        )
        weight_task = asyncio.create_task(
            self._run_weights_forever(stop, drain_requested=drain_requested),
            name="validator-weights",
        )
        longmem_task = asyncio.create_task(
            self._run_longmem_forever(stop, drain_requested=drain_requested),
            name="validator-longmem",
        )
        commitment_task = asyncio.create_task(
            self._round_commitments.run_forever(stop, drain_requested=drain_requested),
            name="validator-round-commitments",
        )
        cathedral_task = asyncio.create_task(
            self._cathedral.run_forever(self._platform, stop),
            name="validator-cathedral-verify",
        )
        bootstrap_resume_pending = bootstrap_resume
        try:
            while not stop.is_set():
                if drain_requested is not None and drain_requested.is_set():
                    await self._acknowledge_drain(
                        stop,
                        drain_requested,
                        bootstrap_resume=bootstrap_resume_pending,
                        extra_busy=extra_busy,
                    )
                    # Bootstrap recovery is deliberately one-shot. Once the
                    # process's initial drain ends, a later operator-requested
                    # USR1 drain must wait for an explicit USR2 forever.
                    bootstrap_resume_pending = None
                    continue
                try:
                    self._scoring_active = True
                    if drain_requested is None:
                        outcome = await self.run_once(set_weights=False)
                    else:
                        outcome = await self.run_once(
                            set_weights=False,
                            stop_requested=stop,
                            drain_requested=drain_requested,
                        )
                    # Preserve compatibility with lightweight test doubles and
                    # older embedders that still return the historical int.
                    queue_depth = (
                        outcome.queue_depth
                        if isinstance(outcome, _SweepOutcome)
                        else outcome
                    )
                    logger.info("scoring sweep complete: %d agent(s)", queue_depth)
                except Exception:  # noqa: BLE001 - a sweep must never kill the loop
                    logger.exception("scoring sweep failed; retrying next sweep")
                    await self._report_heartbeat("error")
                    # A failed heartbeat may have cleared platform acceptance;
                    # never leave an earlier accepted state on disk.
                    write_update_state(
                        "working",
                        platform_accepted=self._platform_accepted,
                        resume_ready=self._bootstrap_resume_ready,
                    )
                finally:
                    self._scoring_active = False
                await self._sleep_or_stop_or_drain(
                    stop, self._config.sweep_seconds, drain_requested
                )
        finally:
            weight_task.cancel()
            longmem_task.cancel()
            commitment_task.cancel()
            cathedral_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await weight_task
            with contextlib.suppress(asyncio.CancelledError):
                await longmem_task
            with contextlib.suppress(asyncio.CancelledError):
                await commitment_task
            # The remembered event belongs to this run's lifetime; a later
            # standalone ``run_once`` must not inherit a drain that ended here.
            if self._drain_requested is drain_requested:
                self._drain_requested = None
            write_update_state("stopping")

    async def _run_longmem_forever(
        self,
        stop: asyncio.Event,
        *,
        drain_requested: asyncio.Event | None = None,
    ) -> None:
        """Continuously service dedicated LongMem slots beside ordinary scoring."""
        while not stop.is_set():
            if drain_requested is not None and drain_requested.is_set():
                # The drain event is already set, so the general interruptible
                # sleep would return immediately and spin. Stay quiescent on a
                # stop-only sleep until the scoring loop publishes the drain.
                await self._sleep_or_stop(stop, 0.05)
                continue
            try:
                self._longmem_active = True
                await self._run_v9_confirmation_lane(
                    stop_requested=stop,
                    drain_requested=drain_requested,
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - optional lane cannot kill worker
                logger.exception("LongMem confirmation sweep failed; retrying")
            finally:
                self._longmem_active = False
            await self._sleep_or_stop_or_drain(
                stop, self._config.sweep_seconds, drain_requested
            )

    async def _cathedral_fold_gate(
        self, weight_entries: list[LedgerEntry]
    ) -> list[LedgerEntry] | None:
        """Enforce: fold a Cathedral-scored entry only on locally verified bundles.

        Reads the attestation feed to its head first, so a bundle Platform
        ingested before this ledger is judged rather than treated as missing.
        Returns ``None`` (keep the last vector) only when the feed could not be
        read and some referenced bundle has no local verdict: dropping it then
        would make this validator's vector depend on its own network luck
        instead of on the bundles.
        """
        referenced = [
            sha
            for entry in weight_entries
            for sha in (cathedral_bundle_refs(entry) or ())
        ]
        if referenced:
            at_head = await self._cathedral.refresh(self._platform)
            unknown = sorted(
                {sha for sha in referenced if self._cathedral.verdict_for(sha) is None}
            )
            if at_head and any(self._cathedral.was_evicted(sha) for sha in unknown):
                # Our cache evicted a bundle the ledger still names; re-read
                # rather than drop it, or this validator would fold differently
                # from a freshly started one.
                at_head = await self._cathedral.rescan(self._platform, needed=unknown)
                unknown = [
                    sha for sha in unknown if self._cathedral.verdict_for(sha) is None
                ]
            if unknown and not at_head:
                logger.warning(
                    "cathedral attestation feed unreadable and %d referenced "
                    "bundle(s) have no local verdict; weights unchanged this epoch",
                    len(unknown),
                )
                return None

        def check(entry: LedgerEntry, sha: str) -> bool:
            bench_version = getattr(entry, "bench_version", None)
            return self._cathedral.bundle_supports(
                sha,
                agent_id=str(entry.agent_id),
                miner_hotkey=entry.miner_hotkey,
                bench_version=bench_version if isinstance(bench_version, int) else None,
            )

        dropped = cathedral_fold_dropped(weight_entries, check)
        if dropped:
            # Fail closed, the same way a v16 row without its season is
            # dropped: every honest validator verifies the same bundles, so
            # every one drops the same rows.
            logger.warning(
                "weight fold dropped %d Cathedral-scored ledger row(s) without "
                "locally verified bundles: %s",
                len(dropped),
                sorted(str(entry.agent_id) for entry in dropped),
            )
        return filter_cathedral_verified(weight_entries, check)

    async def _run_weights_forever(
        self,
        stop: asyncio.Event,
        *,
        drain_requested: asyncio.Event | None = None,
    ) -> None:
        """Keep the weight loop alive for the life of the worker.

        Scoring and heartbeats run in a separate task, so a weight loop that
        dies leaves a validator that looks healthy but never commits again
        and drops out of consensus once ActivityCutoff passes.
        """
        while not stop.is_set():
            try:
                await self._run_weight_epochs(stop, drain_requested=drain_requested)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - weights must outlive any one bug
                delay = await self._weight_restart_delay()
                logger.exception("weight loop crashed; restarting in %.0fs", delay)
                await self._sleep_or_stop_or_drain(stop, delay, drain_requested)

    async def _weight_restart_delay(self) -> float:
        """Seconds to wait before restarting a crashed weight loop.

        A fresh loop trusts ``_seconds_until_weight_window``, which fails open
        to 0 when ``LastUpdate`` is unreadable, so like a drain resume it waits
        out the rest of the full epoch since the last attempt.
        """
        delay = float(self._config.sweep_seconds)
        if self._last_weight_attempt_at is None:
            return delay
        epoch_seconds = max(
            float(self._config.epoch_seconds), await self._chain_min_epoch_seconds()
        )
        remaining = epoch_seconds - (time.monotonic() - self._last_weight_attempt_at)
        return max(delay, remaining)

    async def _run_weight_epochs(
        self,
        stop: asyncio.Event,
        *,
        drain_requested: asyncio.Event | None = None,
    ) -> None:
        """Submit weights in a chain-safe window, independently of scoring."""
        chain_floor = await self._chain_min_epoch_seconds()
        while not stop.is_set():
            if drain_requested is not None and drain_requested.is_set():
                # The scoring loop is the sole drain-acknowledgement owner: it
                # verifies that this task is inactive before publishing
                # ``drained``. The weight loop only remains quiescent here.
                while drain_requested.is_set() and not stop.is_set():
                    await self._sleep_or_stop(stop, 0.05)
                last_submit_at = self._last_weight_attempt_at
                if not stop.is_set() and last_submit_at is not None:
                    # A drain interrupts the cadence sleep. Resume on the
                    # REMAINDER of the interrupted epoch, not a fresh full one:
                    # a deploy that drains late in an epoch used to pay a second
                    # full epoch before weights resumed, up to 72 minutes of
                    # avoidable propagation delay per restart on SN118.
                    #
                    # The remainder is measured from this worker's own last
                    # submission rather than from the chain window, because
                    # ``_seconds_until_weight_window`` fails open to 0 when the
                    # ``LastUpdate`` read is unavailable. Resuming on that alone
                    # would resubmit immediately during a Pylon read outage --
                    # exactly the rate-limit race the original full-epoch sleep
                    # existed to prevent. Local elapsed time is always known.
                    epoch_seconds = max(float(self._config.epoch_seconds), chain_floor)
                    remaining = epoch_seconds - (time.monotonic() - last_submit_at)
                    if remaining > 0:
                        await self._sleep_or_stop_or_drain(
                            stop, remaining, drain_requested
                        )
                continue
            epoch_seconds = max(float(self._config.epoch_seconds), chain_floor)
            window_delay = await self._seconds_until_weight_window(epoch_seconds)
            if window_delay > 0:
                logger.info(
                    "weight update is not chain-due; waiting %.0fs before submission",
                    window_delay,
                )
                await self._sleep_or_stop_or_drain(stop, window_delay, drain_requested)
                # Re-read both chain state and drain/stop state after the wait.
                # A commit by another process (or a resumed Pylon task) may have
                # advanced LastUpdate while this worker slept.
                chain_floor = await self._chain_min_epoch_seconds()
                continue
            started = time.monotonic()
            outcome = _WeightOutcome()
            try:
                self._weights_active = True
                # Do not overwrite an active benchmark heartbeat with the
                # short weight state; benchmark progress remains the useful
                # public current-work signal. Still refresh it: the treasury
                # ledger read requires a fresh managed-validator heartbeat, and
                # a lane that stopped heartbeating must not freeze weights.
                if self._active_agent_id is None:
                    await self._report_heartbeat("updating_weights")
                else:
                    await self._emit_active_heartbeat()
                outcome = await self._update_weights()
                logger.info(
                    "weight request accepted by Pylon: accepted=%s miner(s)=%d; "
                    "on-chain state is observed separately",
                    outcome.submitted,
                    len(outcome.weights),
                )
            except Exception:  # noqa: BLE001 - weights retry next epoch
                logger.exception("weight epoch failed; retrying next epoch")
            finally:
                self._weights_active = False
                self._last_weight_attempt_at = time.monotonic()
            last_update, observed_block = await self._observe_onchain_weight_state()
            self._telemetry.record_sweep(
                SweepStats(
                    sweep_duration_s=time.monotonic() - started,
                    queue_depth=0,
                    failed_count=0 if outcome.submitted else 1,
                    leaderboard=outcome.leaderboard,
                    weights=outcome.weights,
                    weights_submitted=outcome.submitted,
                    weights_fold=outcome.fold,
                    weights_due=True,
                    burn_hotkey=self._last_burn_hotkey,
                    onchain_last_update_block=last_update,
                    onchain_observed_block=observed_block,
                    scoring_sweep=False,
                )
            )
            if self._active_agent_id is None:
                await self._report_heartbeat("idle")
            # Re-read the live floor once per epoch so a hyperparameter change
            # is reflected without coupling this task to the scoring loop.
            chain_floor = await self._chain_min_epoch_seconds()
            epoch_seconds = max(float(self._config.epoch_seconds), chain_floor)
            if outcome.submitted:
                await self._wait_for_weight_window(
                    stop,
                    epoch_seconds=epoch_seconds,
                    drain_requested=drain_requested,
                )
            else:
                # A rejected platform/chain attempt must not spin, and it must
                # not wait out a full epoch before the next ledger read.
                await self._sleep_or_stop_or_drain(
                    stop, self._config.sweep_seconds, drain_requested
                )

    async def _wait_for_weight_window(
        self,
        stop: asyncio.Event,
        *,
        epoch_seconds: float,
        drain_requested: asyncio.Event | None,
    ) -> None:
        """Hold the next commit for the chain window and the local resubmit floor.

        A newly signed king cannot move this earlier. The next epoch reads the
        ledger once, when it folds. Polling it during this wait verified every
        receipt and compared that pool with the king just submitted, then still
        waited out this same delay.
        """
        # A successful local submission is authoritative even if the RPC has
        # not indexed LastUpdate yet. Never let a temporarily stale chain read
        # collapse this guard to zero and create SettingWeightsTooFast churn.
        local_not_before = time.monotonic() + await self._local_resubmit_guard_seconds(
            epoch_seconds
        )
        chain_delay = await self._seconds_until_weight_window(epoch_seconds)
        delay = max(0.0, chain_delay, local_not_before - time.monotonic())
        if delay <= 0 or stop.is_set():
            return
        if drain_requested is not None and drain_requested.is_set():
            return
        await self._sleep_or_stop_or_drain(stop, delay, drain_requested)

    async def _acknowledge_drain(
        self,
        stop: asyncio.Event,
        drain_requested: asyncio.Event,
        *,
        bootstrap_resume: Callable[[], bool] | None = None,
        extra_busy: Callable[[], bool] | None = None,
    ) -> None:
        """Publish drained only once scoring and weight work are quiescent.

        The wait can legitimately last hours: a failed ticket hand-back keeps
        its lease updater-visible until the ticket deadline. It must never go
        silent while it waits. Platform reads a stale heartbeat as an offline
        validator, and a stale managed treasury validator makes Platform refuse
        every validator's ledger read (428). On 2026-10-29 one hand-back
        dropped by a Platform 502 left 5HEouuDa waiting here, with no
        heartbeat, until a manual restart 65 minutes later.
        """
        next_heartbeat = time.monotonic() + _DRAIN_QUIESCENCE_HEARTBEAT_SECONDS
        next_report = time.monotonic()
        while not stop.is_set():
            blockers = self._drain_blockers(extra_busy)
            if not blockers:
                break
            now = time.monotonic()
            if now >= next_report:
                logger.info(
                    "drain requested; waiting for quiescence: %s",
                    ", ".join(blockers),
                )
                next_report = now + _DRAIN_QUIESCENCE_REPORT_SECONDS
            if now >= next_heartbeat:
                await self._report_heartbeat("idle")
                next_heartbeat = time.monotonic() + _DRAIN_QUIESCENCE_HEARTBEAT_SECONDS
            await self._sleep_or_stop(stop, 0.05)
        if stop.is_set():
            return
        self._admission = "draining"
        await self._report_heartbeat("idle")
        write_update_state(
            "drained",
            platform_accepted=self._platform_accepted,
            resume_ready=self._bootstrap_resume_ready,
        )
        await self._wait_for_resume_or_stop(
            stop,
            drain_requested,
            bootstrap_resume=bootstrap_resume,
        )
        if not stop.is_set():
            self._admission = "accepting"
            write_update_state(
                "ready",
                platform_accepted=self._platform_accepted,
                resume_ready=self._bootstrap_resume_ready,
            )

    def _drain_blockers(self, extra_busy: Callable[[], bool] | None) -> list[str]:
        """Name every unit of work that still holds a drain open."""
        blockers = [
            name
            for name, busy in (
                ("scoring sweep", self._scoring_active),
                ("weight epoch", self._weights_active),
                ("LongMem confirmation", self._longmem_active),
                ("extra worker", extra_busy is not None and extra_busy()),
            )
            if busy
        ]
        if self._unresolved_live_tickets():
            latest = max(deadline for _, deadline in self._unresolved_ticket_deadlines)
            blockers.append(
                f"{len(self._unresolved_ticket_deadlines)} unresolved ticket "
                f"hand-back(s) until {latest.isoformat()}"
            )
        return blockers

    @staticmethod
    def _new_work_blocked(*events: asyncio.Event | None) -> bool:
        """Whether shutdown/drain has forbidden another unit of work."""
        return any(event is not None and event.is_set() for event in events)

    async def _wait_for_resume_or_stop(
        self,
        stop: asyncio.Event,
        drain_requested: asyncio.Event,
        *,
        bootstrap_resume: Callable[[], bool] | None = None,
    ) -> None:
        """Remain quiescent while keeping Platform drain state observable.

        A source updater normally sends USR2 after the reconciled stack passes
        its health checks. If that updater exits before signaling, an initial
        bootstrap drain may recover itself after a sustained window of the
        same signed, functional health evidence. Operator-requested drains do
        not receive ``bootstrap_resume`` and therefore remain explicit-only.
        """
        now = time.monotonic()
        next_drain_heartbeat = now + _DRAIN_HEARTBEAT_SECONDS
        healthy_since = now if self._bootstrap_resume_ready else None
        while drain_requested.is_set() and not stop.is_set():
            now = time.monotonic()
            if now >= next_drain_heartbeat:
                await self._report_heartbeat("idle")
                write_update_state(
                    "drained",
                    platform_accepted=self._platform_accepted,
                    resume_ready=self._bootstrap_resume_ready,
                )
                now = time.monotonic()
                next_drain_heartbeat = now + _DRAIN_HEARTBEAT_SECONDS
                if self._bootstrap_resume_ready:
                    healthy_since = healthy_since or now
                else:
                    healthy_since = None
            if (
                bootstrap_resume is not None
                and healthy_since is not None
                and now - healthy_since >= _BOOTSTRAP_SELF_RESUME_SECONDS
            ):
                if bootstrap_resume():
                    logger.info(
                        "self-resuming orphaned bootstrap drain after %.0fs of "
                        "accepted healthy stack heartbeats",
                        _BOOTSTRAP_SELF_RESUME_SECONDS,
                    )
                    drain_requested.clear()
                    break
                logger.error(
                    "bootstrap stack is healthy but resume marker could not be "
                    "persisted; remaining drained"
                )
                healthy_since = now
            await ValidatorWorker._sleep_or_stop(stop, 0.05)

    @staticmethod
    async def _sleep_or_stop_or_drain(
        stop: asyncio.Event,
        seconds: float,
        drain_requested: asyncio.Event | None,
    ) -> None:
        """Sleep until cadence, shutdown, or a cooperative drain request."""
        if drain_requested is None:
            await ValidatorWorker._sleep_or_stop(stop, seconds)
            return
        stop_task = asyncio.create_task(stop.wait())
        drain_task = asyncio.create_task(drain_requested.wait())
        try:
            await asyncio.wait(
                {stop_task, drain_task},
                timeout=seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in (stop_task, drain_task):
                task.cancel()
            await asyncio.gather(stop_task, drain_task, return_exceptions=True)

    async def _chain_min_epoch_seconds(self) -> float:
        """The chain-enforced floor (seconds) on the weight-set cadence.

        Reads the subnet's ``weights_rate_limit`` and ``tempo`` through the
        active weight sink and converts the larger block window to seconds.
        Commit-reveal tasks are tempo-bounded: using only the nominal rate
        limit can enqueue a request that Pylon accepts over HTTP but later
        exhausts its retries with ``CommittingWeightsTooFast``.

        Replaces the hand-set ``VALIDATOR_EPOCH_SECONDS``-only proxy: the loop
        uses ``max(epoch_seconds, this floor)``. **Fail-open:** an unavailable
        rate-limit read returns ``0.0`` so the configured cadence still drives
        the loop. A missing tempo retains the rate-limit floor.
        """
        rate_limit = await self._read_chain_blocks("get_weights_rate_limit")
        if rate_limit is None:
            return 0.0
        tempo = await self._read_chain_blocks("get_tempo")
        cadence_blocks = max(rate_limit, tempo or 0)
        floor = float(cadence_blocks) * _BLOCK_SECONDS
        log = logger.warning if floor > self._config.epoch_seconds else logger.info
        log(
            "chain cadence for netuid %s: weights_rate_limit=%d block(s) "
            "tempo=%s block(s); chain floor=%d block(s) (~%.0fs); "
            "configured epoch_seconds=%d -> "
            "effective %.0fs",
            self._config.netuid,
            rate_limit,
            tempo if tempo is not None else "?",
            cadence_blocks,
            floor,
            self._config.epoch_seconds,
            max(float(self._config.epoch_seconds), floor),
        )
        return floor

    async def _seconds_until_weight_window(self, epoch_seconds: float) -> float:
        """Return a best-effort delay until another commit can be attempted.

        Pylon acknowledges ``put_weights`` before its background task reaches
        Subtensor. On process restart, blindly submitting immediately can race
        the previous successful commit and create a task that only fails later.
        Evidence reads remain fail-open so a temporary Pylon read outage cannot
        permanently wedge weight liveness.

        Preferred schedule: one commit per chain epoch at a fixed offset after
        ``LastEpochBlock`` (:meth:`_seconds_until_anchored_window`). Fallback
        when the anchor is unreadable: ``LastUpdate`` plus the observed head
        waits out the configured/chain cadence, which is what every validator
        did before and which precesses a block or two later every epoch.
        """
        last_update, observed_block = await self._observe_onchain_weight_state()
        if last_update is None or observed_block is None:
            return 0.0
        anchored = await self._seconds_until_anchored_window(
            last_update, observed_block
        )
        if anchored is not None:
            return anchored
        elapsed_blocks = observed_block - last_update
        if elapsed_blocks < 0:
            return 0.0
        required_blocks = math.ceil(epoch_seconds / _BLOCK_SECONDS)
        remaining_blocks = required_blocks - elapsed_blocks
        if remaining_blocks <= 0:
            return 0.0
        # One extra block protects against Pylon's cached head being just behind
        # the node used for the subsequent commit attempt.
        return float(remaining_blocks + 1) * _BLOCK_SECONDS

    async def _seconds_until_anchored_window(
        self, last_update: int, observed_block: int
    ) -> float | None:
        """Delay until ``LastEpochBlock + _WEIGHT_COMMIT_OFFSET_BLOCKS``, or ``None``.

        Subtensor stores the *commit* block as ``LastUpdate`` and every commit
        made in an epoch reveals at the boundary that ends it, so the phase at
        which a validator commits only decides which ledger it reads. Anchoring
        that phase on the chain's own epoch boundary keeps every managed
        validator on one shared, non-drifting schedule:

        * no commit yet in the current epoch: the window is this epoch's
          anchor, immediately if it has already passed, unless the head is
          within the boundary inclusion margin, in which case the next epoch's;
        * a commit already recorded at or after ``LastEpochBlock``: the next
          epoch's anchor;
        * the chain's own ``WeightsSetRateLimit`` is never undercut.

        ``None`` means the anchor or tempo is unusable (or the tempo is too
        short for the fixed offset) and the caller must keep the ``LastUpdate``
        cadence instead.
        """
        last_epoch_block = await self._read_chain_blocks("get_last_epoch_block")
        tempo = await self._read_chain_blocks("get_tempo")
        if (
            last_epoch_block is None
            or tempo is None
            or tempo <= 0
            or last_epoch_block > observed_block
        ):
            return None
        offset = _WEIGHT_COMMIT_OFFSET_BLOCKS
        latest_phase = tempo - _BOUNDARY_INCLUSION_MARGIN_BLOCKS
        if not 0 <= offset < latest_phase:
            logger.warning(
                "fixed weight commit offset %d is outside [0, %d) for tempo %d; "
                "keeping the LastUpdate cadence",
                offset,
                latest_phase,
                tempo,
            )
            return None
        committed_this_epoch = last_update >= last_epoch_block
        if committed_this_epoch or observed_block >= last_epoch_block + latest_phase:
            target = last_epoch_block + tempo + offset
        else:
            target = last_epoch_block + offset
        rate_limit = await self._read_chain_blocks("get_weights_rate_limit")
        if rate_limit is not None and last_update > 0:
            # One extra block protects against Pylon's cached head being just
            # behind the node used for the subsequent commit attempt.
            target = max(target, last_update + rate_limit + 1)
        remaining_blocks = target - observed_block
        if remaining_blocks <= 0:
            return 0.0
        logger.info(
            "weight commit anchored at block %d (LastEpochBlock %d + %d, tempo %d); "
            "head %d, LastUpdate %d",
            target,
            last_epoch_block,
            offset,
            tempo,
            observed_block,
            last_update,
        )
        return float(remaining_blocks) * _BLOCK_SECONDS

    async def _local_resubmit_guard_seconds(self, epoch_seconds: float) -> float:
        """Local floor after a submission before the chain window is trusted again.

        Pylon acknowledges before the commit lands, so ``LastUpdate`` can still
        show the previous epoch for a few blocks and the anchored window would
        read as due. Under the anchored schedule the chain's rate limit is the
        right floor: a commit that has not landed within it may legally be
        repeated. Without a readable anchor the full cadence is kept.
        """
        anchor = await self._read_chain_blocks("get_last_epoch_block")
        rate_limit = await self._read_chain_blocks("get_weights_rate_limit")
        if anchor is None or rate_limit is None or rate_limit <= 0:
            return epoch_seconds
        return min(epoch_seconds, float(rate_limit + 1) * _BLOCK_SECONDS)

    async def _read_chain_blocks(self, method_name: str) -> int | None:
        """Call an optional block-count read on the weight sink, fail-open."""
        read = getattr(self._weight_setter, method_name, None)
        if read is None:
            return None
        try:
            result = read(self._config.netuid)
            if inspect.isawaitable(result):
                result = await result
            return None if result is None else int(result)
        except Exception as e:  # noqa: BLE001 - a flaky read must not wedge the loop
            logger.warning("%s errored (%s); using configured cadence", method_name, e)
            return None

    @staticmethod
    async def _sleep_or_stop(stop: asyncio.Event, seconds: float) -> None:
        """Sleep up to ``seconds``, returning early if ``stop`` is set."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=seconds)

    @staticmethod
    async def _sleep_or_interrupt(
        seconds: float, *events: asyncio.Event | None
    ) -> bool:
        """Sleep up to ``seconds``, returning early if any event is set.

        The in-sweep twin of :meth:`_sleep_or_stop_or_drain`, which requires a
        non-optional ``stop``. Inside ``run_once`` both the stop and drain events
        are optional, so a waiting slot has to tolerate having neither and still
        honour whichever it was given -- otherwise an idle slot's wait would add
        its full duration to every shutdown and drain.

        Returns whether an event ended the wait, decided before the cleanup
        below yields: a sibling may clear a shared event during that await, so
        re-reading it afterwards can miss the wakeup.
        """
        waits = [
            asyncio.create_task(event.wait()) for event in events if event is not None
        ]
        if not waits:
            await asyncio.sleep(seconds)
            return False
        try:
            done, _pending = await asyncio.wait(
                waits, timeout=seconds, return_when=asyncio.FIRST_COMPLETED
            )
            return bool(done)
        finally:
            for task in waits:
                task.cancel()
            await asyncio.gather(*waits, return_exceptions=True)
