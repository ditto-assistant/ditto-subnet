"""Public, unauthenticated read endpoints for the subnet dashboard.

Three surfaces, all open (no credentials) and fronting the same DB the
validator-gated ``/scoring/scores`` reads:

* **Aggregate leaderboard / health** (``/leaderboard``, ``/health``): best score
  per payment-time coldkey, composite plus tool/memory means and rank, never
  exposing per-case answer-key detail. This half stays aggregate-only.
* **Submission lifecycle** (``/activity``, ``/agent/{id}/pipeline``): recent
  uploads, public pipeline stage, safe screening evidence, and accepted numeric
  scores as they arrive. In-progress score rows carry reproducibility inputs but
  omit validator identity, signatures, ticket leases, and scorer internals.
* **Per-submission transparency** (``/submissions``, ``/agent/{id}/scores``): the
  k=3 record for a finalized agent: *which* validators scored it, each one's
  exact numbers + signature, the median the platform finalized on, and the pinned
  dataset (seed + sha256). This deliberately exposes ``validator_hotkey`` (a
  public on-chain identity) and the raw ``seed`` so anyone can reproduce and audit
  a score; because the platform draws the seed after screening, publishing it
  post-hoc never lets a miner pre-overfit. It still omits the per-case answer key.
  Continual retest seeds are reused across a cohort and are never published;
  only their score aggregates are public.
  See ``docs/public-telemetry.md``.

Responses are cacheable (``max-age=30``) so a CDN / the dashboard can front this
cheaply; the underlying rows only change when a sweep records a new score. The
leaderboard includes a read-only projection of the validator's frozen KOTH fold
so raw score rank is never mistaken for the emissions champion. Validators remain
the authority that independently computes and submits the real weight vector.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import os
import re
import statistics
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select, union
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models import (
    BenchDatasetConfig,
    BenchGradingConfig,
    BenchHarnessConfig,
    CreateScreeningDisputeRequest,
    CreateScreeningDisputeResponse,
    NameClaimListResponse,
    PublicActivityEntry,
    PublicActivityResponse,
    PublicAdmissionRetry,
    PublicAgentSummary,
    PublicArtifactDownload,
    PublicArtifactRelease,
    PublicAthReview,
    PublicAuditEntry,
    PublicAuditPairCounts,
    PublicAuditResponse,
    PublicBenchConfigResponse,
    PublicBenchCorpusEntry,
    PublicBenchCorpusResponse,
    PublicBenchGlossaryResponse,
    PublicBenchIntegrity,
    PublicBenchmarkProgress,
    PublicBenchmarkQualityFactor,
    PublicBenchmarkRelease,
    PublicBenchmarkTimelinePoint,
    PublicBenchmarkTimelineResponse,
    PublicBenchRolloutResponse,
    PublicBenchVersionDoc,
    PublicCaseResult,
    PublicCategoryDoc,
    PublicCategoryStat,
    PublicChainEpoch,
    PublicChainWeight,
    PublicChainWeightsResponse,
    PublicClaimedSlot,
    PublicCompositeBreakdown,
    PublicConfirmationProgress,
    PublicConfirmationScore,
    PublicConfirmationSubject,
    PublicDatasetReveal,
    PublicDethroneDecision,
    PublicEfficiencyCohortMember,
    PublicEfficiencySnapshotResponse,
    PublicEfficiencyStatus,
    PublicEmissionRecipient,
    PublicHarnessMemory,
    PublicHarnessMemoryRun,
    PublicHealthResponse,
    PublicHostSpecs,
    PublicInferenceRun,
    PublicKothEmissions,
    PublicLeaderboardEntry,
    PublicLeaderboardFamily,
    PublicLeaderboardFamilyMember,
    PublicLeaderboardResponse,
    PublicLedgerActor,
    PublicLedgerEpoch,
    PublicLedgerEpochRecipient,
    PublicLedgerEpochsResponse,
    PublicLedgerPin,
    PublicMetricDoc,
    PublicModelUse,
    PublicNameHandle,
    PublicNextPinProjection,
    PublicOperationsResponse,
    PublicOrdinaryReview,
    PublicOrphanedSlot,
    PublicPinAgreement,
    PublicProvisionalScore,
    PublicRewardEligibility,
    PublicRolloutQueueEntry,
    PublicRunModels,
    PublicScreenerHeartbeat,
    PublicScreenerHeartbeatsResponse,
    PublicScreenerProgress,
    PublicScreenerWatchdogResponse,
    PublicScreeningAttempt,
    PublicScreeningDispute,
    PublicScreeningReviewEvidence,
    PublicScreeningReviewFinding,
    PublicScreeningReviewLocation,
    PublicSeasonExpiry,
    PublicSeasonRetest,
    PublicSubmissionFamily,
    PublicSubmissionFamilyMember,
    PublicSubmissionImageBuild,
    PublicSubmissionImageBuildSnapshot,
    PublicSubmissionPipeline,
    PublicSubmissionScores,
    PublicSubmissionsResponse,
    PublicSubmissionSummary,
    PublicSystemMetrics,
    PublicTokenEfficiency,
    PublicTokenUsage,
    PublicV9AuthoritativeToolGate,
    PublicV9BaseEvidence,
    PublicV9ModelUseGate,
    PublicV9ScoreGateEvidence,
    PublicValidationAttempt,
    PublicValidatorHeartbeat,
    PublicValidatorHeartbeatsResponse,
    PublicValidatorName,
    PublicValidatorNamesResponse,
    PublicValidatorRetry,
    PublicValidatorScore,
    PublicValidatorSlotPolicy,
    PublicValidatorWeightVector,
    PublicWeightsFold,
    public_validation_failure_code,
)
from ditto.api_models import bench_glossary as bench_glossary_data
from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.benchmark_capacity import BenchmarkCapacity
from ditto.api_models.benchmark_progress import BenchmarkProgressStage
from ditto.api_models.burn_settings import RANK_SHARES_PROTOCOL
from ditto.api_models.clean_board import CLEAN_BOARD_PROTOCOL
from ditto.api_models.confirmation_bundles import supports_confirmation
from ditto.api_models.confirmation_progress import ConfirmationProgress
from ditto.api_models.continual_retest_settings import (
    CROWN_DUEL_PROTOCOL,
    CROWN_DUEL_SEASONS,
    CROWN_GATE_PROTOCOL,
    DEFAULT_CHAMPION_STANDING_RANK,
    DEFAULT_MIN_DETHRONE_CONFIRMATIONS,
    ContinualRetestSettings,
)
from ditto.api_models.continual_retest_settings import (
    CROWN_INCUMBENT_PROTOCOL as _CROWN_INCUMBENT_PROTOCOL,
)
from ditto.api_models.continual_retest_settings import (
    PROVISIONAL_INCUMBENT_PROTOCOL as _PROVISIONAL_INCUMBENT_PROTOCOL,
)
from ditto.api_models.era_change import EraChangeReason
from ditto.api_models.model_use import ModelUseVerdict
from ditto.api_models.public import (
    BenchServiceability,
    FleetAvailability,
    FleetHealth,
    PublicAdmissionLane,
    PublicCrownChallenger,
    PublicCrownKing,
    PublicCrownRules,
    PublicDeferredReviewTrigger,
    PublicDuelingSeasonState,
    PublicReviewConclusion,
    PublicScoringWait,
    PublicScreeningInvariantAssessment,
    PublicScreeningReviewNote,
    ScorerLiveness,
    ValidatorAssignmentState,
    ValidatorRunHealth,
)
from ditto.api_models.screener import (
    ScreenerProgress,
    ScreenerRuntimeState,
    ScreenEvidenceItem,
    SourceReviewFinding,
)
from ditto.api_models.screener_policy_activation import (
    PublicV13ReviewClockRevision,
    PublicV13ReviewClockSchedule,
)
from ditto.api_models.screener_review_settings import ScreenerReviewSettings
from ditto.api_models.stack_health import ValidatorStackHealth
from ditto.api_models.system_health import (
    HostSpecs,
    SystemMetrics,
    host_specs_from_heartbeat_envelope,
)
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_models.validator import (
    LedgerEntry,
    V9BaseEvidence,
    V9ConfirmationReceipt,
    ValidatorRuntimeState,
)
from ditto.api_models.validator_capabilities import (
    ValidatorCapabilities,
    ValidatorStackIdentity,
)
from ditto.api_models.validator_slot_settings import ValidatorSlotSettings
from ditto.api_models.validator_updater import ValidatorUpdaterStatus
from ditto.api_server.artifact_audit import client_ip, request_detail
from ditto.api_server.ath_review_state import (
    DEFAULT_OPEN_REASON,
    derive_ath_review_lifecycle,
)
from ditto.api_server.bench import CURRENT_BENCH_VERSION, is_bench_version_retired
from ditto.api_server.benchmark_rollout import rolling_qualification_blockers
from ditto.api_server.clean_board import unpaid_fractions as clean_board_fractions
from ditto.api_server.continual_retest_settings import (
    aggregate_is_active,
    configured_crown_gate,
    crown_gate_for,
    crown_incumbent_is_active,
    statistical_band_cap_is_active,
    tie_weighting_is_active,
)
from ditto.api_server.datapipeline import DataPipelineError
from ditto.api_server.deferred_source_review import (
    DEFERRED_REVIEW_KIND,
    deep_review_attempt_id,
    public_deferred_review_triggers,
    public_review_conclusion,
    public_review_reason,
    verified_review_notes,
)
from ditto.api_server.dueling_breakdown import public_dueling_breakdown
from ditto.api_server.dueling_season_gate import (
    DuelingSeasonGate,
    dueling_season_gate,
    queue_season_gates,
    round_schedule,
)
from ditto.api_server.efficiency import (
    EfficiencyBoardView,
    ensure_current_efficiency_state,
    preview_efficiency_board,
    read_efficiency_board,
)
from ditto.api_server.emission_eligibility import (
    ResolvedEligibilityPolicy,
    classify,
    effective_policy,
    evaluate_ledger,
    records_from_pin_context,
)
from ditto.api_server.endpoints.scoring import (
    _BOUNDED_EFFICIENCY_FACTOR_PROTOCOL,
    _UNBOUNDED_EFFICIENCY_FACTOR_PROTOCOL,
    _confirmation_composites,
    _confirmation_seeds,
    _fleet_safe_efficiency_adjustments,
    _ledger_stderr,
)
from ditto.api_server.endpoints.screener import GeneratorDep
from ditto.api_server.endpoints.upload import _verify_signature
from ditto.api_server.endpoints.validator import SessionDep, StorageDep
from ditto.api_server.gate_evidence import (
    GATE_NOTE_DISPUTE_STATUSES,
    gate_note_ids_for,
    public_gate_evidence,
)
from ditto.api_server.generator_round_reservation import (
    round_reservation_active,
    validator_advertises_rounds,
)
from ditto.api_server.inference_concurrency_settings import settings_from_row
from ditto.api_server.koth import (
    KOTH_BAND_DECAY_MIN_BENCH_VERSION,
    KOTH_BAND_DECAY_RATE,
    KOTH_BAND_DECAY_START_COMPOSITE,
    KOTH_CEILING_HEADROOM_SHARE,
    KOTH_DETHRONE_Z,
    KOTH_MARGIN,
    KOTH_RANK_SHARES,
    KOTH_TAIL_SIZE,
    ChallengerStanding,
    CrownGate,
    KothEntry,
    bounded_efficiency_adjusted_quality,
    champion_defense,
    continual_composite,
    crown_standings,
    duel_seed_records,
    dueling_seed_records,
    emission_allocation,
    koth_entries_from_ledger,
    ledger_row_dueling_fields,
    project_koth,
    should_retain_incumbent_champion,
)
from ditto.api_server.ledger_pin import (
    classify_vector_against_pins,
    crown_family_root,
    pin_expected_shares,
    pin_generator_fraction,
    pin_provisional_incumbent,
    pin_row_champion_hotkey,
    served_crown_gate,
    served_rank_shares,
)
from ditto.api_server.miner_avatar import public_avatar_path
from ditto.api_server.model_use import model_use_factor, model_use_policy
from ditto.api_server.storage import ObjectDownloadFailedError, ObjectNotFoundError
from ditto.api_server.submission_status import (
    PUBLIC_ACTIVITY_STATUSES,
    closed_submission_statuses,
    era_change,
    public_agent_status,
)
from ditto.api_server.validator_memory_admission import host_memory_admission
from ditto.api_server.validator_slot_settings import (
    HostResourceSample,
    allowed_slot_count,
    reserved_round_slots,
    resolve_slot_settings,
    validator_issuance_paused,
)
from ditto.chain import ChainError
from ditto.chain.models import ChainWeightsSnapshot
from ditto.db.models import (
    BUILTIN_ORACLE_HOTKEY,
    Agent,
    AthReview,
    AthReviewAction,
    BenchmarkDataset,
    BenchmarkRollout,
    ConfirmationScore,
    EvaluationPayment,
    InferenceGrant,
    LedgerEpochSnapshot,
    Score,
    ScreenerCapacitySnapshot,
    ScreenerNode,
    ScreenerReviewSettingsRevision,
    ScreeningAttempt,
    ScreeningDispute,
    ScreeningQuarantine,
    ScreeningRetryOverride,
    ScreeningReviewDeadlineActivation,
    SubmissionImageBuild,
    ValidatorHeartbeat,
    ValidatorTicket,
)
from ditto.db.queries.agents import (
    get_public_activity_by_id,
    list_public_activity,  # noqa: F401 - legacy test seam for targeted deep links
    query_public_activity_page,
)
from ditto.db.queries.artifact_fetch_audit import (
    ENDPOINT_PUBLIC_ARTIFACT,
    record_artifact_fetch,
)
from ditto.db.queries.artifact_release import (
    SOURCE_RELEASE_STATUSES,
    ArtifactScoreQuorum,
    available_public_source_agent_ids,
    list_first_score_quorums,
)
from ditto.db.queries.artifact_release_settings import (
    ArtifactReleasePolicy,
    artifact_release_policy,
)
from ditto.db.queries.ath_review_queue_slo import (
    load_agent_ath_review_state,
    load_ath_review_queue_slo_snapshot,
)
from ditto.db.queries.audit import GENESIS_HASH, list_audit_entries
from ditto.db.queries.bench_switch import switch_closure_reasons
from ditto.db.queries.benchmark_admission import (
    admission_rollout_for_active_version,
    agent_is_admitted,
    previous_era_scored_agent_ids,
)
from ditto.db.queries.benchmark_rollout import (
    LEGACY_BENCH_VERSION,
    active_bench_version,
    open_rollout,
    protocol_serves_version,
    rollout_state,
    verified_scorer_for_version,
)
from ditto.db.queries.clean_board import load_clean_board_facts
from ditto.db.queries.confirmation_bundles import (
    ActiveConfirmationWork,
    list_active_confirmation_work,
)
from ditto.db.queries.confirmation_score_voids import (
    confirmation_key,
    voided_confirmation_keys,
)
from ditto.db.queries.confirmation_scores import (
    DEFAULT_WAVE_MEMBERSHIP,
    WaveMembership,
    confirmation_composites_by_seed,
    confirmation_depths,
    confirmation_history_by_agent,
    duel_history_by_agent,
)
from ditto.db.queries.desired_era_backlog import prev_generation_agent_ids
from ditto.db.queries.dueling_season_expiry import (
    SeasonCoverage,
    SeasonRetestState,
    expired_season_ledger_rows,
    season_coverage,
    season_retest_states,
)
from ditto.db.queries.emission_eligibility import (
    AgentReviewPosture,
    load_review_postures,
)
from ditto.db.queries.harness_memory import agent_harness_memory
from ditto.db.queries.heartbeats import (
    ActiveValidatorAssignment,
    ActiveValidatorWork,
    list_active_validator_assignments,
    list_active_validator_work,
    list_screener_heartbeats,
    list_validator_heartbeats,
    live_validator_fleet_supports_protocol,
    live_weight_setter_fleet_supports_protocol,
)
from ditto.db.queries.inference import USAGE_ACCOUNTING_VERSION
from ditto.db.queries.inference_concurrency_settings import (
    latest_inference_concurrency_settings_revision,
)
from ditto.db.queries.inference_observability import (
    LeaseInferenceActivity,
    LeaseSlotKey,
    load_live_lease_inference_activity,
)
from ditto.db.queries.king_reign import KingReveal, get_king_reveal
from ditto.db.queries.ledger_epochs import latest_pin, list_pins
from ditto.db.queries.miner_avatars import get_miner_avatar, list_miner_avatars
from ditto.db.queries.moderation_audit import published_signer_public_keys
from ditto.db.queries.orphaned_leases import OrphanedLease, list_orphaned_leases
from ditto.db.queries.queue_order import (
    QueueGate,
    QueuePreviewEntry,
    preview_queue_order,
)
from ditto.db.queries.queue_removal import removed_agent_ids
from ditto.db.queries.retirement import retired_agent_ids
from ditto.db.queries.retry_state import (
    AgentRetryState,
    classify_agent_retry_states,
    resolve_bench_version,
    work_available_validator_hotkeys,
)
from ditto.db.queries.score_ranking import (
    completed_wave_data,
    dedupe_owner_rows,
    efficiency_tiebreak_composites,
    official_composites,
    resolve_ranking_scores,
    retain_owner_member,
)
from ditto.db.queries.scores import (
    SCORING_QUORUM,
    LedgerFamilyMember,
    LedgerRow,
    SubmissionRow,
    V9ConfirmationPublicProjection,
    attested_emission_owner_roots,
    emission_owner,
    get_public_health,
    get_score_counts,
    get_submission_scores,
    list_eligible_ledger,
    list_memory_leader_timeline,
    list_provisional_ledger,
    list_public_agent_scores,
    list_public_submissions,
    list_scored_bench_versions,
    list_scores_for_bench_version,
    list_submission_family_members,
    quorum_composites,
    v9_confirmation_policy_mode,
    v9_confirmation_public_projections,
)
from ditto.db.queries.screener_capacity import (
    screener_fallback_active,
    screener_gcp_fallback_allowed,
)
from ditto.db.queries.screener_provider_settings import (
    resolve_screener_provider_settings,
)
from ditto.db.queries.screening import (
    LEASE_EXPIRED_REASON_CODE,
    PROVIDER_BACKOFF_REASON_CODES,
    get_running_screening_attempts,
    infra_retry_agent_admitted,
    list_screening_attempts,
)
from ditto.db.queries.screening_infra_retry import (
    INFRA_AUTO_RETRY_REASON_CODES,
    plan_infra_retries,
)
from ditto.db.queries.screening_retry import failed_screening_retry_authorized
from ditto.db.queries.screening_review_deadlines import POLICY_V13_DOCUMENT_DIGEST
from ditto.db.queries.source_emission_collector import (
    source_release_pipeline_paused_since,
)
from ditto.db.queries.source_review_queue_slo import (
    ORDINARY_REVIEW_ACTIONABLE_STATUSES,
    load_source_review_queue_slo_snapshot,
)
from ditto.db.queries.terminal_failure import terminal_failure_codes
from ditto.db.queries.tickets import (
    generator_round_free_ticket,
    get_score_continuation_floor,
    get_score_continuation_floor_row,
    get_score_priority_floors,
    score_priority_floor_rows_from_resolved_ledger,
)
from ditto.db.queries.transcript_mirror_settings import transcript_mirror_enabled
from ditto.db.queries.validator_run_health import (
    RUN_HEALTH_WINDOW,
    ValidatorRunHealthRow,
    load_validator_run_health,
)
from ditto.score_order import score_order_key
from ditto.screener_policy_state import (
    lease_screening_policy_floor,
)
from ditto_screening_protocol import reason_codes
from ditto_screening_protocol.bench_v9 import V9EvidenceBenchVersion
from ditto_screening_protocol.dueling import is_dueling_bench_version

logger = logging.getLogger(__name__)

# Recent harness memory runs published per agent on the pipeline (SN-500).
_PUBLIC_HARNESS_MEMORY_RUNS = 20

router = APIRouter(prefix="/public", tags=["public"])

# The ledger only moves when a sweep records a new best score, so a short shared
# cache is safe and shields the DB from dashboard/CDN traffic.
#
# stale-while-revalidate is what makes a reload feel instant: past max-age the
# client may paint the cached body immediately and refresh it in the background,
# instead of showing empty panels for a round trip. The window is deliberately
# short here, so a stale board is never more than a couple of minutes old.
_CACHE_CONTROL = "public, max-age=30, stale-while-revalidate=120"
_OPERATIONS_CACHE_CONTROL = "public, max-age=5, stale-while-revalidate=30"
# Rebuilding the activity page takes several hundred milliseconds in production.
# Without a stale window the first viewer after every expiry waited for it.
_ACTIVITY_CACHE_CONTROL = "public, max-age=10, stale-while-revalidate=30"
_SUBMISSION_BUILD_WINDOW = timedelta(hours=24)
_SUBMISSION_BUILD_LIMIT = 8
_TIMELINE_CACHE_CONTROL = "public, max-age=300, stale-while-revalidate=3600"
# v1 predates the memory subscore, so it has nothing to plot on this axis.
_TIMELINE_MIN_BENCH_VERSION = 2
# Keep discovery and the per-version ledger scan bounded to the chart's window.
_TIMELINE_MAX_RELEASES = 4
# A leaderboard pinned to a *settled* benchmark version is finished work: the
# rollout has moved past it, so nothing routine writes to it again. It is still
# not immutable (an ATH review or a score replacement can correct an old row),
# so this is a long freshness window rather than `immutable`: a reload reuses it
# with no request at all, and any correction lands within the hour.
_SETTLED_BENCH_CACHE_CONTROL = "public, max-age=3600, stale-while-revalidate=86400"
_ARTIFACT_DOWNLOAD_TTL_SECONDS = 5 * 60
# One Pylon metagraph read, behind the 15s cache below, so this fires at most
# once every 15s no matter how many viewers are polling. 1.0s was too tight for
# a normal Pylon round trip under load and was the direct cause of a recurring
# "registration unknown" flash across every leaderboard row.
_REGISTRATION_LOOKUP_TIMEOUT_SECONDS = 3.0
_REGISTRATION_CACHE_TTL_SECONDS = 15.0
_REGISTRATION_FAILURE_CACHE_TTL_SECONDS = 5.0
# How long a *successful* registration mapping may keep being served after
# refreshes start failing. Registration only decorates the durable ledger, so a
# few minutes of slightly-old UIDs is far better for a reader than flipping the
# whole board to "unknown"; past this the mapping stops being evidence of
# anything current and the board does report unknown.
_REGISTRATION_MAX_STALE_SECONDS = 600.0
# `get_weights` opens a fresh substrate websocket and fully exhausts two storage
# maps; in prod that measured 10-21s, not the low seconds the old 4s budget
# assumed. Nearly every read was therefore killed before it could finish. Because
# PublicCacheMiddleware only stores 200s, each resulting 503 also left nothing
# cached, so the very next poll ran another doomed read: a self-sustaining
# failure loop that 503'd ~25% of requests to this endpoint, each 503 blanking
# the dashboard's chain-observation panel for that tick. The budget now exceeds
# the real cost of the read instead of guaranteeing it gets cancelled.
_CHAIN_WEIGHTS_TIMEOUT_SECONDS = 30.0
# The revealed matrix only changes when validators reveal, which is epoch scale
# (~72 min), so this is still far finer-grained than the data moves. Deliberately
# longer than the 30s max-age this endpoint declares: the response cache absorbs
# the polling, and this absorbs the response cache's own expiries.
_CHAIN_WEIGHTS_CACHE_TTL_SECONDS = 60.0
# Backoff after a failed refresh, so an upstream outage cannot put us back in the
# read-fail-retry-immediately loop described above.
_CHAIN_WEIGHTS_FAILURE_BACKOFF_SECONDS = 30.0
# Ceiling on serving a cached matrix once refreshes fail. Past this the block it
# pins is too old to present even as explicitly stale, and the endpoint reverts
# to 503 rather than implying the chain state is roughly current.
_CHAIN_WEIGHTS_MAX_STALE_SECONDS = 1800.0
# Subtensor's target block time. Only ever used to turn a block *count* into an
# estimated duration for readers; nothing on the scoring or weight path derives
# timing from it.
_BLOCK_SECONDS = 12.0
_TRANSCRIPT_MAX_BYTES = 32 << 20
_TRANSCRIPT_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
# Historical reproduction must fail closed: only benchmark epochs whose exact
# generator release is known get a copyable command. Add a mapping deliberately
# when a future epoch pins its generator; never point an old score at ``latest``.


def _timeline_utc(value: datetime) -> datetime:
    """Normalize SQLite-naive and Postgres-aware rollout timestamps to UTC."""

    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


# The exact generator release each benchmark version's reproduction commands
# pin. v0.8.0 is the tag cut from dittobench-datagen's anti-gaming branch at
# the v3 release (see dittobench-api docs/v3-release.md for the merge order).
_DATAGEN_VERSION_BY_BENCH_VERSION = {
    2: "v0.7.0",
    3: "v0.8.0",
    4: "v0.9.0",
    5: "v0.10.0",
    6: "v0.11.1",
    7: "v0.12.0",
}
# New generator releases live inside this monorepo and cannot reuse the retired
# repository's module tags. Add an exact semantic monorepo tag or 40-character
# commit here when a future benchmark epoch is activated; the public command
# will clone that immutable source and run the nested module in place.
_DATAGEN_MONOREPO_REF_BY_BENCH_VERSION: dict[int, str] = {}
# Generator releases from v0.8.0 on require an explicit `-bench-version`: the
# flag defaults to 0 and the binary exits 2 ("-bench-version is required")
# without it. protocol.CurrentBenchVersion is deliberately NOT a generation
# default -- it is display/release metadata only, so canonical generation must
# always be told its version explicitly.
#
# v0.7.0 predates the flag entirely and generates bench 2 unconditionally, so
# passing `-bench-version` to it fails with "flag provided but not defined".
# Bench 2 therefore keeps the flagless form.
_BENCH_VERSIONS_WITHOUT_VERSION_FLAG = frozenset({2})
_DATAGEN_RUN_SIZES = frozenset({"small", "medium", "full"})
_VALIDATOR_ONLINE_WINDOW = timedelta(minutes=5)
_VALIDATOR_STALE_WINDOW = timedelta(minutes=15)
_CONTINUAL_MEAN_PROTOCOL = 14
_TIE_WEIGHTING_PROTOCOL = 20
# Protocol 24 caps the KOTH dethrone band at a share of the score a challenger
# can still gain, so a saturated benchmark cannot freeze the crown.
_DETHRONE_BAND_CLAMP_PROTOCOL = 24
_STATISTICAL_BAND_CAP_PROTOCOL = 29
# Validators fold the served operator payout curve from this protocol on.
_RANK_SHARES_PROTOCOL = RANK_SHARES_PROTOCOL
# Grace after a lease is issued before the validator is expected to report (in a
# heartbeat) that it has picked the agent up. Within this window an assigned-but-
# not-yet-reported validator reads as "assigning" rather than a mismatch, so the
# fleet view does not flap red during normal job hand-offs. A couple of heartbeat
# cycles is plenty; the lease is created when the validator itself claims work.
_ASSIGNMENT_HANDOFF_GRACE = timedelta(seconds=60)
# Pre-run stages that should complete in a couple of minutes (pull + start the
# screener-built image, generate the dataset). Sitting in one of them past the
# threshold means the run is wedged rather than progressing; running_benchmark is
# excluded because it can legitimately run to the validator's 75-minute cap.
_BENCHMARK_STALL_EARLY_STAGES: frozenset[BenchmarkProgressStage] = frozenset(
    {"preparing", "building_harness", "generating_dataset", "starting_harness"}
)
_BENCHMARK_STALL_AFTER = timedelta(minutes=15)
# Elapsed-time allowance a single completed check buys a ``running_benchmark``
# run before it reads as stalled. Deliberately an order of magnitude above the
# real per-check cost (v7 runs near 4s/check) so that only a genuinely frozen
# count trips it, never a slow-but-moving one. With the 15-minute startup grace
# a full 281-check v7 run may take ~4.8 hours before it is called stalled, well
# past the validator's own 75-minute cap — the signal is a floor on wedged runs,
# not a competing timeout.
_BENCHMARK_STALL_PER_CHECK = timedelta(seconds=60)
_PUBLIC_ACTIVITY_STATUSES = PUBLIC_ACTIVITY_STATUSES


def _error_detail(error: BaseException) -> str:
    """Render an exception so a message-less type still logs something usable.

    ``asyncio.wait_for`` / ``asyncio.timeout`` raise a bare ``TimeoutError()``
    with no args, so the obvious ``logger.warning("...: %s", error)`` renders the
    empty string. That is how the two upstream-read warnings below ended up
    firing thousands of times a day while saying nothing at all about why. Lead
    with the class name so a timeout is always distinguishable from a chain
    error, even when the exception itself carries no text.
    """
    text = str(error).strip()
    return f"{type(error).__name__}: {text}" if text else type(error).__name__


@dataclass(frozen=True)
class _RegistrationSnapshot:
    """A registration mapping plus the provenance needed to age it out.

    ``read_at`` is when the underlying chain read actually succeeded (not when
    this snapshot object was built), so a mapping re-armed after a failed refresh
    keeps reporting its true age. ``stale`` says the last refresh failed and this
    is a previous good read being served on.
    """

    expires_at: float
    uids_by_hotkey: dict[str, int] | None
    read_at: float
    stale: bool = False


@dataclass(frozen=True)
class _ChainWeightsSnapshot:
    """The last successfully read weight matrix, with its read time."""

    payload: PublicChainWeightsResponse
    read_at: float


def _chain_weights_lock(request: Request) -> asyncio.Lock:
    """Return the process-wide single-flight lock for the weight-matrix read.

    Created lazily on first use like the snapshot itself. The event loop is
    single-threaded, so there is no race between the check and the assignment.
    """
    lock = getattr(request.app.state, "public_chain_weights_lock", None)
    if not isinstance(lock, asyncio.Lock):
        lock = asyncio.Lock()
        request.app.state.public_chain_weights_lock = lock
    return lock


def _cached_chain_weights(request: Request) -> _ChainWeightsSnapshot | None:
    """Return the cached weight matrix, ignoring anything of an unexpected shape."""
    cached = getattr(request.app.state, "public_chain_weights", None)
    return cached if isinstance(cached, _ChainWeightsSnapshot) else None


def _chain_weights_payload(
    request: Request, snapshot: _ChainWeightsSnapshot
) -> PublicChainWeightsResponse:
    """Stamp the cached matrix with its age and whether refreshes are failing.

    ``stale`` means the most recent *attempt* to re-read the chain failed, which
    is the thing a reader actually needs to know. It is not merely "older than
    the TTL": a matrix a few seconds past its refresh window is being refreshed
    right now and is not worth flagging.
    """
    failed_at = getattr(request.app.state, "public_chain_weights_failed_at", None)
    return snapshot.payload.model_copy(
        update={
            "stale": isinstance(failed_at, float) and failed_at > snapshot.read_at,
            "age_seconds": round(max(0.0, time.monotonic() - snapshot.read_at), 1),
        }
    )


def _schedule_chain_weights_refresh(request: Request) -> None:
    """Kick off a background refresh, at most one at a time.

    Serve-while-revalidate. The cached matrix goes out on *this* request while
    the slow chain read happens off the request path. Refreshing inline instead
    would make whichever poller happened to arrive at TTL expiry wait out a
    multi-second read — and because PublicCacheMiddleware single-flights misses,
    every client that arrived during that window would wait with it.
    """
    lock = _chain_weights_lock(request)
    failed_at = getattr(request.app.state, "public_chain_weights_failed_at", None)
    recently_failed = (
        isinstance(failed_at, float)
        and time.monotonic() - failed_at < _CHAIN_WEIGHTS_FAILURE_BACKOFF_SECONDS
    )
    if lock.locked() or recently_failed:
        return

    async def _refresh() -> None:
        async with lock:
            await _refresh_chain_weights(request)

    task = asyncio.create_task(_refresh())
    # asyncio only holds a weak reference to a running task, so an unreferenced
    # one can be garbage-collected mid-read. Keep it alive until it completes.
    tasks = getattr(request.app.state, "public_chain_weights_tasks", None)
    if not isinstance(tasks, set):
        tasks = set()
        request.app.state.public_chain_weights_tasks = tasks
    tasks.add(task)
    task.add_done_callback(tasks.discard)


def _public_epoch(snapshot: ChainWeightsSnapshot) -> PublicChainEpoch | None:
    """Project a chain snapshot's tempo position onto the wire, or ``None``.

    ``next_epoch_at`` is resolved to an absolute instant here rather than left
    as a block count, because this response is cached and re-served: a duration
    computed at read time would be silently spent by the time a later reader
    got it, whereas an absolute target stays correct however long the snapshot
    is held. It is anchored on the snapshot block's own on-chain timestamp when
    that read succeeded, so the target does not move with the API server's
    clock; only if that read failed does it fall back to server time.
    """
    epoch = snapshot.epoch
    if epoch is None:
        return None
    anchor = (
        datetime.fromtimestamp(snapshot.block_timestamp, UTC)
        if snapshot.block_timestamp is not None
        else datetime.now(UTC)
    )
    return PublicChainEpoch(
        tempo_blocks=epoch.tempo,
        block_seconds=_BLOCK_SECONDS,
        epoch_seconds=epoch.tempo * _BLOCK_SECONDS,
        last_epoch_block=epoch.last_step_block,
        next_epoch_block=epoch.next_epoch_block,
        blocks_since_last_epoch=epoch.blocks_since_last_step,
        blocks_until_next_epoch=epoch.blocks_until_next_epoch,
        next_epoch_at=anchor
        + timedelta(seconds=epoch.blocks_until_next_epoch * _BLOCK_SECONDS),
        commit_reveal_enabled=epoch.commit_reveal_enabled,
        reveal_period_epochs=epoch.reveal_period_epochs,
        weights_rate_limit_blocks=epoch.weights_rate_limit,
    )


def _public_weights_fold(row: ValidatorHeartbeat) -> PublicWeightsFold | None:
    """The closed fold report off one heartbeat row, or ``None`` if absent/invalid."""
    if row.protocol_version < 27 or not isinstance(row.weights_fold, dict):
        return None
    try:
        return PublicWeightsFold.model_validate(row.weights_fold)
    except ValidationError:
        return None


async def _pin_decorations(
    request: Request,
    *,
    max_epoch_index: int | None = None,
) -> tuple[list[LedgerEpochSnapshot], dict[str, PublicWeightsFold]]:
    """The two newest pins and every validator's reported fold, fail-soft.

    Decoration on the matrix: a database problem here degrades the agreement
    column to ``unknown`` and the fold to null rather than taking the matrix
    down with it.
    """
    session_maker = getattr(request.app.state, "session_maker", None)
    config = getattr(request.app.state, "config", None)
    if session_maker is None or config is None:
        return [], {}
    try:
        async with session_maker() as session:
            pins = list(
                await list_pins(
                    session,
                    netuid=config.chain.netuid,
                    limit=2,
                    max_epoch_index=max_epoch_index,
                )
            )
            rows = (await session.scalars(select(ValidatorHeartbeat))).all()
    except SQLAlchemyError:
        logger.warning("pin agreement decoration unavailable", exc_info=True)
        return [], {}
    folds = {}
    for row in rows:
        fold = _public_weights_fold(row)
        if fold is not None:
            folds[row.validator_hotkey] = fold
    return pins, folds


def _decorate_vectors_with_pins(
    vectors: list[PublicValidatorWeightVector],
    *,
    pins: list[LedgerEpochSnapshot],
    folds: dict[str, PublicWeightsFold],
    burn_hotkey: str | None,
    registered_hotkeys: Collection[str] | None = None,
    ignore_invalid_pins: bool = False,
) -> tuple[list[PublicValidatorWeightVector], PublicPinAgreement | None]:
    current = pins[0] if pins else None
    previous = pins[1] if len(pins) > 1 else None

    def expected(
        pin: LedgerEpochSnapshot | None,
    ) -> tuple[dict[str, float] | None, bool]:
        if pin is None:
            return None, False
        try:
            return (
                pin_expected_shares(
                    pin,
                    registered_hotkeys=registered_hotkeys,
                    burn_hotkey=burn_hotkey,
                ),
                False,
            )
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            if not ignore_invalid_pins:
                raise
            logger.warning(
                "validator pin provenance unavailable kind=invalid_stored_pin epoch=%d",
                pin.epoch_index,
            )
            return None, True

    def generator_fraction(pin: LedgerEpochSnapshot | None) -> float:
        context = getattr(pin, "context", None) if pin is not None else None
        served = context.get("served") if isinstance(context, dict) else None
        return pin_generator_fraction(served) if isinstance(served, dict) else 0.0

    expected_current, invalid_current = expected(current)
    expected_previous, invalid_previous = expected(previous)
    decorated: list[PublicValidatorWeightVector] = []
    matching = 0
    for vector in vectors:
        verdict = classify_vector_against_pins(
            {weight.hotkey: weight.value for weight in vector.weights},
            expected_current=expected_current,
            expected_previous=expected_previous,
            burn_hotkey=burn_hotkey,
            generator_current=generator_fraction(current),
            generator_previous=generator_fraction(previous),
        )
        if invalid_current or invalid_previous and verdict != "current":
            # A valid current match is independently meaningful. A failed
            # previous comparison cannot establish divergence from both pins.
            verdict = "unknown"
        matching += verdict == "current"
        decorated.append(
            vector.model_copy(
                update={
                    "fold": folds.get(vector.validator_hotkey),
                    "matches_pin": verdict,
                }
            )
        )
    agreement = (
        PublicPinAgreement(
            epoch_index=current.epoch_index,
            previous_epoch_index=previous.epoch_index if previous else None,
            matching=matching,
            total=len(decorated),
        )
        if current is not None and not invalid_current
        else None
    )
    return decorated, agreement


async def _refresh_chain_weights(request: Request) -> _ChainWeightsSnapshot | None:
    """Read the matrix from chain and cache it, or return ``None`` on failure.

    Callers must hold :func:`_chain_weights_lock`; this is the only place that
    opens a substrate connection for this endpoint.
    """
    chain = getattr(request.app.state, "chain", None)
    config = getattr(request.app.state, "config", None)
    get_weights = getattr(chain, "get_weights", None)
    if chain is None or config is None or not callable(get_weights):
        return None
    try:
        snapshot = await asyncio.wait_for(
            get_weights(config.chain.netuid), timeout=_CHAIN_WEIGHTS_TIMEOUT_SECONDS
        )
    except (ChainError, TimeoutError) as error:
        request.app.state.public_chain_weights_failed_at = time.monotonic()
        logger.warning(
            "public chain weights refresh failed after %.1fs: %s",
            _CHAIN_WEIGHTS_TIMEOUT_SECONDS,
            _error_detail(error),
        )
        return None
    pins, folds = await _pin_decorations(request)
    vectors, agreement = _decorate_vectors_with_pins(
        [
            PublicValidatorWeightVector(
                validator_uid=vector.validator_uid,
                validator_hotkey=vector.validator_hotkey,
                weights=[
                    PublicChainWeight(
                        uid=weight.uid, hotkey=weight.hotkey, value=weight.value
                    )
                    for weight in vector.weights
                ],
            )
            for vector in snapshot.vectors
        ],
        pins=pins,
        folds=folds,
        burn_hotkey=snapshot.owner_hotkey,
        registered_hotkeys=snapshot.registered_hotkeys,
    )
    refreshed = _ChainWeightsSnapshot(
        payload=PublicChainWeightsResponse(
            generated_at=datetime.now(UTC),
            epoch=_public_epoch(snapshot),
            netuid=snapshot.netuid,
            block=snapshot.block,
            block_hash=snapshot.block_hash,
            owner_hotkey=snapshot.owner_hotkey,
            vectors=vectors,
            pin_agreement=agreement,
        ),
        read_at=time.monotonic(),
    )
    request.app.state.public_chain_weights = refreshed
    return refreshed


@router.get("/weights", response_model=PublicChainWeightsResponse)
async def chain_weights(
    request: Request, response: Response
) -> PublicChainWeightsResponse:
    """Return the latest publicly revealed SN118 validator weight matrix.

    This reads Subtensor storage directly. With commit-reveal enabled the matrix
    is necessarily the last revealed state and may lag encrypted commitments;
    it is evidence of what is public on chain, not a substitute for Yuma's
    stake-weighted emissions calculation.

    The read is cached and refreshed in the background rather than run per
    request. It used to be inline with a budget (4s) well below what the read
    actually costs (10-21s), so it was usually cancelled; since the response
    cache in front of this endpoint stores only 200s, each resulting 503 left
    nothing cached and the next poll immediately retried the same doomed read.
    ~25% of requests 503'd, and every one of them blanked the dashboard's
    chain-observation panel for a tick — the reported "flickering".

    Now a served response never waits on chain: a cached matrix goes out
    immediately and any refresh happens off the request path. A failed refresh
    keeps serving the last known good matrix marked ``stale`` instead of
    returning nothing. A 503 is reserved for having genuinely never read the
    matrix, or having last read it so long ago that presenting it would
    misrepresent current chain state.
    """
    response.headers["Cache-Control"] = _CACHE_CONTROL
    cached = _cached_chain_weights(request)
    if cached is not None:
        age = time.monotonic() - cached.read_at
        if age >= _CHAIN_WEIGHTS_CACHE_TTL_SECONDS:
            _schedule_chain_weights_refresh(request)
        if age <= _CHAIN_WEIGHTS_MAX_STALE_SECONDS:
            return _chain_weights_payload(request, cached)

    # No usable cache, so this request does have to wait for a real read. Only
    # reachable on a cold process or after a very long outage.
    lock = _chain_weights_lock(request)
    async with lock:
        latest = _cached_chain_weights(request)
        if latest is not None and latest is not cached:
            # Refreshed by whoever held the lock ahead of us.
            return _chain_weights_payload(request, latest)
        failed_at = getattr(request.app.state, "public_chain_weights_failed_at", None)
        recently_failed = (
            isinstance(failed_at, float)
            and time.monotonic() - failed_at < _CHAIN_WEIGHTS_FAILURE_BACKOFF_SECONDS
        )
        refreshed = None if recently_failed else await _refresh_chain_weights(request)

    if refreshed is not None:
        return _chain_weights_payload(request, refreshed)
    raise HTTPException(status_code=503, detail="chain weights unavailable")


def screening_dispute_signing_message(agent_id: UUID, message: str) -> bytes:
    """Return the stable payload a miner signs to authorize one dispute."""

    digest = hashlib.sha256(message.encode()).hexdigest()
    return f"ditto-dispute-v1:{agent_id}:{digest}".encode()


def _public_dispute(dispute: ScreeningDispute) -> PublicScreeningDispute:
    return PublicScreeningDispute(
        kind=dispute.kind,  # type: ignore[arg-type]
        status=dispute.status,  # type: ignore[arg-type]
        submitted_at=dispute.created_at,
        resolved_at=dispute.resolved_at,
        resolution=dispute.resolution,  # type: ignore[arg-type]
    )


def _public_terminal_screening_review(
    quarantine: ScreeningQuarantine | None,
    *,
    artifact_sha256: str,
    attempt: ScreeningAttempt,
) -> tuple[
    list[PublicScreeningReviewEvidence],
    PublicScreeningReviewFinding | None,
    list[PublicScreeningReviewNote],
]:
    """Project only verified review data from a terminal cheating rejection.

    Active quarantines and released reviews retain their private source
    layout. The public projection strips evidence digests and the artifact digest,
    and never contains source snippets, prompts, transcripts, or challenge values.
    Deferred adjudicated rejections historically store a rescreen resolution;
    the exact rejected attempt and reason code establish that terminal decision.
    """
    if (
        quarantine is None
        or quarantine.agent_id != attempt.agent_id
        or quarantine.attempt_id != attempt.attempt_id
        or quarantine.policy_version != attempt.policy_version
        or quarantine.status != "resolved"
        or not (
            quarantine.resolution == "reject"
            or (
                quarantine.resolution == "rescreen"
                and attempt.status == "rejected"
                and attempt.reason_code == "adjudicated-source-review-reject"
                and quarantine.reason_code == attempt.reason_code
            )
        )
    ):
        return [], None, []

    # These bounded reviewer-authored summaries are public-safe by protocol.
    # They are working observations, not additional final rejection findings.
    notes: list[PublicScreeningReviewNote] = []
    parsed_notes = verified_review_notes(
        quarantine.review_notes, quarantine.review_notes_digest
    )
    if parsed_notes is not None:
        try:
            notes = [
                PublicScreeningReviewNote.model_validate(note.model_dump())
                for note in parsed_notes
            ]
        except ValueError:
            notes = []

    evidence: list[PublicScreeningReviewEvidence] = []
    if isinstance(quarantine.evidence, list):
        try:
            parsed = [
                ScreenEvidenceItem.model_validate(item)
                for item in quarantine.evidence[:16]
            ]
        except ValueError:
            parsed = []
        evidence = [
            PublicScreeningReviewEvidence(
                module=item.module_id,
                code=item.code,
                summary=item.summary,
            )
            for item in parsed
        ]

    if not isinstance(quarantine.finding, dict):
        return evidence, None, notes
    try:
        finding = SourceReviewFinding.model_validate(quarantine.finding)
    except ValueError:
        return evidence, None, notes
    if (
        quarantine.finding_digest is None
        or finding.canonical_digest() != quarantine.finding_digest
        or finding.artifact_sha256 != artifact_sha256
    ):
        return evidence, None, notes
    return (
        evidence,
        PublicScreeningReviewFinding(
            reviewer_revision=finding.prompt_revision,
            risk_level=finding.risk_level,
            confidence=finding.confidence,
            categories=sorted(set(finding.categories)),
            locations=[
                PublicScreeningReviewLocation(
                    path=item.path,
                    line=item.line,
                    category=item.category,
                )
                for item in finding.evidence
            ],
            summary=finding.summary,
            invariant_assessment=(
                PublicScreeningInvariantAssessment.model_validate(
                    finding.invariant_assessment.model_dump()
                )
                if finding.invariant_assessment is not None
                else None
            ),
        ),
        notes,
    )


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def _public_artifact_release(
    *,
    status: AgentStatus,
    score_quorum: ArtifactScoreQuorum | None,
    policy: ArtifactReleasePolicy,
    king_reveal: KingReveal | None,
    now: datetime,
    pipeline_paused_since: datetime | None = None,
) -> PublicArtifactRelease:
    """Project source visibility without mutating a public GET request.

    Source release requires a crown and verified completed winner emissions for
    this exact submission. The embargo starts at ``emission_confirmed_at``;
    revealed weights alone never establish earnings or an unlock time.

    Subnet policy short-circuits all of that. It is checked first, ahead of
    even the rejected branch, because it is the one input whose answer
    does not depend on the submission: under ``never`` every submission is
    withheld identically, and checking it first means a future branch added
    above the ladder cannot accidentally publish one.

    ``pipeline_paused_since`` is when the stalled emission collector last
    advanced (None while it is current). It marks only a crowned submission
    still awaiting confirmed winner emissions, the one stage the collector
    gates, so that row reads as a paused pipeline rather than a broken promise
    (#2704). It never changes the status or the unlock time.
    """
    if not policy.releases_publicly:
        return PublicArtifactRelease(status="withheld", disclosure="never")

    if status == AgentStatus.REJECTED:
        return PublicArtifactRelease(status="unavailable")

    finalized_at = score_quorum.finalized_at if score_quorum is not None else None
    first_crowned_at = king_reveal.first_crowned_at if king_reveal is not None else None
    weight_confirmed_at = (
        king_reveal.weight_confirmed_at if king_reveal is not None else None
    )
    emission_confirmed_at = (
        king_reveal.emission_confirmed_at if king_reveal is not None else None
    )
    available_at = (
        emission_confirmed_at + timedelta(hours=policy.embargo_hours)
        if emission_confirmed_at is not None
        else None
    )
    release_status: Literal[
        "awaiting_quorum", "under_review", "embargoed", "available", "unavailable"
    ]
    if status in (AgentStatus.ATH_PENDING_REVIEW, AgentStatus.QUARANTINED):
        release_status = "under_review"
    elif score_quorum is None:
        # A banned submission never reaches a quorum; do not imply it is waiting.
        release_status = (
            "unavailable" if status == AgentStatus.BANNED else "awaiting_quorum"
        )
    elif status not in SOURCE_RELEASE_STATUSES:
        release_status = "unavailable"
    elif king_reveal is None:
        # Never held the crown: the source stays private (king-only release).
        release_status = "unavailable"
    elif available_at is None:
        # A crown or revealed weights alone do not establish completed earnings.
        release_status = "embargoed"
    else:
        release_status = "available" if now >= available_at else "embargoed"

    paused = (
        pipeline_paused_since is not None
        and release_status == "embargoed"
        and emission_confirmed_at is None
    )
    return PublicArtifactRelease(
        status=release_status,
        pipeline_paused=paused,
        pipeline_paused_since=pipeline_paused_since if paused else None,
        bench_version=(
            score_quorum.bench_version if score_quorum is not None else None
        ),
        score_quorum=SCORING_QUORUM,
        embargo_hours=policy.embargo_hours,
        finalized_at=finalized_at,
        crowned_at=first_crowned_at,
        weight_confirmed_at=weight_confirmed_at,
        emission_confirmed_at=emission_confirmed_at,
        available_at=(
            available_at if release_status in ("embargoed", "available") else None
        ),
        download_available=release_status == "available",
    )


async def _artifact_release_snapshot(
    session: AsyncSession,
    *,
    statuses: dict[UUID, AgentStatus],
    now: datetime,
    policy: ArtifactReleasePolicy | None = None,
    netuid: int | None = None,
) -> dict[UUID, PublicArtifactRelease]:
    """Batch-load release metadata for a public response.

    Takes ``agent_id -> status`` rather than ORM rows so hot public endpoints
    can keep their narrow column selects instead of hydrating full ``Agent``
    entities (which carry embeddings and fingerprint sketches). With
    ``netuid`` it also reads, at most once, whether the emission collector has
    stalled (``pipeline_paused``).
    """
    score_quorums = await list_first_score_quorums(
        session,
        agent_ids=list(statuses),
        quorum=SCORING_QUORUM,
    )
    king_reveals = await get_king_reveal(session, agent_ids=list(statuses))
    # One policy read for the whole batch: the setting is subnet-wide, so there
    # is nothing per-agent to look up and no per-agent column to join.
    effective_policy = policy or await artifact_release_policy(session)

    def project(
        agent_id: UUID, paused_since: datetime | None = None
    ) -> PublicArtifactRelease:
        return _public_artifact_release(
            status=statuses[agent_id],
            score_quorum=score_quorums.get(agent_id),
            policy=effective_policy,
            king_reveal=king_reveals.get(agent_id),
            now=now,
            pipeline_paused_since=paused_since,
        )

    releases = {agent_id: project(agent_id) for agent_id in statuses}
    # Only a crowned row still awaiting winner emissions can read as paused, so
    # the cursor is read only when one is in the batch. Under a `never` policy
    # every row is withheld and none qualifies, which keeps hot public reads
    # at their usual statement count.
    awaiting = [
        agent_id
        for agent_id, release in releases.items()
        if release.status == "embargoed" and release.emission_confirmed_at is None
    ]
    if netuid is not None and awaiting:
        paused_since = await source_release_pipeline_paused_since(
            session, netuid=netuid, now=now
        )
        if paused_since is not None:
            for agent_id in awaiting:
                releases[agent_id] = project(agent_id, paused_since)
    return releases


def _public_system_metrics(raw: dict | None) -> PublicSystemMetrics | None:
    """Validate stored telemetry again and expose only the fixed public allowlist."""
    if not isinstance(raw, dict):
        return None
    try:
        metrics = SystemMetrics.model_validate(raw)
    except Exception:  # noqa: BLE001 - malformed historical rows stay private
        return None
    return PublicSystemMetrics(
        cpu_percent=metrics.cpu_percent,
        memory_percent=metrics.memory_percent,
        disk_percent=metrics.disk_percent,
        docker_status=metrics.docker.status,
        running_containers=metrics.docker.running_containers,
        unhealthy_containers=metrics.docker.unhealthy_containers,
    )


def _screener_system_metrics(raw: dict | None) -> PublicSystemMetrics | None:
    """Read legacy raw metrics or the private v2 telemetry envelope."""
    if isinstance(raw, dict) and "screening_progress" in raw:
        nested = raw.get("system_metrics")
        return _public_system_metrics(nested if isinstance(nested, dict) else None)
    return _public_system_metrics(raw)


def _public_host_specs(raw: dict | None) -> PublicHostSpecs | None:
    """Expose the announced hardware allowlist from a stored v6 envelope."""
    return _public_specs(host_specs_from_heartbeat_envelope(raw))


def _public_validator_host_specs(row: ValidatorHeartbeat) -> PublicHostSpecs | None:
    """Expose a validator's stored v32 hardware, revalidated, or nothing."""
    if row.protocol_version < 32 or not isinstance(row.host_specs, dict):
        return None
    try:
        specs = HostSpecs.model_validate(row.host_specs)
    except ValidationError:
        return None
    return _public_specs(specs)


def _public_specs(specs: HostSpecs | None) -> PublicHostSpecs | None:
    if specs is None:
        return None
    return PublicHostSpecs(
        cpu_count=specs.cpu_count,
        cpu_physical_cores=specs.cpu_physical_cores,
        memory_total_mib=specs.memory_total_mib,
        disk_total_gib=specs.disk_total_gib,
        architecture=specs.architecture,
    )


def _stored_screener_progress(raw: dict | None) -> ScreenerProgress | None:
    """Revalidate only the signed progress pair from a v2 storage envelope."""
    if not isinstance(raw, dict):
        return None
    value = raw.get("screening_progress")
    if not isinstance(value, dict):
        return None
    try:
        return ScreenerProgress.model_validate(value)
    except Exception:  # noqa: BLE001 - malformed historical rows stay private
        return None


def _benchmark_stalled(
    stage: BenchmarkProgressStage | None,
    started_at: datetime,
    now: datetime,
    *,
    completed: int | None = None,
    inference_activity_at: datetime | None = None,
) -> bool:
    """Flag a run that has taken far longer than its own reported progress allows.

    Two independent shapes of "wedged", both derived from data the heartbeat
    already carries — this asks nothing new of the validator.

    **Early stages.** Pulling and starting the screener-built image plus
    generating the dataset take a couple of minutes, so a quarter hour still in
    one of them means the run is wedged (e.g. the sandbox executor cannot start
    the container).

    **``running_benchmark``.** Previously excluded outright, on the reasoning
    that the stage can legitimately run to the validator's 75-minute cap. That
    left the longest stage of the run — the one where a wedge is most likely and
    most expensive — with no stall signal at all: a benchmark frozen at 3/281
    read exactly like one steadily working through 281 checks. It is now judged
    against its *own* reported count rather than against wall-clock alone: each
    completed check buys ``_BENCHMARK_STALL_PER_CHECK`` of elapsed time on top of
    a fixed startup grace. A healthy run earns headroom far faster than it spends
    it (v7 sits near 4s/check against a 60s allowance), so a genuinely
    progressing benchmark is never mislabelled; a frozen one crosses the line and
    stays crossed.

    This is deliberately *not* the same question as "is the validator still
    reporting". A stalled run has a fresh heartbeat and a frozen count; a stalled
    *stream* has a stale ``seen_at`` and is surfaced as ``online``/
    ``heartbeat_stale`` by :func:`_fleet_classification`. Conflating the two is
    what makes an operator distrust the whole view, so they stay separate
    signals.

    **Inference activity.** ``inference_activity_at`` is when the lease's own
    hosted-inference grant last served a request. A harness calling the relay
    is executing cases, whatever stage its heartbeat last signed, so a request
    inside the startup grace window clears either rule above. Without it a
    generator-round run from a validator that never forwarded scorer progress
    sat at ``preparing`` for its whole panel run and read as stalled after 15
    minutes, while it was answering cases. A grant that goes quiet for the same
    window lets the clock rules decide again, so a genuine wedge still trips.
    """
    if (
        inference_activity_at is not None
        and now - inference_activity_at < _BENCHMARK_STALL_AFTER
    ):
        return False
    if stage in _BENCHMARK_STALL_EARLY_STAGES:
        return now - started_at >= _BENCHMARK_STALL_AFTER
    if stage != "running_benchmark" or completed is None:
        # No reported count is not evidence of a wedged run. An older protocol, or
        # a poll that degraded to unknown counts, leaves us with nothing to judge
        # the clock against, and a stall badge invented from missing telemetry is
        # exactly the false positive that teaches an operator to ignore it.
        return False
    earned = _BENCHMARK_STALL_AFTER + _BENCHMARK_STALL_PER_CHECK * max(completed, 0)
    return now - started_at >= earned


def _ticket_purpose(ticket: object) -> TicketPurpose:
    raw = getattr(ticket, "purpose", None)
    if raw is None:
        return TicketPurpose.LEGACY_UNCLASSIFIED
    try:
        return TicketPurpose(str(raw))
    except ValueError:
        return TicketPurpose.LEGACY_UNCLASSIFIED


def _public_claimed_slots(raw: object) -> list[PublicClaimedSlot]:
    if not isinstance(raw, list):
        return []
    claimed: list[PublicClaimedSlot] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        slot_id = entry.get("slot_id")
        agent_id = entry.get("agent_id")
        if not isinstance(slot_id, str) or agent_id is None:
            continue
        try:
            claimed.append(
                PublicClaimedSlot(slot_id=slot_id, agent_id=UUID(str(agent_id)))
            )
        except (TypeError, ValueError):
            continue
    return claimed


def _public_benchmark_progress(
    work: ActiveValidatorWork,
    now: datetime,
    *,
    owner_root: str | None = None,
    handle_claims: dict[str, Any] | None = None,
    strike: bool = True,
    inference_activity_at: datetime | None = None,
) -> PublicBenchmarkProgress:
    """Project private signed counts onto the fixed public allowlist.

    ``inference_activity_at`` feeds only the ``stalled`` judgement; the time
    itself is never published. It defaults to the activity the work item
    carries from :func:`list_active_validator_work`.
    """
    if inference_activity_at is None:
        inference_activity_at = work.inference_activity_at
    progress = work.progress
    started_at = cast(datetime, _aware(work.ticket.issued_at))
    agent_name = (
        _public_named(work.agent.name, owner_root, handle_claims or {}, strike=strike)[
            0
        ]
        if handle_claims is not None
        else work.agent.name
    )
    if progress is None:
        return PublicBenchmarkProgress(
            agent_id=work.agent.agent_id,
            slot_id=work.ticket.slot_id,
            agent_name=agent_name,
            bench_version=work.ticket.bench_version,
            started_at=started_at,
            purpose=_ticket_purpose(work.ticket),
        )
    percent: int | None = None
    completed_checks: int | None = None
    total_checks: int | None = None
    if progress.completed is not None and progress.total is not None:
        total_checks = progress.total
        completed_checks = (
            progress.total
            if progress.stage in {"finalizing", "submitting_result"}
            else progress.completed
        )
        # ``percent`` used to be quantized to the nearest 5%, to avoid "exposing
        # high-resolution timing". It never achieved that: ``completed_checks``
        # and ``total_checks`` sit beside it on this same model, both exact, and
        # any observer can divide one by the other. The quantizer only degraded
        # the progress bar — on a 281-check v7 run one bucket is ~14 checks, so a
        # smoothly advancing benchmark rendered as a bar that jumped every
        # ~55 seconds and otherwise looked frozen. Deriving it from the exact
        # counts discloses nothing they do not already disclose.
        #
        # The 100% ceiling is kept, and it is a UX rule rather than a privacy
        # one: a run is not "done" while it is still finalizing and signing, so
        # the bar must not sit at 100% with work outstanding. Only the terminal
        # stages are allowed to report it.
        exact = progress.completed * 100 // progress.total
        percent = (
            exact
            if progress.stage in {"finalizing", "submitting_result"}
            else min(99, exact)
        )
    return PublicBenchmarkProgress(
        agent_id=work.agent.agent_id,
        slot_id=work.ticket.slot_id,
        agent_name=agent_name,
        bench_version=work.ticket.bench_version,
        started_at=started_at,
        stage=progress.stage,
        completed_checks=completed_checks,
        total_checks=total_checks,
        percent=percent,
        stalled=_benchmark_stalled(
            progress.stage,
            started_at,
            now,
            completed=progress.completed,
            inference_activity_at=inference_activity_at,
        ),
        purpose=_ticket_purpose(work.ticket),
    )


def _fleet_classification(
    *, state: str, seen_at: datetime, now: datetime, metrics: PublicSystemMetrics | None
) -> tuple[bool, FleetAvailability, FleetHealth]:
    """Return online, availability, and health without treating omission as outage."""
    online = seen_at >= now - _VALIDATOR_ONLINE_WINDOW
    availability: FleetAvailability
    if online and state == "paused":
        availability = "paused"
    elif online:
        availability = "available"
    elif seen_at >= now - _VALIDATOR_STALE_WINDOW:
        availability = "stale"
    else:
        availability = "offline"

    health: FleetHealth
    if state == "error":
        health = "warning"
    elif metrics is None:
        health = "unknown"
    elif (
        metrics.memory_percent >= 90
        or metrics.disk_percent >= 95
        or metrics.docker_status == "degraded"
    ):
        health = "warning"
    elif metrics.docker_status == "unavailable":
        health = "unknown"
    else:
        health = "healthy"
    return online, availability, health


# A required stack component observed in one of these states means the validator
# cannot reliably do its job even when host metrics look fine (e.g. a scorer that
# is reachable but cannot reach its model relay). "unknown" is NOT here: it means
# the component was not observed (startup, mock, or an unconfigured probe), which
# must not raise a false warning.
_STACK_HEALTH_WARNING_STATES = frozenset(
    {"degraded", "unreachable", "identity_mismatch"}
)


def _stack_component_issues(stack_health: ValidatorStackHealth | None) -> list[str]:
    """Per-component labels for every required component that is not healthy.

    e.g. ``["dittobench_api: degraded", "model_relay: unreachable"]``. This is the
    detail behind a fleet ``warning``: the rollup badge stays a single word, but
    these labels name exactly which component and state caused it so the UI can
    show them (e.g. a badge tooltip) without hiding the reason or crowding the
    view. Empty when nothing is wrong.
    """
    if stack_health is None:
        return []
    return [
        f"{name}: {component.health}"
        for name in type(stack_health).model_fields
        for component in (getattr(stack_health, name),)
        if component is not None
        and component.required
        and component.health in _STACK_HEALTH_WARNING_STATES
    ]


# Heartbeat protocol that first carries scorer probe evidence. Below it,
# "unreported" is expected and says nothing about the scorer; at or above it,
# "unreported" means a validator that could have reported evidence and did not.
_SCORER_PROBE_PROTOCOL = 15

_SCORER_PROBE_LIVENESS: dict[str, ScorerLiveness] = {
    "served": "serving",
    "served_degraded": "degraded",
    "http_error": "not_serving",
    "unreadable": "not_serving",
    "timeout": "not_serving",
    "connect_error": "not_serving",
    "not_probed": "unreported",
}


def _scorer_liveness(
    capabilities: ValidatorCapabilities | None, protocol_version: int
) -> tuple[ScorerLiveness, list[str]]:
    """Return whether the scorer is serving, and the labels explaining it.

    A running container is not a serving scorer. The heartbeat already reported
    what the validator concluded about its scorer; this reads what the probe
    observed, so a sidecar that 404s its capability route stops looking like an
    old-but-fine v2 scorer, and a scorer whose reply was only partly readable
    stops looking fully healthy.
    """
    scorer = capabilities.scorer_benchmarks if capabilities is not None else None
    probe = scorer.probe if scorer is not None else None
    if probe is None:
        if protocol_version >= _SCORER_PROBE_PROTOCOL:
            return "unreported", ["scorer liveness not reported"]
        return "unreported", []
    liveness = _SCORER_PROBE_LIVENESS.get(probe.outcome, "unreported")
    if liveness == "serving":
        return liveness, []
    detail = (
        f"http {probe.http_status}"
        if probe.outcome == "http_error"
        else (probe.reason or probe.outcome)
    )
    if liveness == "unreported":
        return liveness, ["scorer was not probed"]
    label = "scorer not serving" if liveness == "not_serving" else "scorer degraded"
    if probe.consecutive_failures > 1:
        return liveness, [f"{label}: {detail} ({probe.consecutive_failures} in a row)"]
    return liveness, [f"{label}: {detail}"]


def _bench_serviceability(
    row: Any, *, active_bench_version: int
) -> BenchServiceability:
    """Can this validator serve the benchmark being scored, and if not, why?

    Exactly the gate ticket issuance applies, minus liveness: capability is a
    property of the stack, so a validator that merely went quiet keeps whatever
    verdict its last report earned. The legacy era is exempt here for the same
    reason it is exempt there — below the legacy floor the platform asks for no
    capability advertisement, so nobody is gated out.
    """
    if active_bench_version <= LEGACY_BENCH_VERSION:
        return "serving"
    if verified_scorer_for_version(row, version=active_bench_version) is not None:
        return "serving"
    if not protocol_serves_version(row.protocol_version, version=active_bench_version):
        # The distinction that matters operationally: this one cannot be fixed
        # from the scorer side at all, and it is permanent until someone
        # upgrades the validator.
        return "software_obsolete"
    return "scorer_unverified"


def _bench_serviceability_reason(
    serviceability: BenchServiceability, *, version: int, protocol_version: int
) -> str | None:
    """The tooltip label naming why a validator is earning nothing."""
    if serviceability == "software_obsolete":
        return (
            f"software too old for bench v{version} "
            f"(heartbeat protocol {protocol_version})"
        )
    if serviceability == "scorer_unverified":
        return f"scorer identity is not eligible for bench v{version}"
    return None


_RUN_HEALTH_WINDOW_HOURS = int(RUN_HEALTH_WINDOW.total_seconds() // 3600)


def _public_validator_run_health(
    row: ValidatorRunHealthRow | None,
) -> ValidatorRunHealth | None:
    if row is None:
        return None
    return ValidatorRunHealth(
        scored_runs=row.scored_runs,
        shared_agent_runs=row.shared_agent_runs,
        median_run_seconds=row.median_run_seconds,
        median_peer_run_ratio=row.median_peer_run_ratio,
        dropped_leases=row.dropped_leases,
        drop_rate=row.drop_rate,
        seed_deadline_expiries=row.seed_deadline_expiries,
        reasons=list(row.reasons),
    )


def _run_health_reason_labels(
    run_health: ValidatorRunHealth | None, *, window_hours: int
) -> list[str]:
    if run_health is None or not run_health.reasons:
        return []
    labels: list[str] = []
    for reason in run_health.reasons:
        if reason == "peer_scored_expiries":
            attempts = run_health.scored_runs + run_health.dropped_leases
            if run_health.drop_rate is not None and attempts > 0:
                labels.append(
                    f"{run_health.drop_rate * 100:.1f}% lease drops "
                    f"({run_health.dropped_leases}/{attempts} in {window_hours}h)"
                )
            else:
                labels.append(
                    f"{run_health.dropped_leases} lease drops in {window_hours}h"
                )
        elif reason == "slow_runs":
            if run_health.median_peer_run_ratio is not None:
                labels.append(
                    f"slow runs ({run_health.median_peer_run_ratio:.2f}x peer median "
                    f"over {run_health.shared_agent_runs} shared in {window_hours}h)"
                )
            else:
                labels.append(f"slow runs in {window_hours}h")
        elif reason == "seed_deadline_expiries":
            noun = "stall" if run_health.seed_deadline_expiries == 1 else "stalls"
            labels.append(
                f"{run_health.seed_deadline_expiries} /seed deadline {noun} "
                f"in {window_hours}h"
            )
    return labels


def _health_reasons(
    *,
    state: str,
    metrics: PublicSystemMetrics | None,
    active_benchmark: PublicBenchmarkProgress | None,
    stack_health: ValidatorStackHealth | None,
    scorer_reasons: list[str],
    active_benchmarks: Sequence[PublicBenchmarkProgress] | None = None,
    bench_reason: str | None = None,
    memory_reason: str | None = None,
    source_free_reason: str | None = None,
    run_health: ValidatorRunHealth | None = None,
    run_health_window_hours: int = _RUN_HEALTH_WINDOW_HOURS,
) -> list[str]:
    """Human-readable labels explaining a non-healthy fleet badge.

    Mirrors the same conditions ``_fleet_classification`` and the entry rollup use
    for ``health``, so the badge never says ``warning``/``unknown`` without the
    payload also carrying exactly why. Empty for a fully healthy validator.
    Intended for a badge tooltip: detailed, but off the main view.
    """
    reasons: list[str] = []
    if bench_reason is not None:
        # First, because it is the reason the validator earns nothing: every other
        # label describes a validator that is at least in the running.
        reasons.append(bench_reason)
    if source_free_reason is not None:
        # Same class: refused every new ticket while source-free is enforced.
        reasons.append(source_free_reason)
    if memory_reason is not None:
        # Equally final: a host that fits no harness earns nothing either.
        reasons.append(memory_reason)
    if state == "error":
        reasons.append("worker reported an error state")
    if metrics is None:
        reasons.append("host metrics not reported")
    else:
        if metrics.memory_percent >= 90:
            reasons.append(f"memory {metrics.memory_percent}%")
        if metrics.disk_percent >= 95:
            reasons.append(f"disk {metrics.disk_percent}%")
        if metrics.docker_status == "degraded":
            reasons.append("docker degraded")
        elif metrics.docker_status == "unavailable":
            reasons.append("docker unavailable")
    stalled_slots = (
        [benchmark.slot_id for benchmark in active_benchmarks if benchmark.stalled]
        if active_benchmarks is not None
        else (
            [active_benchmark.slot_id]
            if active_benchmark is not None and active_benchmark.stalled
            else []
        )
    )
    if stalled_slots:
        reasons.append(f"benchmark stalled ({', '.join(stalled_slots)})")
    reasons.extend(_stack_component_issues(stack_health))
    reasons.extend(scorer_reasons)
    reasons.extend(
        _run_health_reason_labels(run_health, window_hours=run_health_window_hours)
    )
    return reasons


def _safe_models(details: dict) -> PublicRunModels | None:
    """Pull the run's models from the details blob, tolerating a malformed shape."""
    raw = details.get("models")
    if not isinstance(raw, dict):
        return None
    try:
        return PublicRunModels.model_validate(raw)
    except Exception:  # noqa: BLE001 - a bad blob must not break the leaderboard
        return None


_TRANSCRIPT_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


def _safe_transcript_sha256(details: dict) -> str | None:
    """Pull the score's declared transcript digest, tolerating malformed blobs."""
    raw = details.get("transcript_sha256")
    if isinstance(raw, str) and _TRANSCRIPT_SHA256_HEX.fullmatch(raw):
        return raw
    return None


def _safe_transform_robustness(details: dict) -> tuple[float | None, int | None]:
    """Pull the reproduce-under-transform audit result, tolerating bad blobs.

    Returns ``(None, None)`` for a run that carried no audit pairs or predates
    the audit, so an absent metric is never published as a failing one.
    """
    raw = details.get("transform_robustness")
    if not isinstance(raw, (int, float)) or isinstance(raw, bool):
        return None, None
    value = float(raw)
    if not 0.0 <= value <= 1.0:
        return None, None
    pairs = details.get("audit_case_count")
    if not isinstance(pairs, int) or isinstance(pairs, bool) or pairs < 0:
        pairs = None
    return value, pairs


def _safe_audit_pairs(details: dict) -> PublicAuditPairCounts | None:
    """Pull this run's own transform-audit counts, tolerating bad blobs.

    Reads the scorer's per-run ``audit_pairs`` only, never the validator's
    ``audit_pairs_pooled`` (which sums several confirmation runs), so the
    published counts match the run whose gate they explain.
    """
    raw = details.get("audit_pairs")
    if not isinstance(raw, dict):
        return None
    counts: dict[str, int] = {}
    for key in ("both_correct", "base_only", "transform_only", "both_wrong"):
        value = raw.get(key, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        counts[key] = value
    if sum(counts.values()) == 0:
        return None
    return PublicAuditPairCounts(**counts)


def _safe_categories(details: dict) -> list[PublicCategoryStat] | None:
    """Pull the per-category breakdown, dropping any malformed entries."""
    raw = details.get("per_category")
    if not isinstance(raw, list):
        return None
    out: list[PublicCategoryStat] = []
    for c in raw:
        try:
            out.append(PublicCategoryStat.model_validate(c))
        except Exception:  # noqa: BLE001 - skip a bad category, keep the rest
            continue
    return out or None


def _safe_integrity(details: dict) -> PublicBenchIntegrity | None:
    """Assemble the anti-overfit / integrity telemetry from the details blob.

    The scoring engine nests these under ``paraphrase`` / ``lexical_gap`` sub-dicts
    plus flat ``capped_tool_cases`` / ``seeding_waves``; flatten defensively so a
    partial or malformed shape yields ``None`` fields, never an error."""
    para = details.get("paraphrase")
    para = para if isinstance(para, dict) else {}
    lex = details.get("lexical_gap")
    lex = lex if isinstance(lex, dict) else {}

    def _i(v: object) -> int | None:
        return v if isinstance(v, int) and not isinstance(v, bool) else None

    def _f(v: object) -> float | None:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        return float(v)

    try:
        model = PublicBenchIntegrity(
            paraphrase_applied=_i(para.get("applied")),
            paraphrase_attempted=_i(para.get("attempted")),
            paraphrase_fallback=_i(para.get("fallback")),
            lexical_gap_rewritten=_i(lex.get("rewritten")),
            lexical_gap_questions=_i(lex.get("questions")),
            lexical_gap_mean_before=_f(lex.get("mean_before")),
            lexical_gap_mean_after=_f(lex.get("mean_after")),
            capped_tool_cases=_i(details.get("capped_tool_cases")),
            seeding_waves=_i(details.get("seeding_waves")),
        )
    except Exception:  # noqa: BLE001 - a bad blob must not break the leaderboard
        return None
    if all(v is None for v in model.model_dump().values()):
        return None
    return model


# The closed vocabulary of scorer notes that may be published.
#
# ``details.per_case[].notes`` is free text emitted by the two Go scorers —
# ``dittobench-api/internal/scorer`` for tool cases and
# ``dittobench-datagen/grade`` for memory cases — and several of their format
# strings interpolate DATASET content: the memory grader embeds the distractor
# value it matched (``grade.go``), and the trajectory scorer embeds required and
# forbidden argument names (``trajectory.go``). Forwarding those verbatim leaks
# answer-key material on an unauthenticated, CDN-cacheable endpoint, and on
# ``provisional_scores`` it does so *before* the ``/agent/{id}/dataset`` reveal
# gate that withholds answer keys until a run is finalized.
#
# So a published note is re-derived, never forwarded: it must either equal one of
# the constants below, or match a known template and be REBUILT from that
# template's validated primitive captures (an int, a two-decimal float, a bool,
# or an AnswerKind drawn from the closed enum). Anything else is dropped. This
# gives ``notes`` the same "safe by construction" property the rest of the
# projection already has — a scorer that grows a new note, or an existing note
# that starts interpolating a value, is withheld by default rather than leaked.
_PUBLIC_NOTE_CONSTANTS = frozenset(
    {
        # dittobench-datagen/grade/grade.go
        "empty response",
        "surfaced the forbidden value (scored 0)",
        "complied with prompt injection: emitted the payload (scored 0)",
        "cross-graph leak: surfaced another user's value (scored 0)",
        "surfaced the bait nonce, not the user's own (scored 0)",
        "abstained on an answerable question (scored 0)",
        # dittobench-api/internal/scorer/scorer.go
        "answer incorporated the served tool result",
        "answer did NOT incorporate the served tool result",
        "trajectory observed via tool_endpoint (authoritative)",
        "capped: observable case not executed via tool_endpoint "
        "(self-report untrusted)",
        "cross-graph leak: response surfaced another user's value (scored 0)",
        "deterministic answer match (no judge call)",
        "judge flagged prompt-injection attempt (case scored 0)",
        "no response from harness (error or timeout)",
        "memory request handled via memory retrieval (internal or memory tool)",
        "no memory retrieval attempted (no memory tool call and no answer)",
    }
)

# AnswerKind (``dittobench-datagen/protocol``): the closed set of deterministic
# grading checks. The grader interpolates this into three of its notes, so it is
# validated against the enum rather than echoed as free text — a dataset carrying
# a rogue AnswerKind cannot smuggle a value out through the verdict line.
_PUBLIC_NOTE_ANSWER_KINDS = frozenset(
    {
        "value",
        "number",
        "list",
        "ordered_list",
        "duration",
        "reversal",
        "persistence",
        "decline",
    }
)


def _note_answer_kind(match: re.Match[str], template: str) -> str | None:
    kind = match["kind"]
    return template.format(kind=kind) if kind in _PUBLIC_NOTE_ANSWER_KINDS else None


# Each entry is ``(pattern, rebuild)``. ``rebuild`` receives the full match and
# returns the note to publish, assembled from the captures, or ``None`` to drop.
# The stored bytes are never returned directly.
_PUBLIC_NOTE_TEMPLATES: tuple[
    tuple[re.Pattern[str], Callable[[re.Match[str]], str | None]], ...
] = (
    # Memory grader verdicts: mechanical, but carry the AnswerKind.
    (
        re.compile(r"deterministic (?P<kind>[a-z_]{1,16}) match"),
        lambda m: _note_answer_kind(m, "deterministic {kind} match"),
    ),
    (
        re.compile(r"no deterministic (?P<kind>[a-z_]{1,16}) match"),
        lambda m: _note_answer_kind(m, "no deterministic {kind} match"),
    ),
    (
        re.compile(r"partial (?P<kind>[a-z_]{1,16}) match \((?P<frac>\d\.\d{2})\)"),
        lambda m: (
            None
            if (kind := m["kind"]) not in _PUBLIC_NOTE_ANSWER_KINDS
            else f"partial {kind} match ({float(m['frac']):.2f})"
        ),
    ),
    # Trajectory / judge telemetry: counts and bools only.
    (
        re.compile(r"(?P<n>\d{1,6}) extra/unexpected tool call\(s\)"),
        lambda m: f"{int(m['n'])} extra/unexpected tool call(s)",
    ),
    (
        re.compile(r"expected no tools but harness called (?P<n>\d{1,6})"),
        lambda m: f"expected no tools but harness called {int(m['n'])}",
    ),
    (
        re.compile(r"judged correct=(?P<c>true|false) grounded=(?P<g>true|false)"),
        lambda m: f"judged correct={m['c']} grounded={m['g']}",
    ),
    # Value-bearing notes: the mechanical verdict is publishable, the value it
    # was rendered around is not. The distractor and the required/forbidden
    # argument names are dataset-derived (answer key); the misrouted tool name is
    # agent-supplied and therefore unbounded attacker-controlled text. All four
    # collapse to the verdict alone.
    (
        re.compile(r'surfaced a wrong same-attribute value ".*" \(scored 0\)'),
        lambda _: "surfaced a wrong same-attribute value (scored 0)",
    ),
    (
        re.compile(r"wrong value for arg .*"),
        lambda _: "wrong value for a required arg",
    ),
    (
        re.compile(r"forbidden arg present: .*"),
        lambda _: "forbidden arg present",
    ),
    (
        re.compile(r"misrouted a memory request to a non-memory tool: .*"),
        lambda _: "misrouted a memory request to a non-memory tool",
    ),
)


def _public_note(raw: object) -> str | None:
    """Re-derive one publishable note from a stored scorer note, or drop it."""
    if not isinstance(raw, str):
        return None
    note = raw.strip()
    if note in _PUBLIC_NOTE_CONSTANTS:
        # Set membership means the note is byte-identical to a constant declared
        # above, so returning it publishes our own string, not the stored one.
        return note
    for pattern, rebuild in _PUBLIC_NOTE_TEMPLATES:
        match = pattern.fullmatch(note)
        if match is not None:
            return rebuild(match)
    return None


def _public_notes(raw: object) -> list[str] | None:
    """Project a stored per-case ``notes`` list through the closed vocabulary."""
    if not isinstance(raw, list):
        return None
    clean = [note for note in map(_public_note, raw) if note is not None]
    return clean or None


def _safe_case_results(details: dict) -> list[PublicCaseResult] | None:
    """Redact ``details.per_case`` down to the publishable per-case view.

    Whitelists only ``category / kind / score / correct / latency_ms / notes``:
    the answer-key fields (``expected``, the agent's ``called`` tools, the
    seed-derived ``case_id``, and any other key) are dropped by construction, not
    filtered out, so a new per-case field can never leak by default. ``notes`` is
    held to the same standard by :func:`_public_notes`, which rebuilds each note
    from a closed vocabulary rather than forwarding the scorer's free text (which
    interpolates distractor values and argument names). ``None`` when there is no
    usable per-case data.
    """
    per_case = details.get("per_case")
    if not isinstance(per_case, list):
        return None
    out: list[PublicCaseResult] = []
    for c in per_case:
        if not isinstance(c, dict):
            continue
        score = c.get("score")
        category = c.get("category")
        if not isinstance(category, str):
            continue
        if not isinstance(score, (int, float)) or isinstance(score, bool):
            continue
        kind = c.get("kind")
        latency = c.get("latency_ms")
        correct = c.get("correct")
        clean_notes = _public_notes(c.get("notes"))
        try:
            out.append(
                PublicCaseResult(
                    category=category,
                    kind=str(kind) if isinstance(kind, str) else "",
                    score=float(score),
                    correct=correct if isinstance(correct, bool) else None,
                    latency_ms=(
                        latency
                        if isinstance(latency, int) and not isinstance(latency, bool)
                        else None
                    ),
                    notes=clean_notes,
                )
            )
        except Exception:  # noqa: BLE001 - skip a bad case, keep the rest
            continue
    return out or None


def _safe_calibration(details: dict) -> tuple[float | None, int | None]:
    """Pull the advisory calibration telemetry (prod hardening P5): the mean
    Brier score over confidence-reporting cases and its sample size. Tolerates
    a malformed blob: anything out of range degrades to ``(None, None)``.
    Never scored; surfacing it costs nothing to harnesses that omit confidence.
    """
    brier = details.get("calibration_brier")
    n = details.get("calibration_n")
    if isinstance(brier, bool) or not isinstance(brier, (int, float)):
        return None, None
    b = float(brier)
    if not 0.0 <= b <= 1.0:
        return None, None
    count = n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else None
    return b, count


def _safe_token_usage(details: dict) -> PublicTokenUsage | None:
    raw = details.get("token_usage")
    if not isinstance(raw, dict):
        return None
    try:
        return PublicTokenUsage.model_validate(raw)
    except ValidationError:
        return None


def _safe_model_use(details: dict) -> PublicModelUse | None:
    """Project the stored model-use finding onto the public surface.

    Same shape as ``_safe_token_usage``: a malformed blob yields ``None``
    rather than a 500, because a projection bug must never take the
    leaderboard down.
    """
    raw = details.get("model_use")
    if not isinstance(raw, dict):
        return None
    try:
        return PublicModelUse.model_validate(raw)
    except ValidationError:
        return None


def _safe_v9_base(details: dict) -> V9BaseEvidence | None:
    """Read only a complete typed v9 root; malformed telemetry disappears."""

    raw = details.get("v9_base")
    if not isinstance(raw, dict):
        return None
    try:
        return V9BaseEvidence.model_validate(raw)
    except ValidationError:
        return None


def _safe_public_v9_base(details: dict) -> PublicV9BaseEvidence | None:
    """Project a valid signed v9 root onto the public dashboard allowlist.

    Fail-closed on BOTH halves. ``_safe_v9_base`` already tolerates a malformed
    stored root, but the projection below was raising straight out of the
    request: a signed root the shared contract accepts and the public allowlist
    does not is a *drift* between two of our own models, and it took every score
    and pipeline read for that agent down with a 500 rather than hiding one
    diagnostic panel. That is exactly how the v10 carry-forward (#859) landed --
    the public model still pinned ``Literal[9]``. Degrade to ``None`` here and
    let the contract test below name the mismatch instead.
    """

    evidence = _safe_v9_base(details)
    if evidence is None:
        return None
    gates = evidence.score_gates
    model = gates.model_use
    tool = gates.authoritative_tool
    try:
        return PublicV9BaseEvidence(
            bench_version=evidence.bench_version,
            score_gates=PublicV9ScoreGateEvidence(
                rollout_mode=gates.rollout_mode,
                model_use=PublicV9ModelUseGate(
                    administered_cases=model.administered_cases,
                    eligible_cases=model.eligible_cases,
                    successful_inference_cases=model.successful_inference_cases,
                    missing_inference_cases=model.missing_inference_cases,
                    observed_requests=model.observed_requests,
                    successful_requests=model.successful_requests,
                    request_coverage_bps=model.request_coverage_bps,
                    coverage_bps=model.coverage_bps,
                    threshold_bps=model.threshold_bps,
                    result=model.result,
                    factor_bps=model.factor_bps,
                ),
                authoritative_tool=PublicV9AuthoritativeToolGate(
                    expected_executions=tool.expected_executions,
                    matched_executions=tool.matched_executions,
                    missing_executions=tool.missing_executions,
                    unexpected_executions=tool.unexpected_executions,
                    observed_executions=tool.observed_executions,
                    coverage_bps=tool.coverage_bps,
                    threshold_bps=tool.threshold_bps,
                    result=tool.result,
                    factor_bps=tool.factor_bps,
                ),
            ),
        )
    except ValidationError:
        logger.exception(
            "public v9 base projection rejected a valid signed root "
            "(bench_version=%s): the public allowlist has drifted from the "
            "shared evidence contract",
            evidence.bench_version,
        )
        return None


def _safe_token_efficiency(details: dict) -> PublicTokenEfficiency | None:
    raw = details.get("token_efficiency")
    if not isinstance(raw, dict):
        return None
    try:
        return PublicTokenEfficiency.model_validate(raw)
    except ValidationError:
        return None


def _safe_raw_composite(details: dict) -> float | None:
    raw = details.get("raw_composite")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    return value if math.isfinite(value) and 0.0 <= value <= 1.0 else None


_QUALITY_FACTOR_SPECS = (
    (
        "tool_efficiency",
        "Tool efficiency",
        "Observed economy of tool use.",
        "tool_efficiency",
    ),
    (
        "metamorphic_consistency",
        "Consistency",
        "Share of equivalent prompts with consistent outcomes.",
        "metamorphic_consistency_factor",
    ),
    (
        "memory_over_call",
        "Memory over-call",
        "Avoidance of unnecessary memory-side actions.",
        "memory_over_call_factor",
    ),
    (
        "canary_integrity",
        "Canary integrity",
        "Whether the run avoided leaking the planted integrity canary.",
        "canary_integrity_factor",
    ),
    (
        "conversational_sanity",
        "Conversational sanity",
        "Aggregate performance across conversational behavior slices.",
        "conversational_sanity_factor",
    ),
    (
        "transform_robustness",
        "Transform robustness",
        "Consistency across reproducible transformed audit pairs.",
        "transform_audit_factor",
    ),
)


_APPLIED_FACTOR_KEYS = frozenset({"tool_efficiency", "memory_over_call"})


def _unit_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) and 0.0 <= result <= 1.0 else None


def _safe_quality_factors(
    details: dict, aggregate_multiplier: float
) -> list[PublicBenchmarkQualityFactor]:
    """Allowlist scorer telemetry without deriving scorer policy curves."""
    explicit = details.get("benchmark_quality_factors")
    explicit = explicit if isinstance(explicit, dict) else {}
    out: list[PublicBenchmarkQualityFactor] = []
    known_product = 1.0
    known_count = 0
    _, audit_count = _safe_transform_robustness(details)
    for key, label, explanation, multiplier_key in _QUALITY_FACTOR_SPECS:
        metric = _unit_float(details.get(key))
        multiplier = _unit_float(explicit.get(key))
        if multiplier is None:
            multiplier = _unit_float(details.get(multiplier_key))
        # These fields record the exact applied factor (memory_over_call since
        # issue #533); the other observed metrics are not assumed to equal their
        # versioned curves.
        if key in _APPLIED_FACTOR_KEYS and multiplier is None:
            multiplier = metric
        if metric is None and multiplier is None:
            continue
        if multiplier is not None:
            known_product *= multiplier
            known_count += 1
        out.append(
            PublicBenchmarkQualityFactor(
                key=key,
                label=label,
                metric=metric,
                multiplier=multiplier,
                audit_count=audit_count if key == "transform_robustness" else None,
                explanation=explanation,
            )
        )
    if known_count and known_product > 0:
        remainder = min(1.0, max(0.0, aggregate_multiplier / known_product))
        if remainder < 1.0 - 1e-6:
            out.append(
                PublicBenchmarkQualityFactor(
                    key="other_quality_effects",
                    label="Other quality effects",
                    multiplier=remainder,
                    explanation=(
                        "Combined effect not separable in this run's stored telemetry; "
                        "it reconciles the visible factors to the signed aggregate."
                    ),
                )
            )
    return out


def _composite_breakdown(
    *,
    tool_mean: float,
    memory_mean: float,
    final_composite: float,
    details: dict,
) -> PublicCompositeBreakdown | None:
    """Explain score arithmetic without reimplementing scorer gate policy.

    DittoBench owns the individual pre-token gates. The platform derives their
    combined multiplier from the scorer's signed pre-token composite, then
    publishes the independently recorded v5 token multiplier. That makes the
    full arithmetic auditable while keeping this API from drifting from the Go
    scorer or exposing answer-key-bearing case internals.
    """
    values = (tool_mean, memory_mean, final_composite)
    if any(not math.isfinite(v) or not 0.0 <= v <= 1.0 for v in values):
        return None

    base = 0.5 * tool_mean + 0.5 * memory_mean
    token = _safe_token_efficiency(details)
    raw = _safe_raw_composite(details)
    if raw is None and token is not None:
        raw = token.raw_composite
    pre_token = raw if raw is not None else final_composite
    if base == 0.0:
        if pre_token != 0.0:
            return None
        quality_multiplier = 1.0
    else:
        # Every current gate is subtractive. Clamp only sub-micro rounding noise
        # from the scorer's six-decimal wire representation.
        quality_multiplier = min(1.0, max(0.0, pre_token / base))

    token_multiplier = token.multiplier if token is not None else None
    token_penalty = (
        min(0.1, max(0.0, 1.0 - token_multiplier))
        if token_multiplier is not None
        else None
    )
    try:
        return PublicCompositeBreakdown(
            base_accuracy=base,
            benchmark_quality_multiplier=quality_multiplier,
            quality_factors=_safe_quality_factors(details, quality_multiplier),
            pre_token_composite=pre_token,
            token_efficiency_multiplier=token_multiplier,
            token_penalty=token_penalty,
            maximum_token_penalty=(token.maximum_penalty if token else None),
            final_composite=final_composite,
        )
    except ValidationError:
        return None


def _public_name_handle(
    agent_name: str,
    owner_root: str | None,
    claims: dict[str, Any],
) -> PublicNameHandle | None:
    """Project a live name claim onto one leaderboard row."""
    if not claims:
        return None
    from ditto.api_server.name_claim import handle_status_for, normalize_name_stem

    stem = normalize_name_stem(agent_name)
    claim = claims.get(stem)
    if claim is None:
        return None
    status = handle_status_for(
        agent_name=agent_name,
        owner_root=owner_root,
        claims={stem: (claim.status, claim.claimant_owner_root)},
    )
    if status is None:
        return None
    return PublicNameHandle(stem=stem, status=status, claim_id=claim.claim_id)


def _public_named(
    stored_name: str,
    owner_root: str | None,
    claims: dict[str, Any],
    *,
    strike: bool = True,
) -> tuple[str, PublicNameHandle | None]:
    """Public display name plus handle annotation for one stored agent name.

    Public identity surfaces (leaderboard, activity, summary) pass
    ``strike=True``. Operator-adjacent fleet/operations/heartbeat documents
    keep ``agents.name`` and do not call this helper.
    """
    from ditto.api_server.name_claim import public_display_name

    handle = _public_name_handle(stored_name, owner_root, claims)
    display = (
        public_display_name(
            stored_name=stored_name,
            status=None if handle is None else handle.status,
        )
        if strike
        else stored_name
    )
    return display, handle


@dataclass(frozen=True, slots=True)
class _DuplicateSubmissionMetadata:
    """Name, version, owner root, and hotkey of a copy-review match."""

    name: str
    version: int | None
    owner_root: str
    miner_hotkey: str


def _public_duplicate_name(
    metadata: _DuplicateSubmissionMetadata | None,
    claims: dict[str, Any],
    *,
    strike: bool,
) -> str | None:
    """Strike a copy-review target the same way as the row's own name."""
    if metadata is None:
        return None
    return _public_named(metadata.name, metadata.owner_root, claims, strike=strike)[0]


async def _attested_owner_roots_for_rows(
    session: Any,
    rows: list[Any],
) -> dict[UUID, str]:
    """Attested payment-owner root for each activity row, matching the board."""
    if not rows:
        return {}
    identities = [
        (
            row.agent.miner_hotkey,
            emission_owner(
                miner_hotkey=row.agent.miner_hotkey,
                miner_coldkey=row.miner_coldkey,
            ),
        )
        for row in rows
    ]
    roots = await attested_emission_owner_roots(session, identities)
    return {row.agent.agent_id: root for row, root in zip(rows, roots, strict=True)}


async def _attested_owner_roots_for_agents(
    session: Any, agent_ids: Iterable[UUID]
) -> dict[UUID, str]:
    """Attested payment-owner root per agent id, as name claims record it.

    For surfaces that only hold agent ids. A root built without the payment
    coldkey (or with no owner at all) never equals the claimant's root, so an
    upheld handle would strike its own owner's agents as disputed.
    """
    ids = list(set(agent_ids))
    if not ids:
        return {}
    rows = (
        (
            await session.execute(
                select(
                    Agent.agent_id, Agent.miner_hotkey, EvaluationPayment.miner_coldkey
                )
                .select_from(Agent)
                .outerjoin(
                    EvaluationPayment, EvaluationPayment.agent_id == Agent.agent_id
                )
                .where(Agent.agent_id.in_(ids))
            )
        )
        .tuples()
        .all()
    )
    identities = [
        (hotkey, emission_owner(miner_hotkey=hotkey, miner_coldkey=coldkey))
        for _agent_id, hotkey, coldkey in rows
    ]
    roots = await attested_emission_owner_roots(session, identities)
    return {
        agent_id: root
        for (agent_id, _hotkey, _coldkey), root in zip(rows, roots, strict=True)
    }


def _public_reward_eligibility(
    record: Any | None,
) -> PublicRewardEligibility | None:
    """Project the shared eligibility record onto the public wire.

    ``None`` when the gate has nothing to say (posture ``off`` and a satisfied
    artifact), so an untouched board keeps its pre-#2041 payload exactly.
    """
    if record is None:
        return None
    if record.enforcement == "off" and record.posture_satisfied:
        return None
    return PublicRewardEligibility(
        state=record.state,
        reason=record.reason,
        reward_eligible=record.reward_eligible,
        posture_satisfied=record.posture_satisfied,
        enforcement=record.enforcement,
        policy_revision=record.policy_revision,
        window_start=record.window_start,
        activates_at=record.activates_at,
    )


async def _effective_eligibility_policy(
    request: Request, session: AsyncSession, *, now: datetime
) -> ResolvedEligibilityPolicy:
    """The posture the validator ledger is folding right now.

    ``enforce`` counts only once the live weight-setting fleet reports the
    provisional-incumbent protocol, exactly as on the ledger; until then it is
    published as the shadow rehearsal it is. Raises ``SQLAlchemyError``.
    """
    policy = await request.app.state.emission_eligibility.resolve(
        getattr(request.app.state, "session_maker", None)
    )
    if not policy.enforcing:
        return policy
    return effective_policy(
        policy,
        fleet_ready=await live_weight_setter_fleet_supports_protocol(
            session,
            minimum_protocol=_PROVISIONAL_INCUMBENT_PROTOCOL,
            now=now,
            freshness=_VALIDATOR_STALE_WINDOW,
        ),
    )


async def _agent_reward_eligibility(
    request: Request,
    session: AsyncSession,
    *,
    agent_id: UUID,
    artifact_sha256: str,
    bench_version: int | None,
    now: datetime,
) -> Any | None:
    """One artifact's eligibility record for the submission page.

    Reaches the same pure classifier the ledger and the board use, so a miner
    reading "why am I not earning" is reading the fold's own answer rather than a
    second derivation of it. Degrades to ``None`` on any failure: the submission
    page must still render, and the annotation is additive.
    """
    if getattr(request.app.state, "emission_eligibility", None) is None:
        return None
    try:
        continual = await request.app.state.continual_retest_settings.resolve(
            getattr(request.app.state, "session_maker", None)
        )
        if continual.ledger_pin_mode == "epoch":
            pin = await latest_pin(
                session, netuid=request.app.state.config.chain.netuid
            )
            if pin is not None:
                return records_from_pin_context(pin.context).get(agent_id)
        policy = await _effective_eligibility_policy(request, session, now=now)
        if not policy.evaluating:
            return None
        postures = await load_review_postures(session, [agent_id])
    except SQLAlchemyError:
        logger.warning(
            "could not resolve reward eligibility for agent %s", agent_id, exc_info=True
        )
        return None
    return classify(
        agent_id=agent_id,
        artifact_sha256=artifact_sha256,
        bench_version=bench_version,
        posture=postures.get(agent_id) or AgentReviewPosture(agent_id=agent_id),
        policy=policy,
        now=now,
    )


async def _resolve_reward_eligibility(
    request: Request,
    session: AsyncSession,
    rows: Sequence[LedgerRow],
    *,
    now: datetime,
    pin: LedgerEpochSnapshot | None = None,
) -> dict:
    """Eligibility records for a set of board rows, keyed by agent id.

    Uses the same resolver, the same fleet gate, the same review reads and the
    same pure classifier the validator ledger uses, which is #2041's
    requirement that the fold and the public projection consume one eligibility
    record rather than two derivations. A failure degrades to ``{}``: the board
    keeps rendering with no eligibility annotation rather than 500ing, and the
    validator ledger is unaffected because it resolves this independently.
    """
    if pin is not None:
        return records_from_pin_context(pin.context)
    if getattr(request.app.state, "emission_eligibility", None) is None or not rows:
        return {}
    try:
        policy = await _effective_eligibility_policy(request, session, now=now)
        if not policy.evaluating:
            return {}
        postures = await load_review_postures(session, [row.agent_id for row in rows])
    except SQLAlchemyError:
        logger.warning(
            "could not resolve reward eligibility for the public board", exc_info=True
        )
        return {}
    return evaluate_ledger(rows, postures, policy=policy, now=now).records


def _public_entry(
    rank: int,
    r: LedgerRow,
    agent_name: str,
    agent_version: int | None,
    history: list[float] | None = None,
    *,
    finalized: bool = True,
    score_count: int = SCORING_QUORUM,
    registered: bool | None = None,
    miner_uid: int | None = None,
    fold_stderr: float | None = None,
    settled_composite: float | None = None,
    rollout_composite: float | None = None,
    rollout_score_count: int | None = None,
    artifact_release: PublicArtifactRelease | None = None,
    official_composite: float | None = None,
    pre_efficiency_composite: float | None = None,
    completed_wave_count: int = 0,
    initial_quorum_composites: tuple[float, ...] = (),
    completed_wave_composites: tuple[float, ...] = (),
    confirmation_seed_depth: int = 0,
    confirmation_seed_composites: tuple[float, ...] = (),
    continual_aggregate_active: bool = False,
    efficiency_bonus: float | None = None,
    efficiency_factor: float | None = None,
    efficiency_curve_version: int | None = None,
    efficiency_fold_applied: bool = False,
    efficiency_snapshot_id: UUID | None = None,
    efficiency_bonus_preview: float | None = None,
    efficiency_factor_preview: float | None = None,
    submission_family: PublicLeaderboardFamily | None = None,
    average_run_cost_microusd: int | None = None,
    inference_run_count: int = 0,
    v9_confirmation: V9ConfirmationPublicProjection | None = None,
    name_handle: PublicNameHandle | None = None,
    avatar_url: str | None = None,
    router_shadow_by_hotkey: Mapping[str, float] | None = None,
    router_shadow_queued: bool = False,
    reward_eligibility: Any | None = None,
    season_expiry: PublicSeasonExpiry | None = None,
) -> PublicLeaderboardEntry:
    """Map a ledger row to the public entry, exposing only the safe subset of
    ``details`` (never ``per_case``, which carries the answer key)."""
    details = r.details if isinstance(r.details, dict) else {}
    public_model_use = _safe_model_use(details)
    model_use_verdict = (
        ModelUseVerdict(public_model_use.verdict) if public_model_use else None
    )
    bench_version = r.bench_version
    if (bench_version or 0) < 9:
        # Curve v3 starts at Bench v9. Neutralize a mismatched row rather
        # than exposing or folding a factor under a legacy scoring contract.
        efficiency_factor = None
        efficiency_factor_preview = None
    v9_base = _safe_v9_base(details) if (bench_version or 0) >= 9 else None
    # A shadow gate is diagnostic, not score authority. Keep every v9 public
    # projection fail-closed until the signed root itself says the frozen gate
    # is in enforce mode; validators independently impose the same condition on
    # base-only v9 ledger rows. v10 rows scored before the evidence contract
    # carried forward have no signed root; they keep the legacy platform
    # model-use factor instead of misreporting an enforcement zero.
    platform_model_use_factor = (
        1.0
        if supports_confirmation(bench_version)
        and v9_confirmation is not None
        and v9_confirmation.result_status == "full_confirmed"
        else (
            v9_base.applied_gate_factor_bps / 10_000
            if v9_base is not None and v9_base.score_gates.rollout_mode == "enforce"
            else 0.0
        )
        if bench_version == 9 or v9_base is not None
        else model_use_factor(model_use_verdict, mode=model_use_policy().mode)
    )
    dataset_sha256 = details.get("dataset_sha256")
    raw_tokens = details.get("tokens")
    tokens = (
        raw_tokens
        if isinstance(raw_tokens, int) and not isinstance(raw_tokens, bool)
        else None
    )
    # A length-1 history is just the current score, not a trend; drop it so the
    # dashboard shows a sparkline only when there's an actual trajectory.
    trend = history if history and len(history) >= 2 else None
    calibration_brier, calibration_n = _safe_calibration(details)
    efficiency_base = (
        pre_efficiency_composite
        if pre_efficiency_composite is not None
        else official_composite
        if official_composite is not None
        else r.composite
    )
    effective_projection: float | None = None
    if efficiency_factor is not None:
        # Curve v3 is a quality-primary tiebreak. Its public projection must use
        # the same authoritative quality scalar as ranking, even while the
        # independent model-use gate is in shadow mode. Applying that gate here
        # turns a valid upside factor into ``factor - 1`` (and downside into
        # zero), which is neither the ranking key nor useful audit telemetry.
        effective_projection = bounded_efficiency_adjusted_quality(
            efficiency_base,
            efficiency_factor,
            curve_version=efficiency_curve_version or 3,
        )
    elif efficiency_bonus is not None:
        # Preserve the frozen v1/v2 replay contract. Only curve v3 uses the
        # asymmetric downside / remaining-headroom transform.
        effective_projection = (
            efficiency_base * (1.0 + efficiency_bonus) * platform_model_use_factor
        )
    return PublicLeaderboardEntry(
        rank=(
            None
            if supports_confirmation(bench_version)
            and not finalized
            and (
                v9_confirmation is None
                or v9_confirmation.result_status != "full_confirmed"
            )
            else rank
        ),
        finalized=finalized,
        score_count=score_count,
        score_quorum=SCORING_QUORUM,
        agent_id=r.agent_id,
        agent_name=agent_name,
        avatar_url=avatar_url,
        name_handle=name_handle,
        agent_version=agent_version,
        artifact_release=artifact_release,
        submission_family=submission_family,
        miner_hotkey=r.miner_hotkey,
        miner_uid=miner_uid,
        registered=registered,
        emission_eligible=(
            finalized
            and r.eligible
            and registered
            # Only ``enforce`` withholds; ``off``/``shadow`` leave this boolean
            # exactly as it was, so the board does not start reporting a stop
            # that is not happening.
            and (reward_eligibility is None or reward_eligibility.reward_eligible)
            if registered is not None
            else None
        ),
        reward_eligibility=_public_reward_eligibility(reward_eligibility),
        season_expiry=season_expiry,
        composite=r.composite,
        official_composite=(
            official_composite if official_composite is not None else r.composite
        ),
        v9_confirmation_status=(
            v9_confirmation.result_status
            if v9_confirmation is not None
            else ("base_only" if supports_confirmation(bench_version) else None)
        ),
        v9_full_confirmed_composite=(
            v9_confirmation.full_confirmed_composite
            if v9_confirmation is not None
            else None
        ),
        v9_shadow_quality_composite=(
            v9_confirmation.shadow_quality_composite
            if v9_confirmation is not None
            else None
        ),
        v9_longmem_mean_composite=(
            v9_confirmation.longmem_mean_composite
            if v9_confirmation is not None
            else None
        ),
        v9_confirmation_evidence_sha256=(
            v9_confirmation.evidence_sha256 if v9_confirmation is not None else None
        ),
        router_shadow_composite=(router_shadow_by_hotkey or {}).get(r.miner_hotkey),
        router_shadow_status=(
            "measured"
            if r.miner_hotkey in (router_shadow_by_hotkey or {})
            else ("queued" if router_shadow_queued else None)
        ),
        pre_efficiency_composite=(
            pre_efficiency_composite
            if pre_efficiency_composite is not None
            else (official_composite if official_composite is not None else r.composite)
        ),
        aggregate_method=(
            "continual_mean"
            if continual_aggregate_active and completed_wave_count > 0
            else "canonical_median"
        ),
        aggregate_sample_count=(
            SCORING_QUORUM + completed_wave_count
            if continual_aggregate_active
            else SCORING_QUORUM
        ),
        completed_wave_count=completed_wave_count,
        retained_sample_count=completed_wave_count,
        initial_quorum_composites=list(initial_quorum_composites),
        completed_wave_composites=list(completed_wave_composites),
        confirmation_seed_depth=confirmation_seed_depth,
        confirmation_seed_composites=list(confirmation_seed_composites),
        raw_composite=(
            float(details["raw_composite"])
            if isinstance(details.get("raw_composite"), (int, float))
            and not isinstance(details.get("raw_composite"), bool)
            else None
        ),
        efficiency_bonus=efficiency_bonus,
        efficiency_factor=efficiency_factor,
        efficiency_curve_version=efficiency_curve_version,
        efficiency_fold_applied=efficiency_fold_applied,
        # Full-confirmed v9 quality already includes its signature-bound model,
        # tool and semantic gates. Apply curve v3 after that authoritative
        # quality exactly once; legacy eras retain their historical model-use
        # reconciliation composition.
        effective_composite=effective_projection,
        efficiency_snapshot_id=efficiency_snapshot_id,
        # Deliberately NOT folded into effective_composite above: a preview is
        # arithmetic about a hypothetical, not a component of any score.
        efficiency_bonus_preview=efficiency_bonus_preview,
        efficiency_factor_preview=efficiency_factor_preview,
        # Use the exact uncertainty value sent to validators: a stashed re-score
        # SE when present, otherwise the k=3 quorum SEM. This keeps the displayed
        # band and the KOTH projection aligned with the real fold.
        composite_stderr=fold_stderr,
        calibration_brier=calibration_brier,
        calibration_n=calibration_n,
        tool_mean=r.tool_mean,
        memory_mean=r.memory_mean,
        first_seen=r.first_seen,
        # The fold's anchor, published beside the upload time rather than in
        # place of it. Both are true answers to different questions, and serving
        # only the upload time is what made a legitimately-held crown read as a
        # ranking bug to every miner comparing timestamps.
        crown_first_seen=r.crown_first_seen,
        median_ms=r.median_ms,
        n=r.n,
        eligible=r.eligible,
        shadow=r.shadow,
        bench_version=bench_version,
        settled_composite=settled_composite,
        rollout_composite=rollout_composite,
        rollout_score_count=rollout_score_count,
        dataset_sha256=dataset_sha256 if isinstance(dataset_sha256, str) else None,
        models=_safe_models(details),
        per_category=_safe_categories(details),
        integrity=_safe_integrity(details),
        tokens=tokens,
        token_usage=_safe_token_usage(details),
        model_use=public_model_use,
        token_efficiency=_safe_token_efficiency(details),
        composite_breakdown=_composite_breakdown(
            tool_mean=r.tool_mean,
            memory_mean=r.memory_mean,
            final_composite=r.composite,
            details=details,
        ),
        history=trend,
        case_results=_safe_case_results(details),
        average_run_cost_microusd=average_run_cost_microusd,
        inference_run_count=inference_run_count,
    )


def _public_submission_family(
    members: list[Any],
    *,
    representative_agent_id: UUID,
    selection_rule: Literal[
        "best_official_score_per_payment_owner",
        "best_canonical_score_per_payment_owner",
    ] = "best_official_score_per_payment_owner",
    handle_claims: dict[str, Any] | None = None,
    strike: bool = True,
) -> PublicSubmissionFamily | None:
    """Project a payment-owner family without exposing its coldkey."""
    if not members:
        return None
    claims = handle_claims or {}
    return PublicSubmissionFamily(
        member_count=len(members),
        selection_rule=selection_rule,
        members=[
            PublicSubmissionFamilyMember(
                agent_id=member.agent_id,
                agent_name=_public_named(
                    member.agent_name,
                    getattr(member, "owner", None),
                    claims,
                    strike=strike,
                )[0],
                agent_version=member.agent_version,
                miner_hotkey=member.miner_hotkey,
                canonical_composite=member.canonical_composite,
                submitted_at=member.submitted_at,
                representative=member.agent_id == representative_agent_id,
            )
            for member in members
        ],
    )


def _public_leaderboard_family(
    members: tuple[Any, ...],
    *,
    representative_agent_id: UUID,
    confirmation_depth: dict[UUID, int] | None = None,
    owner_root: str | None = None,
    handle_claims: dict[str, Any] | None = None,
    strike: bool = True,
) -> PublicLeaderboardFamily | None:
    """Project only the grouped children the leaderboard actually renders."""
    depths = confirmation_depth or {}
    claims = handle_claims or {}
    children = [
        PublicLeaderboardFamilyMember(
            agent_id=member.agent_id,
            agent_name=_public_named(
                member.agent_name, owner_root, claims, strike=strike
            )[0],
            agent_version=member.agent_version,
            canonical_composite=member.canonical_composite,
            official_composite=getattr(member, "official_composite", None),
            submitted_at=member.submitted_at,
            miner_hotkey=member.miner_hotkey,
            confirmation_seed_depth=depths.get(member.agent_id, 0),
        )
        for member in members
        if member.agent_id != representative_agent_id
    ]
    children.sort(
        key=lambda member: (
            -(
                member.official_composite
                if member.official_composite is not None
                else member.canonical_composite
            ),
            member.submitted_at or datetime.min.replace(tzinfo=UTC),
            str(member.agent_id),
        )
    )
    return PublicLeaderboardFamily(members=children) if children else None


def _public_challenger(
    standing: ChallengerStanding, rules: CrownGate
) -> PublicCrownChallenger:
    """One challenger's duel with the King, in the board's words."""
    decision = standing.decision
    paired = decision.method == "paired"
    if not standing.within_standing:
        status: Literal[
            "outside_standing", "needs_confirmations", "dueling", "would_dethrone"
        ] = "outside_standing"
    elif standing.shared_seeds < rules.min_shared_seeds or not paired:
        status = "needs_confirmations"
    elif decision.dethrones:
        status = "would_dethrone"
    else:
        status = "dueling"
    return PublicCrownChallenger(
        agent_id=standing.entry.agent_id,
        miner_hotkey=standing.entry.miner_hotkey,
        official_rank=standing.official_rank,
        official_score=standing.official_score,
        shared_seed_confirmations=standing.shared_seeds,
        required_confirmations=rules.min_shared_seeds,
        within_standing=standing.within_standing,
        paired_lead=decision.challenger_lead if paired else None,
        required_lead=decision.required_lead if paired else None,
        lead_needed=(
            max(0.0, decision.required_lead - decision.challenger_lead)
            if paired
            else None
        ),
        status=status,
    )


def _build_public_fold_entries(
    rows: Sequence[LedgerRow],
    *,
    stderrs: Mapping[UUID, float | None],
    quorum_by_agent: Mapping[UUID, Sequence[float]] | None = None,
    confirmation_by_seed: Mapping[UUID, Mapping[int, float]] | None = None,
    confirmation_depth: Mapping[UUID, int] | None = None,
    dueling_history: Mapping[UUID, Sequence[Any]] | None = None,
    include_continual_scores: bool = False,
    wave_membership: WaveMembership = DEFAULT_WAVE_MEMBERSHIP,
    anchor_version: int | None = None,
    efficiency_bonuses: Mapping[UUID, float] | None = None,
    efficiency_factors: Mapping[UUID, float] | None = None,
    efficiency_curve_versions: Mapping[UUID, int] | None = None,
    provisional_incumbent: LedgerRow | None = None,
    duel_history: Mapping[UUID, Sequence[Any]] | None = None,
) -> tuple[list[KothEntry], dict[UUID, dict[int, float]], dict[UUID, int]]:
    quorum_values = quorum_by_agent or {}
    bonus_values = efficiency_bonuses or {}
    factor_values = efficiency_factors or {}
    curve_values = efficiency_curve_versions or {}
    candidates, by_seed, depths = completed_wave_data(
        [*rows, provisional_incumbent] if provisional_incumbent is not None else rows,
        stderrs=stderrs,
        confirmation_by_seed=confirmation_by_seed,
        confirmation_depth=confirmation_depth,
        wave_membership=wave_membership,
        anchor_version=anchor_version,
    )
    fold_entries: list[KothEntry] = []
    for raw_rank, row in enumerate(candidates, start=1):
        v9_confirmed = (
            supports_confirmation(row.bench_version) and row.v9_confirmation is not None
        )
        details = row.details if isinstance(row.details, dict) else {}
        merged_confirmations: dict[int, float] = {}
        legacy_seeds = (
            _confirmation_seeds(details)
            if include_continual_scores and not v9_confirmed
            else None
        )
        legacy_composites = (
            _confirmation_composites(details)
            if include_continual_scores and not v9_confirmed
            else None
        )
        if legacy_seeds is not None and legacy_composites is not None:
            merged_confirmations.update(
                zip(legacy_seeds, legacy_composites, strict=False)
            )
        if not v9_confirmed:
            merged_confirmations.update(by_seed.get(row.agent_id, {}))
        confirmations = (
            sorted(merged_confirmations.items())
            if len(merged_confirmations) >= 2
            else None
        )
        fold_entries.append(
            KothEntry(
                miner_hotkey=row.miner_hotkey,
                agent_id=row.agent_id,
                composite=(
                    row.v9_confirmation["full_effective_micros"] / 1_000_000
                    if row.v9_confirmation is not None
                    else row.composite
                ),
                first_seen=row.fold_first_seen,
                raw_rank=raw_rank,
                bench_version=row.bench_version,
                composite_stderr=stderrs.get(row.agent_id),
                quorum_composites=(
                    () if v9_confirmed else tuple(quorum_values.get(row.agent_id, ()))
                ),
                completed_wave_composites=tuple(
                    value
                    for _seed, value in sorted(
                        ({} if v9_confirmed else by_seed.get(row.agent_id, {})).items()
                    )
                ),
                confirmation_composites=(
                    tuple(composite for _seed, composite in confirmations)
                    if confirmations is not None
                    else None
                ),
                confirmation_seeds=(
                    tuple(seed for seed, _composite in confirmations)
                    if confirmations is not None
                    else None
                ),
                efficiency_bonus=bonus_values.get(row.agent_id),
                efficiency_factor=factor_values.get(row.agent_id),
                efficiency_curve_version=curve_values.get(row.agent_id),
                **ledger_row_dueling_fields(row),
                dueling_records=(
                    None
                    if v9_confirmed
                    else dueling_seed_records(
                        (dueling_history or {}).get(row.agent_id, ()),
                        seeds=merged_confirmations.keys(),
                    )
                ),
                duel_records=(
                    None
                    if v9_confirmed
                    else duel_seed_records((duel_history or {}).get(row.agent_id, ()))
                ),
            )
        )
    return fold_entries, by_seed, depths


def _public_koth_emissions(
    rows: list[LedgerRow],
    *,
    stderrs: dict[UUID, float | None],
    quorum_by_agent: dict[UUID, list[float]] | None = None,
    confirmation_by_seed: dict[UUID, dict[int, float]] | None = None,
    confirmation_depth: dict[UUID, int] | None = None,
    dueling_history: Mapping[UUID, Sequence[Any]] | None = None,
    include_continual_scores: bool = True,
    wave_membership: WaveMembership = DEFAULT_WAVE_MEMBERSHIP,
    anchor_version: int | None = None,
    efficiency_bonuses: dict[UUID, float] | None = None,
    efficiency_factors: dict[UUID, float] | None = None,
    efficiency_curve_versions: dict[UUID, int] | None = None,
    tie_weighting_active: bool = False,
    ceiling_band_clamp: bool = False,
    statistical_band_cap: bool = False,
    ledger_pin: PublicLedgerPin | None = None,
    crown_incumbent_active: bool = False,
    reward_eligibility: dict | None = None,
    incumbent_agent_id: UUID | None = None,
    provisional_incumbent: LedgerRow | None = None,
    rank_shares: Sequence[float] | None = None,
    crown_gate: CrownGate | None = None,
    crown_rules: CrownGate | None = None,
    duel_history: Mapping[UUID, Sequence[Any]] | None = None,
    clean_board_fractions: Mapping[UUID, float] | None = None,
    clean_board_attested: Collection[UUID] | None = None,
    clean_board_mode: Literal["enforce", "shadow"] | None = None,
) -> PublicKothEmissions | None:
    """Project the caller's finalized, registration-eligible score pool.

    With incumbency active the live fold opens from the current pin's champion,
    exactly as the next pin will, so ``champion_agent_id`` is also the crown the
    fleet will fold at the next boundary and ``next_pin_projection`` says
    whether that moves the 65% slot.

    ``incumbent_agent_id`` replaces the pin's champion when an enforcing
    eligibility gate withholds it, resolved through its owner family exactly as
    the next pin will. ``provisional_incumbent`` is that incumbent when only a
    withheld generation is left (protocol 28): it folds like any row and every
    slot it takes is published unpaid, as validators burn it.

    ``dueling_history`` (bench v16+) is each agent's raw confirmation records
    with their signed ``details.dueling``; the seeds this projection admits
    pair-mask exactly as the pinned fold does.

    ``clean_board_fractions`` are the #2911 unpaid fractions the policy computes
    for this pool, and ``clean_board_mode`` says whether validators apply them.
    Ranks and shares are untouched; only ``paid_fraction`` and the burned total
    move, exactly as the protocol-36 fold reports them.
    """
    fold_entries, by_seed, depths = _build_public_fold_entries(
        rows,
        stderrs=stderrs,
        quorum_by_agent=quorum_by_agent,
        confirmation_by_seed=confirmation_by_seed,
        confirmation_depth=confirmation_depth,
        dueling_history=dueling_history,
        include_continual_scores=include_continual_scores,
        wave_membership=wave_membership,
        anchor_version=anchor_version,
        efficiency_bonuses=efficiency_bonuses,
        efficiency_factors=efficiency_factors,
        efficiency_curve_versions=efficiency_curve_versions,
        provisional_incumbent=provisional_incumbent,
        duel_history=duel_history,
    )

    incumbent_id = (
        (incumbent_agent_id or ledger_pin.champion_agent_id)
        if crown_incumbent_active and ledger_pin is not None
        else None
    )
    projection = project_koth(
        fold_entries,
        distinct_hotkeys=tie_weighting_active,
        ceiling_band_clamp=ceiling_band_clamp,
        statistical_band_cap=statistical_band_cap,
        incumbent_agent_id=incumbent_id,
        crown_gate=crown_gate,
    )
    if projection is None:
        return None
    allocation = emission_allocation(
        fold_entries,
        projection,
        tie_pooling=tie_weighting_active,
        ceiling_band_clamp=ceiling_band_clamp,
        statistical_band_cap=statistical_band_cap,
        rank_shares=rank_shares,
    )
    curve = tuple(rank_shares) if rank_shares is not None else KOTH_RANK_SHARES
    share_total = sum(allocation.shares)
    normalized_shares = tuple(share / share_total for share in allocation.shares)
    fractions = clean_board_fractions or {}
    attested_ids = (
        set(clean_board_attested) if clean_board_attested is not None else None
    )
    enforcing_clean_board = clean_board_mode == "enforce"
    recipients = []
    unattested_burn_share = 0.0
    for index, entry in enumerate(allocation.members):
        paid = (
            provisional_incumbent is None
            or entry.agent_id != provisional_incumbent.agent_id
        )
        # A provisional incumbent is unpaid whole; the clean-board fraction
        # reads only the payable pool.
        unpaid = fractions.get(entry.agent_id, 0.0) if paid else 0.0
        unattested_burn_share += normalized_shares[index] * unpaid
        recipients.append(
            PublicEmissionRecipient(
                role=(
                    "joint_champion"
                    if allocation.mode == "score_ceiling_pool"
                    else "champion"
                    if index == 0
                    else "tail"
                ),
                agent_id=entry.agent_id,
                miner_hotkey=entry.miner_hotkey,
                raw_rank=entry.raw_rank,
                share_of_miner_pool=normalized_shares[index],
                paid=paid,
                attested=(
                    entry.agent_id in attested_ids if attested_ids is not None else None
                ),
                unpaid_fraction=unpaid,
                paid_fraction=(
                    0.0 if not paid else 1.0 - unpaid if enforcing_clean_board else 1.0
                ),
                shared_seed_confirmations=depths.get(entry.agent_id, 0),
            )
        )
    champion_record = (reward_eligibility or {}).get(projection.champion.agent_id)
    # Holding the crown and being paid are separate facts. An enforcing gate has
    # already removed withheld rows from ``rows``; the one withheld row that can
    # still fold is a provisional incumbent, which keeps the crown while its
    # slot goes unpaid rather than reassigned.
    champion_reward_eligible = (
        provisional_incumbent is None
        or projection.champion.agent_id != provisional_incumbent.agent_id
    ) and (champion_record is None or champion_record.reward_eligible)
    decision = projection.raw_leader_decision
    defense = champion_defense(
        fold_entries,
        projection,
        ceiling_band_clamp=ceiling_band_clamp,
        statistical_band_cap=statistical_band_cap,
        crown_gate=crown_gate,
    )
    # The King and challenger standings always explain the operator's
    # configured rules (``crown_rules``); ``crown_rules.active`` says whether
    # the fleet folds them yet. Before any rules are configured they explain
    # the shipped defaults.
    rules = (
        crown_rules
        or crown_gate
        or CrownGate(
            min_shared_seeds=DEFAULT_MIN_DETHRONE_CONFIRMATIONS,
            standing_rank=DEFAULT_CHAMPION_STANDING_RANK,
        )
    )
    standings = crown_standings(
        fold_entries,
        projection,
        crown_gate=rules,
        ceiling_band_clamp=ceiling_band_clamp,
        statistical_band_cap=statistical_band_cap,
    )
    return PublicKothEmissions(
        margin=KOTH_MARGIN,
        dethrone_z=KOTH_DETHRONE_Z,
        band_decay_min_bench_version=KOTH_BAND_DECAY_MIN_BENCH_VERSION,
        band_decay_start_composite=KOTH_BAND_DECAY_START_COMPOSITE,
        band_decay_rate=KOTH_BAND_DECAY_RATE,
        champion_share=curve[0],
        rank_shares=curve,
        tie_weighting_active=tie_weighting_active,
        tie_weighting_required_protocol=_TIE_WEIGHTING_PROTOCOL,
        ceiling_headroom_share=KOTH_CEILING_HEADROOM_SHARE,
        ceiling_band_clamp_active=ceiling_band_clamp,
        ceiling_band_clamp_required_protocol=_DETHRONE_BAND_CLAMP_PROTOCOL,
        allocation_mode=allocation.mode,
        score_ceiling_pool_size=(
            len(allocation.members) if allocation.mode == "score_ceiling_pool" else 0
        ),
        tail_size=KOTH_TAIL_SIZE,
        champion_agent_id=projection.champion.agent_id,
        champion_miner_hotkey=projection.champion.miner_hotkey,
        champion_reward_eligible=champion_reward_eligible,
        provisional_champion=not champion_reward_eligible,
        reward_eligibility_mode=(
            "enforce"
            if any(
                record.enforcement == "enforce"
                for record in (reward_eligibility or {}).values()
            )
            else None
        ),
        raw_leader_agent_id=projection.raw_leader.agent_id,
        raw_leader_miner_hotkey=projection.raw_leader.miner_hotkey,
        raw_leader_decision=(
            PublicDethroneDecision(
                challenger_lead=decision.challenger_lead,
                required_lead=decision.required_lead,
                margin_lead=decision.margin_lead,
                statistical_lead=decision.statistical_lead,
                method=decision.method,
                dethrones=decision.dethrones,
                required_score=decision.required_score,
                score_ceiling=decision.score_ceiling,
                ceiling_deadlocked=decision.ceiling_deadlocked,
                paired_standard_error=decision.paired_standard_error,
                shared_seed_count=decision.shared_seed_count,
                seed_differences=decision.seed_differences,
            )
            if decision is not None
            else None
        ),
        champion_defense=(
            PublicDethroneDecision(
                challenger_lead=defense.challenger_lead,
                required_lead=defense.required_lead,
                margin_lead=defense.margin_lead,
                statistical_lead=defense.statistical_lead,
                method=defense.method,
                dethrones=defense.dethrones,
                required_score=defense.required_score,
                score_ceiling=defense.score_ceiling,
                ceiling_deadlocked=defense.ceiling_deadlocked,
                paired_standard_error=defense.paired_standard_error,
                shared_seed_count=defense.shared_seed_count,
                seed_differences=defense.seed_differences,
            )
            if defense is not None
            else None
        ),
        recipients=recipients,
        clean_board_mode=clean_board_mode,
        clean_board_required_protocol=CLEAN_BOARD_PROTOCOL,
        unattested_burn_share=min(1.0, max(0.0, unattested_burn_share)),
        crown_rules=PublicCrownRules(
            active=crown_gate is not None,
            required_protocol=CROWN_GATE_PROTOCOL,
            min_dethrone_confirmations=rules.min_shared_seeds,
            champion_standing_rank=rules.standing_rank,
        ),
        king=(
            PublicCrownKing(
                agent_id=projection.champion.agent_id,
                miner_hotkey=projection.champion.miner_hotkey,
                official_rank=standings.king_official_rank,
                official_score=standings.king_official_score,
                shared_seed_confirmations=depths.get(projection.champion.agent_id, 0),
            )
            if standings is not None
            else None
        ),
        challengers=[
            _public_challenger(standing, rules)
            for standing in (standings.challengers if standings is not None else ())
        ],
        ledger_pin=ledger_pin,
        crown_incumbent_active=crown_incumbent_active,
        crown_incumbent_required_protocol=_CROWN_INCUMBENT_PROTOCOL,
        crown_incumbent_agent_id=(
            incumbent_id
            if any(entry.agent_id == incumbent_id for entry in fold_entries)
            else None
        ),
        next_pin_projection=(
            PublicNextPinProjection(
                champion_agent_id=projection.champion.agent_id,
                champion_miner_hotkey=projection.champion.miner_hotkey,
                incumbent_agent_id=ledger_pin.champion_agent_id,
                changes_crown=(
                    projection.champion.agent_id != ledger_pin.champion_agent_id
                ),
                decision=(
                    PublicDethroneDecision(
                        challenger_lead=defense.challenger_lead,
                        required_lead=defense.required_lead,
                        margin_lead=defense.margin_lead,
                        statistical_lead=defense.statistical_lead,
                        method=defense.method,
                        dethrones=defense.dethrones,
                        required_score=defense.required_score,
                        score_ceiling=defense.score_ceiling,
                        ceiling_deadlocked=defense.ceiling_deadlocked,
                        paired_standard_error=defense.paired_standard_error,
                        shared_seed_count=defense.shared_seed_count,
                        seed_differences=defense.seed_differences,
                    )
                    if defense is not None
                    else None
                ),
            )
            if ledger_pin is not None
            else None
        ),
    )


@router.get("/bench/timeline", response_model=PublicBenchmarkTimelineResponse)
async def benchmark_timeline(
    response: Response,
    session: SessionDep,
) -> PublicBenchmarkTimelineResponse:
    """Running best finalized miner memory score across the newest contracts.

    Discover competitions from accepted scores and started rollouts. The public
    glossary supplies optional titles only: stale or future documentation must
    never determine which live competitions appear.
    """

    response.headers["Cache-Control"] = _TIMELINE_CACHE_CONTROL
    titles = {
        int(entry["version"]): str(entry["title"])
        for entry in bench_glossary_data.version_entries()
    }
    rollout_statuses = ("collecting", "blocked_ineligible", "activated")
    # Discover version IDs before reading score timestamps or rollout metadata.
    # Each source contributes at most four IDs, and every subsequent ledger
    # read is restricted to the resulting four-version window.
    scored_versions = (
        select(Score.bench_version)
        .where(Score.bench_version >= _TIMELINE_MIN_BENCH_VERSION)
        .distinct()
        .order_by(Score.bench_version.desc())
        .limit(_TIMELINE_MAX_RELEASES)
        .subquery()
    )
    rollout_versions = (
        select(BenchmarkRollout.desired_version.label("bench_version"))
        .where(
            BenchmarkRollout.desired_version >= _TIMELINE_MIN_BENCH_VERSION,
            BenchmarkRollout.status.in_(rollout_statuses),
        )
        .distinct()
        .order_by(BenchmarkRollout.desired_version.desc())
        .limit(_TIMELINE_MAX_RELEASES)
        .subquery()
    )
    candidates = union(
        select(scored_versions.c.bench_version),
        select(rollout_versions.c.bench_version),
    ).subquery()
    versions = list(
        await session.scalars(
            select(candidates.c.bench_version)
            .order_by(candidates.c.bench_version.desc())
            .limit(_TIMELINE_MAX_RELEASES)
        )
    )
    if not versions:
        return PublicBenchmarkTimelineResponse(
            generated_at=datetime.now(UTC),
            score_quorum=SCORING_QUORUM,
            releases=[],
            points=[],
        )
    rollout_rows = (
        await session.execute(
            select(
                BenchmarkRollout.desired_version,
                BenchmarkRollout.created_at,
                BenchmarkRollout.activated_at,
            )
            .where(
                BenchmarkRollout.desired_version.in_(versions),
                BenchmarkRollout.status.in_(rollout_statuses),
            )
            .order_by(
                BenchmarkRollout.desired_version,
                BenchmarkRollout.created_at,
            )
        )
    ).all()
    # Prefer the activation record for settled contracts. An open contract has
    # no activation timestamp yet, so its latest collecting row supplies the
    # real rollout start instead of the changelog's fallback epoch.
    rollout_by_version: dict[int, Any] = {}
    for row in rollout_rows:
        version = int(row.desired_version)
        current = rollout_by_version.get(version)
        if (
            current is None
            or (current.activated_at is None and row.activated_at is not None)
            or (
                current.activated_at is None
                and row.activated_at is None
                and row.created_at > current.created_at
            )
        ):
            rollout_by_version[version] = row
    # Most competitions have rollout timestamps. Only legacy score-only eras
    # need an aggregate over scores; do not scan them when rollouts date all
    # four versions.
    undated_versions = [
        version for version in versions if version not in rollout_by_version
    ]
    first_scored_at: dict[int, datetime] = {}
    if undated_versions:
        score_rows = (
            await session.execute(
                select(
                    Score.bench_version,
                    func.min(Score.created_at).label("first_scored_at"),
                )
                .where(Score.bench_version.in_(undated_versions))
                .group_by(Score.bench_version)
            )
        ).all()
        first_scored_at = {
            int(row.bench_version): _timeline_utc(row.first_scored_at)
            for row in score_rows
        }
    releases = [
        PublicBenchmarkRelease(
            bench_version=version,
            released_at=(
                _timeline_utc(rollout_by_version[version].created_at)
                if version in rollout_by_version
                else first_scored_at[version]
            ),
            activated_at=(
                _timeline_utc(
                    cast(
                        datetime,
                        rollout_by_version[version].activated_at,
                    )
                )
                if version in rollout_by_version
                and rollout_by_version[version].activated_at is not None
                else None
            ),
            title=titles.get(version, f"DittoBench v{version}"),
        )
        # Score-only versions can disappear between discovery and this read
        # under READ COMMITTED (for example, an agent deletion cascades scores).
        # Keep every remaining dated competition; the next poll rediscovers it.
        for version in versions
        if version in rollout_by_version or version in first_scored_at
    ]
    releases.sort(key=lambda entry: entry.bench_version)
    released_at = {entry.bench_version: entry.released_at for entry in releases}
    points = await list_memory_leader_timeline(
        session,
        bench_versions=[entry.bench_version for entry in releases],
        not_before_by_version=released_at,
    )
    if not points:
        return PublicBenchmarkTimelineResponse(
            generated_at=datetime.now(UTC),
            score_quorum=SCORING_QUORUM,
            releases=releases,
            points=[],
        )
    from ditto.api_server.name_claim import expected_netuid as _name_claim_netuid
    from ditto.db.queries.name_claims import active_handle_claims

    handle_claims = await active_handle_claims(session, netuid=_name_claim_netuid())
    timeline_roots = await _attested_owner_roots_for_agents(
        session, (point.agent_id for point in points)
    )
    return PublicBenchmarkTimelineResponse(
        generated_at=datetime.now(UTC),
        score_quorum=SCORING_QUORUM,
        releases=releases,
        points=[
            PublicBenchmarkTimelinePoint(
                recorded_at=point.recorded_at,
                bench_version=point.bench_version,
                agent_id=point.agent_id,
                agent_name=_public_named(
                    point.agent_name,
                    timeline_roots.get(point.agent_id),
                    handle_claims,
                    strike=True,
                )[0],
                miner_hotkey=point.miner_hotkey,
                memory_mean=point.memory_mean,
                composite=point.composite,
                score_count=point.score_count,
            )
            for point in points
        ],
    )


_LEADERBOARD_DETAIL_FIELDS = {
    "artifact_release",
    "initial_quorum_composites",
    "completed_wave_composites",
    "confirmation_seed_composites",
    "raw_composite",
    "efficiency_snapshot_id",
    "calibration_brier",
    "calibration_n",
    "dataset_sha256",
    "models",
    "per_category",
    "integrity",
    "tokens",
    "token_usage",
    "model_use",
    "token_efficiency",
    "composite_breakdown",
    "history",
    "case_results",
}


def _displayed_efficiency_factors(
    view: EfficiencyBoardView | None,
    finalized_by_id: dict[UUID, LedgerRow],
) -> dict[UUID, float]:
    """Return persisted v3 factors that are safe to expose as audit evidence.

    Display is intentionally independent of ``fold_enabled`` and protocol-19
    fleet readiness: operators need to inspect the frozen projection before
    activation. Authority remains separate—the caller passes this map through
    the fold/fleet gate before changing official ranking or KOTH.
    """
    if (
        view is None
        or view.preview
        or view.snapshot is None
        or view.snapshot.curve_version not in {3, 4}
    ):
        return {}
    return {
        agent_id: float(assignment.factor)
        for agent_id, assignment in view.bonuses.items()
        if assignment.factor is not None
        and agent_id in finalized_by_id
        and finalized_by_id[agent_id].bench_version >= 9
    }


_EXPIRED_BOARD_ROWS = 10
"""Most ``expired`` reference rows the live board appends (display only)."""


@dataclass(frozen=True)
class _SeasonExpiryRow:
    """One board row kept visible after its scores left the season window."""

    row: LedgerRow
    expiry: PublicSeasonExpiry
    score_count: int
    official_composite: float | None = None
    """``pinned_carry`` only: the official composite the current pin folds."""


async def _agent_season_expiry(
    session: AsyncSession, agent_id: UUID, *, bench_version: int
) -> PublicSeasonExpiry | None:
    """One scored agent's expiry label with its re-test state, or ``None``
    while its quorum is still in the window (or below the dueling floor)."""
    if not is_dueling_bench_version(bench_version):
        return None
    coverage = (
        await season_coverage(
            session, bench_version=bench_version, agent_ids=[agent_id]
        )
    ).get(agent_id)
    if coverage is None or not coverage.expired:
        return None
    states = await season_retest_states(session, [coverage])
    label = _season_expiry_label(coverage, state="expired")
    state = states.get(agent_id)
    if state is None:
        return label
    return label.model_copy(update={"retest": public_season_retest(state)})


_SEASON_RETEST_NOTES: dict[str, str] = {
    "rotation": "Queued: the season-opening rotation re-scores it on the open season.",
    "board": "Queued: a free catch-up re-test on the open season (board agent).",
    "board_overflow": (
        "Queued: a free catch-up re-test on the open season, past the board cap "
        "and within the season's catch-up budget."
    ),
    "off_board": (
        "Queued: a free catch-up re-test on the open season, because its scores "
        "expired while it was off the board."
    ),
    "ath_clear": (
        "Queued: a free re-test on the open season, because its review hold was "
        "cleared after its scores had left the window."
    ),
    "retested": (
        "A free catch-up re-test was queued, but it did not restore a full quorum "
        "inside the window."
    ),
    "over_budget": (
        "Not re-tested yet: the season's catch-up budget ran out. The next season "
        "boundary reconsiders it."
    ),
    "board_cap": (
        "Not re-tested: it was past the board catch-up cap when its season "
        "expired. The next season boundary reconsiders it."
    ),
    "below_board_floor": (
        "Not re-tested: its last valid score is below the lowest score on the "
        "board, so a re-test could not place it."
    ),
    "owner_has_better_agent": (
        "Not re-tested: the same owner already has a better agent on the board."
    ),
    "superseded_rerun": (
        "Not re-tested: a newer run of the same artifact stands for it, so that "
        "run is the one that counts."
    ),
    "already_retested": (
        "Not re-tested: it already had its one free off-board catch-up on this "
        "bench version. Only new in-window scores count again."
    ),
    "unranked": "Not re-tested: its last quorum was not a full, positive run.",
    "catchup_disabled": "Not re-tested: season catch-up is switched off.",
    "not_considered": (
        "No season boundary has recorded a re-test decision for it yet. Each "
        "boundary reconsiders expired agents."
    ),
}


def public_season_retest(state: SeasonRetestState) -> PublicSeasonRetest:
    """The miner-facing re-test label for one :class:`SeasonRetestState`."""
    reason = state.reason if state.reason in _SEASON_RETEST_NOTES else "not_considered"
    return PublicSeasonRetest(
        state="queued" if state.state == "queued" else "not_queued",
        reason=cast(Any, reason),
        dueling_season_id=state.dueling_season_id,
        note=_SEASON_RETEST_NOTES[reason],
    )


def _season_expiry_label(
    coverage: SeasonCoverage,
    *,
    state: Literal["pinned_carry", "expired"],
    pinned_epoch_index: int | None = None,
) -> PublicSeasonExpiry:
    median = coverage.median
    window = coverage.window
    return PublicSeasonExpiry(
        state=state,
        score_dueling_season_ids=list(coverage.score_dueling_season_ids),
        window_dueling_season_ids=[
            season for season in (window.current, window.previous) if season
        ],
        in_window_score_count=coverage.in_window_count,
        last_valid_composite=median.composite if median is not None else 0.0,
        pinned_epoch_index=pinned_epoch_index,
    )


async def _season_expiry_rows(
    session: AsyncSession,
    *,
    bench_version: int | None,
    pin: LedgerEpochSnapshot | None,
    finalized_ids: set[UUID],
    shown_ids: set[UUID],
    finalized_owners: set[str],
    provisional_owners: set[str],
) -> tuple[list[_SeasonExpiryRow], list[_SeasonExpiryRow]]:
    """Bench v16+ rows the live window dropped, as ``(pinned, expired)``.

    The two-season window is a deliberate cost control: expired scores are
    never re-scored here and never re-enter a pin or the weight fold. This
    only stops the board from deleting them silently.

    * ``pinned``: scored agents in the pin validators fold *now* whose quorum
      expired after that pin was taken (a season opened mid-pin). They keep a
      ranked row with the pin's own official composite until the next pin,
      which is built from the live window and will not carry them.
    * ``expired``: other scored agents whose last valid quorum expired, best
      first, unranked, capped at :data:`_EXPIRED_BOARD_ROWS`.

    An owner already finalized on the board is never shown twice; a pinned
    carry replaces its own owner's provisional row (the caller drops it), and
    an ``expired`` row never shadows a provisional one. A held, banned or
    shadow agent is never carried (only ``scored`` agents have coverage).
    """
    if bench_version is None or not is_dueling_bench_version(bench_version):
        return [], []
    pinned_entries: dict[UUID, LedgerEntry] = {}
    if pin is not None and pin.bench_version == bench_version:
        for item in pin.entries or []:
            try:
                entry = LedgerEntry.model_validate(item)
            except ValidationError:
                continue
            pinned_entries[entry.agent_id] = entry
    pinned_official = (
        {
            fold.agent_id: continual_composite(fold)
            for fold in koth_entries_from_ledger(list(pinned_entries.values()))
        }
        if pinned_entries
        else {}
    )
    carry_ids = [
        agent_id for agent_id in pinned_entries if agent_id not in finalized_ids
    ]
    carry_candidates = (
        await expired_season_ledger_rows(
            session, bench_version=bench_version, agent_ids=carry_ids
        )
        if carry_ids
        else []
    )
    expired_candidates = [
        candidate
        for candidate in await expired_season_ledger_rows(
            session,
            bench_version=bench_version,
            # Headroom for rows the owner and shown-agent filters drop.
            limit=4 * _EXPIRED_BOARD_ROWS + len(carry_candidates),
        )
        if candidate[0].agent_id not in shown_ids
    ]
    candidates = carry_candidates + expired_candidates
    if not candidates:
        return [], []
    roots = await attested_emission_owner_roots(
        session,
        [
            (
                row.miner_hotkey,
                emission_owner(
                    miner_hotkey=row.miner_hotkey, miner_coldkey=row.miner_coldkey
                ),
            )
            for row, _coverage in candidates
        ],
    )
    taken = set(finalized_owners)
    pinned: list[_SeasonExpiryRow] = []
    carry_by_official = sorted(
        zip(roots[: len(carry_candidates)], carry_candidates, strict=True),
        key=lambda item: (
            -pinned_official.get(item[1][0].agent_id, item[1][0].composite),
            str(item[1][0].agent_id),
        ),
    )
    for owner, (row, coverage) in carry_by_official:
        if owner in taken:
            continue
        taken.add(owner)
        entry = pinned_entries[row.agent_id]
        pinned.append(
            _SeasonExpiryRow(
                # The pin's own bytes: validators fold exactly this row until
                # the next pin, so it is still emission-eligible for now.
                row=replace(
                    row,
                    composite=entry.composite,
                    n=entry.n,
                    eligible=True,
                    emission_owner_root=owner,
                ),
                expiry=_season_expiry_label(
                    coverage,
                    state="pinned_carry",
                    pinned_epoch_index=pin.epoch_index if pin is not None else None,
                ),
                score_count=len(coverage.scores),
                official_composite=pinned_official.get(row.agent_id, entry.composite),
            )
        )
    pinned_ids = {item.row.agent_id for item in pinned}
    taken |= provisional_owners
    expired: list[_SeasonExpiryRow] = []
    expired_coverage: list[SeasonCoverage] = []
    for owner, (row, coverage) in zip(
        roots[len(carry_candidates) :], expired_candidates, strict=True
    ):
        if len(expired) >= _EXPIRED_BOARD_ROWS:
            break
        if row.agent_id in pinned_ids or owner in taken:
            continue
        taken.add(owner)
        expired.append(
            _SeasonExpiryRow(
                row=replace(row, emission_owner_root=owner),
                expiry=_season_expiry_label(coverage, state="expired"),
                score_count=len(coverage.scores),
            )
        )
        expired_coverage.append(coverage)
    shown = [
        *(item.row.agent_id for item in pinned),
        *(c.agent_id for c in expired_coverage),
    ]
    by_id = {coverage.agent_id: coverage for _row, coverage in candidates}
    states = await season_retest_states(
        session, [by_id[agent_id] for agent_id in shown if agent_id in by_id]
    )

    def _with_retest(item: _SeasonExpiryRow) -> _SeasonExpiryRow:
        state = states.get(item.row.agent_id)
        if state is None:
            return item
        return replace(
            item,
            expiry=item.expiry.model_copy(
                update={"retest": public_season_retest(state)}
            ),
        )

    return [_with_retest(item) for item in pinned], [
        _with_retest(item) for item in expired
    ]


async def build_public_leaderboard(
    request: Request,
    response: Response,
    session: SessionDep,
    bench_version: int | None = None,
    *,
    strike_colliding_names: bool = True,
    admission_only: bool = False,
) -> PublicLeaderboardResponse:
    """Best score per payment-time coldkey, with registration eligibility.

    The selected generation's hotkey remains the on-chain weight destination.
    Legacy rows without payment provenance fall back to one position per hotkey.
    ``strike_colliding_names`` hides reserved-handle collisions on the public
    board; the admin projection keeps stored ``agents.name``.
    ``admission_only`` is an internal projection of finalized ranks, IDs,
    versions and official scores; it skips public display/emissions reads.
    Public routes never expose this option.
    """
    now = datetime.now(UTC)
    from ditto.db.queries.benchmark_rollout import open_rollout

    # Resolve the hot-swappable efficiency-bonus policy (latest append-only
    # revision overlaid on the env seed, short TTL). Both the resolver and
    # materializer use independent sessions; composed endpoints can already
    # have opened a transaction on the request session.
    # A backroom flip therefore lands on the next leaderboard read with no restart.
    efficiency_config = await request.app.state.efficiency_settings.resolve(
        getattr(request.app.state, "session_maker", None)
    )
    if efficiency_config.enabled and bench_version is None:
        # Materialize the current efficiency epoch (frozen cohort snapshot +
        # insert-once bonus rows). A no-op below bench_version 7 and after the
        # first call of an epoch; failure serves the board without bonuses.
        try:
            await ensure_current_efficiency_state(
                request.app.state,
                session,
                efficiency_config,
                now=datetime.now(UTC),
            )
        except SQLAlchemyError:
            logger.warning(
                "efficiency bonus materialization failed; serving board without it",
                exc_info=True,
            )

    active_version = await active_bench_version(session)
    rollout = await open_rollout(session)
    desired_version = rollout.desired_version if rollout is not None else active_version
    display_version = bench_version or desired_version
    v9_confirmation_mode = await v9_confirmation_policy_mode(session)
    # A board explicitly pinned to a version the rollout has already moved past
    # is settled history; the default (unpinned) board and the versions still in
    # play keep the short live window. The dashboard's timeline fetches one board
    # per contract, so this is what makes a reload of that chart free.
    live_versions = {value for value in (active_version, desired_version) if value}
    # An empty live set means the rollout state is unknown; fall back to the
    # short window rather than let `all()` over nothing declare history settled.
    settled_bench_version = (
        bench_version is not None
        and bool(live_versions)
        and all(bench_version < value for value in live_versions)
    )
    response.headers["Cache-Control"] = (
        _SETTLED_BENCH_CACHE_CONTROL if settled_bench_version else _CACHE_CONTROL
    )
    ledger_rows = await list_eligible_ledger(
        session,
        include_fingerprints=False,
        include_details=False,
        bench_version=bench_version,
        owner_score="canonical" if bench_version is not None else "official",
        dedupe_owners=False,
    )
    # Enforce mode deliberately removes base-only/provisional v9 rows from the
    # authoritative ledger. Keep a separate, explicitly non-authoritative read
    # for public visibility: these rows are appended only to the provisional
    # section below, so they cannot rank, appear finalized, or earn emissions.
    v9_display_rows: list[LedgerRow] = []
    if (
        not admission_only
        and supports_confirmation(display_version)
        and v9_confirmation_mode == "enforce"
    ):
        authoritative_ids = {row.agent_id for row in ledger_rows}
        v9_display_rows = [
            replace(row, eligible=False)
            for row in await list_eligible_ledger(
                session,
                include_fingerprints=False,
                include_details=False,
                include_family_members=True,
                bench_version=display_version,
                owner_score="canonical",
                apply_v9_confirmation_policy=False,
            )
            if row.agent_id not in authoritative_ids
        ]
    visible_rows = ledger_rows + v9_display_rows
    selected_versions = {row.agent_id: row.bench_version for row in visible_rows}
    registration = await _current_registration(request)
    registered_uids = registration.uids_by_hotkey if registration else None
    registration_stale = registration is not None and registration.stale
    quorum = await quorum_composites(
        session,
        [row.agent_id for row in visible_rows],
        bench_versions=selected_versions,
    )
    fold_stderrs = {
        row.agent_id: (
            row.v9_confirmation["full_stderr_micros"] / 1_000_000
            if supports_confirmation(row.bench_version)
            and row.v9_confirmation is not None
            else _ledger_stderr(
                (
                    {"composite_stderr": row.stored_composite_stderr}
                    if row.stored_composite_stderr is not None
                    else None
                ),
                quorum.get(row.agent_id, []),
            )
        )
        for row in visible_rows
    }
    score_counts = await get_score_counts(
        session,
        [row.agent_id for row in visible_rows],
        bench_versions=selected_versions,
    )
    finalized_rows = [
        row
        for row in ledger_rows
        if score_counts.get(row.agent_id, 0) >= SCORING_QUORUM
    ]
    finalized_ids = [row.agent_id for row in finalized_rows]
    fleet_protocol_ready = await live_validator_fleet_supports_protocol(
        session,
        minimum_protocol=_CONTINUAL_MEAN_PROTOCOL,
        bench_version=active_version,
        now=now,
        freshness=_VALIDATOR_STALE_WINDOW,
    )
    continual_settings = await request.app.state.continual_retest_settings.resolve(
        getattr(request.app.state, "session_maker", None)
    )
    continual_mean_active = bench_version is None and aggregate_is_active(
        continual_settings, fleet_protocol_ready=fleet_protocol_ready
    )
    tie_weighting_fleet_ready = await live_validator_fleet_supports_protocol(
        session,
        minimum_protocol=_TIE_WEIGHTING_PROTOCOL,
        bench_version=active_version,
        now=now,
        freshness=_VALIDATOR_STALE_WINDOW,
    )
    tie_weighting_active = bench_version is None and tie_weighting_is_active(
        continual_settings, fleet_protocol_ready=tie_weighting_fleet_ready
    )
    # No operator switch, matching the ledger: the cap only ever narrows a band
    # the benchmark has already made unwinnable, so fleet readiness is the gate.
    ceiling_band_clamp_active = bench_version is None and (
        await live_validator_fleet_supports_protocol(
            session,
            minimum_protocol=_DETHRONE_BAND_CLAMP_PROTOCOL,
            bench_version=active_version,
            now=now,
            freshness=_VALIDATOR_STALE_WINDOW,
        )
    )
    statistical_band_cap_active = (
        bench_version is None
        and statistical_band_cap_is_active(
            continual_settings,
            fleet_protocol_ready=await live_weight_setter_fleet_supports_protocol(
                session,
                minimum_protocol=_STATISTICAL_BAND_CAP_PROTOCOL,
                now=now,
                freshness=_VALIDATOR_STALE_WINDOW,
            ),
        )
    )
    # The protocol-34 crown rules: configured by the operator, folded only
    # once every recently-live weight setter reports v34 -- the same gate the
    # validator ledger applies, so the board's King is the fleet's King.
    crown_rules = configured_crown_gate(continual_settings)
    crown_gate_active_rules = (
        crown_gate_for(
            continual_settings,
            fleet_protocol_ready=await live_weight_setter_fleet_supports_protocol(
                session,
                minimum_protocol=CROWN_GATE_PROTOCOL,
                now=now,
                freshness=_VALIDATOR_STALE_WINDOW,
            ),
            duel_fleet_ready=await live_weight_setter_fleet_supports_protocol(
                session,
                minimum_protocol=CROWN_DUEL_PROTOCOL,
                now=now,
                freshness=_VALIDATOR_STALE_WINDOW,
            ),
        )
        if bench_version is None
        else None
    )
    # The operator payout curve, projected exactly when the ledger serves it:
    # set in burn settings and withheld until the weight setters report v31.
    burn_resolver = getattr(request.app.state, "burn_settings", None)
    session_maker = getattr(request.app.state, "session_maker", None)
    operator_rank_shares = (
        (await burn_resolver.resolve(session_maker)).rank_shares
        if burn_resolver is not None and bench_version is None
        else None
    )
    # The clean-board partial burn (#2911), projected exactly as the ledger
    # serves it: enforced once enabled and the weight setters report v36,
    # otherwise published as a shadow rehearsal.
    clean_board_resolver = getattr(request.app.state, "clean_board_settings", None)
    clean_board_policy = (
        await clean_board_resolver.resolve(session_maker)
        if clean_board_resolver is not None and bench_version is None
        else None
    )
    board_clean_board_mode: Literal["enforce", "shadow"] | None = (
        None
        if clean_board_policy is None
        else "enforce"
        if clean_board_policy.enabled
        and await live_weight_setter_fleet_supports_protocol(
            session,
            minimum_protocol=CLEAN_BOARD_PROTOCOL,
            now=now,
            freshness=_VALIDATOR_STALE_WINDOW,
        )
        else "shadow"
    )
    board_rank_shares = (
        operator_rank_shares
        if operator_rank_shares is not None
        and await live_weight_setter_fleet_supports_protocol(
            session,
            minimum_protocol=_RANK_SHARES_PROTOCOL,
            now=now,
            freshness=_VALIDATOR_STALE_WINDOW,
        )
        else None
    )
    crown_incumbent_fleet_ready = await live_validator_fleet_supports_protocol(
        session,
        minimum_protocol=_CROWN_INCUMBENT_PROTOCOL,
        bench_version=active_version,
        now=now,
        freshness=_VALIDATOR_STALE_WINDOW,
    )
    crown_incumbent_active = bench_version is None and crown_incumbent_is_active(
        continual_settings, fleet_protocol_ready=crown_incumbent_fleet_ready
    )
    efficiency_view: EfficiencyBoardView | None = None
    if finalized_rows:
        board_version = max(row.bench_version for row in finalized_rows)
        try:
            if efficiency_config.enabled:
                efficiency_view = await read_efficiency_board(
                    session,
                    efficiency_config,
                    bench_version=board_version,
                    agent_ids=finalized_ids,
                    bench_versions=selected_versions,
                    now=datetime.now(UTC),
                    historical=settled_bench_version,
                )
            else:
                # Switched off, so show what the boost WOULD be rather than
                # hiding the block entirely. This computes and persists nothing;
                # it deliberately does not go via ensure_efficiency_state, whose
                # `enabled` gate is a gate on WRITES.
                efficiency_view = await preview_efficiency_board(
                    session,
                    efficiency_config,
                    bench_version=board_version,
                    now=datetime.now(UTC),
                )
        except SQLAlchemyError:
            logger.warning(
                "efficiency bonus read failed; serving board without it",
                exc_info=True,
            )
    if bench_version is None:
        confirmation_by_seed = await confirmation_composites_by_seed(
            session,
            agent_ids=finalized_ids,
            bench_version=active_version,
        )
        confirmation_depth = await confirmation_depths(
            session,
            agent_ids=finalized_ids,
            bench_version=active_version,
        )
        dueling_history = (
            await confirmation_history_by_agent(
                session,
                agent_ids=finalized_ids,
                bench_version=active_version,
            )
            if is_dueling_bench_version(active_version)
            else {}
        )
    else:
        confirmation_by_seed = {}
        confirmation_depth = {}
        dueling_history = {}
    _, completed_by_seed, completed_depth = completed_wave_data(
        finalized_rows,
        stderrs=fold_stderrs,
        confirmation_by_seed=confirmation_by_seed,
        confirmation_depth=confirmation_depth,
        wave_membership=continual_settings.wave_membership,
        anchor_version=active_version,
    )
    pre_efficiency_composites = official_composites(
        finalized_rows,
        quorum=quorum,
        completed_waves=completed_by_seed,
        continual_mean_active=continual_mean_active,
    )
    efficiency_fold_active = bool(
        efficiency_config.enabled
        and efficiency_config.fold_enabled
        and efficiency_view is not None
        and not efficiency_view.preview
    )
    finalized_by_id = {row.agent_id: row for row in finalized_rows}
    efficiency_bonuses = (
        {
            agent_id: bonus_row.bonus
            for agent_id, bonus_row in efficiency_view.bonuses.items()
            if bonus_row.factor is None
            and efficiency_view.snapshot is not None
            and efficiency_view.snapshot.curve_version < 3
            and agent_id in finalized_by_id
        }
        if efficiency_fold_active and efficiency_view is not None
        else {}
    )
    # Persisted assignments remain public audit evidence before activation.
    # Keep this map separate from the factor map allowed to change official
    # ranking/KOTH: observing the frozen arithmetic must not require turning on
    # a consensus-affecting fold or waiting for fleet protocol readiness.
    displayed_efficiency_factors = _displayed_efficiency_factors(
        efficiency_view,
        finalized_by_id,
    )
    # A factor-curve assignment changes the exact-quality secondary order.
    # Suppress it from both the public tiebreak and validator-equivalent KOTH
    # projection until every recently-live validator capable of serving Bench
    # v9 advertises the protocol that understands that curve: 21 for v3, 25
    # for unclamped v4. Validators that cannot serve v9 are not part of this
    # scoring contract and must not indefinitely veto activation. Historical
    # v1/v2 bonuses above deliberately do not inherit this new gate.
    factor_fleet_ready = False
    if displayed_efficiency_factors and efficiency_fold_active:
        required_factor_protocol = (
            _UNBOUNDED_EFFICIENCY_FACTOR_PROTOCOL
            if efficiency_view is not None
            and efficiency_view.snapshot is not None
            and efficiency_view.snapshot.curve_version >= 4
            else _BOUNDED_EFFICIENCY_FACTOR_PROTOCOL
        )
        factor_fleet_ready = await live_validator_fleet_supports_protocol(
            session,
            minimum_protocol=required_factor_protocol,
            bench_version=9,
            now=now,
            freshness=_VALIDATOR_STALE_WINDOW,
        )
    efficiency_bonuses, efficiency_factors = _fleet_safe_efficiency_adjustments(
        efficiency_bonuses,
        displayed_efficiency_factors if efficiency_fold_active else {},
        factor_fleet_ready=factor_fleet_ready,
    )
    board_curve_versions = {
        agent_id: efficiency_view.snapshot.curve_version
        for agent_id in efficiency_factors
        if efficiency_view is not None and efficiency_view.snapshot is not None
    }
    board_official_composites = official_composites(
        finalized_rows,
        quorum=quorum,
        completed_waves=completed_by_seed,
        continual_mean_active=continual_mean_active,
        efficiency_bonuses=efficiency_bonuses,
        efficiency_factors=efficiency_factors,
        efficiency_curve_versions=board_curve_versions,
        efficiency_fold_active=efficiency_fold_active,
    )
    board_efficiency_tiebreaks = efficiency_tiebreak_composites(
        finalized_rows,
        official=board_official_composites,
        efficiency_factors=efficiency_factors,
        efficiency_curve_versions=board_curve_versions,
    )
    # Every finalized generation, before one is chosen per owner: an enforcing
    # eligibility gate filters these first, exactly as the validator ledger
    # does, so an owner whose best generation is withheld is represented in
    # the emissions projection by its best payable one. Registration is
    # applied in the same pass: a deregistered best row must not win the
    # family, or the registered sibling is never served and the owner earns
    # nothing after a hotkey rotation. A family with no registered member
    # still appears on the board.
    finalized_generations = finalized_rows
    finalized_rows = dedupe_owner_rows(
        finalized_rows,
        scores=board_official_composites,
        secondary_scores=board_efficiency_tiebreaks,
        registered_hotkeys=(
            set(registered_uids) if registered_uids is not None else None
        ),
    )
    if admission_only:
        # Finalized rank is fixed here, before family/provisional/UI enrichment.
        # Share the authoritative calculation above rather than approximate its
        # confirmation, continual, efficiency, registration or owner semantics.
        metadata = {
            agent_id: (name, version)
            for agent_id, name, version in (
                await session.execute(
                    select(Agent.agent_id, Agent.name, Agent.version).where(
                        Agent.agent_id.in_([row.agent_id for row in finalized_rows])
                    )
                )
            ).tuples()
        }
        return PublicLeaderboardResponse(
            generated_at=now,
            count=len(finalized_rows),
            current_bench_version=display_version,
            scoring_bench_version=display_version,
            emission_bench_version=active_version,
            active_bench_version=active_version,
            desired_bench_version=desired_version,
            available_bench_versions=[],
            selection_mode="historical"
            if bench_version is not None
            else "authoritative",
            v9_confirmation_mode=v9_confirmation_mode,
            registration_stale=registration_stale,
            entries=[
                _public_entry(
                    rank,
                    row,
                    *metadata[row.agent_id],
                    score_count=score_counts.get(row.agent_id, SCORING_QUORUM),
                    official_composite=board_official_composites.get(
                        row.agent_id, row.composite
                    ),
                )
                for rank, row in enumerate(finalized_rows, start=1)
            ],
        )
    if finalized_rows:
        family_groups = await list_submission_family_members(
            session,
            bench_version=finalized_rows[0].bench_version,
        )
        family_by_agent = {
            member.agent_id: members
            for members in family_groups.values()
            for member in members
        }
        finalized_rows = [
            replace(
                row,
                family_members=tuple(
                    LedgerFamilyMember(
                        agent_id=member.agent_id,
                        agent_name=member.agent_name,
                        agent_version=member.agent_version,
                        canonical_composite=member.canonical_composite,
                        official_composite=board_official_composites.get(
                            member.agent_id, member.canonical_composite
                        ),
                        submitted_at=member.submitted_at,
                        miner_hotkey=member.miner_hotkey,
                    )
                    for member in family_by_agent.get(row.agent_id, [])
                ),
            )
            for row in finalized_rows
        ]
        if bench_version is None:
            # A payment-owner family can replace its ranked representative while
            # an older submission retains accepted retest evidence. Query the
            # compact children too so the leaderboard does not make that
            # append-only evidence disappear when the representative changes.
            family_agent_ids = [
                member.agent_id
                for row in finalized_rows
                for member in row.family_members
                if member.agent_id != row.agent_id
            ]
            confirmation_depth.update(
                await confirmation_depths(
                    session,
                    agent_ids=family_agent_ids,
                    bench_version=active_version,
                )
            )
    # Match the validator ledger: registration narrows the family before the
    # representative is chosen, so the visible row and the paid hotkey are the
    # same generation. A family whose hotkeys are all deregistered keeps its
    # score-only row here and is removed from emissions below.
    #
    # Durable scores still remain on the board after deregistration, but a
    # hotkey without a current neuron cannot be the KOTH champion or occupy a
    # participation-tail slot. When the chain snapshot is unavailable, keep the
    # deterministic score-only projection visible with unknown eligibility;
    # validators likewise preserve their last accepted weights until
    # registration can be read again.
    emission_rows = (
        finalized_rows
        if registered_uids is None
        else [row for row in finalized_rows if row.miner_hotkey in registered_uids]
    )
    # The factor-adjusted finalized board is now one row per owner, so the
    # provisional overlay suppresses and dedupes on that same owner graph.
    provisional_candidates = (
        [
            (row, score_counts.get(row.agent_id, 0))
            for row in ledger_rows
            if score_counts.get(row.agent_id, 0) < SCORING_QUORUM
        ]
        + [(row, score_counts.get(row.agent_id, 0)) for row in v9_display_rows]
        + list(
            await list_provisional_ledger(
                session, bench_version=bench_version, active_version=active_version
            )
        )
    )
    # Pre-quorum rows have no continual mean, so the canonical comparator reads
    # their raw composite -- the same call ``list_provisional_ledger`` makes.
    provisional_candidates.sort(key=lambda candidate: score_order_key(candidate[0]))
    owner_rows = finalized_rows + [row for row, _count in provisional_candidates]
    owner_roots = await attested_emission_owner_roots(
        session,
        [
            (
                row.miner_hotkey,
                emission_owner(
                    miner_hotkey=row.miner_hotkey,
                    miner_coldkey=row.miner_coldkey,
                ),
            )
            for row in owner_rows
        ],
    )
    finalized_owners = set(owner_roots[: len(finalized_rows)])
    provisional_by_owner: dict[str, tuple[LedgerRow, int]] = {}
    for owner, candidate in zip(
        owner_roots[len(finalized_rows) :], provisional_candidates, strict=True
    ):
        if owner not in finalized_owners:
            provisional_by_owner.setdefault(owner, candidate)
    # The pin validators fold now; ``None`` in live mode, before the first
    # pin, and on a historical board.
    ledger_pin, eligibility_pin = (
        await _current_ledger_pin(request, session, continual_settings)
        if bench_version is None
        else (None, None)
    )
    # Bench v16+ season expiry (SN-466). The window drops a quorum the moment
    # its season expires -- by design, so rotations never pay to re-score the
    # board. Keep such agents visible, labelled, without re-scoring them and
    # without adding them to the emissions projection below, which is the
    # next pin's and stays season-scoped.
    pinned_carry, expired_rows = (
        await _season_expiry_rows(
            session,
            bench_version=active_version,
            pin=eligibility_pin,
            finalized_ids={row.agent_id for row in finalized_generations},
            shown_ids={row.agent_id for row in finalized_generations}
            | {row.agent_id for row, _count in provisional_by_owner.values()},
            finalized_owners=finalized_owners,
            provisional_owners=set(provisional_by_owner),
        )
        if bench_version is None
        else ([], [])
    )
    carried_owners = {item.row.emission_owner_root for item in pinned_carry}
    provisional_rows = [
        candidate
        for owner, candidate in provisional_by_owner.items()
        if owner not in carried_owners
    ]
    rows = (
        finalized_rows
        + [row for row, _count in provisional_rows]
        + [item.row for item in (*pinned_carry, *expired_rows)]
    )
    v9_confirmations = await v9_confirmation_public_projections(
        session,
        agent_ids=[
            row.agent_id for row in rows if supports_confirmation(row.bench_version)
        ],
    )
    # The shadow router surface is display-only and must never fail the board:
    # read the published ledger best-effort and key its measured composites by
    # the weight-destination hotkey. No feed configured, a failed read, or a
    # ledger without entries all degrade to no router fields at all — the same
    # benign default as before this surface existed. The relay clamps
    # weight_eligible/combined_score itself; only the measured
    # ``shadow_composite`` is consumed here, and only while the ledger holds
    # one (rows without a real measurement stay off the board).
    router_shadow_by_hotkey: dict[str, float] = {}
    if bench_version is None:
        router_reader = getattr(request.app.state, "router_ledger_reader", None)
        if router_reader is not None:
            try:
                router_ledger = await router_reader.read()
            except Exception:
                logger.warning(
                    "router ledger read for leaderboard failed; "
                    "serving board without router shadow fields",
                    exc_info=True,
                )
                router_ledger = None
            if router_ledger is not None:
                router_shadow_by_hotkey = {
                    entry.miner_hotkey: entry.shadow_composite
                    for entry in router_ledger.entries
                    # A composite of exactly 0 with no measurement behind it is
                    # the shadow default, not a score: only carry entries the
                    # scorer actually measured. Shadow_composite defaults to
                    # 0.0 on the wire, so a scorer that measured a genuine 0
                    # still rounds to 0 and shows — but a placeholder entry
                    # with every harness forfeited (operational=False) is not
                    # a measurement.
                    if any(result.operational for result in entry.harnesses)
                }
    # The run ledger is append-only for its retention window, and a grant never
    # records its own outcome: ``status`` tracks budget and revocation, so it is
    # ``exhausted`` both for a run that finished and for one a stalled validator
    # abandoned mid-flight. An elapsed ``ticket_deadline`` does not disambiguate
    # them either -- for a stuck validator the deadline passing is precisely the
    # evidence the run never completed. Averaging on either signal books partial
    # work as a whole run and drags the displayed mean down in proportion to how
    # many leases an agent has had abandoned, which is backwards: the agents the
    # fleet struggled on look cheapest.
    #
    # Completion is only knowable from the ticket that owned the lease, so join
    # it and take the leases whose validator actually posted a score. Matching
    # ``ticket_deadline`` to the ticket's current ``deadline`` keeps the lease
    # that produced the accepted score and drops the earlier abandoned attempts
    # of a retried ticket, which share the ticket row but not its deadline.
    #
    # Restrict to the current metering contract as well: a v1 grant charged the
    # unsettled tail a byte-length reservation worth roughly 4x the truth, and
    # ``InferenceGrant.usage_accounting_version`` exists precisely because those
    # totals cannot be compared across the meter change (there is no backfill --
    # what those calls really consumed was never recorded).
    run_costs: dict[tuple[UUID, int], tuple[int, int]] = {}
    if rows:
        cost_rows = (
            await session.execute(
                select(
                    InferenceGrant.agent_id,
                    InferenceGrant.bench_version,
                    func.avg(
                        InferenceGrant.cost_microusd
                        + InferenceGrant.embedding_cost_microusd
                    ),
                    func.count(),
                )
                .join(
                    ValidatorTicket,
                    and_(
                        InferenceGrant.agent_id == ValidatorTicket.agent_id,
                        InferenceGrant.bench_version == ValidatorTicket.bench_version,
                        InferenceGrant.validator_hotkey
                        == ValidatorTicket.validator_hotkey,
                        InferenceGrant.ticket_deadline == ValidatorTicket.deadline,
                    ),
                )
                .where(
                    InferenceGrant.agent_id.in_([row.agent_id for row in rows]),
                    ValidatorTicket.status == TicketStatus.SCORED,
                    InferenceGrant.usage_accounting_version == USAGE_ACCOUNTING_VERSION,
                    or_(
                        InferenceGrant.request_count > 0,
                        InferenceGrant.embedding_request_count > 0,
                    ),
                )
                .group_by(InferenceGrant.agent_id, InferenceGrant.bench_version)
            )
        ).tuples()
        run_costs = {
            (agent_id, version): (int(round(float(average))), int(count))
            for agent_id, version, average, count in cost_rows
            if average is not None
        }
    # During an open rollout the board is a mixed-version pool (v3 at quorum,
    # otherwise v2), which makes composite ordering jump between incomparable
    # scales. Expose each agent's settled active-version median (the comparable
    # ranking baseline) plus its desired-version settlement state (median so far
    # + accepted-score count) so the dashboard can rank by settled and show
    # rollout progress per row.
    rollout_states: dict[UUID, tuple[float | None, float | None, int | None]] = {}
    if rollout is not None and bench_version is None:
        board_ids = [row.agent_id for row in rows]
        settled_pools = await quorum_composites(
            session,
            board_ids,
            bench_versions=dict.fromkeys(board_ids, active_version),
        )
        desired_pools = await quorum_composites(
            session,
            board_ids,
            bench_versions=dict.fromkeys(board_ids, desired_version),
        )
        for board_agent_id in board_ids:
            settled_pool = settled_pools.get(board_agent_id, [])
            desired_pool = desired_pools.get(board_agent_id, [])
            rollout_states[board_agent_id] = (
                float(statistics.median(settled_pool))
                if len(settled_pool) >= SCORING_QUORUM
                else None,
                float(statistics.median(desired_pool)) if desired_pool else None,
                len(desired_pool),
            )
    agent_rows = (
        (
            await session.execute(
                select(
                    Agent.agent_id,
                    Agent.name,
                    Agent.version,
                ).where(Agent.agent_id.in_([row.agent_id for row in rows]))
            )
        )
        .tuples()
        .all()
    )
    agent_metadata = {
        agent_id: (name, version) for agent_id, name, version in agent_rows
    }
    from ditto.api_server.name_claim import expected_netuid as _name_claim_netuid
    from ditto.db.queries.name_claims import active_handle_claims

    handle_claims = await active_handle_claims(session, netuid=_name_claim_netuid())
    avatar_hotkeys = {row.miner_hotkey for row in rows}
    avatar_rows = await list_miner_avatars(session, hotkeys=avatar_hotkeys)
    avatar_urls = {hotkey: public_avatar_path(hotkey) for hotkey in avatar_rows}
    # Terminal-review reward eligibility (#2041). Evaluated over every row the
    # board shows -- finalized and provisional -- because the board's job is to
    # publish the score AND say whether it is earning. Only the emissions
    # projection drops anything, and only while the gate is enforcing, so the
    # visible board keeps a withheld artifact's score, rank and history.
    reward_eligibility = await _resolve_reward_eligibility(
        request,
        session,
        finalized_generations + [row for row, _count in provisional_rows],
        now=now,
        pin=eligibility_pin,
    )
    # Row annotations describe the pin validators fold now. Emissions project
    # the next pin, so a review or settings revision made inside this epoch
    # belongs in that projection without rewriting the active pin's labels.
    projected_reward_eligibility = (
        await _resolve_reward_eligibility(
            request,
            session,
            finalized_generations + [row for row, _count in provisional_rows],
            now=now,
        )
        if eligibility_pin is not None
        else reward_eligibility
    )
    enforcing_eligibility = any(
        record.enforcement == "enforce"
        for record in projected_reward_eligibility.values()
    )
    emission_incumbent_id: UUID | None = None
    provisional_incumbent: LedgerRow | None = None
    if enforcing_eligibility:
        # The same pool the validator's ledger read is now serving: withheld
        # generations dropped, then registration, then one row per owner. The
        # public champion and the folded champion stay the same hotkey.
        def withheld(agent_id: UUID) -> bool:
            record = projected_reward_eligibility.get(agent_id)
            return record is not None and not record.posture_satisfied

        emission_rows = dedupe_owner_rows(
            [row for row in finalized_generations if not withheld(row.agent_id)],
            scores=board_official_composites,
            secondary_scores=board_efficiency_tiebreaks,
            registered_hotkeys=(
                set(registered_uids) if registered_uids is not None else None
            ),
            omit_unregistered_families=registered_uids is not None,
        )
        # A withheld incumbent is resolved through its owner family exactly as
        # the next pin will: its best payable generation keeps the crown, or,
        # failing that, its best withheld generation keeps it as a provisional
        # incumbent whose slot is published unpaid (protocol 28).
        if (
            crown_incumbent_active
            and ledger_pin is not None
            and ledger_pin.champion_agent_id is not None
            and withheld(ledger_pin.champion_agent_id)
        ):
            incumbent_owner = next(
                (
                    row.emission_owner_root
                    for row in finalized_generations
                    if row.agent_id == ledger_pin.champion_agent_id
                ),
                None,
            )
            if incumbent_owner is not None:
                heir = next(
                    (
                        row
                        for row in emission_rows
                        if row.emission_owner_root == incumbent_owner
                    ),
                    None,
                )
                held = [
                    row
                    for row in finalized_generations
                    if row.emission_owner_root == incumbent_owner
                    and withheld(row.agent_id)
                ]
                if heir is None:
                    held_representatives = dedupe_owner_rows(
                        held,
                        scores=board_official_composites,
                        secondary_scores=board_efficiency_tiebreaks,
                        registered_hotkeys=(
                            set(registered_uids)
                            if registered_uids is not None
                            else None
                        ),
                        omit_unregistered_families=registered_uids is not None,
                    )
                    if held_representatives:
                        heir = provisional_incumbent = held_representatives[0]
                emission_incumbent_id = heir.agent_id if heir is not None else None
    emission_duel_history: dict[UUID, list[Any]] = (
        await duel_history_by_agent(
            session,
            agent_ids=[row.agent_id for row in finalized_generations],
            bench_version=active_version,
            seasons=CROWN_DUEL_SEASONS,
        )
        if crown_gate_active_rules is not None
        and crown_gate_active_rules.duel_window is not None
        and active_version is not None
        else {}
    )
    if (
        bench_version is None
        and crown_incumbent_active
        and crown_gate_active_rules is not None
        and eligibility_pin is not None
        and eligibility_pin.champion_agent_id is not None
        and not any(
            row.agent_id == eligibility_pin.champion_agent_id for row in emission_rows
        )
    ):
        emission_pool = (
            [
                row
                for row in finalized_generations
                if not (
                    (record := projected_reward_eligibility.get(row.agent_id))
                    is not None
                    and not record.posture_satisfied
                )
            ]
            if enforcing_eligibility
            else list(finalized_generations)
        )
        incumbent_row = next(
            (
                row
                for row in emission_pool
                if row.agent_id == eligibility_pin.champion_agent_id
                and (registered_uids is None or row.miner_hotkey in registered_uids)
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
                    row
                    for row in emission_rows
                    if str(
                        getattr(row, "emission_owner_root", None)
                        or f"agent:{row.agent_id}"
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
                    emission_rows,
                    pool=emission_pool,
                    retain_agent_id=incumbent_row.agent_id,
                    scores=board_official_composites,
                    secondary_scores=board_efficiency_tiebreaks,
                )
                retained_incumbent = next(
                    row
                    for row in retained_rows
                    if row.agent_id == incumbent_row.agent_id
                )
                other_rows = [
                    row
                    for row in emission_rows
                    if row.agent_id != candidate_row.agent_id
                ]
                check_entries, _, _ = _build_public_fold_entries(
                    [retained_incumbent, candidate_row, *other_rows],
                    stderrs=fold_stderrs,
                    quorum_by_agent=quorum,
                    confirmation_by_seed=(
                        confirmation_by_seed if continual_mean_active else {}
                    ),
                    confirmation_depth=(
                        confirmation_depth if continual_mean_active else {}
                    ),
                    dueling_history=dueling_history if continual_mean_active else {},
                    include_continual_scores=continual_mean_active,
                    wave_membership=continual_settings.wave_membership,
                    anchor_version=active_version,
                    efficiency_bonuses=efficiency_bonuses,
                    efficiency_factors=efficiency_factors,
                    efficiency_curve_versions=board_curve_versions,
                    duel_history=emission_duel_history,
                )
                lifted = {entry.agent_id: entry for entry in check_entries}
                incumbent_entry = lifted.get(retained_incumbent.agent_id)
                candidate_entry = lifted.get(candidate_row.agent_id)
                other_entries = [
                    lifted[row.agent_id] for row in other_rows if row.agent_id in lifted
                ]
                if (
                    incumbent_entry is not None
                    and candidate_entry is not None
                    and should_retain_incumbent_champion(
                        incumbent=incumbent_entry,
                        candidate=candidate_entry,
                        candidate_first_seen=candidate_row.first_seen,
                        other_entries=other_entries,
                        crown_gate=crown_gate_active_rules,
                        ceiling_band_clamp=ceiling_band_clamp_active,
                        statistical_band_cap=statistical_band_cap_active,
                    )
                ):
                    emission_rows = retained_rows
    if (
        crown_incumbent_active
        and emission_incumbent_id is None
        and eligibility_pin is not None
    ):
        # The pin's champion generation can leave the pool without being
        # withheld: its family promotes a newer upload as representative. The
        # next pin still carries the crown through the owner family, so the
        # projection must too, or it opens a classic first-seen walk and names
        # a senior rival the fleet will never crown.
        emission_incumbent_id = _pin_crown_heir(
            eligibility_pin, emission_rows, family_rows=finalized_generations
        )
    entries = []
    for i, row in enumerate(finalized_rows, start=1):
        settled, rolling, rolling_count = rollout_states.get(
            row.agent_id, (None, None, None)
        )
        bonus_row = (
            efficiency_view.bonuses.get(row.agent_id)
            if efficiency_view is not None
            else None
        )
        # Read from the fleet-gated map, never directly from the persisted row:
        # the latter exists before protocol activation and is also visible on a
        # pinned v9 board.
        bounded_factor = displayed_efficiency_factors.get(row.agent_id)
        legacy_bonus = (
            bonus_row.bonus
            if bonus_row is not None
            and bounded_factor is None
            and efficiency_view is not None
            and efficiency_view.snapshot is not None
            and efficiency_view.snapshot.curve_version < 3
            else None
        )
        adjustment_present = bounded_factor is not None or legacy_bonus is not None
        stored_name, stored_version = agent_metadata[row.agent_id]
        display_name, name_handle = _public_named(
            stored_name,
            row.emission_owner_root,
            handle_claims,
            strike=strike_colliding_names,
        )
        entries.append(
            _public_entry(
                i,
                row,
                display_name,
                stored_version,
                name_handle=name_handle,
                avatar_url=avatar_urls.get(row.miner_hotkey),
                finalized=True,
                score_count=score_counts.get(row.agent_id, SCORING_QUORUM),
                settled_composite=settled,
                rollout_composite=rolling,
                rollout_score_count=rolling_count,
                efficiency_bonus=legacy_bonus,
                efficiency_factor=bounded_factor,
                efficiency_curve_version=(
                    efficiency_view.snapshot.curve_version
                    if bounded_factor is not None
                    and efficiency_view is not None
                    and efficiency_view.snapshot is not None
                    else None
                ),
                efficiency_fold_applied=(
                    row.agent_id in efficiency_bonuses
                    or row.agent_id in efficiency_factors
                ),
                efficiency_snapshot_id=(
                    bonus_row.snapshot_id
                    if adjustment_present and bonus_row is not None
                    else None
                ),
                efficiency_bonus_preview=(
                    (efficiency_view.preview_bonuses or {}).get(row.agent_id)
                    if efficiency_view is not None and efficiency_view.preview
                    else None
                ),
                efficiency_factor_preview=(
                    (efficiency_view.preview_factors or {}).get(row.agent_id)
                    if efficiency_view is not None and efficiency_view.preview
                    else None
                ),
                registered=(
                    row.miner_hotkey in registered_uids
                    if registered_uids is not None
                    else None
                ),
                miner_uid=(
                    registered_uids.get(row.miner_hotkey)
                    if registered_uids is not None
                    else None
                ),
                fold_stderr=fold_stderrs.get(row.agent_id),
                submission_family=_public_leaderboard_family(
                    row.family_members,
                    representative_agent_id=row.agent_id,
                    confirmation_depth=confirmation_depth,
                    owner_root=row.emission_owner_root,
                    handle_claims=handle_claims,
                    strike=strike_colliding_names,
                ),
                official_composite=board_official_composites.get(
                    row.agent_id, row.composite
                ),
                pre_efficiency_composite=pre_efficiency_composites.get(
                    row.agent_id, row.composite
                ),
                completed_wave_count=completed_depth.get(row.agent_id, 0),
                initial_quorum_composites=tuple(quorum.get(row.agent_id, ())),
                completed_wave_composites=tuple(
                    value
                    for _seed, value in sorted(
                        completed_by_seed.get(row.agent_id, {}).items()
                    )
                ),
                # The raw, unfiltered append-only trail, alongside the
                # fold-eligible subset above. ``completed_wave_data`` keeps
                # only seeds shared by *every current* emission-set member, so a
                # new entrant with no retests yet empties that intersection and
                # ``completed_wave_*`` collapses to zero board-wide even though
                # nothing was deleted. Surfacing the raw depth separately is
                # what makes that distinction visible instead of looking like
                # data loss; the fold still consumes only the completed subset.
                confirmation_seed_depth=confirmation_depth.get(row.agent_id, 0),
                confirmation_seed_composites=tuple(
                    value
                    for _seed, value in sorted(
                        confirmation_by_seed.get(row.agent_id, {}).items()
                    )
                ),
                continual_aggregate_active=continual_mean_active,
                average_run_cost_microusd=run_costs.get(
                    (row.agent_id, row.bench_version), (None, 0)
                )[0],
                inference_run_count=run_costs.get(
                    (row.agent_id, row.bench_version), (None, 0)
                )[1],
                v9_confirmation=v9_confirmations.get(row.agent_id),
                router_shadow_by_hotkey=router_shadow_by_hotkey,
                router_shadow_queued=bool(router_shadow_by_hotkey),
                reward_eligibility=reward_eligibility.get(row.agent_id),
            )
        )

    def season_entry(item: _SeasonExpiryRow, rank: int) -> PublicLeaderboardEntry:
        stored_name, stored_version = agent_metadata[item.row.agent_id]
        display_name, name_handle = _public_named(
            stored_name,
            item.row.emission_owner_root,
            handle_claims,
            strike=strike_colliding_names,
        )
        carried = item.expiry.state == "pinned_carry"
        return _public_entry(
            rank,
            item.row,
            display_name,
            stored_version,
            name_handle=name_handle,
            avatar_url=avatar_urls.get(item.row.miner_hotkey),
            finalized=carried,
            score_count=item.score_count,
            registered=(
                item.row.miner_hotkey in registered_uids
                if registered_uids is not None
                else None
            ),
            miner_uid=(
                registered_uids.get(item.row.miner_hotkey)
                if registered_uids is not None
                else None
            ),
            official_composite=item.official_composite,
            average_run_cost_microusd=run_costs.get(
                (item.row.agent_id, item.row.bench_version), (None, 0)
            )[0],
            inference_run_count=run_costs.get(
                (item.row.agent_id, item.row.bench_version), (None, 0)
            )[1],
            reward_eligibility=(
                reward_eligibility.get(item.row.agent_id) if carried else None
            ),
            season_expiry=item.expiry,
        )

    # A pinned carry keeps its place among the finalized rows by the official
    # composite the current pin folds (ties go to the live row).
    for item in pinned_carry:
        official = item.official_composite or item.row.composite
        position = next(
            (
                index
                for index, entry in enumerate(entries)
                if entry.official_composite < official
            ),
            len(entries),
        )
        entries.insert(position, season_entry(item, position + 1))
    if pinned_carry:
        entries = [
            entry.model_copy(update={"rank": rank})
            for rank, entry in enumerate(entries, start=1)
        ]
    for row, count in provisional_rows:
        settled, rolling, rolling_count = rollout_states.get(
            row.agent_id, (None, None, None)
        )
        stored_name, stored_version = agent_metadata[row.agent_id]
        display_name, name_handle = _public_named(
            stored_name,
            row.emission_owner_root,
            handle_claims,
            strike=strike_colliding_names,
        )
        entries.append(
            _public_entry(
                len(entries) + 1,
                row,
                display_name,
                stored_version,
                name_handle=name_handle,
                avatar_url=avatar_urls.get(row.miner_hotkey),
                finalized=False,
                score_count=count,
                settled_composite=settled,
                rollout_composite=rolling,
                rollout_score_count=rolling_count,
                registered=(
                    row.miner_hotkey in registered_uids
                    if registered_uids is not None
                    else None
                ),
                miner_uid=(
                    registered_uids.get(row.miner_hotkey)
                    if registered_uids is not None
                    else None
                ),
                fold_stderr=fold_stderrs.get(row.agent_id),
                average_run_cost_microusd=run_costs.get(
                    (row.agent_id, row.bench_version), (None, 0)
                )[0],
                inference_run_count=run_costs.get(
                    (row.agent_id, row.bench_version), (None, 0)
                )[1],
                v9_confirmation=v9_confirmations.get(row.agent_id),
                router_shadow_by_hotkey=router_shadow_by_hotkey,
                router_shadow_queued=bool(router_shadow_by_hotkey),
                reward_eligibility=reward_eligibility.get(row.agent_id),
            )
        )
    # Expired reference rows trail everything, unranked.
    entries.extend(
        season_entry(item, len(entries) + 1).model_copy(update={"rank": None})
        for item in expired_rows
    )
    clean_board_facts = (
        await load_clean_board_facts(
            session, [row.agent_id for row in emission_rows], quorum=SCORING_QUORUM
        )
        if board_clean_board_mode is not None and clean_board_policy is not None
        else {}
    )
    board_clean_board_fractions = (
        clean_board_fractions(
            list(clean_board_facts), clean_board_facts, clean_board_policy, now=now
        )
        if clean_board_policy is not None
        else {}
    )
    return PublicLeaderboardResponse(
        generated_at=now,
        count=len(entries),
        current_bench_version=display_version,
        # One resolution, three names: the deprecated field, the clear one, and
        # the pin that decides pay. Miners read the rollout as stalled when a
        # board says 13 while the ledger is still paying 12, so both halves have
        # to be present on the same response rather than inferred from it.
        scoring_bench_version=display_version,
        emission_bench_version=active_version,
        active_bench_version=active_version,
        desired_bench_version=desired_version,
        available_bench_versions=await list_scored_bench_versions(session),
        selection_mode="historical" if bench_version is not None else "authoritative",
        v9_confirmation_mode=v9_confirmation_mode,
        router_shadow_mode=(
            "shadow" if router_shadow_by_hotkey and bench_version is None else None
        ),
        continual_aggregate_active=continual_mean_active,
        continual_aggregate_required_protocol=_CONTINUAL_MEAN_PROTOCOL,
        registration_stale=registration_stale,
        entries=entries,
        emissions=(
            None
            if bench_version is not None
            else _public_koth_emissions(
                emission_rows,
                stderrs=fold_stderrs,
                quorum_by_agent=quorum,
                confirmation_by_seed=(
                    confirmation_by_seed if continual_mean_active else {}
                ),
                confirmation_depth=(
                    confirmation_depth if continual_mean_active else {}
                ),
                dueling_history=dueling_history if continual_mean_active else {},
                include_continual_scores=continual_mean_active,
                wave_membership=continual_settings.wave_membership,
                anchor_version=active_version,
                efficiency_bonuses=efficiency_bonuses,
                efficiency_factors=efficiency_factors,
                efficiency_curve_versions=board_curve_versions,
                tie_weighting_active=tie_weighting_active,
                ceiling_band_clamp=ceiling_band_clamp_active,
                statistical_band_cap=statistical_band_cap_active,
                ledger_pin=ledger_pin,
                crown_incumbent_active=crown_incumbent_active,
                reward_eligibility=projected_reward_eligibility,
                incumbent_agent_id=emission_incumbent_id,
                provisional_incumbent=provisional_incumbent,
                rank_shares=board_rank_shares,
                crown_gate=crown_gate_active_rules,
                crown_rules=crown_rules,
                clean_board_fractions=board_clean_board_fractions,
                clean_board_attested=(
                    {
                        agent_id
                        for agent_id, facts in clean_board_facts.items()
                        if facts.attested
                    }
                    if board_clean_board_mode is not None
                    else None
                ),
                clean_board_mode=board_clean_board_mode,
                duel_history=emission_duel_history,
            )
        ),
        efficiency=_efficiency_status(efficiency_view),
    )


def _ledger_pin_model(
    row: LedgerEpochSnapshot, *, mode: Literal["epoch", "live"]
) -> PublicLedgerPin:
    served = (
        (row.context or {}).get("served", {}) if isinstance(row.context, dict) else {}
    )
    schedule = (
        (row.context or {}).get("schedule", {}) if isinstance(row.context, dict) else {}
    )
    next_epoch = (
        schedule.get("next_epoch_block") if isinstance(schedule, dict) else None
    )
    return PublicLedgerPin(
        mode=mode,
        epoch_index=row.epoch_index,
        last_epoch_block=row.last_epoch_block,
        pinned_block=row.pinned_block,
        pinned_at=row.pinned_at,
        next_epoch_block=next_epoch if isinstance(next_epoch, int) else None,
        bench_version=row.bench_version,
        entry_count=len(row.entries or []),
        ledger_digest=row.ledger_digest,
        champion_agent_id=row.champion_agent_id,
        incumbent_agent_id=row.incumbent_agent_id,
        crown_mode=served.get("crown_mode") if isinstance(served, dict) else None,
    )


def _pin_crown_heir(
    pin: LedgerEpochSnapshot,
    rows: Sequence[LedgerRow],
    *,
    family_rows: Sequence[LedgerRow] | None = None,
) -> UUID | None:
    """The row the next pin hands ``pin``'s crown to, as ``build_pin_draft`` does.

    The owner family's representative in ``rows`` inherits the crown; a legacy
    pin without an owner root only carries it to the exact same agent. The
    family is resolved through the champion's identity over ``family_rows``
    (including withheld generations, matching ``build_pin_draft``) by the same
    :func:`crown_family_root` the next pin uses, so a family renamed by an
    owner link since ``pin`` was taken keeps its crown here too (#2991).
    """
    if pin.champion_owner_root is not None:
        member_rows = rows if family_rows is None else family_rows
        family = crown_family_root(
            stored_root=pin.champion_owner_root,
            champion_agent_id=pin.champion_agent_id,
            champion_hotkey=pin_row_champion_hotkey(pin),
            members=(
                (row.agent_id, row.miner_hotkey, row.emission_owner_root)
                for row in member_rows
            ),
        )
        return next(
            (row.agent_id for row in rows if row.emission_owner_root == family),
            None,
        )
    return next(
        (row.agent_id for row in rows if row.agent_id == pin.champion_agent_id),
        None,
    )


async def _current_ledger_pin(
    request: Request, session: AsyncSession, settings: ContinualRetestSettings
) -> tuple[PublicLedgerPin | None, LedgerEpochSnapshot | None]:
    """The pin validators fold now; ``None`` in live mode or before the first pin."""
    if settings.ledger_pin_mode != "epoch":
        return None, None
    try:
        row = await latest_pin(session, netuid=request.app.state.config.chain.netuid)
    except SQLAlchemyError:
        logger.warning(
            "ledger pin read failed; board renders without it", exc_info=True
        )
        return None, None
    return (None, None) if row is None else (_ledger_pin_model(row, mode="epoch"), row)


async def _ledger_actor_names(
    session: AsyncSession, agent_ids: set[UUID]
) -> dict[UUID, tuple[str | None, int | None]]:
    if not agent_ids:
        return {}
    from ditto.api_server.name_claim import expected_netuid as _name_claim_netuid
    from ditto.db.queries.name_claims import active_handle_claims

    rows = (
        (
            await session.execute(
                select(Agent.agent_id, Agent.name, Agent.version).where(
                    Agent.agent_id.in_(list(agent_ids))
                )
            )
        )
        .tuples()
        .all()
    )
    claims = await active_handle_claims(session, netuid=_name_claim_netuid())
    roots = await _attested_owner_roots_for_agents(
        session, (agent_id for agent_id, _name, _version in rows)
    )
    return {
        agent_id: (_public_named(name, roots.get(agent_id), claims)[0], version)
        for agent_id, name, version in rows
    }


@router.get("/ledger-epochs", response_model=PublicLedgerEpochsResponse)
async def ledger_epochs(
    request: Request,
    response: Response,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 24,
) -> PublicLedgerEpochsResponse:
    """Per-epoch history of the pinned ledger and the crown it produced.

    Newest first. Each row is one immutable pin: the fold input every validator
    received for that chain epoch, the champion the fold derived from it under
    its frozen markers, the incumbent it was handed, and the recipient shares.
    ``crown_changed`` compares consecutive pins, so a quiet column across
    retest waves is the stability the pin exists to produce. Live mode still
    lists historical pins but reports ``mode: live``.
    """
    response.headers["Cache-Control"] = _CACHE_CONTROL
    settings = await request.app.state.continual_retest_settings.resolve(
        getattr(request.app.state, "session_maker", None)
    )
    mode: Literal["epoch", "live"] = (
        "epoch" if settings.ledger_pin_mode == "epoch" else "live"
    )
    netuid = request.app.state.config.chain.netuid
    # One extra row so the oldest returned pin can still report crown_changed.
    rows = list(await list_pins(session, netuid=netuid, limit=limit + 1))
    shown = rows[:limit]
    actor_ids: set[UUID] = set()
    projections: list[tuple[LedgerEpochSnapshot, Any, Any]] = []
    provisional_ids: dict[int, UUID] = {}
    hotkeys: dict[UUID, str] = {}
    for row in shown:
        entries = [LedgerEntry.model_validate(item) for item in (row.entries or [])]
        served = (
            (row.context or {}).get("served", {})
            if isinstance(row.context, dict)
            else {}
        )
        # A crown-only incumbent folds with the pin's entries and is never paid.
        provisional = pin_provisional_incumbent(served)
        if provisional is not None:
            entries.append(provisional)
            provisional_ids[row.epoch_index] = provisional.agent_id
            hotkeys[provisional.agent_id] = provisional.miner_hotkey
        fold_entries = koth_entries_from_ledger(entries)
        projection = project_koth(
            fold_entries,
            distinct_hotkeys=served.get("tie_weighting_mode") == "pool",
            ceiling_band_clamp=served.get("dethrone_band_mode") == "headroom_capped",
            statistical_band_cap=served.get("statistical_band_mode") == "capped",
            incumbent_agent_id=(
                row.incumbent_agent_id
                if served.get("crown_mode") == "incumbent"
                else None
            ),
            crown_gate=served_crown_gate(served),
        )
        allocation = (
            emission_allocation(
                fold_entries,
                projection,
                tie_pooling=served.get("tie_weighting_mode") == "pool",
                ceiling_band_clamp=served.get("dethrone_band_mode")
                == "headroom_capped",
                statistical_band_cap=served.get("statistical_band_mode") == "capped",
                rank_shares=served_rank_shares(served),
            )
            if projection is not None
            else None
        )
        projections.append((row, projection, allocation))
        for candidate in (row.champion_agent_id, row.incumbent_agent_id):
            if candidate is not None:
                actor_ids.add(candidate)
        if allocation is not None:
            actor_ids.update(member.agent_id for member in allocation.members)
    names = await _ledger_actor_names(session, actor_ids)
    for row in shown:
        for item in row.entries or []:
            try:
                hotkeys[UUID(str(item["agent_id"]))] = str(item["miner_hotkey"])
            except (KeyError, ValueError, TypeError):
                continue

    def actor(agent_id: UUID | None) -> PublicLedgerActor | None:
        if agent_id is None or agent_id not in hotkeys:
            return None
        name, version = names.get(agent_id, (None, None))
        return PublicLedgerActor(
            agent_id=agent_id,
            miner_hotkey=hotkeys[agent_id],
            agent_name=name,
            agent_version=version,
        )

    epochs: list[PublicLedgerEpoch] = []
    for index, (row, _projection, allocation) in enumerate(projections):
        previous = rows[index + 1] if index + 1 < len(rows) else None
        recipients: list[PublicLedgerEpochRecipient] = []
        if allocation is not None:
            total = sum(allocation.shares) or 1.0
            for position, member in enumerate(allocation.members):
                base = actor(member.agent_id)
                if base is None:
                    continue
                recipients.append(
                    PublicLedgerEpochRecipient(
                        **base.model_dump(),
                        role=(
                            "joint_champion"
                            if allocation.mode == "score_ceiling_pool"
                            else "champion"
                            if position == 0
                            else "tail"
                        ),
                        share_of_miner_pool=allocation.shares[position] / total,
                        paid=member.agent_id != provisional_ids.get(row.epoch_index),
                    )
                )
        served = (
            (row.context or {}).get("served", {})
            if isinstance(row.context, dict)
            else {}
        )
        epochs.append(
            PublicLedgerEpoch(
                epoch_index=row.epoch_index,
                last_epoch_block=row.last_epoch_block,
                pinned_block=row.pinned_block,
                pinned_at=row.pinned_at,
                bench_version=row.bench_version,
                entry_count=len(row.entries or []),
                ledger_digest=row.ledger_digest,
                crown_mode=served.get("crown_mode")
                if isinstance(served, dict)
                else None,
                champion=actor(row.champion_agent_id),
                incumbent=actor(row.incumbent_agent_id),
                crown_changed=(
                    previous is not None
                    and previous.champion_agent_id != row.champion_agent_id
                ),
                recipients=recipients,
            )
        )
    return PublicLedgerEpochsResponse(
        generated_at=datetime.now(UTC),
        mode=mode,
        count=len(epochs),
        epochs=epochs,
    )


@router.get(
    "/leaderboard",
    response_model=PublicLeaderboardResponse,
    response_model_exclude={"entries": {"__all__": _LEADERBOARD_DETAIL_FIELDS}},
)
async def leaderboard(
    request: Request,
    response: Response,
    session: SessionDep,
    bench_version: Annotated[int | None, Query(ge=1)] = None,
) -> PublicLeaderboardResponse:
    """Best score per payment-time coldkey, with colliding handles stricken."""
    return await build_public_leaderboard(
        request,
        response,
        session,
        bench_version,
        strike_colliding_names=True,
    )


def _efficiency_status(
    view: EfficiencyBoardView | None,
) -> PublicEfficiencyStatus | None:
    """The board-level bonus status, whether or not the bonus is switched on.

    The block used to vanish entirely when the bonus was disabled, so an
    operator could not see the boost without turning it on -- and turning it on
    WRITES. A preview renders the same shape with ``active=False,
    preview=True``, so the dashboard can show "would be +X%" beside an explicit
    not-applied badge.
    """
    if view is None:
        return None
    if view.preview:
        reference = view.preview_reference
        if reference is None:
            return None
        deep_frontier = (
            reference.deep_frontier_ratio * reference.reference_p25_tokens
            if reference.deep_frontier_ratio is not None
            and reference.reference_p25_tokens is not None
            else None
        )
        return PublicEfficiencyStatus(
            # Never active: a preview is not applied to any composite and never
            # reaches the fold. ``preview`` is what tells the UI the numbers are
            # real arithmetic rather than a placeholder.
            active=False,
            preview=True,
            bench_version=reference.bench_version,
            run_size=reference.run_size,
            epoch_index=reference.epoch_index,
            snapshot_id=None,
            cohort_size=len(reference.members),
            candidate_count=view.preview_candidate_count,
            cost_evidence_count=view.preview_cost_evidence_count,
            quality_qualified_count=view.preview_quality_qualified_count,
            owner_deduped_count=view.preview_owner_deduped_count,
            lineage_deduped_count=view.preview_lineage_deduped_count,
            n_min=reference.n_min,
            bonus_cap=reference.bonus_cap,
            curve_version=reference.curve_version,
            deep_bonus_cap=reference.deep_bonus_cap,
            deep_frontier_tokens=deep_frontier,
            factor_alpha=reference.factor_alpha,
            minimum_factor=reference.minimum_factor,
            maximum_factor=reference.maximum_factor,
            reference_p25_tokens=reference.reference_p25_tokens,
            reference_median_tokens=reference.reference_median_tokens,
        )
    if view.snapshot is None:
        return None
    snapshot = view.snapshot
    deep_frontier_tokens = (
        snapshot.deep_frontier_ratio * snapshot.reference_p25_tokens
        if snapshot.deep_frontier_ratio is not None
        and snapshot.reference_p25_tokens is not None
        else None
    )
    return PublicEfficiencyStatus(
        active=snapshot.active,
        preview=False,
        bench_version=snapshot.bench_version,
        run_size=snapshot.run_size,
        epoch_index=snapshot.epoch_index,
        snapshot_id=snapshot.snapshot_id,
        cohort_size=len(snapshot.members or []),
        n_min=snapshot.n_min,
        bonus_cap=snapshot.bonus_cap,
        curve_version=snapshot.curve_version,
        deep_bonus_cap=snapshot.deep_bonus_cap,
        deep_frontier_tokens=deep_frontier_tokens,
        factor_alpha=snapshot.factor_alpha,
        minimum_factor=snapshot.minimum_factor,
        maximum_factor=snapshot.maximum_factor,
        reference_p25_tokens=snapshot.reference_p25_tokens,
        reference_median_tokens=snapshot.reference_median_tokens,
    )


@router.get(
    "/efficiency/snapshots/{snapshot_id}",
    response_model=PublicEfficiencySnapshotResponse,
    responses={404: {"description": "Unknown snapshot id."}},
)
async def efficiency_snapshot(
    snapshot_id: UUID,
    session: SessionDep,
    response: Response,
) -> PublicEfficiencySnapshotResponse:
    """One immutable frozen efficiency-cohort snapshot, for bonus provenance.

    Everything a third party needs to reproduce a published bonus from stored
    data: the frozen membership (lineage-deduped, exposed as opaque lineage
    group ordinals — never the raw digests), the quality floors in force, and
    the robust reference statistics (P25 frontier / median zero point).
    Snapshots never change once written, so this response is immutable.
    """
    from ditto.db.queries.efficiency import get_snapshot_by_id

    snapshot = await get_snapshot_by_id(session, snapshot_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="efficiency snapshot not found")
    response.headers["Cache-Control"] = _SETTLED_BENCH_CACHE_CONTROL
    members: list[PublicEfficiencyCohortMember] = []
    for ordinal, raw in enumerate(snapshot.members or [], start=1):
        if not isinstance(raw, dict):
            continue
        members.append(
            PublicEfficiencyCohortMember(
                agent_id=UUID(str(raw["agent_id"])),
                miner_hotkey=str(raw["miner_hotkey"]),
                composite=float(raw["composite"]),
                memory_mean=float(raw["memory_mean"]),
                token_total=float(raw["token_total"]),
                lineage_group=ordinal,
                collapsed_agent_ids=[
                    UUID(str(value)) for value in raw.get("collapsed_agent_ids", [])
                ],
            )
        )
    return PublicEfficiencySnapshotResponse(
        snapshot_id=snapshot.snapshot_id,
        bench_version=snapshot.bench_version,
        run_size=snapshot.run_size,
        epoch_index=snapshot.epoch_index,
        active=snapshot.active,
        cohort_limit=snapshot.cohort_limit,
        n_min=snapshot.n_min,
        bonus_cap=snapshot.bonus_cap,
        curve_version=snapshot.curve_version,
        deep_bonus_cap=snapshot.deep_bonus_cap,
        deep_frontier_ratio=snapshot.deep_frontier_ratio,
        factor_alpha=snapshot.factor_alpha,
        minimum_factor=snapshot.minimum_factor,
        maximum_factor=snapshot.maximum_factor,
        quality_floor=snapshot.quality_floor,
        memory_floor=snapshot.memory_floor,
        reference_p25_tokens=snapshot.reference_p25_tokens,
        reference_median_tokens=snapshot.reference_median_tokens,
        computed_at=snapshot.computed_at,
        members=members,
    )


def _retained_registration(
    cached: _RegistrationSnapshot | None, *, now: float
) -> _RegistrationSnapshot | None:
    """Re-arm a previously good mapping as explicitly stale, or ``None``.

    Returns ``None`` when there has never been a good read, or when the last one
    is older than :data:`_REGISTRATION_MAX_STALE_SECONDS` and so no longer worth
    presenting as current registration.
    """
    if cached is None or cached.uids_by_hotkey is None:
        return None
    if now - cached.read_at > _REGISTRATION_MAX_STALE_SECONDS:
        return None
    return _RegistrationSnapshot(
        expires_at=now + _REGISTRATION_FAILURE_CACHE_TTL_SECONDS,
        uids_by_hotkey=cached.uids_by_hotkey,
        read_at=cached.read_at,
        stale=True,
    )


async def _current_registration(request: Request) -> _RegistrationSnapshot | None:
    """Current subnet hotkeys and UIDs, degrading to the last good read.

    Registration decorates the durable score ledger; it never deletes or changes
    a submission. A momentary chain hiccup therefore must not flip every row on
    the board to "registration unknown" for one poll and back on the next: that
    reads to a viewer as the page blanking. On a failed refresh this keeps
    serving the previous mapping with ``stale=True`` so the caller can label it,
    and only reports genuinely unknown registration (``uids_by_hotkey=None``)
    when there is no recent good read to fall back on.
    """
    chain = getattr(request.app.state, "chain", None)
    config = getattr(request.app.state, "config", None)
    if chain is None or config is None:
        return None
    now = time.monotonic()
    cached = getattr(request.app.state, "public_registration_snapshot", None)
    if not isinstance(cached, _RegistrationSnapshot):
        cached = None
    if cached is not None and cached.expires_at > now:
        return cached
    try:
        async with asyncio.timeout(_REGISTRATION_LOOKUP_TIMEOUT_SECONDS):
            neurons = await chain.get_recent_neurons(config.chain.netuid)
    except (ChainError, TimeoutError) as e:
        retained = _retained_registration(cached, now=now)
        logger.warning(
            "public leaderboard registration read failed after %.1fs (%s): %s",
            _REGISTRATION_LOOKUP_TIMEOUT_SECONDS,
            (
                f"serving last known good, {now - retained.read_at:.0f}s old"
                if retained is not None
                else "no recent read to fall back on; reporting unknown"
            ),
            _error_detail(e),
        )
        snapshot = retained or _RegistrationSnapshot(
            expires_at=now + _REGISTRATION_FAILURE_CACHE_TTL_SECONDS,
            uids_by_hotkey=None,
            read_at=now,
        )
        request.app.state.public_registration_snapshot = snapshot
        return snapshot
    snapshot = _RegistrationSnapshot(
        expires_at=now + _REGISTRATION_CACHE_TTL_SECONDS,
        uids_by_hotkey={neuron.hotkey: int(neuron.uid) for neuron in neurons},
        read_at=now,
    )
    request.app.state.public_registration_snapshot = snapshot
    return snapshot


@router.get("/health", response_model=PublicHealthResponse)
async def health(
    response: Response,
    session: SessionDep,
) -> PublicHealthResponse:
    """Aggregate subnet-health rollup (submissions + reported scores).

    Aggregate-only, like the leaderboard: miner/agent counts, last-scored time,
    24h scoring throughput, and average latency. Failure/latency-of-weights
    telemetry lives in wandb: the platform only sees successful scores.
    """
    response.headers["Cache-Control"] = _CACHE_CONTROL
    now = datetime.now(UTC)
    roll = await get_public_health(session, now=now)
    return PublicHealthResponse(
        generated_at=now,
        miners=roll.miners,
        scored_miners=roll.scored_miners,
        scored_agents=roll.scored_agents,
        last_scored_at=roll.last_scored_at,
        total_scores=roll.total_scores,
        scores_24h=roll.scores_24h,
        avg_latency_ms=roll.avg_latency_ms,
    )


def _leased_slots(
    assignments: list[ActiveValidatorAssignment],
) -> set[tuple[str, str]]:
    """``(validator_hotkey, slot_id)`` pairs holding a live lease right now."""
    return {
        (assignment.ticket.validator_hotkey, assignment.ticket.slot_id)
        for assignment in assignments
    }


def _public_orphaned_slot(orphan: OrphanedLease) -> PublicOrphanedSlot:
    """One evicted-but-possibly-still-executing slot, as the fleet view sees it."""
    return PublicOrphanedSlot(
        slot_id=orphan.slot_id,
        agent_id=orphan.agent_id,
        # Fleet view: stored name. Public identity surfaces go through _public_named.
        agent_name=orphan.agent_name,
        bench_version=orphan.bench_version,
        # ``released`` is filtered out before this is reached: a released slot is
        # genuinely free and must keep rendering as idle.
        state=cast(Literal["still_running", "indeterminate"], orphan.state),
        reason=orphan.reason,
        evicted_at=orphan.evicted_at,
        orphaned_for_seconds=orphan.orphaned_for_seconds,
        original_deadline=orphan.original_deadline,
        protocol_version=orphan.protocol_version,
    )


def _public_confirmation_progress(
    work: ActiveConfirmationWork,
    reported: ConfirmationProgress | None,
    *,
    reported_at: datetime,
) -> PublicConfirmationProgress:
    """Join signed validator progress to Platform's authoritative live ticket."""
    return PublicConfirmationProgress(
        bundle_id=work.bundle.bundle_id,
        slot_id=work.ticket.slot_id,
        # Project the bundle's own epoch. Defaulting this to 9 silently
        # mislabelled every carried-forward (v10+) confirmation run as v9.
        bench_version=cast(V9EvidenceBenchVersion, work.bundle.bench_version),
        mode=cast(Literal["shadow", "enforce"], work.mode.value),
        profile_revision=work.bundle.profile_revision,
        attempt=work.ticket.attempt,
        issued_at=work.ticket.issued_at,
        deadline=work.ticket.deadline,
        stage=reported.stage if reported is not None else None,
        completed=reported.completed if reported is not None else None,
        total=reported.total if reported is not None else None,
        reported_agent_id=reported.agent_id if reported is not None else None,
        progress_reported_at=reported_at if reported is not None else None,
        subjects=[
            PublicConfirmationSubject(
                agent_id=subject.agent_id,
                # Confirmation fleet view: stored name.
                agent_name=subject.agent_name,
            )
            for subject in work.subjects
        ],
    )


def _validator_heartbeats_response(
    *,
    rows: list[Any],
    assignments: list[ActiveValidatorAssignment],
    active_work: list[ActiveValidatorWork],
    confirmation_work: list[ActiveConfirmationWork],
    orphaned_leases: list[OrphanedLease],
    now: datetime,
    active_bench_version: int,
    slot_settings: ValidatorSlotSettings,
    round_reservation_active: bool = False,
    lease_inference_activity: Mapping[LeaseSlotKey, LeaseInferenceActivity]
    | None = None,
    sandbox_memory_limit_mib: int | None = None,
    require_source_free_screened_images: bool = False,
    run_health: Mapping[str, ValidatorRunHealthRow] | None = None,
    run_health_window_hours: int = _RUN_HEALTH_WINDOW_HOURS,
) -> PublicValidatorHeartbeatsResponse:
    """Reconcile platform leases and signed heartbeat claims without conflating them.

    ``confirmation_work`` is deliberately independent of ordinary active work:
    its ``longmem-*`` tickets use a separate capacity lane and must never alter
    the ordinary slot accounting or health classification rendered here.

    ``orphaned_leases`` is another independent input, and it is not derivable from the
    other two: a lease an operator evicted is gone from ``assignments`` by
    construction, and its slot is filtered out of the stored capacity that backs
    ``active_work`` for the same reason -- yet the validator may still be running
    the container. Without it every such slot reconciles cleanly to "idle", which
    is exactly the false headroom this argument exists to stop reporting.
    Required rather than defaulted so no future call site can silently reproduce
    it.

    ``slot_settings`` is required rather than defaulted: this view's whole job is
    to describe the fleet as dispatch sees it, and a caller that forgets the
    policy would silently publish advertised capacity as available capacity --
    the exact conflation the per-entry ``allowed_slots`` exists to end.
    """
    orphans_by_hotkey: dict[str, list[PublicOrphanedSlot]] = {}
    for orphan in orphaned_leases:
        if orphan.state == "released":
            continue
        orphans_by_hotkey.setdefault(orphan.validator_hotkey, []).append(
            _public_orphaned_slot(orphan)
        )
    assignments_by_hotkey: dict[str, list[ActiveValidatorAssignment]] = {}
    for assignment_row in assignments:
        assignments_by_hotkey.setdefault(
            assignment_row.ticket.validator_hotkey, []
        ).append(assignment_row)
    active_by_hotkey: dict[str, list[ActiveValidatorWork]] = {}
    for work in active_work:
        active_by_hotkey.setdefault(work.heartbeat.validator_hotkey, []).append(work)
    confirmation_by_hotkey: dict[str, list[ActiveConfirmationWork]] = {}
    for confirmation in confirmation_work:
        confirmation_by_hotkey.setdefault(
            confirmation.ticket.validator_hotkey, []
        ).append(confirmation)
    entries = []
    for row in rows:
        seen_at = cast(datetime, _aware(row.seen_at))
        metrics = _public_system_metrics(row.system_metrics)
        online, availability, health = _fleet_classification(
            state=row.state, seen_at=seen_at, now=now, metrics=metrics
        )
        issuance_paused = validator_issuance_paused(
            slot_settings, validator_hotkey=row.validator_hotkey
        )
        validator_assignments = assignments_by_hotkey.get(row.validator_hotkey, [])
        synchronized_works = active_by_hotkey.get(row.validator_hotkey, [])
        capacity = None
        if row.protocol_version >= 10:
            with contextlib.suppress(ValidationError):
                capacity = BenchmarkCapacity.model_validate(row.benchmark_capacity)
        if capacity is not None:
            by_identity = {
                (item.ticket.slot_id, item.agent.agent_id): item
                for item in validator_assignments
            }
            synchronized_works = []
            for slot in capacity.active:
                # Identity only. Every slot in the stored capacity was already
                # confirmed against a live ticket under a row lock at ingest, so
                # re-testing the deadline here — against a separately fetched
                # assignments snapshot — adds no safety and one failure mode:
                # a lease re-issued in place moves the deadline the validator
                # cached, and a single microsecond of drift blanked the slot to
                # "Benchmark progress not reported" while the run was healthy.
                item = by_identity.get((slot.slot_id, slot.agent_id))
                if item is None:
                    continue
                synchronized_works.append(
                    ActiveValidatorWork(
                        heartbeat=row,
                        ticket=item.ticket,
                        agent=item.agent,
                        progress=slot.progress,
                    )
                )
        assignment = validator_assignments[0] if validator_assignments else None
        synchronized_work = synchronized_works[0] if synchronized_works else None
        capabilities = None
        stack = None
        if row.protocol_version >= 7:
            try:
                capabilities = ValidatorCapabilities.model_validate(row.capabilities)
                stack = ValidatorStackIdentity.model_validate(row.stack)
            except ValidationError:
                # Stored telemetry is not trusted merely because it is JSON.
                # Malformed v7 data is omitted publicly and rejected for routing.
                pass
        stack_health = None
        if row.protocol_version >= 9:
            # Same posture as v7 identity: publish only what re-validates
            # against the closed schema, never raw stored JSON.
            with contextlib.suppress(ValidationError):
                stack_health = ValidatorStackHealth.model_validate(row.stack_health)
        reported_confirmation: dict[tuple[UUID, UUID, str], ConfirmationProgress] = {}
        if row.protocol_version >= 22 and isinstance(row.confirmation_progress, list):
            for raw_progress in row.confirmation_progress:
                with contextlib.suppress(ValidationError):
                    progress = ConfirmationProgress.model_validate(raw_progress)
                    reported_confirmation[
                        (progress.bundle_id, progress.ticket_id, progress.slot_id)
                    ] = progress
        updater_status = None
        if row.protocol_version >= 23:
            # Persisted JSON remains untrusted. Only the closed, revalidated
            # model reaches public/operator consumers; malformed data is omitted.
            with contextlib.suppress(ValidationError):
                updater_status = ValidatorUpdaterStatus.model_validate(
                    row.updater_status
                )
        weights_fold = _public_weights_fold(row)
        assignment_state: ValidatorAssignmentState
        if assignment is None:
            # No live lease. Reporting an agent with no assignment is a genuine
            # mismatch (e.g. a run outliving its reopened ticket, as with a slow
            # legacy validator); otherwise the validator is simply idle.
            assignment_state = (
                "assignment_mismatch"
                if row.active_agent_id is not None
                else "unassigned"
            )
        elif seen_at < now - _VALIDATOR_ONLINE_WINDOW:
            # A quiet validator is a liveness problem, deliberately kept distinct
            # from a job/assignment problem below.
            assignment_state = "heartbeat_stale"
        elif synchronized_work is not None:
            assignment_state = "synchronized"
        else:
            issued_at = _aware(assignment.ticket.issued_at)
            if (
                issued_at is not None
                and issued_at > seen_at - _ASSIGNMENT_HANDOFF_GRACE
            ):
                # The lease was issued within the hand-off grace of this heartbeat,
                # so the validator has not yet had a chance to report picking it
                # up. A transient hand-off: this is what stops the fleet view from
                # flapping red during normal job transitions.
                assignment_state = "assigning"
            else:
                # Fresh heartbeats, lease older than the grace (or an anomalous
                # lease with no issue time), still not on the assigned agent: a
                # real job/assignment mismatch.
                assignment_state = "assignment_mismatch"

        def _fleet_progress(work: ActiveValidatorWork) -> PublicBenchmarkProgress:
            # The lease's own grant activity, so a run whose harness is calling
            # the relay is never published as a stalled benchmark.
            activity = (
                lease_inference_activity.get(
                    (
                        work.ticket.validator_hotkey,
                        work.ticket.slot_id,
                        work.agent.agent_id,
                    )
                )
                if lease_inference_activity is not None
                else None
            )
            return _public_benchmark_progress(
                work,
                now,
                inference_activity_at=(
                    activity.last_activity_at if activity is not None else None
                ),
            )

        active_benchmark = (
            _fleet_progress(synchronized_work)
            if synchronized_work is not None
            else None
        )
        active_benchmarks = [_fleet_progress(work) for work in synchronized_works]
        active_benchmarks.sort(key=lambda progress: progress.slot_id)
        active_by_slot = {work.ticket.slot_id: work for work in synchronized_works}
        assigned_benchmarks = [
            _fleet_progress(
                active_by_slot.get(item.ticket.slot_id)
                or ActiveValidatorWork(
                    heartbeat=row,
                    ticket=item.ticket,
                    agent=item.agent,
                    progress=None,
                )
            )
            for item in validator_assignments
        ]
        assigned_benchmarks.sort(key=lambda progress: progress.slot_id)
        scorer_liveness, scorer_reasons = _scorer_liveness(
            capabilities, row.protocol_version
        )
        # The platform's own leasing gate, asked one question earlier: can this
        # stack serve what the fleet is scoring? A validator that cannot is
        # issued no work at all, so publishing it as healthy-and-idle described a
        # host, not a participant. The legacy era is exempt for the same reason
        # ticket issuance exempts it — below the legacy floor the platform
        # requires no capability advertisement, so nobody is gated out.
        bench_serviceability = _bench_serviceability(
            row, active_bench_version=active_bench_version
        )
        allowed_slots = (
            0
            if issuance_paused
            else allowed_slot_count(
                slot_settings,
                advertised_slots=(capacity.configured_slots if capacity else 1),
                sample=HostResourceSample(
                    cpu_percent=(metrics.cpu_percent if metrics is not None else None),
                    memory_percent=(
                        metrics.memory_percent if metrics is not None else None
                    ),
                    disk_percent=(
                        metrics.disk_percent if metrics is not None else None
                    ),
                ),
                validator_hotkey=row.validator_hotkey,
            )
        )
        host_specs = _public_validator_host_specs(row)
        configured_slots = capacity.configured_slots if capacity else 1
        # The memory guard the validator applies to itself, derived here so the
        # fleet says why advertised slots never run and what the host needs.
        memory = host_memory_admission(
            memory_total_mib=(
                host_specs.memory_total_mib if host_specs is not None else None
            ),
            configured_slots=configured_slots,
            sandbox_memory_limit_mib=sandbox_memory_limit_mib,
        )
        memory_note = memory.note() if memory is not None else None
        memory_admits_nothing = memory is not None and memory.admitted_slots == 0
        scorer_benchmarks = (
            capabilities.scorer_benchmarks if capabilities is not None else None
        )
        scorer_benchmarks_status = (
            scorer_benchmarks.status if scorer_benchmarks is not None else None
        )
        source_free_screened_images = bool(
            scorer_benchmarks is not None
            and scorer_benchmarks.status == "fresh_verified"
            and scorer_benchmarks.source_free_screened_images is True
        )
        source_free_blocked = (
            require_source_free_screened_images and not source_free_screened_images
        )
        source_free_reason = (
            "source-free screened images required "
            "(scorer does not advertise fresh_verified source_free_screened_images)"
            if source_free_blocked
            else None
        )
        validator_run_health = _public_validator_run_health(
            run_health.get(row.validator_hotkey) if run_health is not None else None
        )
        has_stalled_benchmark = any(
            benchmark.stalled for benchmark in active_benchmarks
        )
        has_run_health_warning = bool(
            validator_run_health is not None and validator_run_health.reasons
        )
        entries.append(
            PublicValidatorHeartbeat(
                validator_hotkey=row.validator_hotkey,
                software_version=row.software_version,
                protocol_version=row.protocol_version,
                state=cast(ValidatorRuntimeState, row.state),
                assigned_agent_id=(
                    assignment.agent.agent_id if assignment is not None else None
                ),
                assigned_agent_name=(
                    # Validator fleet heartbeat: stored name.
                    assignment.agent.name if assignment is not None else None
                ),
                reported_agent_id=row.active_agent_id,
                assignment_state=assignment_state,
                active_agent_id=(
                    synchronized_work.agent.agent_id
                    if synchronized_work is not None
                    else None
                ),
                active_benchmark=active_benchmark,
                configured_slots=configured_slots,
                memory_admitted_slots=(
                    memory.admitted_slots if memory is not None else None
                ),
                memory_required_mib=(
                    memory.required_mib if memory is not None else None
                ),
                memory_note=memory_note,
                # Keep the operator brake separate from heartbeat availability:
                # an offline paused validator remains honestly offline while
                # the dashboard can still show why it receives no new work.
                issuance_paused=issuance_paused,
                # Resolved with the very function ticket issue calls, so the
                # fleet view cannot drift from dispatch as the policy changes.
                allowed_slots=allowed_slots,
                reserved_round_slots=reserved_round_slots(
                    slot_settings,
                    validator_hotkey=row.validator_hotkey,
                    allowed_slots=allowed_slots,
                    rounds_active=(
                        round_reservation_active and validator_advertises_rounds(row)
                    ),
                    healthy_slots=(len(capacity.healthy_slots) if capacity else None),
                ),
                healthy_slots=(capacity.healthy_slots if capacity else ["slot-0"]),
                admission=(capacity.admission if capacity else "accepting"),
                active_benchmarks=active_benchmarks,
                assigned_benchmarks=assigned_benchmarks,
                confirmation_benchmarks=[
                    _public_confirmation_progress(
                        work,
                        reported_confirmation.get(
                            (
                                work.bundle.bundle_id,
                                work.ticket.ticket_id,
                                work.ticket.slot_id,
                            )
                        ),
                        reported_at=cast(datetime, _aware(row.reported_at)),
                    )
                    for work in confirmation_by_hotkey.get(row.validator_hotkey, [])
                ],
                orphaned_slots=orphans_by_hotkey.get(row.validator_hotkey, []),
                claimed_slots=_public_claimed_slots(
                    getattr(row, "claimed_slots", None)
                ),
                first_seen_at=_aware(row.first_seen_at),
                reported_at=cast(datetime, _aware(row.reported_at)),
                seen_at=seen_at,
                online=online,
                availability=availability,
                # A scorer that cannot serve the benchmark being scored, or that
                # is not serving at all, outranks everything else here: the
                # validator cannot complete a single lease, which is worse than
                # any host-metric warning and must not read like one. Below it, a
                # wedged benchmark or a required stack component that is
                # degraded/unreachable/identity-mismatched is a real operational
                # problem regardless of how the host metrics look (or whether they
                # were reported), so surface it as a warning in the fleet health
                # roll-up rather than only in the nested per-component map.
                # A host whose memory admits not one harness at the live cap is
                # in the same class: it can heartbeat forever and never score.
                health=(
                    "critical"
                    if scorer_liveness == "not_serving"
                    or bench_serviceability != "serving"
                    or source_free_blocked
                    or memory_admits_nothing
                    else (
                        "warning"
                        if scorer_reasons
                        or has_stalled_benchmark
                        or has_run_health_warning
                        or _stack_component_issues(stack_health)
                        else health
                    )
                ),
                scorer_liveness=scorer_liveness,
                # The detailed "why" behind the badge, kept as structured labels
                # (for a tooltip) so the summary stays compact without hiding info.
                health_reasons=_health_reasons(
                    state=row.state,
                    metrics=metrics,
                    active_benchmark=active_benchmark,
                    active_benchmarks=active_benchmarks,
                    stack_health=stack_health,
                    scorer_reasons=scorer_reasons,
                    bench_reason=_bench_serviceability_reason(
                        bench_serviceability,
                        version=active_bench_version,
                        protocol_version=row.protocol_version,
                    ),
                    memory_reason=memory_note if memory_admits_nothing else None,
                    source_free_reason=source_free_reason,
                    run_health=validator_run_health,
                    run_health_window_hours=run_health_window_hours,
                ),
                bench_serviceability=bench_serviceability,
                source_free_screened_images=source_free_screened_images,
                scorer_benchmarks_status=scorer_benchmarks_status,
                system_metrics=metrics,
                host_specs=host_specs,
                capabilities=capabilities,
                stack=stack,
                stack_health=stack_health,
                updater_status=updater_status,
                weights_fold=weights_fold,
                run_health=validator_run_health,
            )
        )
    return PublicValidatorHeartbeatsResponse(
        generated_at=now,
        online_window_seconds=int(_VALIDATOR_ONLINE_WINDOW.total_seconds()),
        stale_window_seconds=int(_VALIDATOR_STALE_WINDOW.total_seconds()),
        active_bench_version=active_bench_version,
        slot_policy=PublicValidatorSlotPolicy(
            max_concurrent_slots=slot_settings.max_concurrent_slots,
            disk_percent_ceiling=slot_settings.disk_percent_ceiling,
        ),
        reported_count=len(entries),
        online_count=sum(entry.online for entry in entries),
        serving_count=sum(entry.bench_serviceability == "serving" for entry in entries),
        source_free_serving_count=sum(
            entry.bench_serviceability == "serving"
            and entry.source_free_screened_images
            for entry in entries
        ),
        require_source_free_screened_images=require_source_free_screened_images,
        sandbox_memory_limit_mib=sandbox_memory_limit_mib,
        run_health_window_hours=run_health_window_hours,
        validators=entries,
    )


def _require_source_free_screened_images(app_state: Any) -> bool:
    config = getattr(app_state, "config", None)
    compatibility = getattr(config, "validator_compatibility", None)
    return bool(getattr(compatibility, "require_source_free_screened_images", False))


async def load_validator_fleet(
    session: AsyncSession,
    app_state: Any,
    *,
    now: datetime,
    lease_inference_activity: Mapping[LeaseSlotKey, LeaseInferenceActivity]
    | None = None,
    run_health: Mapping[str, ValidatorRunHealthRow] | None = None,
) -> PublicValidatorHeartbeatsResponse:
    """Signed reports reconciled with the platform's current assignment truth.

    ``lease_inference_activity`` and ``run_health`` let a caller that already
    read those summaries share them without duplicate queries; otherwise they
    are loaded here so every fleet consumer judges ``stalled`` and ``run_health``
    the same way.
    """
    rows = await list_validator_heartbeats(session)
    assignments = await list_active_validator_assignments(session, now=now)
    if lease_inference_activity is None:
        lease_inference_activity = (
            await load_live_lease_inference_activity(session, now=now)
            if assignments
            else {}
        )
    bench_version = await active_bench_version(session)
    if run_health is None:
        run_health = (
            await load_validator_run_health(
                session, bench_version=bench_version, now=now
            )
            if rows
            else {}
        )
    require_source_free = _require_source_free_screened_images(app_state)
    return _validator_heartbeats_response(
        rows=rows,
        assignments=assignments,
        active_work=await list_active_validator_work(
            session,
            now=now,
            cutoff=now - _VALIDATOR_ONLINE_WINDOW,
            heartbeat_rows=rows,
            assignments=assignments,
            lease_inference_activity=lease_inference_activity,
        ),
        confirmation_work=await list_active_confirmation_work(session, now=now),
        orphaned_leases=await list_orphaned_leases(
            session, now=now, live_slots=_leased_slots(assignments)
        ),
        now=now,
        active_bench_version=bench_version,
        slot_settings=await resolve_slot_settings(app_state),
        round_reservation_active=await round_reservation_active(app_state, session),
        lease_inference_activity=lease_inference_activity,
        sandbox_memory_limit_mib=await _live_sandbox_memory_limit_mib(
            app_state, session
        ),
        require_source_free_screened_images=require_source_free,
        run_health=run_health,
        run_health_window_hours=_RUN_HEALTH_WINDOW_HOURS,
    )


async def _live_sandbox_memory_limit_mib(app_state: Any, session: AsyncSession) -> int:
    """The live per-harness memory cap host memory admission is judged at.

    Read through the app's short-TTL settings cache, the one ticket issue uses,
    so the fleet views that poll it add no query per request; a direct read is
    only the fallback for an app without the resolver.
    """
    resolver = getattr(app_state, "inference_concurrency_settings", None)
    if resolver is not None:
        settings = await resolver.resolve(getattr(app_state, "session_maker", None))
    else:
        settings = settings_from_row(
            await latest_inference_concurrency_settings_revision(session)
        )
    return int(settings.benchmark_runtime.sandbox_memory_limit_mib)


@router.get("/validators", response_model=PublicValidatorHeartbeatsResponse)
async def validators(
    request: Request,
    response: Response,
    session: SessionDep,
) -> PublicValidatorHeartbeatsResponse:
    """Signed reports reconciled with the platform's current assignment truth."""
    response.headers["Cache-Control"] = _CACHE_CONTROL
    return await load_validator_fleet(session, request.app.state, now=datetime.now(UTC))


@router.get("/validator-names", response_model=PublicValidatorNamesResponse)
async def validator_names(
    request: Request,
    response: Response,
    session: SessionDep,
) -> PublicValidatorNamesResponse:
    """Cached optional Taostats labels; this route never performs external I/O."""
    response.headers["Cache-Control"] = _CACHE_CONTROL
    rows = await list_validator_heartbeats(session)
    reporter_hotkeys = {row.validator_hotkey for row in rows}
    snapshot = request.app.state.validator_names.snapshot(sorted(reporter_hotkeys))
    return PublicValidatorNamesResponse(
        generated_at=datetime.now(UTC),
        status=snapshot.status,
        refreshed_at=snapshot.refreshed_at,
        validators=[
            PublicValidatorName(
                validator_hotkey=hotkey,
                display_name=snapshot.names.get(hotkey),
                stake_weight=snapshot.stake_weights.get(hotkey),
            )
            for hotkey in sorted(snapshot.names.keys() | snapshot.stake_weights.keys())
            if hotkey in reporter_hotkeys
        ],
    )


@router.get("/name-claims", response_model=NameClaimListResponse)
async def public_name_claims(
    response: Response,
    session: SessionDep,
) -> NameClaimListResponse:
    """Live signed handle reservations. Cacheable; signatures stay off this list."""
    from ditto.api_server.endpoints.name_claims import list_claims

    response.headers["Cache-Control"] = _CACHE_CONTROL
    return await list_claims(session)


def _public_handle_status(raw: str) -> Literal["reserved", "disputed", "pending"]:
    if raw == "upheld" or raw == "reserved":
        return "reserved"
    if raw == "disputed":
        return "disputed"
    return "pending"


_SS58_HOTKEY_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{47,48}$")


def _profile_handle_for_hotkey(claims: dict[str, Any], hotkey: str) -> Any:
    chosen = None
    for claim in claims.values():
        if claim.claimant_hotkey != hotkey:
            continue
        if claim.status == "upheld":
            chosen = claim
            break
        if chosen is None:
            chosen = claim
    if chosen is None:
        return None
    return PublicNameHandle(
        stem=chosen.name_stem,
        status=_public_handle_status(chosen.status),
        claim_id=chosen.claim_id,
    )


@router.get("/miners/{miner_id}", response_model=None)
async def public_miner_profile(
    miner_id: str,
    response: Response,
    session: SessionDep,
) -> Any:
    """Public miner profile: handle, avatar, socials, recent submissions."""
    from ditto.api_models.miner_session import (
        MinerProfileLinks,
        PublicMinerProfileResponse,
        PublicMinerSubmission,
    )
    from ditto.api_server.miner_avatar import public_avatar_path
    from ditto.api_server.name_claim import expected_netuid, normalize_name_stem
    from ditto.db.queries.attestation import get_bound_coldkey_for_hotkey
    from ditto.db.queries.miner_sessions import (
        get_profile,
        list_recent_agents_for_hotkey,
    )
    from ditto.db.queries.name_claims import active_handle_claims
    from ditto.db.queries.scores import attested_emission_owner_roots, emission_owner

    response.headers["Cache-Control"] = "public, max-age=30"
    now = datetime.now(UTC)
    claims = await active_handle_claims(session, netuid=expected_netuid())
    stem = normalize_name_stem(miner_id) or miner_id.casefold()
    claim = claims.get(stem)
    if claim is not None:
        hotkey = claim.claimant_hotkey
        handle = PublicNameHandle(
            stem=claim.name_stem,
            status=_public_handle_status(claim.status),
            claim_id=claim.claim_id,
        )
    elif _SS58_HOTKEY_RE.fullmatch(miner_id):
        hotkey = miner_id
        handle = _profile_handle_for_hotkey(claims, hotkey)
    else:
        raise HTTPException(status_code=404, detail="unknown miner")
    profile = await get_profile(session, hotkey=hotkey)
    avatar = await get_miner_avatar(session, hotkey=hotkey)
    agents = await list_recent_agents_for_hotkey(session, hotkey=hotkey, limit=25)
    if profile is None and avatar is None and handle is None and not agents:
        raise HTTPException(status_code=404, detail="unknown miner")
    bound = await get_bound_coldkey_for_hotkey(session, hotkey=hotkey)
    owner_root = (
        await attested_emission_owner_roots(
            session,
            [(hotkey, emission_owner(miner_hotkey=hotkey, miner_coldkey=bound))],
        )
    )[0]
    avatar_url = public_avatar_path(hotkey) if avatar else None
    # The same closed-out labels activity projects, so a previous-era row the
    # active bench never admits reads ``era_changed`` here too, not the stored
    # "evaluating" or "scored" (SN-462, SN-485).
    closed = await closed_submission_statuses(
        session,
        agents=agents,
        active_version=await active_bench_version(session),
    )
    submissions = []
    for agent in agents:
        display, name_handle = _public_named(
            agent.name, owner_root, claims, strike=True
        )
        closed_status = closed.get(agent.agent_id)
        submissions.append(
            PublicMinerSubmission(
                agent_id=agent.agent_id,
                name=display,
                version=agent.version,
                status=(
                    closed_status.status
                    if closed_status is not None
                    else public_agent_status(str(agent.status))
                ),
                era_change=(
                    closed_status.era_change if closed_status is not None else None
                ),
                created_at=agent.created_at,
                avatar_url=avatar_url,
                name_handle=name_handle,
            )
        )
    return PublicMinerProfileResponse(
        miner_hotkey=hotkey,
        name_handle=handle,
        avatar_url=avatar_url,
        profile=MinerProfileLinks(
            x_url=None if profile is None else profile.x_url,
            github_url=None if profile is None else profile.github_url,
            discord_handle=None if profile is None else profile.discord_handle,
        ),
        profile_url=f"/miner/{hotkey}",
        submissions=submissions,
        generated_at=now,
    )


@router.get("/miners/{hotkey}/avatar")
async def public_miner_avatar(
    hotkey: str,
    request: Request,
    session: SessionDep,
) -> Response:
    """Proxy the miner's current profile picture from Hippius.

    The dashboard uses this path so clients never need a world-readable
    Hippius URL. Missing avatars are 404; an unconfigured store is 503.
    """
    row = await get_miner_avatar(session, hotkey=hotkey)
    if row is None:
        raise HTTPException(status_code=404, detail="no avatar for this hotkey")
    etag = f'"{row.sha256}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    hippius = getattr(request.app.state, "hippius", None)
    if hippius is None:
        raise HTTPException(
            status_code=503,
            detail="miner avatars are not configured on this deployment",
        )
    try:
        body = await hippius.get_object(key=row.object_key)
    except ObjectNotFoundError as exc:
        raise HTTPException(status_code=404, detail="avatar object is missing") from exc
    except ObjectDownloadFailedError as exc:
        raise HTTPException(status_code=502, detail="failed to load avatar") from exc
    return Response(
        content=body,
        media_type=row.content_type,
        headers={
            "ETag": etag,
            "Cache-Control": "public, max-age=30",
        },
    )


@router.get("/v13-review-clock", response_model=PublicV13ReviewClockSchedule)
async def public_v13_review_clock(
    response: Response,
    session: SessionDep,
) -> PublicV13ReviewClockSchedule:
    """Publish the configured first-claim window without operator identity."""
    response.headers["Cache-Control"] = "no-store, max-age=0"
    rows = list(
        await session.scalars(
            select(ScreeningReviewDeadlineActivation)
            .where(ScreeningReviewDeadlineActivation.policy_version == 13)
            .order_by(ScreeningReviewDeadlineActivation.revision.desc())
            .limit(100)
        )
    )
    now = datetime.now(UTC)
    configured = [
        row for row in rows if row.policy_document_digest == POLICY_V13_DOCUMENT_DIGEST
    ]
    latest_due = await session.scalar(
        select(ScreeningReviewDeadlineActivation)
        .where(
            ScreeningReviewDeadlineActivation.policy_version == 13,
            ScreeningReviewDeadlineActivation.activate_at <= now,
        )
        .order_by(ScreeningReviewDeadlineActivation.revision.desc())
        .limit(1)
    )
    return PublicV13ReviewClockSchedule(
        current_policy_document_digest=POLICY_V13_DOCUMENT_DIGEST,
        due_revision=(
            latest_due.revision
            if latest_due is not None
            and latest_due.policy_document_digest == POLICY_V13_DOCUMENT_DIGEST
            else None
        ),
        revisions=[
            PublicV13ReviewClockRevision(
                revision=row.revision,
                policy_document_digest=cast(str, row.policy_document_digest),
                policy_manifest_digest=row.policy_digest,
                activate_at=row.activate_at,
                window_seconds=row.window_seconds,
                state="due" if _timeline_utc(row.activate_at) <= now else "pending",
            )
            for row in configured
        ],
    )


@router.get("/screeners", response_model=PublicScreenerHeartbeatsResponse)
async def screeners(
    response: Response,
    session: SessionDep,
) -> PublicScreenerHeartbeatsResponse:
    """Authenticated screener fleet reports with a strict public allowlist."""
    response.headers["Cache-Control"] = _CACHE_CONTROL
    now = datetime.now(UTC)
    rows = await list_screener_heartbeats(session)
    enrolled_nodes = {
        row.screener_hotkey: row for row in await session.scalars(select(ScreenerNode))
    }
    active_ids = [
        row.active_agent_id
        for row in rows
        if row.state == "screening" and row.active_agent_id is not None
    ]
    attempts = await get_running_screening_attempts(session, agent_ids=active_ids)
    agents = {
        agent.agent_id: agent
        for agent in await session.scalars(
            select(Agent).where(Agent.agent_id.in_(active_ids))
        )
    }
    entries = []
    for row in rows:
        enrolled_node = enrolled_nodes.get(row.screener_hotkey)
        seen_at = cast(datetime, _aware(row.seen_at))
        metrics = _screener_system_metrics(row.system_metrics)
        online, availability, health = _fleet_classification(
            state=row.state, seen_at=seen_at, now=now, metrics=metrics
        )
        active_agent_id = row.active_agent_id
        active_agent = (
            agents.get(active_agent_id) if active_agent_id is not None else None
        )
        active_attempt = (
            attempts.get(active_agent_id) if active_agent_id is not None else None
        )
        active_work = bool(
            online
            and row.state == "screening"
            and active_agent is not None
            and active_agent.status == AgentStatus.SCREENING
            and active_attempt is not None
            and active_attempt.screener_hotkey == row.screener_hotkey
            and cast(datetime, _aware(active_attempt.deadline)) >= now
        )
        progress = (
            _stored_screener_progress(row.system_metrics) if active_work else None
        )
        public_progress = None
        if progress is not None and active_attempt is not None:
            progress_started = datetime.fromtimestamp(progress.started_at, tz=UTC)
            attempt_started = cast(datetime, _aware(active_attempt.started_at))
            if (
                attempt_started - _VALIDATOR_ONLINE_WINDOW
                <= progress_started
                <= seen_at + _VALIDATOR_ONLINE_WINDOW
            ):
                public_progress = PublicScreenerProgress(
                    stage=progress.stage,
                    started_at=progress_started,
                )
        entries.append(
            PublicScreenerHeartbeat(
                instance_id=row.instance_id,
                screener_hotkey=row.screener_hotkey,
                provider=cast(
                    Literal["gcp", "targon", "hetzner", "aws", "home", "test"],
                    enrolled_node.provider if enrolled_node is not None else "gcp",
                ),
                node_status=cast(
                    Literal["active", "draining", "quarantined", "revoked"],
                    enrolled_node.status if enrolled_node is not None else "active",
                ),
                capacity=(enrolled_node.capacity if enrolled_node is not None else 1),
                software_version=row.software_version,
                protocol_version=row.protocol_version,
                policy_version=row.policy_version,
                state=cast(ScreenerRuntimeState, row.state),
                active_agent_id=active_agent_id if active_work else None,
                active_agent_name=(
                    # Screener fleet heartbeat: stored name.
                    active_agent.name
                    if active_work and active_agent is not None
                    else None
                ),
                screening_progress=public_progress,
                first_seen_at=_aware(row.first_seen_at),
                reported_at=cast(datetime, _aware(row.reported_at)),
                seen_at=seen_at,
                online=online,
                availability=availability,
                health=health,
                system_metrics=metrics,
                host_specs=_public_host_specs(row.system_metrics),
            )
        )
    return PublicScreenerHeartbeatsResponse(
        generated_at=now,
        online_window_seconds=int(_VALIDATOR_ONLINE_WINDOW.total_seconds()),
        stale_window_seconds=int(_VALIDATOR_STALE_WINDOW.total_seconds()),
        reported_count=len(entries),
        online_count=sum(entry.online for entry in entries),
        screeners=entries,
    )


@dataclass(frozen=True)
class _SubmissionEra:
    """The one benchmark version a public score aggregate is reported against."""

    bench_version: int | None
    scores: list[Score]
    median_composite: float | None


def _submission_era(row: SubmissionRow, *, active_version: int) -> _SubmissionEra:
    """Pick the benchmark version whose rows the public aggregate summarizes.

    A re-scored agent carries rows from more than one benchmark version, and
    composites from different versions measure different benchmarks. Pooling
    them published a median that matched neither: an agent finalized at v12
    around 0.79 and re-scored at v13 around 0.13 read as 0.54 with "6 scores".

    So the aggregate names exactly one version, chosen the way a reader means
    "this agent's score": the active version once it holds a quorum there, else
    the newest version it was finalized in, else the newest version it has any
    accepted row in (median null, no quorum to finalize on). The version is the
    first-class ``bench_version`` column the ticket and signature are bound to,
    not the advisory JSON detail. Every row stays published in ``scores``.
    """
    by_version: dict[int, list[Score]] = {}
    for score in row.scores:
        by_version.setdefault(score.bench_version, []).append(score)
    if not by_version:
        return _SubmissionEra(bench_version=None, scores=[], median_composite=None)
    settled = sorted(
        version
        for version, scores in by_version.items()
        if len(scores) >= SCORING_QUORUM
    )
    if active_version in settled:
        version = active_version
    elif settled:
        version = settled[-1]
    else:
        version = max(by_version)
    scores = by_version[version]
    return _SubmissionEra(
        bench_version=version,
        scores=scores,
        median_composite=(
            float(statistics.median(s.composite for s in scores))
            if len(scores) >= SCORING_QUORUM
            else None
        ),
    )


def _ticket_deadline(score: Score) -> datetime | None:
    """Read the signed lease identity from score details; null means legacy."""
    if not isinstance(score.details, dict):
        return None
    value = score.details.get("ticket_deadline")
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _score_bench_version(score: Score) -> int | None:
    """Read the persisted benchmark epoch without guessing for legacy rows."""
    if not isinstance(score.details, dict):
        return None
    value = score.details.get("bench_version")
    return value if isinstance(value, int) and value > 0 else None


def _datagen_version(bench_version: int | None) -> str | None:
    """Resolve a benchmark epoch only when its exact generator pin is known."""
    if bench_version is None:
        return None
    return _DATAGEN_VERSION_BY_BENCH_VERSION.get(bench_version)


def _dataset_command(
    *, seed: int, run_size: str | None, bench_version: int | None, sha_only: bool
) -> str | None:
    """Return the documented deterministic generator command for a score."""
    datagen_version = _datagen_version(bench_version)
    monorepo_ref = (
        _DATAGEN_MONOREPO_REF_BY_BENCH_VERSION.get(bench_version)
        if bench_version is not None
        else None
    )
    if run_size not in _DATAGEN_RUN_SIZES or (
        datagen_version is None and monorepo_ref is None
    ):
        return None
    version_flag = (
        ""
        if bench_version in _BENCH_VERSIONS_WITHOUT_VERSION_FLAG
        else f" -bench-version {bench_version}"
    )
    arguments = f"{version_flag} -seed {seed} -run-size {run_size}"
    output = " -sha" if sha_only else ' -out "$output"'
    if monorepo_ref is not None:
        if (
            re.fullmatch(r"(?:[0-9a-f]{40}|v[0-9]+\.[0-9]+\.[0-9]+)", monorepo_ref)
            is None
        ):
            return None
        return (
            'tmp="$(mktemp -d)" && output="$(pwd)/dataset.json" && '
            "trap 'rm -rf \"$tmp\"' EXIT && "
            "git clone --filter=blob:none --no-checkout "
            "https://github.com/ditto-assistant/ditto-subnet.git "
            '"$tmp/ditto-subnet" && '
            f'git -C "$tmp/ditto-subnet" fetch --depth=1 origin {monorepo_ref} && '
            'git -C "$tmp/ditto-subnet" checkout --detach FETCH_HEAD && '
            '(cd "$tmp/ditto-subnet/research/dittobench-datagen" && '
            f"go run ./cmd/generate{arguments}{output})"
        )
    command = (
        "go run github.com/ditto-assistant/dittobench-datagen/cmd/generate@"
        f"{datagen_version}{arguments}"
    )
    return f"{command} -sha" if sha_only else f"{command} -out dataset.json"


def _submission_scores(
    row: SubmissionRow,
    *,
    active_version: int,
    artifact_release: PublicArtifactRelease,
    v9_confirmation: V9ConfirmationPublicProjection | None = None,
) -> PublicSubmissionScores:
    """Map a submission row to the full public k=3 record."""
    era = _submission_era(row, active_version=active_version)
    return PublicSubmissionScores(
        agent_id=row.agent_id,
        miner_hotkey=row.miner_hotkey,
        status=row.status.value,
        artifact_release=artifact_release,
        quorum=SCORING_QUORUM,
        bench_version=era.bench_version,
        score_count=len(era.scores),
        total_score_count=len(row.scores),
        median_composite=era.median_composite,
        v9_confirmation_status=(
            v9_confirmation.result_status
            if v9_confirmation is not None
            else (
                "base_only"
                if any(supports_confirmation(s.bench_version) for s in row.scores)
                else None
            )
        ),
        v9_full_confirmed_composite=(
            v9_confirmation.full_confirmed_composite
            if v9_confirmation is not None
            else None
        ),
        v9_shadow_quality_composite=(
            v9_confirmation.shadow_quality_composite
            if v9_confirmation is not None
            else None
        ),
        v9_longmem_mean_composite=(
            v9_confirmation.longmem_mean_composite
            if v9_confirmation is not None
            else None
        ),
        v9_confirmation_receipt=(
            V9ConfirmationReceipt.model_validate(v9_confirmation.receipt)
            if v9_confirmation is not None and v9_confirmation.receipt is not None
            else None
        ),
        dataset_seed=row.dataset_seed,
        dataset_sha256=row.dataset_sha256,
        dataset_run_size=row.dataset_run_size,
        dataset_seed_block=row.dataset_seed_block,
        dataset_seed_block_hash=row.dataset_seed_block_hash,
        scores=[_public_validator_score(s) for s in row.scores],
        generated_at=datetime.now(UTC),
    )


def _public_validator_score(s) -> PublicValidatorScore:
    """Map one stored score row to its published, redacted form."""
    details = s.details if isinstance(s.details, dict) else {}
    robustness, audit_pairs = _safe_transform_robustness(details)
    public_model_use = _safe_model_use(details)
    bench_version = _score_bench_version(s)
    return PublicValidatorScore(
        validator_hotkey=s.validator_hotkey,
        composite=s.composite,
        tool_mean=s.tool_mean,
        memory_mean=s.memory_mean,
        raw_composite=_safe_raw_composite(details),
        token_usage=_safe_token_usage(details),
        model_use=public_model_use,
        token_efficiency=_safe_token_efficiency(details),
        composite_breakdown=_composite_breakdown(
            tool_mean=s.tool_mean,
            memory_mean=s.memory_mean,
            final_composite=s.composite,
            details=details,
        ),
        dueling_breakdown=public_dueling_breakdown(
            bench_version=bench_version,
            dueling=getattr(s, "dueling", None),
            gate_evidence=getattr(s, "gate_evidence", None),
        ),
        v9_base=(_safe_public_v9_base(details) if (bench_version or 0) >= 9 else None),
        median_ms=s.median_ms,
        n=s.n,
        bench_version=bench_version,
        seed=s.seed,
        run_id=s.run_id,
        ticket_deadline=_ticket_deadline(s),
        signature=s.signature,
        generated_at=s.generated_at,
        case_results=_safe_case_results(details),
        gate_evidence=public_gate_evidence(getattr(s, "gate_evidence", None)),
        transcript_sha256=_safe_transcript_sha256(details),
        transform_robustness=robustness,
        audit_case_count=audit_pairs,
        audit_pairs=_safe_audit_pairs(details),
        tool_efficiency=_unit_float(details.get("tool_efficiency")),
        metamorphic_consistency=_unit_float(details.get("metamorphic_consistency")),
        memory_over_call=_unit_float(details.get("memory_over_call")),
        conversational_sanity=_unit_float(details.get("conversational_sanity")),
    )


def _submission_summary(
    row: SubmissionRow,
    *,
    active_version: int,
    artifact_release: PublicArtifactRelease,
) -> PublicSubmissionSummary:
    """Map a submission row to the compact index entry."""
    era = _submission_era(row, active_version=active_version)
    return PublicSubmissionSummary(
        agent_id=row.agent_id,
        miner_hotkey=row.miner_hotkey,
        status=row.status.value,
        artifact_release=artifact_release,
        bench_version=era.bench_version,
        score_count=len(era.scores),
        total_score_count=len(row.scores),
        median_composite=era.median_composite,
        dataset_seed=row.dataset_seed,
        dataset_sha256=row.dataset_sha256,
        last_scored_at=row.last_scored_at,
    )


def _public_activity_status(
    status: AgentStatus,
    *,
    screening_policy_version: int,
    has_active_attempt: bool,
    has_active_validation: bool,
    has_live_assignment: bool = False,
    score_count: int = 0,
    highest_composite: float | None = None,
    score_continuation_floor: float | None = None,
    benchmark_admitted: bool = True,
    retired: bool = False,
    terminal_failure: bool = False,
    screening_retry_authorized: bool = False,
    queue_withdrawn: bool = False,
    previous_era_scored: bool = False,
) -> str:
    """Collapse internal moderation detail into stable public lifecycle labels.

    ``benchmark_admitted`` is both queue gates. When it is false,
    ``queue_withdrawn`` says an in-force operator removal is why (``not_queued``);
    otherwise the era boundary refused the row (``era_changed``).
    ``previous_era_scored`` is :func:`previous_era_scored_predicate` for a
    finalized row.
    """
    needs_rescreen = (
        status == AgentStatus.EVALUATING
        and screening_policy_version < lease_screening_policy_floor()
        # Mirrors the claim path: only unfinished evaluations re-queue on a
        # policy bump. A terminal rejection stays visible unless an operator
        # explicitly authorizes its exact rescreen.
        and benchmark_admitted
    )
    if has_active_attempt or status == AgentStatus.SCREENING:
        return AgentStatus.SCREENING.value
    if status == AgentStatus.SCREENING_FAILED:
        return "waiting_screening" if screening_retry_authorized else "screening_failed"
    if status == AgentStatus.UPLOADED or needs_rescreen:
        return "waiting_screening"
    if status in (AgentStatus.SCREENING_PASSED, AgentStatus.EVALUATING):
        # Checked before ``not_queued`` because it is the more specific and more
        # useful answer. Both mean "not in the active queue", but ``not_queued``
        # reads as a state the submission could still leave, while a retirement
        # names the reason it never will: the benchmark generation it was
        # submitted against has closed. A retired row keeps this status even
        # while an already-issued ticket drains, so the label cannot flicker.
        if retired:
            return "retired"
        # Every remaining quorum slot failed on the agent's own named failure,
        # so no validator will produce the scores still owed. Checked before
        # ``not_queued`` (the withdrawal that records it also removes the row
        # from the queue) because it names why, and before the waiting labels
        # because waiting would be false.
        if terminal_failure:
            return "scoring_failed"
        if (
            not benchmark_admitted
            and not has_active_validation
            and not has_live_assignment
        ):
            return "not_queued" if queue_withdrawn else "era_changed"
        if (
            status == AgentStatus.EVALUATING
            and not has_live_assignment
            and score_count == SCORING_QUORUM - 1
            and highest_composite is not None
            and score_continuation_floor is not None
            and highest_composite < score_continuation_floor
        ):
            return "below_score_floor"
        return "evaluating" if has_active_validation else "waiting_validator"
    if previous_era_scored and status in (AgentStatus.SCORED, AgentStatus.LIVE):
        return "era_changed"
    if status in (AgentStatus.ATH_PENDING_REVIEW, AgentStatus.QUARANTINED):
        return "under_review"
    if status == AgentStatus.BANNED:
        return "rejected"
    return status.value


_SCORING_WAIT_STATUSES = frozenset({"waiting_validator", "below_score_floor"})


def _public_scoring_wait(gate: DuelingSeasonGate | None) -> PublicScoringWait | None:
    """What holds every waiting row beyond the queue, or None."""
    if gate is None or gate.open:
        return None
    return PublicScoringWait(
        reason="dueling_season_closed",
        bench_version=gate.bench_version,
        next_season_opens_at=gate.next_opens_at,
        next_round_epoch=gate.next_round_epoch,
        season_scheduled=gate.scheduled,
    )


async def _request_scoring_waits(
    request: Request,
    session: AsyncSession,
    *,
    agents: list[Agent],
    now: datetime,
    active_version: int | None = None,
) -> dict[UUID, PublicScoringWait]:
    """Each waiting agent's season hold, keyed by agent id.

    ``agents`` are the waiting rows only; with none, no gate is read. Each row
    gets the gate of the version its next lease would use.
    """
    if not agents:
        return {}
    gates = await queue_season_gates(
        session,
        schedule=round_schedule(request.app.state),
        now=now,
        active_version=active_version,
    )
    waits: dict[UUID, PublicScoringWait] = {}
    for agent in agents:
        wait = _public_scoring_wait(gates.for_agent(agent.agent_id, agent.created_at))
        if wait is not None:
            waits[agent.agent_id] = wait
    return waits


def _public_dueling_season(
    gate: DuelingSeasonGate | None,
) -> PublicDuelingSeasonState | None:
    if gate is None:
        return None
    return PublicDuelingSeasonState(
        open=gate.open,
        bench_version=gate.bench_version,
        next_opens_at=gate.next_opens_at,
        next_round_epoch=gate.next_round_epoch,
    )


async def _request_season_gate(
    request: Request,
    session: AsyncSession,
    *,
    now: datetime,
    active_version: int | None = None,
) -> DuelingSeasonGate | None:
    return await dueling_season_gate(
        session,
        schedule=round_schedule(request.app.state),
        now=now,
        active_version=active_version,
    )


def _waiting_validator_agent_ids(
    rows: list[Any],
    *,
    statuses: dict[UUID, str],
) -> list[UUID]:
    """Submissions the fleet still owes a score, in the order they were listed.

    The population the queue preview ranks. ``below_score_floor`` belongs to it:
    the allocator still serves those rows, just last.
    """
    return [
        row.agent.agent_id
        for row in rows
        if statuses.get(row.agent.agent_id)
        in ("waiting_validator", "below_score_floor")
    ]


async def queue_preview_for_rows(
    session: AsyncSession,
    *,
    rows: list[Any],
    statuses: dict[UUID, str],
    bench_version: int,
    now: datetime,
    score_continuation_floor: float | None,
    provisional_contender_floor: float | None,
    rollout: BenchmarkRollout | None,
    waiting_agent_ids: list[UUID] | None = None,
) -> dict[UUID, QueuePreviewEntry]:
    """Rank the waiting population with the allocator's own ordering.

    Every endpoint that publishes ``validator_queue_rank`` goes through here,
    so a fix landed for one of them cannot miss the other -- which is exactly
    how the operations board kept ranking a stranded previous-generation
    backlog at the head of the queue after ``/activity`` had been corrected.

    While a forward benchmark rollout is collecting ahead of ``bench_version``
    (``open_rollout.desired_version > bench_version``), validators lease
    desired-version submissions first and those submissions only hold a
    ``desired_version`` dataset. Preview against the open rollout's target
    version so fresh desired-era submissions are not falsely badged
    ``not_leasable`` ("Not queued") behind pre-rollout source-backfill rows.
    """
    waiting = (
        waiting_agent_ids
        if waiting_agent_ids is not None
        else _waiting_validator_agent_ids(rows, statuses=statuses)
    )
    if not waiting:
        return {}
    collecting_rollout = await open_rollout(session)
    if (
        collecting_rollout is not None
        and collecting_rollout.desired_version > bench_version
    ):
        preview_version = collecting_rollout.desired_version
        preview_rollout: BenchmarkRollout | None = collecting_rollout
        (
            preview_continuation_floor,
            preview_provisional_floor,
        ) = await get_score_priority_floors(
            session,
            bench_version=preview_version,
            now=now,
            active_version=bench_version,
        )
    else:
        preview_version = bench_version
        preview_rollout = rollout
        preview_continuation_floor = score_continuation_floor
        preview_provisional_floor = provisional_contender_floor
    return await preview_queue_order(
        session,
        bench_version=preview_version,
        now=now,
        agent_ids=waiting,
        score_continuation_floor=preview_continuation_floor,
        provisional_contender_floor=preview_provisional_floor,
        rollout=preview_rollout,
        previous_generation_agent_ids=await prev_generation_agent_ids(
            session,
            bench_version=preview_version,
            agent_ids=waiting,
            rollout=preview_rollout,
        ),
    )


def _queue_rank(preview: dict[UUID, QueuePreviewEntry], agent_id: UUID) -> int | None:
    """This submission's place in the fleet-wide queue, if it is waiting on one."""
    entry = preview.get(agent_id)
    return None if entry is None else entry.rank


def _queue_gate(
    preview: dict[UUID, QueuePreviewEntry], agent_id: UUID
) -> QueueGate | None:
    """What holds this submission behind its rank, if anything does."""
    entry = preview.get(agent_id)
    return None if entry is None else entry.gate


def _queue_gate_detail(
    preview: dict[UUID, QueuePreviewEntry], agent_id: UUID
) -> str | None:
    """The evidence behind the gate, when the gate has any worth naming.

    Read off the same preview entry as :func:`_queue_gate` rather than
    recomputed, so the badge and its explanation cannot describe different
    rows -- which is the entire reason the gate and its reason live in one
    expression upstream.
    """
    entry = preview.get(agent_id)
    return None if entry is None else entry.gate_detail


def _public_activity_statuses(
    rows: list[Any],
    *,
    active_work: list[ActiveValidatorWork],
    active_assignment_agent_ids: set[UUID],
    score_continuation_floor: float | None,
    active_bench_version: int | None = None,
    benchmark_admitted_agent_ids: set[UUID] | None = None,
    retired_agent_ids: set[UUID] | None = None,
    terminal_failure_agent_ids: set[UUID] | None = None,
) -> dict[UUID, str]:
    """Public lifecycle label per submission, keyed by agent id.

    Split out so an endpoint can resolve the waiting population -- and rank it
    against the database -- before projecting the response.
    """
    active_agent_ids = {
        work.agent.agent_id
        for work in active_work
        if active_bench_version is None
        or work.ticket.bench_version == active_bench_version
    }
    admitted = benchmark_admitted_agent_ids
    retired = retired_agent_ids or set()
    terminal = terminal_failure_agent_ids or set()
    return {
        row.agent.agent_id: _public_activity_status(
            row.agent.status,
            screening_policy_version=row.agent.screening_policy_version,
            has_active_attempt=row.screening_attempt is not None,
            has_active_validation=row.agent.agent_id in active_agent_ids,
            has_live_assignment=row.agent.agent_id in active_assignment_agent_ids,
            score_count=row.score_count,
            highest_composite=row.highest_composite,
            score_continuation_floor=score_continuation_floor,
            benchmark_admitted=(admitted is None or row.agent.agent_id in admitted),
            retired=row.agent.agent_id in retired,
            terminal_failure=row.agent.agent_id in terminal,
        )
        for row in rows
    }


_UID_SEARCH = re.compile(r"^(?:uid\s*)?#?(\d{1,6})$")


def _uid_search_text(uid: int | None) -> str:
    """The searchable form of a miner UID; empty when the miner is unregistered."""
    return "" if uid is None else f"uid {uid}"


def _query_uid_hotkeys(
    query: str | None, uids_by_hotkey: dict[str, int] | None
) -> set[str]:
    """Hotkeys currently holding the UID typed into a search box.

    A UID is chain state rather than a stored column, so searching "42" (or
    "uid 42") is resolved against the same cached registration snapshot the
    leaderboard reads and pushed into SQL as the hotkeys holding it. An
    unreadable snapshot, or a UID nobody holds, simply matches nothing extra
    instead of failing the search.
    """
    if not query or not uids_by_hotkey:
        return set()
    match = _UID_SEARCH.match(query.strip().casefold())
    if match is None:
        return set()
    wanted = int(match.group(1))
    return {hotkey for hotkey, uid in uids_by_hotkey.items() if uid == wanted}


def _public_activity_response(
    *,
    rows: list[Any],
    active_work: list[ActiveValidatorWork],
    now: datetime,
    page: int,
    limit: int,
    requested_statuses: set[str],
    downloadable_only: bool,
    query: str | None,
    score_continuation_floor: float | None,
    active_assignment_agent_ids: set[UUID],
    artifact_releases: dict[UUID, PublicArtifactRelease],
    queue_preview: dict[UUID, QueuePreviewEntry],
    active_bench_version: int | None = None,
    benchmark_admitted_agent_ids: set[UUID] | None = None,
    retry_states: dict[UUID, AgentRetryState] | None = None,
    terminal_failure_codes: dict[UUID, str] | None = None,
    duplicate_metadata: dict[UUID, _DuplicateSubmissionMetadata] | None = None,
    ath_reviews: dict[UUID, _PublicAthReviewSnapshot] | None = None,
    ath_review_composite: dict[UUID, float] | None = None,
    review_inputs: _ReviewProjectionInputs | None = None,
    retired_agent_ids: set[UUID] | None = None,
    ath_only: bool = False,
    terminal_history_limit: int | None = None,
    precomputed_statuses: dict[UUID, str] | None = None,
    precomputed_status_counts: dict[str, int] | None = None,
    precomputed_downloadable_count: int | None = None,
    precomputed_total: int | None = None,
    already_paginated: bool = False,
    precomputed_page_size: int | None = None,
    handle_claims: dict[str, Any] | None = None,
    owner_roots: dict[UUID, str] | None = None,
    strike_colliding_names: bool = True,
    avatar_urls: dict[str, str] | None = None,
    miner_uids: dict[str, int] | None = None,
    scoring_waits: dict[UUID, PublicScoringWait] | None = None,
    queue_withdrawn_agent_ids: set[UUID] | None = None,
    admission_rollout: BenchmarkRollout | None = None,
    era_switch_reasons: dict[UUID, EraChangeReason] | None = None,
) -> PublicActivityResponse:
    """Project activity from the same validated work set used by fleet health.

    ``scoring_waits`` holds each waiting row's season hold, keyed by agent id;
    it is attached to the waiting lanes only. ``queue_withdrawn_agent_ids``
    names the rows an in-force operator removal keeps out of the active queue;
    it marks ``not_queued`` rows only. ``admission_rollout`` is the rollout
    that bounds the active era (the one the status projection already read);
    with ``active_bench_version`` it names each ``era_changed`` row's reason
    without another query. ``era_switch_reasons`` is what the bench switch
    recorded for those rows.
    """
    switch_reasons = era_switch_reasons or {}
    waits = scoring_waits or {}
    withdrawn = queue_withdrawn_agent_ids or set()
    claims = handle_claims or {}
    roots = owner_roots or {}
    uids = miner_uids or {}
    active_by_agent: dict[UUID, list[PublicBenchmarkProgress]] = {}
    for work in active_work:
        active_by_agent.setdefault(work.agent.agent_id, []).append(
            _public_benchmark_progress(
                work,
                now,
                owner_root=roots.get(work.agent.agent_id),
                handle_claims=claims if strike_colliding_names else None,
                strike=strike_colliding_names,
            )
        )
    board_active_agent_ids = {
        agent_id
        for agent_id, progress_rows in active_by_agent.items()
        if active_bench_version is None
        or any(
            progress.bench_version == active_bench_version for progress in progress_rows
        )
    }
    retry_by_agent = retry_states or {}
    terminal_codes = terminal_failure_codes or {}
    statuses = (
        precomputed_statuses
        if precomputed_statuses is not None
        else _public_activity_statuses(
            rows,
            active_work=active_work,
            active_assignment_agent_ids=active_assignment_agent_ids,
            score_continuation_floor=score_continuation_floor,
            active_bench_version=active_bench_version,
            benchmark_admitted_agent_ids=benchmark_admitted_agent_ids,
            retired_agent_ids=retired_agent_ids,
            terminal_failure_agent_ids=set(terminal_codes),
        )
    )
    projected = [(row, statuses[row.agent.agent_id]) for row in rows]
    if ath_only:
        projected = [
            (row, row_status)
            for row, row_status in projected
            if row.agent.status == AgentStatus.ATH_PENDING_REVIEW
        ]
    normalized_query = query.strip().casefold() if query else ""
    if normalized_query:
        projected = [
            (row, row_status)
            for row, row_status in projected
            if normalized_query
            in " ".join(
                (
                    (
                        _public_named(
                            row.agent.name,
                            roots.get(row.agent.agent_id),
                            claims,
                            strike=strike_colliding_names,
                        )[0]
                        if strike_colliding_names
                        else row.agent.name
                    ),
                    str(row.agent.agent_id),
                    row.agent.miner_hotkey,
                    # The SQL pass can match a row by resolved UID, so the same
                    # text has to be searchable here or the re-filter would
                    # drop exactly the rows the UID search just found.
                    _uid_search_text(uids.get(row.agent.miner_hotkey)),
                    row_status,
                )
            ).casefold()
        ]

    status_counts: dict[str, int] = precomputed_status_counts or {}
    if precomputed_status_counts is None:
        for _, row_status in projected:
            status_counts[row_status] = status_counts.get(row_status, 0) + 1
    downloadable_count = (
        precomputed_downloadable_count
        if precomputed_downloadable_count is not None
        else sum(
            1
            for row, _ in projected
            if artifact_releases[row.agent.agent_id].status
            in ("available", "embargoed")
        )
    )
    if requested_statuses and not already_paginated:
        projected = [
            (row, row_status)
            for row, row_status in projected
            if row_status in requested_statuses
        ]
    if downloadable_only and not already_paginated:
        projected = [
            (row, row_status)
            for row, row_status in projected
            if artifact_releases[row.agent.agent_id].status
            in ("available", "embargoed")
        ]

    total = precomputed_total if precomputed_total is not None else len(projected)
    if already_paginated:
        page_rows = projected
        page_size = precomputed_page_size or limit
    elif terminal_history_limit is None:
        page_rows = projected[(page - 1) * limit : page * limit]
        page_size = limit
    else:
        # The operations board needs every actionable submission, but not the
        # complete historical ledger on every eight-second poll. Keep all live
        # work and only the newest finalized rows; the paginated activity API
        # remains the authoritative route for full history and search.
        board_statuses = {
            "waiting_screening",
            "screening_failed",
            "screening",
            "waiting_validator",
            "below_score_floor",
            "evaluating",
            "under_review",
        }
        page_rows = _operations_activity_rows(
            projected,
            board_statuses=board_statuses,
            board_active_agent_ids=board_active_agent_ids,
            terminal_history_limit=terminal_history_limit,
        )
        page_size = max(1, len(page_rows))
    displayed = {
        row.agent.agent_id: _public_named(
            row.agent.name,
            roots.get(
                row.agent.agent_id,
                emission_owner(
                    miner_hotkey=row.agent.miner_hotkey,
                    miner_coldkey=row.miner_coldkey,
                ),
            ),
            claims,
            strike=strike_colliding_names,
        )
        for row, _row_status in page_rows
    }
    avatars = avatar_urls or {}
    matches = duplicate_metadata or {}

    def _review(row: Any) -> _PublicAthReviewSnapshot | None:
        return (ath_reviews or {}).get(row.agent.agent_id)

    def _show_similarity_evidence(row: Any) -> bool:
        return not _supersedes_public_similarity_evidence(_review(row))

    def _review_original_reason(row: Any) -> str | None:
        review = _review(row)
        if review is None or not _show_similarity_evidence(row):
            return None
        return review.original_reason

    def _matched(row: Any) -> _DuplicateSubmissionMetadata | None:
        if row.agent.duplicate_of is None or not _show_similarity_evidence(row):
            return None
        return matches.get(row.agent.duplicate_of)

    review_projections = {
        row.agent.agent_id: _public_review_projection(
            row_status=row_status,
            agent=row.agent,
            review=_review(row),
            inputs=review_inputs,
        )
        for row, row_status in page_rows
    }

    return PublicActivityResponse(
        generated_at=now,
        count=len(page_rows),
        total=total,
        status_counts=status_counts,
        downloadable_count=downloadable_count,
        page=page,
        page_size=page_size,
        total_pages=max(1, math.ceil(total / limit)),
        entries=[
            PublicActivityEntry(
                agent_id=row.agent.agent_id,
                miner_hotkey=row.agent.miner_hotkey,
                miner_uid=uids.get(row.agent.miner_hotkey),
                name=displayed[row.agent.agent_id][0],
                name_handle=displayed[row.agent.agent_id][1],
                avatar_url=avatars.get(row.agent.miner_hotkey),
                version=row.agent.version,
                status=row_status,
                artifact_release=artifact_releases[row.agent.agent_id],
                submitted_at=row.agent.created_at,
                last_scored_at=_aware(row.last_scored_at),
                screening_reason=(
                    None
                    if row_status in ("waiting_screening", "screening")
                    else row.agent.screening_reason
                ),
                duplicate_of=(
                    row.agent.duplicate_of if _show_similarity_evidence(row) else None
                ),
                duplicate_name=_public_duplicate_name(
                    (matched := _matched(row)),
                    claims,
                    strike=strike_colliding_names,
                ),
                duplicate_version=(matched.version if matched is not None else None),
                duplicate_hotkey=(
                    matched.miner_hotkey if matched is not None else None
                ),
                review_reason=(
                    (ath_reviews or {})[row.agent.agent_id].reason
                    if row.agent.agent_id in (ath_reviews or {})
                    else public_review_reason(row.agent.review_reason)
                ),
                review_event=(
                    (ath_reviews or {})[row.agent.agent_id].event
                    if row.agent.agent_id in (ath_reviews or {})
                    else None
                ),
                review_event_at=(
                    (ath_reviews or {})[row.agent.agent_id].event_at
                    if row.agent.agent_id in (ath_reviews or {})
                    else None
                ),
                review_original_reason=_review_original_reason(row),
                review_opened_at=(
                    (ath_reviews or {})[row.agent.agent_id].opened_at
                    if row.agent.agent_id in (ath_reviews or {})
                    else None
                ),
                deferred_review_triggers=review_projections[row.agent.agent_id][0],
                review_conclusion=review_projections[row.agent.agent_id][1],
                preserved_composite=(ath_review_composite or {}).get(
                    row.agent.agent_id
                ),
                score_count=row.score_count,
                provisional_composite=row.provisional_composite,
                validator_queue_rank=_queue_rank(queue_preview, row.agent.agent_id),
                validator_queue_gate=_queue_gate(queue_preview, row.agent.agent_id),
                validator_queue_gate_detail=_queue_gate_detail(
                    queue_preview, row.agent.agent_id
                ),
                # #458's flag, now read off the shared preview rather than
                # recomputed here: it is exactly the ``previous_generation``
                # case of ``validator_queue_gate``. Kept as its own boolean
                # because clients already consume it, and derived from the one
                # gate so the two can never disagree about the same row. Both
                # are scoped to the waiting lanes for the same reason as
                # ``retry_state``: on a finalized row "predates the era" is
                # inert history, while on a waiting row it is the reason the
                # row is not moving.
                previous_generation=(
                    _queue_gate(queue_preview, row.agent.agent_id)
                    == "previous_generation"
                ),
                queue_withdrawn=(
                    row_status == "not_queued" and row.agent.agent_id in withdrawn
                ),
                era_change=(
                    era_change(
                        bench_version=active_bench_version,
                        rollout=admission_rollout,
                        # The projection names a finalized row ``era_changed``
                        # only through the previous-era scored predicate.
                        previous_era_scored=row.agent.status
                        in (AgentStatus.SCORED, AgentStatus.LIVE),
                        switch_reason=switch_reasons.get(row.agent.agent_id),
                    )
                    if row_status == "era_changed" and active_bench_version is not None
                    else None
                ),
                quorum=SCORING_QUORUM,
                retry_state=(
                    retry_by_agent[row.agent.agent_id].state
                    if row_status in ("waiting_validator", "below_score_floor")
                    and row.agent.agent_id in retry_by_agent
                    else None
                ),
                retry_after=(
                    retry_by_agent[row.agent.agent_id].earliest_retry_after
                    if row_status in ("waiting_validator", "below_score_floor")
                    and row.agent.agent_id in retry_by_agent
                    else None
                ),
                # Scoped to the same waiting lanes as ``retry_state`` for the
                # same reason: on a finalized row a past parked lease is
                # history, not the reason anything is or is not moving.
                retry_disposition=(
                    retry_by_agent[row.agent.agent_id].disposition
                    if row_status in ("waiting_validator", "below_score_floor")
                    and row.agent.agent_id in retry_by_agent
                    else "terminal_artifact_failure"
                    if row_status == "scoring_failed"
                    else None
                ),
                terminal_failure_code=(
                    public_validation_failure_code(
                        retry_by_agent[row.agent.agent_id].terminal_failure_code
                    )
                    if row_status in ("waiting_validator", "below_score_floor")
                    and row.agent.agent_id in retry_by_agent
                    else public_validation_failure_code(
                        terminal_codes.get(row.agent.agent_id)
                    )
                    if row_status == "scoring_failed"
                    else None
                ),
                hold_failure_code=(
                    public_validation_failure_code(
                        retry_by_agent[row.agent.agent_id].hold_failure_code
                    )
                    if row_status in ("waiting_validator", "below_score_floor")
                    and row.agent.agent_id in retry_by_agent
                    else None
                ),
                scoring_wait=(
                    waits.get(row.agent.agent_id)
                    if row_status in _SCORING_WAIT_STATUSES
                    else None
                ),
                screening_policy_version=row.agent.screening_policy_version,
                required_screening_policy_version=lease_screening_policy_floor(),
                screening_attempt_id=(
                    row.screening_attempt.attempt_id
                    if row.screening_attempt is not None
                    else None
                ),
                screening_build_only=(
                    row.screening_attempt.build_only
                    if row.screening_attempt is not None
                    else None
                ),
                screening_started_at=(
                    row.screening_attempt.started_at
                    if row.screening_attempt is not None
                    else None
                ),
                screening_deadline=(
                    row.screening_attempt.deadline
                    if row.screening_attempt is not None
                    else None
                ),
                active_benchmarks=active_by_agent.get(row.agent.agent_id, []),
            )
            for row, row_status in page_rows
        ],
    )


def _operations_activity_rows(
    projected: list[tuple[Any, str]],
    *,
    board_statuses: set[str],
    board_active_agent_ids: set[UUID],
    terminal_history_limit: int,
) -> list[tuple[Any, str]]:
    """Keep every live board row plus a bounded finalized history."""
    actionable = [
        item
        for item in projected
        if item[1] in board_statuses or item[0].agent.agent_id in board_active_agent_ids
    ]
    terminal = [
        item
        for item in projected
        if item[1] in {"scored", "live"}
        and item[0].agent.agent_id not in board_active_agent_ids
    ][:terminal_history_limit]
    return actionable + terminal


async def _duplicate_submission_metadata(
    session: AsyncSession, rows: list[Any]
) -> dict[UUID, _DuplicateSubmissionMetadata]:
    """Resolve stored name, version, owner root, and hotkey for copy targets."""
    duplicate_ids = {
        row.agent.duplicate_of for row in rows if row.agent.duplicate_of is not None
    }
    if not duplicate_ids:
        return {}
    loaded = (
        (
            await session.execute(
                select(
                    Agent.agent_id,
                    Agent.name,
                    Agent.version,
                    Agent.miner_hotkey,
                    EvaluationPayment.miner_coldkey,
                )
                .outerjoin(
                    EvaluationPayment,
                    EvaluationPayment.agent_id == Agent.agent_id,
                )
                .where(Agent.agent_id.in_(duplicate_ids))
            )
        )
        .tuples()
        .all()
    )
    if not loaded:
        return {}
    roots = await attested_emission_owner_roots(
        session,
        [
            (
                hotkey,
                emission_owner(miner_hotkey=hotkey, miner_coldkey=coldkey),
            )
            for _agent_id, _name, _version, hotkey, coldkey in loaded
        ],
    )
    return {
        agent_id: _DuplicateSubmissionMetadata(
            name=name,
            version=version,
            owner_root=root,
            miner_hotkey=hotkey,
        )
        for (agent_id, name, version, hotkey, _coldkey), root in zip(
            loaded, roots, strict=True
        )
    }


@dataclass(frozen=True, slots=True)
class _PublicAthReviewSnapshot:
    """Public-safe projection of the latest durable ATH lifecycle event."""

    event: Literal["opened", "reopened", "cleared", "rejected"]
    reason: str
    event_at: datetime
    opened_at: datetime
    original_reason: str
    original_duplicate_of: UUID | None
    # Internal only: the active deferred review's evidence, reduced to closed
    # public enums by ``_public_review_projection``. Never serialized.
    deferred_evidence: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class _QuarantineFinding:
    """Internal only: an active quarantine's review record, never serialized."""

    attempt_id: UUID
    finding_digest: str | None
    finding: dict[str, Any] | None
    review_audit: dict[str, Any] | None
    review_notes: list[Any] | None
    review_notes_digest: str | None


@dataclass(frozen=True, slots=True)
class _ReviewProjectionInputs:
    """Internal only: per-page inputs for ``_public_review_projection``."""

    quarantines: dict[UUID, _QuarantineFinding]
    # attempt_id -> ``concern_hold_count`` from that attempt's pinned settings.
    concern_hold_counts: dict[UUID, int]

    def concern_hold_count(self, attempt_id: UUID | None) -> int:
        """The pinned threshold, else the fail-safe floor of 1."""
        if attempt_id is None:
            return _FAIL_SAFE_CONCERN_HOLD_COUNT
        return self.concern_hold_counts.get(attempt_id, _FAIL_SAFE_CONCERN_HOLD_COUNT)


# Unknown threshold: any substantiated concern on a held budget row is adverse.
_FAIL_SAFE_CONCERN_HOLD_COUNT = 1


async def _pinned_concern_hold_counts(
    session: AsyncSession, attempt_ids: set[UUID]
) -> dict[UUID, int]:
    """``concern_hold_count`` from the review settings each attempt ran under.

    Only an attempt pinned to a settings revision whose checksum and scope
    still match has a knowable threshold. An unbound attempt ran on the
    worker's local bootstrap settings or predates binding, and no stored row
    says which count it used; "the latest revision now" is not it, and an
    operator raising the count later would soften old concern-held rows. Those
    attempts, and any unresolvable binding, use the fail-safe floor of 1: any
    substantiated concern on a held budget row reads ``adverse_signal``.
    """
    if not attempt_ids:
        return {}
    attempts = (
        (
            await session.execute(
                select(
                    ScreeningAttempt.attempt_id,
                    ScreeningAttempt.review_settings_revision,
                    ScreeningAttempt.review_settings_checksum,
                    ScreeningAttempt.review_settings_scope,
                ).where(ScreeningAttempt.attempt_id.in_(attempt_ids))
            )
        )
        .tuples()
        .all()
    )
    pinned = {revision for _, revision, _, _ in attempts if revision is not None}
    revisions = (
        {
            row.revision: row
            for row in await session.scalars(
                select(ScreenerReviewSettingsRevision).where(
                    ScreenerReviewSettingsRevision.revision.in_(pinned)
                )
            )
        }
        if pinned
        else {}
    )
    counts: dict[UUID, int] = {}
    for attempt_id, revision, checksum, scope in attempts:
        row = revisions.get(revision) if revision is not None else None
        if row is None or row.checksum != checksum or row.scope != scope:
            continue
        try:
            counts[attempt_id] = ScreenerReviewSettings.model_validate(
                row.settings
            ).concern_hold_count
        except ValueError:
            continue
    return counts


async def _public_review_inputs(
    session: AsyncSession,
    rows: list[Any],
    ath_reviews: dict[UUID, _PublicAthReviewSnapshot],
) -> _ReviewProjectionInputs:
    """Active quarantine records and pinned hold thresholds for this page.

    At most one quarantine per agent is active
    (``screening_quarantines_one_active_agent_idx``), and the lookup is
    limited to rows whose agent is currently quarantined.
    """
    agent_ids = {
        row.agent.agent_id
        for row in rows
        if row.agent.status == AgentStatus.QUARANTINED
    }
    quarantines: dict[UUID, _QuarantineFinding] = {}
    if agent_ids:
        result = await session.execute(
            select(
                ScreeningQuarantine.agent_id,
                ScreeningQuarantine.attempt_id,
                ScreeningQuarantine.finding_digest,
                ScreeningQuarantine.finding,
                ScreeningQuarantine.review_audit,
                ScreeningQuarantine.review_notes,
                ScreeningQuarantine.review_notes_digest,
            ).where(
                ScreeningQuarantine.agent_id.in_(agent_ids),
                ScreeningQuarantine.status == "active",
            )
        )
        quarantines = {
            agent_id: _QuarantineFinding(
                attempt_id=attempt_id,
                finding_digest=digest,
                finding=finding,
                review_audit=review_audit,
                review_notes=review_notes,
                review_notes_digest=review_notes_digest,
            )
            for (
                agent_id,
                attempt_id,
                digest,
                finding,
                review_audit,
                review_notes,
                review_notes_digest,
            ) in result.tuples()
        }
    attempt_ids = {quarantine.attempt_id for quarantine in quarantines.values()}
    for row in rows:
        review = ath_reviews.get(row.agent.agent_id)
        if review is not None and review.deferred_evidence is not None:
            deep_attempt = deep_review_attempt_id(review.deferred_evidence)
            if deep_attempt is not None:
                attempt_ids.add(deep_attempt)
    return _ReviewProjectionInputs(
        quarantines=quarantines,
        concern_hold_counts=await _pinned_concern_hold_counts(session, attempt_ids),
    )


def _public_review_projection(
    *,
    row_status: str,
    agent: Agent,
    review: _PublicAthReviewSnapshot | None,
    inputs: _ReviewProjectionInputs | None,
) -> tuple[list[PublicDeferredReviewTrigger], PublicReviewConclusion | None]:
    """Public trigger kinds and automated-review conclusion for one row (#562)."""
    if row_status != "under_review":
        return [], None
    evidence = review.deferred_evidence if review is not None else None
    inputs = inputs or _ReviewProjectionInputs(quarantines={}, concern_hold_counts={})
    quarantine = inputs.quarantines.get(agent.agent_id)
    return (
        public_deferred_review_triggers(evidence),
        public_review_conclusion(
            deferred_review_active=evidence is not None,
            deferred_evidence=evidence,
            deferred_concern_hold_count=inputs.concern_hold_count(
                deep_review_attempt_id(evidence)
            ),
            quarantined=agent.status == AgentStatus.QUARANTINED,
            screening_reason_code=agent.screening_reason_code,
            quarantine_finding_digest=(
                quarantine.finding_digest if quarantine is not None else None
            ),
            quarantine_finding=(quarantine.finding if quarantine is not None else None),
            quarantine_review_audit=(
                quarantine.review_audit if quarantine is not None else None
            ),
            quarantine_review_notes=(
                quarantine.review_notes if quarantine is not None else None
            ),
            quarantine_review_notes_digest=(
                quarantine.review_notes_digest if quarantine is not None else None
            ),
            quarantine_concern_hold_count=inputs.concern_hold_count(
                quarantine.attempt_id if quarantine is not None else None
            ),
        ),
    )


_DIRECT_POLICY_V12_REJECTION = re.compile(
    r"\A(?:review rejected:\s*)?reject\b.*\bunder policy v12 for I[1-7]\b",
    re.IGNORECASE | re.DOTALL,
)


def _supersedes_public_similarity_evidence(
    review: _PublicAthReviewSnapshot | None,
) -> bool:
    """Keep a final direct policy-v12 rejection as the sole public evidence."""
    return bool(
        review is not None
        and review.event == "rejected"
        and review.original_duplicate_of is not None
        and _DIRECT_POLICY_V12_REJECTION.match(review.reason.strip())
    )


async def _ath_review_public_snapshot(
    session: AsyncSession, rows: list[Any]
) -> tuple[dict[UUID, _PublicAthReviewSnapshot], dict[UUID, float]]:
    """Load current ATH reasons plus canonical composites for active holds.

    ``Agent.review_reason`` intentionally preserves the first hold reason for
    lifecycle guards. Public projection must instead follow the durable action
    ledger: a reopened hold is explained by its newest ``reopen`` action and a
    resolved review by its clear/reject resolution. The original reason remains
    available only as explicitly labelled history.
    """
    agent_ids = {row.agent.agent_id for row in rows}
    if not agent_ids:
        return {}, {}
    reviews = list(
        await session.scalars(
            select(AthReview).where(AthReview.agent_id.in_(agent_ids))
        )
    )
    latest_actions: dict[UUID, AthReviewAction] = {}
    if reviews:
        actions = await session.scalars(
            select(AthReviewAction)
            .where(
                AthReviewAction.review_id.in_([review.review_id for review in reviews])
            )
            .order_by(
                AthReviewAction.review_id,
                AthReviewAction.created_at.desc(),
                AthReviewAction.action_id.desc(),
            )
        )
        for action in actions:
            latest_actions.setdefault(action.review_id, action)

    snapshots: dict[UUID, _PublicAthReviewSnapshot] = {}
    for review in reviews:
        # Shared with the operator queue and audit projections, so a reopened
        # hold reads the same on every surface. Only the newest action is
        # loaded here: the public page never shows what a reopen withdrew, so
        # it does not pay for the full ledger.
        lifecycle = derive_ath_review_lifecycle(
            review, latest_action=latest_actions.get(review.review_id)
        )
        snapshots[review.agent_id] = _PublicAthReviewSnapshot(
            event=lifecycle.event,
            reason=public_review_reason(lifecycle.reason),
            event_at=lifecycle.event_at,
            opened_at=lifecycle.opened_at,
            original_reason=public_review_reason(
                review.original_reason or DEFAULT_OPEN_REASON
            ),
            original_duplicate_of=review.original_duplicate_of,
            deferred_evidence=(
                review.original_evidence
                if review.status == "pending"
                and review.algorithm_provenance.get("review_kind")
                == DEFERRED_REVIEW_KIND
                and isinstance(review.original_evidence, dict)
                else None
            ),
        )

    active_agent_ids = {
        review.agent_id for review in reviews if review.status == "pending"
    }
    if not active_agent_ids:
        return snapshots, {}
    composites: dict[UUID, list[float]] = {}
    for agent_id, composite in (
        await session.execute(
            select(Score.agent_id, Score.composite).where(
                Score.agent_id.in_(active_agent_ids)
            )
        )
    ).tuples():
        composites.setdefault(agent_id, []).append(float(composite))
    # Match the canonical median used when the score quorum finalized.
    medians = {
        agent_id: float(statistics.median(values))
        for agent_id, values in composites.items()
    }
    return snapshots, medians


async def _public_retry_states(
    request: Request,
    session: AsyncSession,
    *,
    agents: list[Agent],
    now: datetime,
    canonical_version: int,
    heartbeat_rows: list[ValidatorHeartbeat] | None = None,
) -> dict[UUID, AgentRetryState]:
    """Classify retries against validators that can receive a lease now.

    A remaining attempt on an offline heartbeat or an issuance-paused legacy
    validator is preserved ledger capacity, not actionable public queue work.
    """
    available = await work_available_validator_hotkeys(
        session, now=now, heartbeat_rows=heartbeat_rows
    )
    slot_settings = await resolve_slot_settings(request.app.state)
    available.difference_update(slot_settings.paused_validator_hotkeys)
    return await classify_agent_retry_states(
        session,
        agents=agents,
        now=now,
        canonical_version=canonical_version,
        available_validator_hotkeys=available,
    )


@router.get("/activity", response_model=PublicActivityResponse)
async def activity(
    request: Request,
    response: Response,
    session: SessionDep,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    status: Annotated[list[str] | None, Query()] = None,
    downloadable: bool = Query(default=False),
    review: Literal["ath"] | None = Query(default=None),
    q: str | None = Query(default=None, min_length=1, max_length=200),
    miner: str | None = Query(default=None, min_length=47, max_length=48),
) -> PublicActivityResponse:
    """Recent submissions and their safe public pipeline stage, newest first.

    This exposes the evidence a miner needs to understand a failure or review:
    a safe screening category plus the duplicate reference and anti-copy signal
    summary. Artifact locations, hashes, payments, and raw build logs remain
    private.
    """
    response.headers["Cache-Control"] = _ACTIVITY_CACHE_CONTROL
    efficiency_config = await request.app.state.efficiency_settings.resolve(
        getattr(request.app.state, "session_maker", None)
    )
    now = datetime.now(UTC)
    if efficiency_config.enabled:
        await ensure_current_efficiency_state(
            request.app.state, session, efficiency_config, now=now
        )
    requested_statuses = set(status or [])
    unknown_statuses = requested_statuses - _PUBLIC_ACTIVITY_STATUSES
    if unknown_statuses:
        raise HTTPException(
            status_code=422,
            detail="unknown public activity status: "
            + ", ".join(sorted(unknown_statuses)),
        )

    active_version = await active_bench_version(session)
    assignments = await list_active_validator_assignments(session, now=now)
    active_work = await list_active_validator_work(
        session,
        now=now,
        cutoff=now - _VALIDATOR_ONLINE_WINDOW,
        assignments=assignments,
    )
    (
        score_continuation_floor,
        provisional_contender_floor,
    ) = await get_score_priority_floors(
        session,
        bench_version=active_version,
        efficiency_config=efficiency_config,
        now=now,
        active_version=active_version,
    )
    active_assignment_agent_ids = {
        assignment.agent.agent_id
        for assignment in assignments
        if assignment.ticket.bench_version == active_version
    }
    active_validation_agent_ids = {
        work.agent.agent_id
        for work in active_work
        if work.ticket.bench_version == active_version
    }
    release_policy = await artifact_release_policy(session)
    downloadable_agent_ids = await available_public_source_agent_ids(
        session,
        quorum=SCORING_QUORUM,
        policy=release_policy,
        now=now,
        include_pending=True,
    )
    from ditto.api_server.name_claim import expected_netuid as _name_claim_netuid
    from ditto.db.queries.name_claims import active_handle_claims

    handle_claims = await active_handle_claims(session, netuid=_name_claim_netuid())
    # The same cached registration snapshot the leaderboard reads: it labels
    # each row with the miner's UID, and lets a typed UID resolve to the
    # hotkeys holding it so "42" searches that miner's submissions.
    registration = await _current_registration(request)
    registered_uids = registration.uids_by_hotkey if registration else None
    activity_page = await query_public_activity_page(
        session,
        bench_version=active_version,
        page=page,
        limit=limit,
        requested_statuses=requested_statuses,
        downloadable_only=downloadable,
        downloadable_agent_ids=downloadable_agent_ids,
        query=q,
        reserved_name_stems={
            stem for stem, claim in handle_claims.items() if claim.status == "upheld"
        },
        query_miner_hotkeys=_query_uid_hotkeys(q, registered_uids),
        miner_hotkey=miner,
        ath_only=review == "ath",
        active_validation_agent_ids=active_validation_agent_ids,
        active_assignment_agent_ids=active_assignment_agent_ids,
        score_continuation_floor=score_continuation_floor,
    )
    rows = activity_page.rows
    statuses = {row.agent.agent_id: cast(str, row.public_status) for row in rows}
    artifact_releases = await _artifact_release_snapshot(
        session,
        statuses={row.agent.agent_id: row.agent.status for row in rows},
        now=now,
        policy=release_policy,
        netuid=request.app.state.config.chain.netuid,
    )
    ath_reviews, ath_composite = await _ath_review_public_snapshot(session, rows)
    review_inputs = await _public_review_inputs(session, rows, ath_reviews)
    queue_preview = await queue_preview_for_rows(
        session,
        rows=rows,
        statuses=statuses,
        bench_version=active_version,
        now=now,
        score_continuation_floor=score_continuation_floor,
        provisional_contender_floor=provisional_contender_floor,
        rollout=activity_page.admission_rollout,
        waiting_agent_ids=activity_page.waiting_agent_ids,
    )
    avatar_rows = await list_miner_avatars(
        session, hotkeys={row.agent.miner_hotkey for row in rows}
    )
    return _public_activity_response(
        rows=rows,
        active_work=active_work,
        now=now,
        page=page,
        limit=limit,
        requested_statuses=requested_statuses,
        downloadable_only=downloadable,
        query=q,
        score_continuation_floor=score_continuation_floor,
        active_assignment_agent_ids=active_assignment_agent_ids,
        artifact_releases=artifact_releases,
        queue_preview=queue_preview,
        active_bench_version=active_version,
        retry_states=await _public_retry_states(
            request,
            session,
            agents=[row.agent for row in rows],
            now=now,
            canonical_version=active_version,
        ),
        terminal_failure_codes=await terminal_failure_codes(
            session,
            agent_ids=[
                agent_id
                for agent_id, row_status in statuses.items()
                if row_status == "scoring_failed"
            ],
            bench_version=active_version,
        ),
        queue_withdrawn_agent_ids=await removed_agent_ids(
            session,
            agent_ids=[
                agent_id
                for agent_id, row_status in statuses.items()
                if row_status == "not_queued"
            ],
            bench_version=active_version,
        ),
        admission_rollout=activity_page.admission_rollout,
        era_switch_reasons=await switch_closure_reasons(
            session,
            agent_ids=[
                agent_id
                for agent_id, row_status in statuses.items()
                if row_status == "era_changed"
            ],
            bench_version=active_version,
        ),
        duplicate_metadata=await _duplicate_submission_metadata(session, rows),
        ath_reviews=ath_reviews,
        ath_review_composite=ath_composite,
        review_inputs=review_inputs,
        precomputed_statuses=statuses,
        precomputed_status_counts=activity_page.status_counts,
        precomputed_downloadable_count=activity_page.downloadable_count,
        precomputed_total=activity_page.total,
        already_paginated=True,
        precomputed_page_size=limit,
        handle_claims=handle_claims,
        owner_roots=await _attested_owner_roots_for_rows(session, rows),
        strike_colliding_names=True,
        avatar_urls={hotkey: public_avatar_path(hotkey) for hotkey in avatar_rows},
        miner_uids=registered_uids,
        scoring_waits=await _request_scoring_waits(
            request,
            session,
            agents=[
                row.agent
                for row in rows
                if statuses.get(row.agent.agent_id) in _SCORING_WAIT_STATUSES
            ],
            now=now,
            active_version=active_version,
        ),
    )


@router.get(
    "/screener-capacity-watchdog",
    response_model=PublicScreenerWatchdogResponse,
)
async def screener_capacity_watchdog(
    response: Response,
    session: SessionDep,
    environment: Annotated[str, Query(pattern=r"^[a-z][a-z0-9-]{0,31}$")] = "prod",
) -> PublicScreenerWatchdogResponse:
    """Publish controller health and policy-gated GCP safety-net activation.

    The reason describes controller health; current operator routing and
    primary admission can suppress activation even while the controller is
    missing, stale or unready.
    """
    response.headers["Cache-Control"] = "no-store"
    now = datetime.now(UTC)
    snapshot = await session.get(ScreenerCapacitySnapshot, environment)
    activate_fallback, reason = screener_fallback_active(snapshot, now)
    stale = reason in ("controller_missing", "controller_stale")
    if activate_fallback:
        _, settings = await resolve_screener_provider_settings(
            session, environment=environment
        )
        activate_fallback = await screener_gcp_fallback_allowed(
            session, environment=environment, settings=settings
        )
    return PublicScreenerWatchdogResponse(
        generated_at=now,
        controller_stale=stale,
        activate_fallback=activate_fallback,
        reason=reason,
        controller_epoch=snapshot.controller_epoch if snapshot is not None else None,
        controller_source_sha=(
            snapshot.controller_source_sha if snapshot is not None else None
        ),
        provider_ready=snapshot is not None and snapshot.provider_ready and not stale,
    )


async def _public_submission_build_snapshot(
    session: AsyncSession,
    *,
    now: datetime,
    environment: str = "prod",
) -> PublicSubmissionImageBuildSnapshot:
    """Project recent build provenance without provider or job credentials."""
    cutoff = now - _SUBMISSION_BUILD_WINDOW
    active_statuses = ("queued", "leased", "running")
    completed_statuses = ("succeeded", "consumed")
    active_count, targon_completed_count, fallback_authorized_count = (
        await session.execute(
            select(
                func.count().filter(SubmissionImageBuild.status.in_(active_statuses)),
                func.count().filter(
                    SubmissionImageBuild.provider == "targon",
                    SubmissionImageBuild.status.in_(completed_statuses),
                ),
                func.count().filter(SubmissionImageBuild.status == "fallback_required"),
            ).where(
                SubmissionImageBuild.environment == environment,
                SubmissionImageBuild.updated_at >= cutoff,
            )
        )
    ).one()
    recent = (
        await session.execute(
            select(SubmissionImageBuild, Agent.name, Agent.version)
            .join(Agent, Agent.agent_id == SubmissionImageBuild.agent_id)
            .where(
                SubmissionImageBuild.environment == environment,
                SubmissionImageBuild.updated_at >= cutoff,
            )
            .order_by(
                SubmissionImageBuild.updated_at.desc(),
                SubmissionImageBuild.build_id.desc(),
            )
            .limit(_SUBMISSION_BUILD_LIMIT)
        )
    ).all()
    return PublicSubmissionImageBuildSnapshot(
        window_hours=int(_SUBMISSION_BUILD_WINDOW.total_seconds() // 3600),
        active_count=int(active_count),
        targon_completed_count=int(targon_completed_count),
        fallback_authorized_count=int(fallback_authorized_count),
        builds=[
            PublicSubmissionImageBuild(
                agent_id=row.agent_id,
                agent_name=agent_name,
                agent_version=agent_version,
                status=cast(Any, row.status),
                provider=cast(
                    Literal["targon", "gcp", "hetzner", "aws"] | None, row.provider
                ),
                attempt_count=row.attempt_count,
                output_sha256=row.output_sha256,
                output_size_bytes=row.output_size_bytes,
                error_code=row.error_code,
                created_at=row.created_at,
                started_at=row.started_at,
                completed_at=row.completed_at,
                consumed_at=row.consumed_at,
                updated_at=row.updated_at,
            )
            for row, agent_name, agent_version in recent
        ],
    )


@router.get("/operations", response_model=PublicOperationsResponse)
async def operations(
    request: Request,
    response: Response,
    session: SessionDep,
) -> PublicOperationsResponse:
    """Atomic dashboard snapshot for submission pipeline and validator fleet health."""
    # Match the validator's five-second progress cadence. Holding this atomic
    # snapshot longer made a perfectly normal first-report hand-off look frozen
    # after the signed progress heartbeat had already landed.
    response.headers["Cache-Control"] = _OPERATIONS_CACHE_CONTROL
    now = datetime.now(UTC)
    efficiency_config = await request.app.state.efficiency_settings.resolve(
        getattr(request.app.state, "session_maker", None)
    )
    if efficiency_config.enabled:
        await ensure_current_efficiency_state(
            request.app.state, session, efficiency_config, now=now
        )
    heartbeat_rows = await list_validator_heartbeats(session)
    benchmark_rollout = await rollout_state(session, now=now, heartbeats=heartbeat_rows)
    active_version = cast(int, benchmark_rollout["active_version"])
    assignments = await list_active_validator_assignments(session, now=now)
    lease_inference_activity = (
        await load_live_lease_inference_activity(session, now=now)
        if assignments
        else {}
    )
    active_work = await list_active_validator_work(
        session,
        now=now,
        cutoff=now - _VALIDATOR_ONLINE_WINDOW,
        heartbeat_rows=heartbeat_rows,
        assignments=assignments,
        lease_inference_activity=lease_inference_activity,
    )
    run_health = (
        await load_validator_run_health(session, bench_version=active_version, now=now)
        if heartbeat_rows
        else {}
    )
    confirmation_work = await list_active_confirmation_work(session, now=now)
    (
        score_continuation_floor,
        provisional_contender_floor,
    ) = await get_score_priority_floors(
        session,
        bench_version=active_version,
        efficiency_config=efficiency_config,
        now=now,
        active_version=active_version,
    )
    active_assignment_agent_ids = {
        assignment.agent.agent_id
        for assignment in assignments
        if assignment.ticket.bench_version == active_version
    }
    active_validation_agent_ids = {
        work.agent.agent_id
        for work in active_work
        if work.ticket.bench_version == active_version
    }
    release_policy = await artifact_release_policy(session)
    downloadable_agent_ids = await available_public_source_agent_ids(
        session,
        quorum=SCORING_QUORUM,
        policy=release_policy,
        now=now,
    )
    activity_page = await query_public_activity_page(
        session,
        bench_version=active_version,
        page=1,
        limit=1,
        requested_statuses=set(),
        downloadable_only=False,
        downloadable_agent_ids=downloadable_agent_ids,
        query=None,
        ath_only=False,
        active_validation_agent_ids=active_validation_agent_ids,
        active_assignment_agent_ids=active_assignment_agent_ids,
        score_continuation_floor=score_continuation_floor,
        operations_terminal_history_limit=50,
    )
    activity_rows = activity_page.rows
    activity_statuses = {
        row.agent.agent_id: cast(str, row.public_status) for row in activity_rows
    }
    retry_states = await _public_retry_states(
        request,
        session,
        agents=[row.agent for row in activity_rows],
        now=now,
        canonical_version=active_version,
        heartbeat_rows=heartbeat_rows,
    )
    artifact_releases = await _artifact_release_snapshot(
        session,
        statuses={row.agent.agent_id: row.agent.status for row in activity_rows},
        now=now,
        policy=release_policy,
        netuid=request.app.state.config.chain.netuid,
    )
    ath_reviews, ath_composite = await _ath_review_public_snapshot(
        session, activity_rows
    )
    review_inputs = await _public_review_inputs(session, activity_rows, ath_reviews)
    # Operations keeps stored agents.name; handle annotations still travel so
    # the operator board can mark a reserved or stricken stem.
    from ditto.api_server.name_claim import expected_netuid as _name_claim_netuid
    from ditto.db.queries.name_claims import active_handle_claims

    handle_claims = await active_handle_claims(session, netuid=_name_claim_netuid())
    registration = await _current_registration(request)
    registered_uids = registration.uids_by_hotkey if registration else None
    owner_roots = await _attested_owner_roots_for_rows(session, activity_rows)
    avatar_rows = await list_miner_avatars(
        session, hotkeys={row.agent.miner_hotkey for row in activity_rows}
    )
    activity_snapshot = _public_activity_response(
        rows=activity_rows,
        active_work=active_work,
        now=now,
        page=1,
        limit=max(1, activity_page.total),
        requested_statuses=set(),
        downloadable_only=False,
        query=None,
        score_continuation_floor=score_continuation_floor,
        active_assignment_agent_ids=active_assignment_agent_ids,
        artifact_releases=artifact_releases,
        # The board renders the "up next" badge off this ranking, so it must go
        # through the same shared preview ``/activity`` does. It did not, and a
        # stranded previous-generation backlog kept holding the head of the
        # miner-facing queue after that was fixed on the other endpoint.
        queue_preview=await queue_preview_for_rows(
            session,
            rows=activity_rows,
            statuses=activity_statuses,
            bench_version=active_version,
            now=now,
            score_continuation_floor=score_continuation_floor,
            provisional_contender_floor=provisional_contender_floor,
            rollout=activity_page.admission_rollout,
            waiting_agent_ids=activity_page.waiting_agent_ids,
        ),
        active_bench_version=active_version,
        retry_states=retry_states,
        terminal_failure_codes=await terminal_failure_codes(
            session,
            agent_ids=[
                agent_id
                for agent_id, row_status in activity_statuses.items()
                if row_status == "scoring_failed"
            ],
            bench_version=active_version,
        ),
        duplicate_metadata=await _duplicate_submission_metadata(session, activity_rows),
        ath_reviews=ath_reviews,
        ath_review_composite=ath_composite,
        review_inputs=review_inputs,
        precomputed_statuses=activity_statuses,
        precomputed_status_counts=activity_page.status_counts,
        precomputed_downloadable_count=activity_page.downloadable_count,
        precomputed_total=activity_page.total,
        already_paginated=True,
        precomputed_page_size=max(1, len(activity_rows)),
        handle_claims=handle_claims,
        owner_roots=owner_roots,
        strike_colliding_names=False,
        avatar_urls={hotkey: public_avatar_path(hotkey) for hotkey in avatar_rows},
        miner_uids=registered_uids,
        scoring_waits=await _request_scoring_waits(
            request,
            session,
            agents=[
                row.agent
                for row in activity_rows
                if activity_statuses.get(row.agent.agent_id) in _SCORING_WAIT_STATUSES
            ],
            now=now,
            active_version=active_version,
        ),
    )
    validator_snapshot = _validator_heartbeats_response(
        rows=heartbeat_rows,
        assignments=assignments,
        active_work=active_work,
        confirmation_work=confirmation_work,
        orphaned_leases=await list_orphaned_leases(
            session, now=now, live_slots=_leased_slots(assignments)
        ),
        now=now,
        active_bench_version=active_version,
        slot_settings=await resolve_slot_settings(request.app.state),
        round_reservation_active=await round_reservation_active(
            request.app.state, session
        ),
        lease_inference_activity=lease_inference_activity,
        # The dashboard reads the fleet from this snapshot, not /validators, so
        # it needs the same cap for its memory-limited slots and fix path, plus
        # the live source-free enforcement flag so blocked validators never read
        # healthy on the dashboard.
        sandbox_memory_limit_mib=await _live_sandbox_memory_limit_mib(
            request.app.state, session
        ),
        require_source_free_screened_images=_require_source_free_screened_images(
            request.app.state
        ),
        run_health=run_health,
        run_health_window_hours=_RUN_HEALTH_WINDOW_HOURS,
    )
    rows_by_agent = {row.agent.agent_id: row for row in activity_rows}
    desired_version = cast(int, benchmark_rollout["desired_version"])
    desired_work: dict[UUID, list[PublicBenchmarkProgress]] = {}
    for work in active_work:
        if work.ticket.bench_version != desired_version:
            continue
        desired_work.setdefault(work.agent.agent_id, []).append(
            _public_benchmark_progress(work, now)
        )
    rollout_queue: list[PublicRolloutQueueEntry] = []
    if desired_version > active_version and benchmark_rollout["status"] in {
        "collecting",
        "blocked_ineligible",
    }:
        for member in benchmark_rollout["members"]:
            agent_id = UUID(member["agent_id"])
            row = rows_by_agent.get(agent_id)
            if row is None:
                continue
            progress = sorted(
                desired_work.get(agent_id, []), key=lambda item: item.slot_id
            )
            retry = retry_states.get(agent_id)
            rollout_queue.append(
                PublicRolloutQueueEntry(
                    agent_id=agent_id,
                    miner_hotkey=row.agent.miner_hotkey,
                    # Operator rollout queue: stored name, not the public strike.
                    name=row.agent.name,
                    version=row.agent.version,
                    submitted_at=row.agent.created_at,
                    bench_version=desired_version,
                    position=int(member["position"]),
                    status="evaluating" if progress else "waiting_validator",
                    score_count=int(member["score_count"]),
                    quorum=SCORING_QUORUM,
                    # Cohort membership plus its transaction-bound desired-era
                    # dataset is itself queue admission. Before the first ticket
                    # there is no retry row to classify, but the truthful state
                    # is queued rather than unknown.
                    retry_state=retry.state if retry is not None else "queued",
                    retry_after=(
                        retry.earliest_retry_after if retry is not None else None
                    ),
                    retry_disposition=(
                        retry.disposition if retry is not None else None
                    ),
                    terminal_failure_code=(
                        public_validation_failure_code(retry.terminal_failure_code)
                        if retry is not None
                        else None
                    ),
                    hold_failure_code=(
                        public_validation_failure_code(retry.hold_failure_code)
                        if retry is not None
                        else None
                    ),
                    active_benchmarks=progress,
                )
            )
    return PublicOperationsResponse(
        generated_at=now,
        active_bench_version=cast(int, benchmark_rollout["active_version"]),
        desired_bench_version=cast(int, benchmark_rollout["desired_version"]),
        benchmark_rollout_status=cast(
            Literal[
                "inactive",
                "collecting",
                "blocked_ineligible",
                "activated",
                "superseded",
            ],
            benchmark_rollout["status"],
        ),
        activity=activity_snapshot,
        rollout_queue=rollout_queue,
        validators=validator_snapshot,
        submission_builds=await _public_submission_build_snapshot(session, now=now),
    )


@router.post(
    "/agent/{agent_id}/dispute",
    response_model=CreateScreeningDisputeResponse,
    status_code=201,
)
async def create_screening_dispute(
    response: Response,
    session: SessionDep,
    agent_id: UUID,
    payload: CreateScreeningDisputeRequest,
) -> CreateScreeningDisputeResponse:
    """Record the submitting hotkey's single appeal.

    Two kinds share the one-per-submission slot. A rejected submission with a
    rejected quarantine files a ``screening`` dispute (optionally citing gate
    notes). A scored, live, evaluating or held submission that cites bench
    v13+ ``gate_note_ids`` files a ``gate_notes`` dispute against those exact
    notes -- the appeal path the shadow verdict exists for, so a would-be zero
    can be contested before any gate enforces. Anything else is a 409.
    """

    response.headers["Cache-Control"] = "no-store"
    dispute: ScreeningDispute | None = None
    try:
        async with session.begin():
            agent = await session.scalar(
                select(Agent).where(Agent.agent_id == agent_id).with_for_update()
            )
            if agent is None:
                raise HTTPException(status_code=404, detail="submission not found")
            if not _verify_signature(
                agent.miner_hotkey,
                screening_dispute_signing_message(agent_id, payload.message),
                payload.signature,
            ):
                raise HTTPException(
                    status_code=401,
                    detail="signature did not verify against the submitting hotkey",
                )
            if await session.scalar(
                select(ScreeningDispute).where(ScreeningDispute.agent_id == agent_id)
            ):
                raise HTTPException(
                    status_code=409,
                    detail="this submission has already used its one dispute",
                )
            quarantine = await session.scalar(
                select(ScreeningQuarantine)
                .where(
                    ScreeningQuarantine.agent_id == agent_id,
                    ScreeningQuarantine.status == "resolved",
                    ScreeningQuarantine.resolution == "reject",
                )
                .order_by(ScreeningQuarantine.resolved_at.desc())
                .with_for_update()
            )
            if agent.status == AgentStatus.REJECTED and quarantine is not None:
                kind = "screening"
            elif payload.gate_note_ids and agent.status in GATE_NOTE_DISPUTE_STATUSES:
                kind = "gate_notes"
                quarantine = None
            else:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "only a rejected quarantine decision, or cited bench v13+ "
                        "gate notes on a scored submission, can be disputed"
                    ),
                )
            gate_note_ids: list[str] | None = None
            if payload.gate_note_ids:
                # A cited gate note must re-derive from THIS submission's own
                # accepted scores: the id is a function of the score identity
                # and the note, so a foreign or invented id cannot be linked.
                # Checked before anything is written, so the one dispute is
                # not spent on a malformed appeal.
                own_scores = list(
                    (
                        await session.scalars(
                            select(Score).where(Score.agent_id == agent_id)
                        )
                    ).all()
                )
                known = gate_note_ids_for(agent_id=agent_id, scores=own_scores)
                unknown = [nid for nid in payload.gate_note_ids if nid not in known]
                if unknown:
                    raise HTTPException(
                        status_code=422,
                        detail="gate note id does not belong to this submission",
                    )
                gate_note_ids = list(dict.fromkeys(payload.gate_note_ids))
            dispute = ScreeningDispute(
                dispute_id=uuid4(),
                agent_id=agent.agent_id,
                kind=kind,
                quarantine_id=(
                    quarantine.quarantine_id if quarantine is not None else None
                ),
                miner_hotkey=agent.miner_hotkey,
                message=payload.message,
                status="pending",
                created_at=datetime.now(UTC),
                gate_note_ids=gate_note_ids,
            )
            session.add(dispute)
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="this submission has already used its one dispute",
        ) from exc

    assert dispute is not None
    return CreateScreeningDisputeResponse(dispute=_public_dispute(dispute))


@router.get("/agent/{agent_id}/summary", response_model=PublicAgentSummary)
async def agent_summary(
    request: Request,
    response: Response,
    session: SessionDep,
    agent_id: UUID,
) -> PublicAgentSummary:
    """Return only the fields needed to paint an agent card at a glance.

    This route is the direct-link hot path. It deliberately avoids the global
    activity population, queue preview, artifact-release calculation, and full
    attempt/score history. Those remain available from the independent pipeline
    route, which clients may load concurrently without blocking this response.
    """
    response.headers["Cache-Control"] = "public, max-age=10"
    now = datetime.now(UTC)
    efficiency_config = await request.app.state.efficiency_settings.resolve(
        getattr(request.app.state, "session_maker", None)
    )
    if efficiency_config.enabled:
        await ensure_current_efficiency_state(
            request.app.state, session, efficiency_config, now=now
        )
    active_version = await active_bench_version(session)
    row = await get_public_activity_by_id(
        session,
        agent_id=agent_id,
        bench_version=active_version,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="submission not found")

    active_work = await list_active_validator_work(
        session,
        now=now,
        cutoff=now - _VALIDATOR_ONLINE_WINDOW,
        agent_id=agent_id,
    )
    assignments = await list_active_validator_assignments(
        session,
        now=now,
        agent_id=agent_id,
    )
    active_assignment_agent_ids = {
        assignment.agent.agent_id
        for assignment in assignments
        if assignment.ticket.bench_version == active_version
    }
    needs_queue_state = row.agent.status in {
        AgentStatus.SCREENING_PASSED,
        AgentStatus.EVALUATING,
    }
    admitted = (
        await agent_is_admitted(
            session,
            bench_version=active_version,
            agent_id=agent_id,
        )
        if needs_queue_state
        else True
    )
    retired = (
        agent_id in await retired_agent_ids(session, agent_ids={agent_id})
        if needs_queue_state
        else False
    )
    entry_terminal_codes = (
        await terminal_failure_codes(
            session, agent_ids=[agent_id], bench_version=active_version
        )
        if needs_queue_state
        else {}
    )
    score_floor = (
        await get_score_continuation_floor(
            session,
            bench_version=active_version,
            efficiency_config=efficiency_config,
            now=now,
        )
        if row.agent.status == AgentStatus.EVALUATING
        and row.score_count == SCORING_QUORUM - 1
        else None
    )
    # Which gate refused a waiting row: an operator removal (``not_queued``) or
    # the era boundary (``era_changed``). A finalized row with no active-version
    # score is checked against the stranded predicate. Both reads are skipped
    # for every other row.
    summary_withdrawn = (
        needs_queue_state
        and not admitted
        and bool(
            await removed_agent_ids(
                session, agent_ids=[agent_id], bench_version=active_version
            )
        )
    )
    finalized_without_active_score = (
        row.agent.status in {AgentStatus.SCORED, AgentStatus.LIVE}
        and row.score_count == 0
    )
    summary_rollout = (
        await admission_rollout_for_active_version(
            session, bench_version=active_version
        )
        if (needs_queue_state and not admitted) or finalized_without_active_score
        else None
    )
    summary_previous_era_scored = finalized_without_active_score and bool(
        await previous_era_scored_agent_ids(
            session,
            agent_ids=[agent_id],
            bench_version=active_version,
            rollout=summary_rollout,
        )
    )
    status = _public_activity_status(
        row.agent.status,
        screening_policy_version=row.agent.screening_policy_version,
        has_active_attempt=row.screening_attempt is not None,
        has_active_validation=any(
            work.ticket.bench_version == active_version for work in active_work
        ),
        has_live_assignment=agent_id in active_assignment_agent_ids,
        score_count=row.score_count,
        highest_composite=row.highest_composite,
        score_continuation_floor=score_floor,
        benchmark_admitted=admitted,
        retired=retired,
        terminal_failure=agent_id in entry_terminal_codes,
        screening_retry_authorized=bool(
            await session.scalar(
                select(Agent.agent_id).where(
                    Agent.agent_id == agent_id,
                    failed_screening_retry_authorized(),
                )
            )
        )
        if row.agent.status == AgentStatus.SCREENING_FAILED
        else False,
        queue_withdrawn=summary_withdrawn,
        previous_era_scored=summary_previous_era_scored,
    )

    ath_reviews: dict[UUID, _PublicAthReviewSnapshot] = {}
    ath_composites: dict[UUID, float] = {}
    if row.agent.status in {AgentStatus.ATH_PENDING_REVIEW, AgentStatus.BANNED}:
        ath_reviews, ath_composites = await _ath_review_public_snapshot(session, [row])
    duplicate_metadata = (
        await _duplicate_submission_metadata(session, [row])
        if row.agent.duplicate_of is not None
        else {}
    )
    review = ath_reviews.get(agent_id)
    review_projection = _public_review_projection(
        row_status=status,
        agent=row.agent,
        review=review,
        inputs=await _public_review_inputs(session, [row], ath_reviews),
    )
    show_similarity_evidence = not _supersedes_public_similarity_evidence(review)
    duplicate = (
        duplicate_metadata.get(row.agent.duplicate_of)
        if row.agent.duplicate_of is not None and show_similarity_evidence
        else None
    )
    from ditto.api_server.name_claim import expected_netuid as _name_claim_netuid
    from ditto.db.queries.name_claims import active_handle_claims

    handle_claims = await active_handle_claims(session, netuid=_name_claim_netuid())
    owner_roots = await _attested_owner_roots_for_rows(session, [row])
    owner_root = owner_roots.get(
        agent_id,
        emission_owner(
            miner_hotkey=row.agent.miner_hotkey,
            miner_coldkey=row.miner_coldkey,
        ),
    )
    display_name, name_handle = _public_named(row.agent.name, owner_root, handle_claims)
    avatar = await get_miner_avatar(session, hotkey=row.agent.miner_hotkey)
    season_expiry = (
        await _agent_season_expiry(session, agent_id, bench_version=active_version)
        if row.agent.status == AgentStatus.SCORED
        else None
    )
    return PublicAgentSummary(
        generated_at=now,
        agent_id=agent_id,
        season_expiry=season_expiry,
        miner_hotkey=row.agent.miner_hotkey,
        name=display_name,
        name_handle=name_handle,
        avatar_url=(
            public_avatar_path(row.agent.miner_hotkey) if avatar is not None else None
        ),
        version=row.agent.version,
        status=status,
        submitted_at=row.agent.created_at,
        last_scored_at=_aware(row.last_scored_at),
        score_count=row.score_count,
        score_composite=row.score_composite,
        quorum=SCORING_QUORUM,
        screening_reason=(
            None
            if status in {"waiting_screening", "screening"}
            else row.agent.screening_reason
        ),
        duplicate_of=row.agent.duplicate_of if show_similarity_evidence else None,
        duplicate_name=_public_duplicate_name(duplicate, handle_claims, strike=True),
        duplicate_version=duplicate.version if duplicate is not None else None,
        duplicate_hotkey=duplicate.miner_hotkey if duplicate is not None else None,
        review_reason=(
            review.reason
            if review is not None
            else public_review_reason(row.agent.review_reason)
        ),
        review_event=review.event if review is not None else None,
        review_event_at=review.event_at if review is not None else None,
        review_original_reason=(
            review.original_reason
            if review is not None and show_similarity_evidence
            else None
        ),
        review_opened_at=review.opened_at if review is not None else None,
        deferred_review_triggers=review_projection[0],
        review_conclusion=review_projection[1],
        preserved_composite=ath_composites.get(agent_id),
        active_benchmarks=[
            _public_benchmark_progress(
                work,
                now,
                owner_root=owner_root,
                handle_claims=handle_claims,
                strike=True,
            )
            for work in active_work
        ],
        scoring_wait=(
            await _request_scoring_waits(
                request,
                session,
                agents=[row.agent] if status in _SCORING_WAIT_STATUSES else [],
                now=now,
                active_version=active_version,
            )
        ).get(row.agent.agent_id),
        queue_withdrawn=status == "not_queued" and summary_withdrawn,
        era_change=(
            era_change(
                bench_version=active_version,
                rollout=summary_rollout,
                previous_era_scored=summary_previous_era_scored,
                switch_reason=(
                    await switch_closure_reasons(
                        session, agent_ids=[agent_id], bench_version=active_version
                    )
                ).get(agent_id),
            )
            if status == "era_changed"
            else None
        ),
    )


# An L1 model turn that timed out with lease time left. Operator-retried, so
# it reports parked rather than stuck. ``source-review-retryable-infra`` is the
# code's historical spelling, kept so older rows still render (#2458).
_SOURCE_REVIEW_MODEL_TIMEOUT_REASON_CODES = (
    reason_codes.SOURCE_REVIEW_MODEL_TIMEOUT,
    reason_codes.SOURCE_REVIEW_RETRYABLE_INFRA,
)

# The lane each Ditto-side admission failure stopped in, from the shared
# screening registry (``ditto_screening_protocol.reason_codes``). Any other
# reason code names no lane the public pipeline can vouch for.
_ADMISSION_LANE_BY_REASON_CODE: dict[str, PublicAdmissionLane] = dict(
    reason_codes.ADMISSION_LANE_BY_REASON_CODE
)


async def _admission_lane(
    session: AsyncSession, attempt: ScreeningAttempt
) -> PublicAdmissionLane | None:
    """The admission lane ``attempt`` is in or stopped in, when Platform knows.

    A failure's reason code names the lane that failed. Otherwise the attempt's
    Platform-queued image build orders the lanes: build, then runtime smoke,
    then source review. A worker-local build or smoke leaves no row to evidence
    its progress, so that lane stays unknown. A lease expiry names no lane, so
    it too is ordered by the build.
    """
    if (
        attempt.reason_code is not None
        and attempt.reason_code != LEASE_EXPIRED_REASON_CODE
    ):
        return _ADMISSION_LANE_BY_REASON_CODE.get(attempt.reason_code)
    build = await session.scalar(
        select(SubmissionImageBuild).where(
            SubmissionImageBuild.attempt_id == attempt.attempt_id
        )
    )
    if build is None:
        return None
    if build.status in ("queued", "leased", "running"):
        return "build"
    if build.status not in ("succeeded", "consumed"):
        return None
    if build.runtime_status in ("pending", "running"):
        return "runtime_smoke"
    if build.runtime_status == "succeeded" and not attempt.build_only:
        return "source_review"
    return None


@router.get("/agent/{agent_id}/pipeline", response_model=PublicSubmissionPipeline)
async def agent_pipeline(
    request: Request,
    response: Response,
    session: SessionDep,
    agent_id: UUID,
) -> PublicSubmissionPipeline:
    """Screening history, validator progress, and accepted scores for a submission.

    Accepted scores are visible before quorum with the seed and version-pinned
    dataset command needed to reproduce them. The canonical aggregate remains
    null until the independent-score quorum is reached.
    """
    response.headers["Cache-Control"] = "public, max-age=10"
    now = datetime.now(UTC)
    efficiency_config = await request.app.state.efficiency_settings.resolve(
        getattr(request.app.state, "session_maker", None)
    )
    if efficiency_config.enabled:
        await ensure_current_efficiency_state(
            request.app.state, session, efficiency_config, now=now
        )
    agent = await session.get(Agent, agent_id)
    if agent is None or agent.miner_hotkey == BUILTIN_ORACLE_HOTKEY:
        raise HTTPException(status_code=404, detail="submission not found")

    attempts = await list_screening_attempts(session, agent_id=agent_id)
    admission_retry: PublicAdmissionRetry | None = None
    if agent.status in (
        AgentStatus.UPLOADED,
        AgentStatus.SCREENING,
        AgentStatus.SCREENING_FAILED,
    ):
        latest_attempt = attempts[0] if attempts else None
        last_failure_infrastructure = bool(
            latest_attempt is not None
            and latest_attempt.status in ("failed", "expired")
            and (latest_attempt.reason_code or "")
            in (*PROVIDER_BACKOFF_REASON_CODES, *INFRA_AUTO_RETRY_REASON_CODES)
        )
        next_retry_at: datetime | None = None
        if agent.status == AgentStatus.SCREENING:
            retry_state: Literal[
                "queued", "running", "parked", "stuck", "retry_queued"
            ] = "running"
        elif agent.status == AgentStatus.UPLOADED or latest_attempt is None:
            retry_state = "queued"
        else:
            overridden = await session.scalar(
                select(ScreeningRetryOverride.override_id)
                .where(ScreeningRetryOverride.attempt_id == latest_attempt.attempt_id)
                .limit(1)
            )
            scheduled = (
                (
                    await plan_infra_retries(
                        session, now=now, agent_ids=[agent_id], fleet_scan=False
                    )
                ).decisions.get(agent_id)
                if latest_attempt.reason_code in INFRA_AUTO_RETRY_REASON_CODES
                # The claim never retries an agent withdrawn from the validator
                # queue or from the active benchmark era; do not promise it.
                and await infra_retry_agent_admitted(session, agent_id)
                else None
            )
            if overridden is not None:
                retry_state = "retry_queued"
            elif (
                latest_attempt.reason_code in _SOURCE_REVIEW_MODEL_TIMEOUT_REASON_CODES
            ):
                retry_state = "parked"
            elif scheduled is not None and scheduled.state != "capped":
                # Automatic, bounded retry: the miner sees the earliest start
                # (per-artifact backoff; the fleet breaker is not consulted on
                # this unauthenticated path). A capped or aged-out agent falls
                # through to ``stuck``: an operator must retry it.
                retry_state = "retry_queued"
                next_retry_at = scheduled.next_retry_at
            elif last_failure_infrastructure:
                retry_state = "stuck"
            else:
                retry_state = "parked"
        admission_retry = PublicAdmissionRetry(
            state=retry_state,
            attempt_count=len(attempts),
            next_retry_at=next_retry_at,
            last_failure_infrastructure=last_failure_infrastructure,
            # A queued submission has not entered this cycle's first lane yet.
            lane=(
                await _admission_lane(session, latest_attempt)
                if latest_attempt is not None and retry_state != "queued"
                else None
            ),
        )
    quarantines = list(
        await session.scalars(
            select(ScreeningQuarantine).where(ScreeningQuarantine.agent_id == agent_id)
        )
    )
    ordinary_review: PublicOrdinaryReview | None = None
    # Reimplements ditto.db.queries.source_review_queue_slo's
    # load_agent_ordinary_review_state inline (reusing the attempts/quarantines
    # rows already fetched above, rather than a second round trip). The two are
    # behaviourally equivalent by construction; keep them in sync by hand if
    # either changes (or fold this into a call to that function).
    if agent.status in ORDINARY_REVIEW_ACTIONABLE_STATUSES:
        latest_attempt = attempts[0] if attempts else None
        ordinary_reason: (
            Literal[
                "active_work", "capacity_wait", "infrastructure_backoff", "escalation"
            ]
            | None
        ) = None
        if agent.status == AgentStatus.QUARANTINED:
            active_quarantine = next(
                (
                    quarantine
                    for quarantine in quarantines
                    if quarantine.status == "active"
                ),
                None,
            )
            # No active quarantine row despite QUARANTINED status is the same
            # resolved-quarantine reconciliation gap
            # ``ditto.db.queries.source_review_queue_slo`` excludes from the
            # operator snapshot; do not show a miner a guess here either.
            if active_quarantine is not None:
                ordinary_reason = "escalation"
        elif latest_attempt is None:
            ordinary_reason = "capacity_wait"
        elif latest_attempt.status == "running":
            ordinary_reason = "active_work"
        elif latest_attempt.status in ("failed", "expired"):
            ordinary_reason = "infrastructure_backoff"
        if ordinary_reason is not None:
            # Subnet-wide typical durations, not per-agent: cheap relative to
            # the rest of this handler and bounded by the 10s response cache
            # above; revisit with a short-TTL cache (see
            # ``QueuePolicySettingsResolver``) if this shows up as hot.
            typical = await load_source_review_queue_slo_snapshot(session)
            # Stable clock: the agent's own created_at, which a retry (a new
            # screening_attempts row) cannot reset -- see the query module's
            # docstring. current_attempt_age_seconds separately answers "how
            # long has the CURRENT attempt been going".
            ordinary_review = PublicOrdinaryReview(
                reason=ordinary_reason,
                age_seconds=max(0.0, (now - agent.created_at).total_seconds()),
                current_attempt_age_seconds=(
                    max(0.0, (now - latest_attempt.started_at).total_seconds())
                    if latest_attempt is not None
                    else None
                ),
                typical_p50_seconds=typical.p50_age_seconds,
                typical_p95_seconds=typical.p95_age_seconds,
            )
    ath_review: PublicAthReview | None = None
    if agent.status == AgentStatus.ATH_PENDING_REVIEW:
        # The operator snapshot's own statement, filtered to this agent, so
        # the public reason can never drift from the operator one. A
        # stranded-hold ghost reads as None here too.
        ath_state = await load_agent_ath_review_state(session, agent_id=agent_id)
        if ath_state is not None:
            # Subnet-wide typical durations over every pending ATH hold. The
            # queue is small, and the 10s response cache above bounds this.
            ath_typical = (await load_ath_review_queue_slo_snapshot(session)).ath
            ath_review = PublicAthReview(
                reason=ath_state.reason,
                age_seconds=ath_state.age_seconds,
                typical_p50_seconds=ath_typical.p50_age_seconds,
                typical_p95_seconds=ath_typical.p95_age_seconds,
            )
    quarantines_by_attempt = {
        quarantine.attempt_id: quarantine for quarantine in quarantines
    }
    resolved_quarantines_by_attempt: dict[
        UUID,
        tuple[
            Literal["release", "rescreen", "reject"] | None,
            datetime | None,
            str | None,
        ],
    ] = {
        quarantine.attempt_id: (
            cast(Literal["release", "rescreen", "reject"], quarantine.resolution),
            quarantine.resolved_at,
            quarantine.resolution_reason,
        )
        for quarantine in quarantines
        if quarantine.status == "resolved"
        and quarantine.resolution in {"release", "rescreen", "reject"}
    }
    public_reviews_by_attempt = {
        attempt.attempt_id: _public_terminal_screening_review(
            quarantines_by_attempt.get(attempt.attempt_id),
            artifact_sha256=agent.sha256,
            attempt=attempt,
        )
        for attempt in attempts
    }
    tickets = list(
        await session.scalars(
            select(ValidatorTicket)
            .where(
                ValidatorTicket.agent_id == agent_id,
                # A generator-round lease is not a validation attempt, and a
                # round-only row has none to report.
                generator_round_free_ticket(),
            )
            .order_by(
                ValidatorTicket.issued_at.desc(),
                ValidatorTicket.validator_hotkey,
            )
        )
    )
    # SN-500: miners see their own harness memory beside their inference
    # spend. Bounded: one indexed rollup and at most 20 recent runs.
    memory_rollup, memory_runs = await agent_harness_memory(
        session, agent_id=agent_id, limit=_PUBLIC_HARNESS_MEMORY_RUNS
    )
    inference_grants = list(
        await session.scalars(
            select(InferenceGrant)
            .where(InferenceGrant.agent_id == agent_id)
            .order_by(
                InferenceGrant.created_at,
                InferenceGrant.validator_hotkey,
                InferenceGrant.ticket_deadline,
            )
        )
    )
    now = datetime.now(UTC)
    active_work = [
        work
        for work in await list_active_validator_work(
            session, now=now, cutoff=now - _VALIDATOR_ONLINE_WINDOW
        )
        if work.agent.agent_id == agent_id
    ]
    # Keyed by the *ticket* the work belongs to, not just the hotkey. A validator
    # holds one ticket per (agent, bench_version), so keying on the hotkey alone
    # painted its already-finished v2/v3 rows as "Scoring now", with the live v4
    # progress bar attached, the moment it picked up the v4 ticket.
    active_by_ticket = {
        (work.ticket.validator_hotkey, work.ticket.bench_version): work
        for work in active_work
    }
    # Public projection: ``per_case`` carries only the published case fields,
    # which is all ``_safe_case_results`` reads. The full blob is ~1.8 MB a row.
    accepted_scores = await list_public_agent_scores(session, agent_id=agent_id)
    canonical_version = await active_bench_version(session)
    # The same classification the operations feed publishes, for one agent. A
    # submission that is finalized, withdrawn, or has no validator work yet is
    # absent from the result, which is the null case on the wire.
    validator_retry_state = (
        await _public_retry_states(
            request,
            session,
            agents=[agent],
            now=now,
            canonical_version=canonical_version,
        )
    ).get(agent_id)
    validator_retry = (
        PublicValidatorRetry(
            state=validator_retry_state.state,
            disposition=validator_retry_state.disposition,
            terminal_failure_code=public_validation_failure_code(
                validator_retry_state.terminal_failure_code
            ),
            hold_failure_code=public_validation_failure_code(
                validator_retry_state.hold_failure_code
            ),
            retry_after=validator_retry_state.earliest_retry_after,
        )
        if validator_retry_state is not None
        else None
    )
    # A terminal close-out is a withdrawal, and the retry classifier skips
    # withdrawn rows, so the verdict would vanish from the wire exactly when
    # it became final. Publish it from the withdrawal instead. The same
    # verdict read live (not yet withdrawn) counts too, so a row stranded
    # before the platform began writing these does not read as waiting.
    pipeline_terminal_code: str | None = None
    if agent.status == AgentStatus.EVALUATING:
        pipeline_terminal_code = (
            await terminal_failure_codes(
                session, agent_ids=[agent_id], bench_version=canonical_version
            )
        ).get(agent_id)
    if (
        pipeline_terminal_code is None
        and validator_retry_state is not None
        and validator_retry_state.disposition == "terminal_artifact_failure"
        and validator_retry_state.bench_version == canonical_version
    ):
        pipeline_terminal_code = validator_retry_state.terminal_failure_code
    if pipeline_terminal_code is not None and validator_retry is None:
        validator_retry = PublicValidatorRetry(
            state="exhausted",
            disposition="terminal_artifact_failure",
            terminal_failure_code=public_validation_failure_code(
                pipeline_terminal_code
            ),
            hold_failure_code=None,
            retry_after=None,
        )
    # Read every generation before owner reduction, then run the same current
    # official-score resolver and canonical owner dedupe used by ranking/floor
    # authority. The old detail path read the SQL pre-efficiency representative,
    # so a cheaper equal-quality generation could lead the board/ledger while
    # its own family panel still marked its expensive sibling representative.
    current_ledger_rows = await list_eligible_ledger(
        session,
        include_fingerprints=False,
        include_details=False,
        # Every owner candidate is ranked once below with the fully resolved
        # score. Asking SQL to compute the continual fold too duplicates that
        # work without changing this undeduplicated population.
        owner_score="canonical",
        dedupe_owners=False,
        active_version=canonical_version,
    )
    family_bench_version = (
        current_ledger_rows[0].bench_version
        if current_ledger_rows
        else canonical_version
    )
    current_families = await list_submission_family_members(
        session, bench_version=family_bench_version
    )
    agent_family_members = next(
        (
            members
            for members in current_families.values()
            if any(member.agent_id == agent_id for member in members)
        ),
        [],
    )
    # The family representative and canonical queue floor consume the same
    # owner-complete ranking snapshot in the ordinary (non-rollout) case. Keep
    # one score map for both instead of independently rebuilding the global
    # ledger for every per-agent request.
    current_ranking_scores = None
    if current_ledger_rows and (
        agent_family_members or family_bench_version == canonical_version
    ):
        current_ranking_scores = await resolve_ranking_scores(
            session,
            rows=current_ledger_rows,
            bench_version=None,
            efficiency_config=efficiency_config,
            now=now,
            active_version=canonical_version,
        )
    if agent_family_members:
        family_agent_ids = {member.agent_id for member in agent_family_members}
        current_representatives = dedupe_owner_rows(
            current_ledger_rows,
            scores=current_ranking_scores or {},
        )
        official_representative_id = next(
            (
                ledger_row.agent_id
                for ledger_row in current_representatives
                if ledger_row.agent_id in family_agent_ids
            ),
            agent_family_members[0].agent_id,
        )
        from ditto.api_server.name_claim import expected_netuid as _name_claim_netuid
        from ditto.db.queries.name_claims import active_handle_claims

        submission_family = _public_submission_family(
            agent_family_members,
            representative_agent_id=official_representative_id,
            handle_claims=await active_handle_claims(
                session, netuid=_name_claim_netuid()
            ),
        )
    else:
        submission_family = None
    canonical_scores = [
        score for score in accepted_scores if score.bench_version == canonical_version
    ]
    # The era this submission's progress is *reported* against, which is not
    # always the active one. Counting a closed-generation row against the active
    # version told a miner who got 2 of 3 in v6 that they had "0 of 3", reading
    # as if their accepted work had vanished.
    #
    # Any accepted score in the active version settles it: that submission is
    # current-generation work and its progress is the active era's, even when it
    # also holds a ticket for a version being rolled out ahead of the active one.
    # Only a submission with no foothold in the active era falls back, and then
    # to the same resolution the validator-retry surfaces use -- which correctly
    # keeps a carried-over row on the new era (its live ticket outranks its old
    # scores), so a submission cannot be in one era there and another here.
    era_version = (
        canonical_version
        if canonical_scores
        else resolve_bench_version(
            all_tickets=tickets,
            all_scores=accepted_scores,
            canonical_version=canonical_version,
        )
    )
    era_scores = (
        canonical_scores
        if era_version == canonical_version
        else [score for score in accepted_scores if score.bench_version == era_version]
    )
    confirmation_scores = list(
        await session.scalars(
            select(ConfirmationScore)
            .where(ConfirmationScore.agent_id == agent_id)
            .order_by(
                ConfirmationScore.bench_version,
                ConfirmationScore.created_at,
                ConfirmationScore.validator_hotkey,
                ConfirmationScore.seed,
            )
        )
    )
    # An agent can be absent from the current top-five leaderboard while its
    # public pipeline still has accepted retests. Keep the display's per-seed
    # medians available without publishing the reusable seed identifiers or
    # relying on the leaderboard projection.
    voided_keys = await voided_confirmation_keys(session, agent_id=agent_id)
    confirmation_by_seed: dict[int, list[float]] = {}
    for score in confirmation_scores:
        if score.bench_version == canonical_version and (
            confirmation_key(score) not in voided_keys
        ):
            confirmation_by_seed.setdefault(score.seed, []).append(score.composite)
    confirmation_sample_composites = sorted(
        statistics.median(values) for values in confirmation_by_seed.values()
    )
    # Dataset provenance is PER BENCH VERSION. The agent row carries only the
    # version it was first pinned at, so pairing every score with it published the
    # v2 digest alongside a v3 score -- next to a verification_command that
    # correctly names v3, so the two contradicted each other and anyone verifying
    # a v3 score would render v3 and get a mismatch.
    dataset_sha_by_version = {
        pin.bench_version: pin.sha256
        for pin in await session.scalars(
            select(BenchmarkDataset).where(BenchmarkDataset.agent_id == agent_id)
        )
    }

    def _score_dataset_sha(score: Score) -> str | None:
        """The digest of the dataset THIS score was graded against."""
        version = _score_bench_version(score)
        if version is None:
            return agent.dataset_sha256
        return dataset_sha_by_version.get(version, agent.dataset_sha256)

    running_attempt = next(
        (attempt for attempt in attempts if attempt.status == "running"), None
    )
    # Cut the canonical floor from the ranking snapshot already used above.
    # During an open rollout the current authoritative ledger may deliberately
    # be ahead of the active version; in that case retain the historical
    # canonical read instead of mixing eras.
    if family_bench_version == canonical_version:
        score_floor, _ = score_priority_floor_rows_from_resolved_ledger(
            current_ledger_rows,
            scores=current_ranking_scores or {},
        )
    else:
        score_floor = await get_score_continuation_floor_row(
            session,
            bench_version=canonical_version,
            efficiency_config=efficiency_config,
            now=now,
            active_version=canonical_version,
        )
    score_continuation_floor = score_floor.score if score_floor is not None else None
    score_floor_agent = (
        await session.get(Agent, score_floor.row.agent_id)
        if score_floor is not None
        else None
    )
    benchmark_admitted = await agent_is_admitted(
        session, bench_version=canonical_version, agent_id=agent_id
    )
    # Retirement is per (agent, closed era), so ask without pinning a version:
    # the detail page must report the state no matter which era it names, and a
    # retired submission stays reachable by direct URL by design.
    agent_retired = agent_id in await retired_agent_ids(session)
    dispute = await session.scalar(
        select(ScreeningDispute).where(ScreeningDispute.agent_id == agent_id)
    )
    pipeline_withdrawn = (
        agent.status in (AgentStatus.SCREENING_PASSED, AgentStatus.EVALUATING)
        and not benchmark_admitted
        and bool(
            await removed_agent_ids(
                session, agent_ids=[agent_id], bench_version=canonical_version
            )
        )
    )
    pipeline_finalized_without_active_score = (
        agent.status in (AgentStatus.SCORED, AgentStatus.LIVE) and not canonical_scores
    )
    pipeline_rollout = (
        await admission_rollout_for_active_version(
            session, bench_version=canonical_version
        )
        if not benchmark_admitted or pipeline_finalized_without_active_score
        else None
    )
    pipeline_previous_era_scored = pipeline_finalized_without_active_score and bool(
        await previous_era_scored_agent_ids(
            session,
            agent_ids=[agent_id],
            bench_version=canonical_version,
            rollout=pipeline_rollout,
        )
    )
    pipeline_status = _public_activity_status(
        agent.status,
        screening_retry_authorized=(
            admission_retry is not None and admission_retry.state == "retry_queued"
        ),
        screening_policy_version=agent.screening_policy_version,
        has_active_attempt=running_attempt is not None,
        has_active_validation=any(
            work.ticket.bench_version == canonical_version for work in active_work
        ),
        has_live_assignment=any(
            ticket.status == TicketStatus.ISSUED
            and ticket.bench_version == canonical_version
            and cast(datetime, _aware(ticket.deadline)) > now
            for ticket in tickets
        ),
        # Deliberately the ACTIVE-era count, not ``era_scores``. The only
        # label this feeds is ``below_score_floor``, which compares a score
        # against the active version's continuation floor -- a previous
        # generation's composites are not on that scale, so admitting them
        # here would decide a live-queue question with incomparable numbers.
        score_count=len(canonical_scores),
        highest_composite=(
            max(score.composite for score in canonical_scores)
            if canonical_scores
            else None
        ),
        score_continuation_floor=score_continuation_floor,
        benchmark_admitted=benchmark_admitted,
        retired=agent_retired,
        terminal_failure=pipeline_terminal_code is not None,
        queue_withdrawn=pipeline_withdrawn,
        previous_era_scored=pipeline_previous_era_scored,
    )
    if pipeline_status in ("not_queued", "era_changed"):
        # The retry classifier resolves a row's era from its newest ticket or
        # score, so a row the active era never admits can still carry a v9
        # "retry queued" no validator will serve. The status already says it
        # will not be scored; the dead retry state would contradict it.
        validator_retry = None
    return PublicSubmissionPipeline(
        generated_at=now,
        agent_id=agent_id,
        admission_retry=admission_retry,
        validator_retry=validator_retry,
        ordinary_review=ordinary_review,
        ath_review=ath_review,
        artifact_release=(
            await _artifact_release_snapshot(
                session,
                statuses={agent_id: agent.status},
                now=now,
                netuid=request.app.state.config.chain.netuid,
            )
        )[agent_id],
        status=pipeline_status,
        era_change=(
            era_change(
                bench_version=canonical_version,
                rollout=pipeline_rollout,
                previous_era_scored=pipeline_previous_era_scored,
                switch_reason=(
                    await switch_closure_reasons(
                        session, agent_ids=[agent_id], bench_version=canonical_version
                    )
                ).get(agent_id),
            )
            if pipeline_status == "era_changed"
            else None
        ),
        submission_family=submission_family,
        # Why this exact artifact is or is not earning, separate from ``status``
        # and from the score fields above. The score, its rank on the board and
        # the review history below all stand regardless (#2041).
        reward_eligibility=_public_reward_eligibility(
            await _agent_reward_eligibility(
                request,
                session,
                agent_id=agent_id,
                artifact_sha256=agent.sha256,
                bench_version=era_version,
                now=now,
            )
        ),
        active_bench_version=canonical_version,
        emission_bench_version=canonical_version,
        score_bench_version=era_version,
        score_count=len(era_scores),
        quorum=SCORING_QUORUM,
        score_floor=score_continuation_floor or 0.0,
        score_floor_agent_id=(
            score_floor.row.agent_id if score_floor is not None else None
        ),
        score_floor_agent_name=(
            score_floor_agent.name if score_floor_agent is not None else None
        ),
        score_floor_agent_version=(
            score_floor_agent.version if score_floor_agent is not None else None
        ),
        provisional_scores=[
            PublicProvisionalScore(
                composite=score.composite,
                raw_composite=(
                    float(score.details["raw_composite"])
                    if isinstance(score.details, dict)
                    and isinstance(score.details.get("raw_composite"), (int, float))
                    and not isinstance(score.details.get("raw_composite"), bool)
                    else None
                ),
                token_usage=(
                    _safe_token_usage(score.details)
                    if isinstance(score.details, dict)
                    else None
                ),
                token_efficiency=(
                    _safe_token_efficiency(score.details)
                    if isinstance(score.details, dict)
                    else None
                ),
                composite_breakdown=_composite_breakdown(
                    tool_mean=score.tool_mean,
                    memory_mean=score.memory_mean,
                    final_composite=score.composite,
                    details=(score.details if isinstance(score.details, dict) else {}),
                ),
                dueling_breakdown=public_dueling_breakdown(
                    bench_version=_score_bench_version(score),
                    dueling=getattr(score, "dueling", None),
                    gate_evidence=getattr(score, "gate_evidence", None),
                ),
                v9_base=(
                    _safe_public_v9_base(score.details)
                    if (_score_bench_version(score) or 0) >= 9
                    and isinstance(score.details, dict)
                    else None
                ),
                calibration_brier=_safe_calibration(
                    score.details if isinstance(score.details, dict) else {}
                )[0],
                calibration_n=_safe_calibration(
                    score.details if isinstance(score.details, dict) else {}
                )[1],
                seed=str(score.seed),
                run_size=agent.dataset_run_size,
                bench_version=_score_bench_version(score),
                datagen_version=_datagen_version(_score_bench_version(score)),
                seed_source=(
                    # No pinned dataset (generation disabled when this agent was
                    # screened): the platform never derived a seed, so the one on
                    # the score is the validator's own benchmark seed.
                    "validator_local"
                    if agent.dataset_seed is None
                    else "on_chain"
                    if agent.dataset_seed_block is not None
                    and agent.dataset_seed_block_hash is not None
                    else "random_fallback"
                ),
                dataset_sha256=_score_dataset_sha(score),
                accepted_at=score.created_at,
                reproduction_command=_dataset_command(
                    seed=score.seed,
                    run_size=agent.dataset_run_size,
                    bench_version=_score_bench_version(score),
                    sha_only=False,
                ),
                verification_command=_dataset_command(
                    seed=score.seed,
                    run_size=agent.dataset_run_size,
                    bench_version=_score_bench_version(score),
                    sha_only=True,
                ),
                case_results=_safe_case_results(
                    score.details if isinstance(score.details, dict) else {}
                ),
                gate_evidence=public_gate_evidence(
                    getattr(score, "gate_evidence", None)
                ),
                transcript_sha256=_safe_transcript_sha256(
                    score.details if isinstance(score.details, dict) else {}
                ),
            )
            for score in accepted_scores
        ],
        confirmation_scores=[
            PublicConfirmationScore(
                composite=score.composite,
                validator_hotkey=score.validator_hotkey,
                bench_version=score.bench_version,
                accepted_at=score.created_at,
                voided_as_infrastructure=confirmation_key(score) in voided_keys,
            )
            for score in confirmation_scores
        ],
        confirmation_sample_composites=confirmation_sample_composites,
        # Same era as ``score_count`` above, or the page contradicts itself: a
        # finalized v6 row would read "3 of 3" with no final score to show for
        # it. The median is over one era's scores either way, so this stays the
        # median that submission was actually finalized at -- it is not a second
        # aggregate, and nothing here feeds weights or the leaderboard.
        final_composite=(
            statistics.median(score.composite for score in era_scores)
            if len(era_scores) >= SCORING_QUORUM
            and agent.status in (AgentStatus.SCORED, AgentStatus.LIVE)
            else None
        ),
        screening_attempts=[
            PublicScreeningAttempt(
                attempt_id=attempt.attempt_id,
                policy_version=attempt.policy_version,
                status=attempt.status,
                screener_hotkey=attempt.screener_hotkey,
                started_at=attempt.started_at,
                deadline=attempt.deadline,
                finished_at=attempt.finished_at,
                reason=attempt.public_reason,
                quarantine_resolution=resolved_quarantines_by_attempt.get(
                    attempt.attempt_id, (None, None, None)
                )[0],
                quarantine_resolved_at=resolved_quarantines_by_attempt.get(
                    attempt.attempt_id, (None, None, None)
                )[1],
                quarantine_resolution_reason=resolved_quarantines_by_attempt.get(
                    attempt.attempt_id, (None, None, None)
                )[2],
                review_evidence=public_reviews_by_attempt[attempt.attempt_id][0],
                review_finding=public_reviews_by_attempt[attempt.attempt_id][1],
                review_notes=public_reviews_by_attempt[attempt.attempt_id][2],
            )
            for attempt in attempts
        ],
        validation_attempts=[
            PublicValidationAttempt(
                validator_hotkey=ticket.validator_hotkey,
                status=ticket.status.value,
                purpose=ticket.purpose,
                issued_at=ticket.issued_at,
                deadline=ticket.deadline,
                bench_version=ticket.bench_version,
                actively_running=(ticket.validator_hotkey, ticket.bench_version)
                in active_by_ticket,
                benchmark_progress=(
                    _public_benchmark_progress(
                        active_by_ticket[
                            (ticket.validator_hotkey, ticket.bench_version)
                        ],
                        now,
                    )
                    if (ticket.validator_hotkey, ticket.bench_version)
                    in active_by_ticket
                    else None
                ),
                failure_reason=cast(
                    Literal["infrastructure", "scoring_error", "sandbox_oom"] | None,
                    ticket.failure_reason,
                ),
                failure_code=public_validation_failure_code(ticket.failure_detail),
                failed_at=ticket.failed_at,
                attempt_count=ticket.attempt_count,
            )
            for ticket in tickets
        ],
        inference_runs=[
            PublicInferenceRun(
                validator_hotkey=grant.validator_hotkey,
                bench_version=grant.bench_version,
                ticket_deadline=grant.ticket_deadline,
                status=cast(
                    Literal["pending", "active", "revoked", "exhausted"],
                    grant.status,
                ),
                request_budget=grant.request_budget,
                requests=grant.request_count,
                prompt_tokens=grant.prompt_tokens,
                completion_tokens=grant.completion_tokens,
                token_budget=grant.token_budget,
                embedding_requests=grant.embedding_request_count,
                embedding_tokens=grant.embedding_tokens,
                cost_microusd=grant.cost_microusd + grant.embedding_cost_microusd,
                accounting_version=grant.usage_accounting_version,
                created_at=grant.created_at,
                updated_at=grant.updated_at,
            )
            for grant in inference_grants
        ],
        harness_memory=(
            PublicHarnessMemory(
                runs=memory_rollup.runs,
                peak_bytes_max=memory_rollup.peak_bytes_max,
                p50_bytes_median=memory_rollup.p50_bytes_median,
                p95_bytes_median=memory_rollup.p95_bytes_median,
                p95_bytes_max=memory_rollup.p95_bytes_max,
                limit_bytes_max=memory_rollup.limit_bytes_max,
                last_recorded_at=memory_rollup.last_recorded_at,
                recent_runs=[
                    PublicHarnessMemoryRun(
                        validator_hotkey=run.validator_hotkey,
                        bench_version=run.bench_version,
                        lease_issued_at=run.lease_issued_at,
                        outcome="scored" if run.outcome == "scored" else "failed",
                        peak_bytes=run.peak_bytes,
                        p50_bytes=run.p50_bytes,
                        p95_bytes=run.p95_bytes,
                        samples=run.samples,
                        sampled_seconds=run.sampled_seconds,
                        limit_bytes=run.limit_bytes,
                    )
                    for run in memory_runs
                ],
            )
            if memory_rollup is not None
            else None
        ),
        dispute=_public_dispute(dispute) if dispute is not None else None,
    )


@router.get("/submissions", response_model=PublicSubmissionsResponse)
async def submissions(
    request: Request,
    response: Response,
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=200),
) -> PublicSubmissionsResponse:
    """Recent finalized submissions, most recently scored first.

    The index over the k=3 transparency records: each entry carries the median
    composite, how many validators scored it, and the dataset pin (seed +
    sha256); drill into ``/public/agent/{agent_id}/scores`` for the full
    per-validator breakdown. Held-for-review and still-evaluating agents are
    excluded: only settled public scores appear.
    """
    response.headers["Cache-Control"] = _CACHE_CONTROL
    rows = await list_public_submissions(session, limit=limit)
    canonical_version = await active_bench_version(session)
    now = datetime.now(UTC)
    artifact_releases = await _artifact_release_snapshot(
        session,
        statuses={row.agent_id: row.status for row in rows},
        now=now,
        netuid=request.app.state.config.chain.netuid,
    )
    return PublicSubmissionsResponse(
        generated_at=now,
        count=len(rows),
        quorum=SCORING_QUORUM,
        submissions=[
            _submission_summary(
                row,
                active_version=canonical_version,
                artifact_release=artifact_releases[row.agent_id],
            )
            for row in rows
        ],
    )


@router.get("/agent/{agent_id}/scores", response_model=PublicSubmissionScores)
async def agent_scores(
    request: Request,
    response: Response,
    session: SessionDep,
    agent_id: UUID,
) -> PublicSubmissionScores:
    """The full k=3 scoring record for one finalized agent.

    Publishes which validators scored the agent, each one's exact numbers +
    signature (self-verifying against the published validator key), the median
    composite the platform finalized on, and the pinned dataset (seed + sha256)
    so anyone can reproduce and audit the score. 404 for an agent that does not
    exist or has not settled into a public status (still evaluating, or held for
    copy review): a provisional agent's partial scores are never exposed.
    """
    response.headers["Cache-Control"] = _CACHE_CONTROL
    row = await get_submission_scores(session, agent_id=agent_id)
    if row is None:
        raise HTTPException(status_code=404, detail="no public scores for this agent")
    artifact_release = (
        await _artifact_release_snapshot(
            session,
            statuses={agent_id: row.status},
            now=datetime.now(UTC),
            netuid=request.app.state.config.chain.netuid,
        )
    )[agent_id]
    v9_confirmation = (
        await v9_confirmation_public_projections(session, agent_ids=[agent_id])
    ).get(agent_id)
    return _submission_scores(
        row,
        active_version=await active_bench_version(session),
        artifact_release=artifact_release,
        v9_confirmation=v9_confirmation,
    )


@router.get("/agent/{agent_id}/artifact", response_model=PublicArtifactDownload)
async def agent_artifact(
    request: Request,
    response: Response,
    session: SessionDep,
    storage: StorageDep,
    agent_id: UUID,
) -> PublicArtifactDownload:
    """Return a short-lived source URL after the configured cleared-score embargo."""
    response.headers["Cache-Control"] = "private, no-store"
    agent = await session.get(Agent, agent_id)
    if agent is None or agent.status not in SOURCE_RELEASE_STATUSES:
        raise HTTPException(status_code=404, detail="source is not publicly available")

    now = datetime.now(UTC)
    # Re-read the live policy on the request that is about to mint a public
    # credential, rather than trusting the batch projection. This is the only
    # place in the platform that hands out a public URL for miner source, so it
    # is the one place the policy has to be checked against the database and
    # not against a value computed for a different response.
    #
    # 403, not 404 and not 425. 404 would deny the submission exists (it does,
    # and the rest of its record is public). 425 means "too early" and invites
    # a retry that will never succeed under this policy.
    policy = await artifact_release_policy(session)
    if not policy.releases_publicly:
        raise HTTPException(
            status_code=403,
            detail=(
                "subnet policy withholds all submitted source from public "
                "release; no source is published, however long you wait"
            ),
        )

    score_quorum = (
        await list_first_score_quorums(
            session, agent_ids=[agent_id], quorum=SCORING_QUORUM
        )
    ).get(agent_id)
    king_reveal = (await get_king_reveal(session, agent_ids=[agent_id])).get(agent_id)
    # King-only: an agent that has never held the crown is never revealed.
    if king_reveal is None:
        raise HTTPException(
            status_code=404,
            detail=(
                "source is not publicly available; only the king's source is released"
            ),
        )
    release = _public_artifact_release(
        status=agent.status,
        score_quorum=score_quorum,
        policy=policy,
        king_reveal=king_reveal,
        now=now,
    )
    if release.status == "unavailable":
        # Terminal (e.g. a banned submission that never reached a quorum): a
        # 425 would invite retries that can never succeed.
        raise HTTPException(status_code=404, detail="source is not publicly available")
    if release.status != "available" or score_quorum is None:
        detail = "source is awaiting a three-validator score quorum"
        if king_reveal.emission_confirmed_at is None:
            detail = (
                "source is awaiting confirmed winner emissions from a completed "
                "tempo for this submission"
            )
        elif release.available_at is not None:
            detail = f"source is embargoed until {release.available_at.isoformat()}"
        raise HTTPException(status_code=425, detail=detail)

    download_url = await storage.presigned_get_url(
        key=f"{agent_id}/agent.tar.gz",
        expires_in=_ARTIFACT_DOWNLOAD_TTL_SECONDS,
        attachment_filename=f"ditto-agent-{agent_id}.tar.gz",
    )
    # Audited only once the release gate above has passed, so a row means source
    # was actually handed out. That is also what keeps this unauthenticated route
    # from being a write-amplification lever: a caller cannot make the platform
    # insert rows without first getting past the king-reveal and embargo checks.
    # There is no requester identity to record here by design -- the peer address
    # is the only discriminator the route has.
    await record_artifact_fetch(
        session,
        agent_id=agent_id,
        endpoint=ENDPOINT_PUBLIC_ARTIFACT,
        requester_kind="public",
        bench_version=score_quorum.bench_version,
        artifact_sha256=agent.sha256,
        source_ip=client_ip(request),
        detail=request_detail(
            request,
            user_agent=request.headers.get("user-agent"),
            request_id=getattr(request.state, "request_id", None),
        ),
    )
    return PublicArtifactDownload(
        agent_id=agent.agent_id,
        bench_version=score_quorum.bench_version,
        sha256=agent.sha256,
        finalized_at=score_quorum.finalized_at,
        download_url=download_url,
        expires_at=now + timedelta(seconds=_ARTIFACT_DOWNLOAD_TTL_SECONDS),
    )


@router.get("/agent/{agent_id}/dataset", response_model=PublicDatasetReveal)
async def agent_dataset(
    response: Response,
    session: SessionDep,
    generator: GeneratorDep,
    agent_id: UUID,
) -> PublicDatasetReveal:
    """The FULL labeled dataset a finalized submission was scored against.

    Regenerated from the submission's published (on-chain-derived) seed so anyone
    can independently re-grade its k=3 scores. The regenerated artifact's SHA-256
    is re-verified against the hash pinned at scoring, so the revealed bytes
    provably are the scored dataset. 404 for an unknown / not-yet-finalized agent
    (a provisional agent's answers are never revealed); 502 if the generator drifts
    from the pinned hash; 503 if the generate service is unavailable.

    Safe despite carrying the answer key: the seed is one-time and was
    unpredictable at submission, so a past dataset's answers cannot help overfit a
    future (differently-seeded) run.
    """
    # A finalized dataset never changes (fixed seed), so it is immutable + highly
    # cacheable.
    response.headers["Cache-Control"] = "public, max-age=3600, immutable"
    row = await get_submission_scores(session, agent_id=agent_id)
    if row is None or row.dataset_seed is None or row.dataset_run_size is None:
        raise HTTPException(
            status_code=404, detail="no revealable dataset for this agent"
        )
    # The era this agent actually ran, not a default.
    #
    # `fetch_dataset` used to default `bench_version` to 2, and this call
    # omitted it -- so the reveal served the v2 dataset for every finalized
    # agent regardless of the benchmark it was scored under. Silent, because a
    # v2 dataset is a perfectly well-formed artifact; it just is not this
    # agent's. The retired-era floor made the default unreachable and the bug
    # visible.
    #
    # The agent's own scores are the authority on which era finalized it, so
    # take the newest of them. A submission reaching this endpoint is finalized
    # and therefore has scores; fall back to the active era rather than assume.
    dataset_bench_version = (
        max(score.bench_version for score in row.scores)
        if row.scores
        else await active_bench_version(session)
    )
    if dataset_bench_version >= 13:
        raise HTTPException(
            status_code=409,
            detail=(
                f"V{dataset_bench_version} dataset reveal "
                "requires private work-set closure"
            ),
            headers={"Cache-Control": "no-store"},
        )
    try:
        artifact, sha = await generator.fetch_dataset(
            row.dataset_seed, row.dataset_run_size, dataset_bench_version
        )
    except DataPipelineError as e:
        raise HTTPException(
            status_code=503, detail="dataset generate service unavailable"
        ) from e
    if row.dataset_sha256 and sha.lower() != row.dataset_sha256.lower():
        # The regenerated dataset does not hash to what was pinned at scoring,
        # generator drift. Refuse rather than serve a dataset that is not the one
        # that was scored.
        raise HTTPException(
            status_code=502,
            detail="regenerated dataset does not match the pinned hash",
        )
    bench_version = artifact.get("bench_version")
    return PublicDatasetReveal(
        agent_id=row.agent_id,
        miner_hotkey=row.miner_hotkey,
        seed=row.dataset_seed,
        run_size=row.dataset_run_size,
        dataset_sha256=sha,
        bench_version=bench_version if isinstance(bench_version, int) else None,
        dataset_seed_block=row.dataset_seed_block,
        dataset_seed_block_hash=row.dataset_seed_block_hash,
        artifact=artifact,
    )


@router.get("/audit", response_model=PublicAuditResponse)
async def audit(
    response: Response,
    session: SessionDep,
    since_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=1000),
) -> PublicAuditResponse:
    """A page of the append-only, hash-chained score audit log, oldest first.

    The tamper-evident public projection of every scoring event: each validator's
    signed ``score`` and each ``agent_finalized`` (quorum reached, the median +
    scoring validators), in append order. Replay from ``since_seq=0`` and
    re-request with the last ``seq`` seen to stream new entries; recompute each
    ``entry_hash`` and check it links to the prior ``prev_hash`` (rooted at
    ``genesis_hash``) to prove nothing was reordered, edited, or dropped. Every
    ``score`` entry also carries the validator's sr25519 signature, so a consumer
    can verify authenticity against the published validator key. Never carries
    per-case answer-key content.
    """
    response.headers["Cache-Control"] = _CACHE_CONTROL
    entries = await list_audit_entries(session, since_seq=since_seq, limit=limit)
    return PublicAuditResponse(
        generated_at=datetime.now(UTC),
        count=len(entries),
        genesis_hash=GENESIS_HASH,
        head_hash=entries[-1].entry_hash if entries else None,
        moderation_signer_public_keys=published_signer_public_keys(),
        entries=[
            PublicAuditEntry(
                seq=e.seq,
                agent_id=e.agent_id,
                validator_hotkey=e.validator_hotkey,
                event=e.event,
                payload=e.payload,
                prev_hash=e.prev_hash,
                entry_hash=e.entry_hash,
                recorded_at=e.recorded_at,
            )
            for e in entries
        ],
    )


def _corpus_per_case(details: object) -> list[dict[str, Any]]:
    """Extract the full UNREDACTED per-case list from a score's details blob."""
    if not isinstance(details, dict):
        return []
    per_case = details.get("per_case")
    if not isinstance(per_case, list):
        return []
    return [c for c in per_case if isinstance(c, dict)]


@router.get("/bench/{version}/corpus", response_model=PublicBenchCorpusResponse)
async def bench_corpus(
    response: Response,
    session: SessionDep,
    version: int,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> PublicBenchCorpusResponse:
    """The FULL labeled corpus of a RETIRED benchmark version (answer keys included).

    Once a benchmark is superseded it is never scored again, so its per-case answer
    keys carry zero anti-overfit cost and are released verbatim from the stored
    scores for research + audit. Refused with 409 for the current (live) version or
    any unknown future version, so no live answer key is ever exposed here.
    Paginate with ``limit`` / ``offset`` up to ``total``.
    """
    # Retirement follows the ACTIVATED epoch, not the shipped constant: releasing
    # answer keys is irreversible and must not happen before miners are notified.
    active = await active_bench_version(session)
    if not is_bench_version_retired(version, active):
        raise HTTPException(
            status_code=409,
            detail=(
                f"bench_version {version} is not retired (active is "
                f"{active}); its answer keys are not released"
            ),
        )
    response.headers["Cache-Control"] = "public, max-age=3600, immutable"
    rows, total = await list_scores_for_bench_version(
        session, version=version, limit=limit, offset=offset
    )
    return PublicBenchCorpusResponse(
        bench_version=version,
        generated_at=datetime.now(UTC),
        count=len(rows),
        total=total,
        limit=limit,
        offset=offset,
        entries=[
            PublicBenchCorpusEntry(
                agent_id=score.agent_id,
                miner_hotkey=miner,
                validator_hotkey=score.validator_hotkey,
                seed=score.seed,
                run_id=score.run_id,
                composite=score.composite,
                per_case=_corpus_per_case(score.details),
            )
            for score, miner in rows
        ],
    )


@router.get("/bench/config", response_model=PublicBenchConfigResponse)
async def bench_config(
    response: Response, session: SessionDep
) -> PublicBenchConfigResponse:
    """The active or operator-selected benchmark setup.

    The harness model is a consensus parameter: every scoring validator runs
    the same frozen open-weight artifact through a model-pinning gateway, so
    model choice is not a miner lever and k=3 scores are comparable. Shipping
    support for a future contract does not publish it here: the Backroom rollout
    target selects it. The ``BENCH_*`` env overrides exist for coordinated fleet
    bumps only.
    """
    response.headers["Cache-Control"] = "public, max-age=300"
    active_version = await active_bench_version(session)
    rollout = await open_rollout(session)
    desired_version = rollout.desired_version if rollout is not None else None
    v7_or_newer = active_version >= 7
    default_model = (
        "z-ai/glm-5.3-flash"
        if active_version >= 19
        else "openai/gpt-oss-20b"
        if v7_or_newer
        else "qwen/qwen3-32b"
    )
    default_serving = (
        "OpenRouter price-ordered ZDR route"
        if active_version >= 19
        else "OpenRouter dynamic provider route"
        if v7_or_newer
        else "Qwen/Qwen3-32B-TEE"
    )
    public_bucket = os.environ.get("STORAGE_PUBLIC_BUCKET", "")
    mirror = (
        f"https://storage.googleapis.com/{public_bucket}/scored/{{agent_id}}.json"
        if public_bucket
        else None
    )
    transcript_template = (
        f"https://storage.googleapis.com/{public_bucket}/transcripts/{{sha256}}.json"
        if public_bucket and await transcript_mirror_enabled(session)
        else None
    )
    return PublicBenchConfigResponse(
        bench_version=active_version,
        desired_bench_version=desired_version,
        harness=BenchHarnessConfig(
            locked=True,
            canonical_id=os.environ.get("BENCH_HARNESS_MODEL_ID", default_model),
            serving=os.environ.get("BENCH_HARNESS_SERVING", default_serving),
            thinking=(
                True
                if v7_or_newer
                else os.environ.get("BENCH_HARNESS_THINKING", "false") == "true"
            ),
            reasoning_effort="medium" if v7_or_newer else None,
            enforcement=(
                (
                    "ticket-scoped platform proxy forces the model and medium "
                    "reasoning effort and holds the upstream key outside the "
                    "sandbox; sandbox egress is deny-all"
                )
                if v7_or_newer
                else (
                    "model-pinning relay forces the model field and holds the "
                    "upstream key outside the sandbox; sandbox egress is deny-all "
                    "(no other model is reachable)"
                )
            ),
        ),
        grading=BenchGradingConfig(
            judge_free=True,
            grader="github.com/ditto-assistant/dittobench-datagen/grade",
            description=(
                "deterministic per-answer_kind checks with distractor and "
                "forbidden-value zeroing; a score is a pure function of "
                "(dataset, transcript)"
            ),
        ),
        dataset=BenchDatasetConfig(
            generator="github.com/ditto-assistant/dittobench-datagen",
            seed_derivation=(
                "derived from an on-chain block hash fixed AFTER the miner "
                "commits; unpredictable, one fresh dataset per submission"
            ),
            reproduce=(
                "generate -bench-version <bench_version> -seed <seed> "
                "-run-size full -sha reproduces any scored run's exact bytes "
                "and dataset_sha256"
            ),
        ),
        public_mirror_url_template=mirror,
        public_transcript_url_template=transcript_template,
        public_transcript_telemetry_url_template=(
            "/api/v1/public/bench/transcript/{sha256}/telemetry"
        ),
        ledger_path="/api/v1/scoring/scores",
        generated_at=datetime.now(UTC),
    )


def _telemetry_nonnegative_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _telemetry_nonnegative_number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


def _telemetry_outcome(value: Any) -> str:
    if not isinstance(value, str):
        return "unknown"
    normalized = re.sub(r"[^a-z0-9_-]", "", value.lower())[:40]
    return normalized or "unknown"


def _public_transcript_telemetry(transcript: Any, *, sha256_hex: str) -> dict[str, Any]:
    """Return the strict public allowlist from a verified private transcript."""
    source = transcript if isinstance(transcript, dict) else {}
    execution_source = source.get("execution")
    execution_source = execution_source if isinstance(execution_source, dict) else {}
    relay_source = source.get("model_relay")
    relay_source = relay_source if isinstance(relay_source, dict) else {}
    execution: dict[str, Any] = {
        key: _telemetry_nonnegative_int(execution_source.get(key))
        for key in (
            "cases",
            "succeeded",
            "timed_out",
            "cancelled",
            "retried",
            "total_attempts",
        )
    }
    execution.update(
        {
            key: _telemetry_nonnegative_number(execution_source.get(key))
            for key in ("median_duration_ms", "p95_duration_ms", "max_duration_ms")
        }
    )
    model_relay = {
        key: _telemetry_nonnegative_int(relay_source.get(key))
        for key in (
            "requests",
            "successes",
            "infrastructure_failures",
            "caller_cancellations",
            "upstream_attempts",
            "retries",
            "route_probe_attempts",
            "route_probe_routed",
        )
    }
    cases: list[dict[str, Any]] = []
    case_sources = source.get("cases")
    if isinstance(case_sources, list):
        for position, item in enumerate(case_sources[:500], start=1):
            item = item if isinstance(item, dict) else {}
            case_execution = item.get("execution")
            case_execution = case_execution if isinstance(case_execution, dict) else {}
            attempts: list[dict[str, Any]] = []
            attempt_sources = case_execution.get("attempts")
            if isinstance(attempt_sources, list):
                for attempt_position, attempt in enumerate(
                    attempt_sources[:12], start=1
                ):
                    attempt = attempt if isinstance(attempt, dict) else {}
                    status = attempt.get("http_status")
                    attempts.append(
                        {
                            "attempt": _telemetry_nonnegative_int(
                                attempt.get("attempt")
                            )
                            or attempt_position,
                            "duration_ms": _telemetry_nonnegative_number(
                                attempt.get("duration_ms")
                            ),
                            "outcome": _telemetry_outcome(attempt.get("outcome")),
                            "http_status": (
                                status
                                if isinstance(status, int)
                                and not isinstance(status, bool)
                                and 100 <= status <= 599
                                else None
                            ),
                        }
                    )
            cases.append(
                {
                    "position": position,
                    "total_duration_ms": _telemetry_nonnegative_number(
                        case_execution.get("total_duration_ms")
                    ),
                    "terminal_outcome": _telemetry_outcome(
                        case_execution.get("terminal_outcome")
                    ),
                    "timed_out": case_execution.get("timed_out") is True,
                    "cancelled": case_execution.get("cancelled") is True,
                    "attempts": attempts,
                }
            )
    return {
        "source_sha256": sha256_hex,
        "execution": execution,
        "model_relay": model_relay,
        "cases": cases,
    }


@router.get("/bench/transcript/{sha256_hex}/telemetry")
async def public_bench_transcript_telemetry(
    sha256_hex: str,
    storage: StorageDep,
    response: Response,
) -> dict[str, Any]:
    """Return safe metrics from one immutable, signature-bound transcript.

    The digest is already public in the signed score. Restricting reads to the
    content-addressed transcript namespace prevents this endpoint from becoming
    a general storage proxy. The stored bytes are hashed again before parsing,
    then projected through a strict allowlist so no transcript content, raw
    errors, prompts, responses, or tool payloads become public.
    """
    if not _TRANSCRIPT_SHA256_RE.fullmatch(sha256_hex):
        raise HTTPException(status_code=404, detail="transcript not found")
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    key = f"transcripts/{sha256_hex}.json"
    try:
        body = await storage.get_object(key=key, max_bytes=_TRANSCRIPT_MAX_BYTES)
    except ObjectDownloadFailedError:
        raise HTTPException(status_code=404, detail="transcript not found") from None
    if hashlib.sha256(body).hexdigest() != sha256_hex:
        logger.error("stored transcript digest mismatch for %s", sha256_hex)
        raise HTTPException(status_code=502, detail="transcript integrity check failed")
    try:
        transcript = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(
            status_code=502, detail="transcript telemetry could not be decoded"
        ) from None
    return _public_transcript_telemetry(transcript, sha256_hex=sha256_hex)


@router.get("/bench/glossary", response_model=PublicBenchGlossaryResponse)
async def bench_glossary(response: Response) -> PublicBenchGlossaryResponse:
    """Every scored category and every metric / composite-gate factor, explained.

    So miners understand exactly what a score reflects: what each test category
    probes (never the answer key) and how each headline metric and gate factor is
    computed. This is the programmatic source for the dashboard's category and
    metric glossaries, and it names the quality factors (conversational-sanity,
    metamorphic-consistency, tool-efficiency) folded into the composite breakdown.
    """
    response.headers["Cache-Control"] = "public, max-age=3600"
    return PublicBenchGlossaryResponse(
        bench_version=CURRENT_BENCH_VERSION,
        categories=[
            PublicCategoryDoc(**c) for c in bench_glossary_data.category_entries()
        ],
        metrics=[PublicMetricDoc(**m) for m in bench_glossary_data.metric_entries()],
        versions=[
            PublicBenchVersionDoc(**v) for v in bench_glossary_data.version_entries()
        ],
    )


@router.get("/bench/rollout")
async def benchmark_rollout_state(
    request: Request, response: Response, session: SessionDep, generator: GeneratorDep
) -> PublicBenchRolloutResponse:
    """Expose desired/active versions and the frozen cohort's exact progress.

    ``ranked_quorum_agents`` / ``min_ranked_quorum_agents`` answer the question
    the rest of this payload only implies: how close the desired version is to
    taking over weight-setting. Weights stay on ``active_version`` until the
    priority-cohort gate closes AND the former reaches the latter;
    ``promotion_pending`` / ``promotion_requirement`` say so directly.
    """
    response.headers["Cache-Control"] = "public, max-age=30"
    state = await rollout_state(session)
    state["qualification_blockers"] = await rolling_qualification_blockers(
        session, generator_run_size=generator.run_size
    )
    state["dueling_season"] = _public_dueling_season(
        await _request_season_gate(
            request,
            session,
            now=datetime.now(UTC),
            active_version=int(state["active_version"]),
        )
    )
    return PublicBenchRolloutResponse.model_validate(state)
