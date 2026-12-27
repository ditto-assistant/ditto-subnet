// Submission activity, agent summary/pipeline detail, ATH reviews, and
// run-telemetry wire shapes (/public/activity, /public/agent/{id}/summary,
// /public/agent/{id}/pipeline, and the digest-verified transcript telemetry
// sidecar).

import type {
  CaseResult,
  CodingShadowScore,
  DuelingBreakdown,
  GateEvidence,
  NameHandle,
  V9BaseEvidence,
} from "./leaderboard";

// ── Activity / submissions (/public/activity) ────────────────

/** Coarse public reason a submission entered deferred source review. */
export type DeferredReviewTrigger = "top_five" | "anomaly";

/** Public automated-review conclusion for a held submission. */
export type ReviewConclusion =
  | "pending"
  | "not_completed"
  | "no_finding"
  | "budget_exhausted"
  | "adverse_signal";

/** Why a waiting submission is not being scored right now when the hold is
 * not the validator fleet's (`scoring_wait` on activity rows and the agent
 * summary). From bench v16 every scored run needs an open dueling season. */
export interface ScoringWait {
  reason: "dueling_season_closed";
  bench_version: number;
  /** Approximate UTC time the next season opens; null when unknown. */
  next_season_opens_at?: string | null;
  next_round_epoch?: number | null;
  /** False when no season is scheduled for bench_version at all (the source
   * version of an open benchmark rollout); absent means true. */
  season_scheduled?: boolean;
}

/** Why a submission reads `era_changed` (`era_change` on activity rows, the
 * agent summary, the pipeline and miner submission lists): it belongs to an
 * earlier bench version the active one does not admit, so it does not compete
 * there. Derived at read time; it clears when the row is admitted. */
export interface EraChange {
  reason:
    | "not_admitted_to_active_bench"
    | "agent_failure"
    | "replaced_by_newer_upload"
    | "carryover_full"
    | "cannot_run_on_new_bench";
  /** The active bench version the submission does not compete on. */
  bench_version: number;
  /** The earlier version it finalized on; its scores there stay visible.
   * Null for a row that was still waiting for scores. */
  scored_bench_version?: number | null;
  /** `wait_for_review`: Ditto reviews it for a free upload credit. */
  next_step: "resubmit" | "wait_for_review";
}

export interface ActivityEntry {
  agent_id?: string;
  name?: string | null;
  name_handle?: NameHandle | null;
  avatar_url?: string | null;
  version?: number | null;
  miner_hotkey?: string;
  /** Submitting miner's current SN118 UID; null when unregistered or when the
   * chain snapshot was unavailable. Decoration only — never a status or score. */
  miner_uid?: number | null;
  /** Submission status slug, e.g. "waiting_screening" | "scored" | "rejected". */
  status?: string;
  submitted_at?: string;
  score_count?: number | null;
  /** @deprecated Coding is retired: always absent. Tolerated until the field is removed. */
  coding_shadow?: CodingShadowScore | null;
  quorum?: number | null;
  score_floor?: number | null;
  review_reason?: string | null;
  screening_reason?: string | null;
  /** Why an active deferred-source-review hold was opened (#562). Empty when
   * the row is not held for deferred review. */
  deferred_review_triggers?: DeferredReviewTrigger[] | null;
  /** What the automated source review concluded for a held row (#562); null
   * when the hold has no automated conclusion (e.g. a copy review). */
  review_conclusion?: ReviewConclusion | null;
  duplicate_of?: string | null;
  duplicate_name?: string | null;
  duplicate_version?: number | null;
  /** Hotkey of the matched submission; equals miner_hotkey on a same-miner rename. */
  duplicate_hotkey?: string | null;
  artifact_sha256?: string | null;
  screening_policy_version?: number | null;
  required_screening_policy_version?: number | null;
  /** Set only on waiting rows held by something beyond the queue. */
  scoring_wait?: ScoringWait | null;
  /** True on a `not_queued` row an operator withdrew from the active
   * benchmark queue, rather than one that predates the active era. */
  queue_withdrawn?: boolean;
  /** Set only on an `era_changed` row. */
  era_change?: EraChange | null;
}

interface ActivityPayloadBase<E> {
  entries?: E[];
  status_counts?: Record<string, number>;
  downloadable_count?: number;
  page?: number;
  total_pages?: number;
  total?: number;
  count?: number;
  page_size?: number;
  generated_at?: string;
}

export type ActivityPayload = ActivityPayloadBase<ActivityEntry>;

/** One held high-score submission from the ATH review queue
 * (/public/activity?review=ath&status=under_review). */
export interface AthReview extends ActivityEntry {
  preserved_composite?: number | null;
  review_opened_at?: string | null;
}

/** The stitched multi-page ATH review snapshot. */
export type AthSnapshot = ActivityPayloadBase<AthReview>;

/**
 * `/public/agent/{id}/summary` — glance-level state for opening ONE agent card
 * (`PublicAgentSummary`, #648). It is the direct-link hot path: the screening,
 * score, and validator histories are deliberately absent. The drawer starts
 * this summary and `PipelinePayload` concurrently. `score_composite` and
 * `active_benchmarks` let the summary paint where the submission stands
 * without waiting on history.
 */
export interface AgentSummaryPayload extends ActivityEntry {
  generated_at?: string;
  last_scored_at?: string | null;
  /** Median composite across accepted current-benchmark scores. */
  score_composite?: number | null;
  review_event?: "opened" | "reopened" | "cleared" | "rejected" | null;
  review_event_at?: string | null;
  review_original_reason?: string | null;
  review_opened_at?: string | null;
  preserved_composite?: number | null;
  active_benchmarks?: BenchmarkProgress[];
}

// ── Operations pipeline feed + agent pipeline detail ─────────

/** Live progress of one benchmark run (validator slot or pipeline card). */
export interface BenchmarkProgress {
  /** "preparing" | "building_harness" | … | "failed_retrying". */
  stage?: string | null;
  percent?: number | null;
  stalled?: boolean;
  started_at?: string | null;
  completed_checks?: number | null;
  total_checks?: number | null;
  bench_version?: number | null;
  agent_id?: string | null;
  agent_name?: string | null;
  slot_id?: string | null;
  purpose?: string | null;
  /** Stamped client-side when a fast poll carries no telemetry for a slot the
   * previous poll reported: the prior signed progress is preserved through a
   * bounded grace and labeled as delayed rather than missing. */
  _telemetry_delayed?: boolean;
  _telemetry_delayed_at?: string | null;
}

/** One row of the operations activity feed (superset of a submission row). */
export interface PipelineEntry extends ActivityEntry {
  last_scored_at?: string | null;
  /** Frozen inherited-cohort rollout slot (weekend drift #623 region). */
  queue_bench_version?: number | null;
  rollout_position?: number | null;
  validator_queue_rank?: number | null;
  /** "exhausted" | "cooling_down" | others advance on their own. */
  retry_state?: string | null;
  retry_after?: string | null;
  /** "operator_hold" | "terminal_artifact_failure"; null while advancing. A
   * parked row says whose failure it was: the fleet's, or the artifact's. */
  retry_disposition?: string | null;
  /** Allowlisted machine cause behind a terminal disposition, else null. */
  terminal_failure_code?: string | null;
  /** Allowlisted cause behind an operator hold, when every remaining slot
   * agrees on one. Null means unattributed, not that the fleet is at fault. */
  hold_failure_code?: string | null;
  provisional_composite?: number | null;
  active_benchmarks?: BenchmarkProgress[];
  active_bench_version?: number | null;
}

/** The `activity` slice of the operations payload (and what the pipeline
 * board re-renders from cache). */
export interface PipelineFeed {
  entries?: PipelineEntry[];
}

export interface ScreeningReviewLocation {
  path?: string;
  line?: number | string;
  category?: string;
}

export interface ScreeningReviewFinding {
  summary?: string;
  confidence?: number | null;
  categories?: string[];
  locations?: ScreeningReviewLocation[];
  reviewer_revision?: string;
  invariant_assessment?: {
    decisions: {
      invariant: string;
      disposition: string;
      summary: string;
      evidence_indices: number[];
    }[];
  } | null;
}

export interface ScreeningReviewEvidence {
  code?: string;
  summary?: string;
}

export interface ScreeningAttempt {
  /** "running" | "passed" | "rejected" | "failed" | "expired" | "quarantined" | … */
  status?: string;
  policy_version?: number | null;
  screener_hotkey?: string;
  reason?: string | null;
  deadline?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  /** "release" | "rescreen" | "reject"; overrides status display when quarantined. */
  quarantine_resolution?: string | null;
  quarantine_resolution_reason?: string | null;
  quarantine_resolved_at?: string | null;
  review_finding?: ScreeningReviewFinding | null;
  review_evidence?: ScreeningReviewEvidence[] | null;
  review_notes?:
    | {
        kind: "concern" | "cleared" | "observation";
        stage: string;
        summary: string;
        path?: string | null;
        line?: number | null;
      }[]
    | null;
}

export interface ValidationAttempt {
  /** "issued" | "expired" | "scored" | … */
  status?: string;
  actively_running?: boolean;
  /** "canonical_quorum" | "continual_retest" | "legacy_unclassified". */
  purpose?: string;
  validator_hotkey?: string;
  /** "sandbox_oom" | "infrastructure" | "scoring_error". */
  failure_reason?: string | null;
  /** Public-safe machine cause behind failure_reason. */
  failure_code?:
    | "inference_allowance_exhausted"
    | "inference_request_rejected"
    | "model_inference_required"
    | "inference_lane_saturated"
    | "provider_recovery_exhausted"
    | "grant_decline_evidence_mismatch"
    | "budget_evidence_absent"
    | "request_too_large"
    | "invalid_json"
    | "invalid_schema"
    | "stale_session"
    | "model_not_allowed"
    | "grant_not_servable"
    | "grant_rate_denied"
    | "platform_capacity"
    | "provider_failure"
    | "harness_oom"
    | "host_memory_pressure"
    | "harness_killed_137"
    | null;
  deadline?: string | null;
  benchmark_progress?: BenchmarkProgress | null;
  bench_version?: number | null;
  issued_at?: string | null;
  failed_at?: string | null;
}

/** Platform-metered inference accounting for one validator benchmark lease. */
export interface InferenceRun {
  validator_hotkey?: string;
  bench_version?: number | null;
  ticket_deadline?: string | null;
  status?: "pending" | "active" | "revoked" | "exhausted";
  request_budget?: number | null;
  requests?: number | null;
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  token_budget?: number | null;
  embedding_requests?: number | null;
  embedding_tokens?: number | null;
  cost_microusd?: number | null;
  accounting_version?: number | null;
  created_at?: string | null;
  updated_at?: string | null;
}

/** Harness memory one validator's scorer measured for one run (SN-500). */
export interface HarnessMemoryRun {
  validator_hotkey?: string;
  bench_version?: number | null;
  lease_issued_at?: string | null;
  outcome?: "scored" | "failed";
  peak_bytes?: number | null;
  p50_bytes?: number | null;
  p95_bytes?: number | null;
  samples?: number | null;
  sampled_seconds?: number | null;
  limit_bytes?: number | null;
}

/** The agent's measured harness memory across its validator runs (SN-500). */
export interface HarnessMemory {
  runs?: number | null;
  peak_bytes_max?: number | null;
  p50_bytes_median?: number | null;
  p95_bytes_median?: number | null;
  p95_bytes_max?: number | null;
  limit_bytes_max?: number | null;
  last_recorded_at?: string | null;
  recent_runs?: HarnessMemoryRun[];
}

/** An accepted (provisional/quorum) validator score with its reproducibility
 * evidence. */
export interface AcceptedScore {
  composite: number;
  bench_version?: number | null;
  accepted_at?: string | null;
  seed?: string | number;
  /** "on_chain" | "validator_local" | anything else reads as legacy fallback. */
  seed_source?: string | null;
  reproduction_command?: string | null;
  verification_command?: string | null;
  dataset_sha256?: string | null;
  transcript_sha256?: string | null;
  v9_base?: V9BaseEvidence | null;
  case_results?: CaseResult[];
  /** Bench v13+ run-level gate verdict (aggregates only). */
  gate_evidence?: GateEvidence | null;
  /** Bench v16+ dueling and priced-cost breakdown; omitted below v16. */
  dueling_breakdown?: DuelingBreakdown | null;
}

/** A continual top-five retest result. Reusable seed identifiers stay private. */
export interface ConfirmationScore {
  composite: number;
  bench_version?: number | null;
  validator_hotkey?: string;
  accepted_at?: string | null;
}

export interface Dispute {
  /** "screening" appeals a rejected quarantine; "gate_notes" appeals cited
   * bench v13+ gate notes on a scored submission (either resolution only
   * records the verdict). Absent on pre-v13 records: screening. */
  kind?: "screening" | "gate_notes";
  /** "pending" or resolved. */
  status?: string;
  /** "release" means accepted; anything else reads as upheld. */
  resolution?: string | null;
  submitted_at?: string | null;
}

/** Live validator-retry state while a submission is below scoring quorum. */
export interface ValidatorRetry {
  state?: string | null;
  disposition?: string | null;
  terminal_failure_code?: string | null;
  hold_failure_code?: string | null;
  retry_after?: string | null;
}

/** Live admission-retry state while a submission is still in admission. */
export interface AdmissionRetry {
  state?: string | null;
  attempt_count?: number | null;
  next_retry_at?: string | null;
  last_failure_infrastructure?: boolean | null;
  /** "build" | "runtime_smoke" | "source_review"; null when unknown. */
  lane?: string | null;
}

/** Terminal-review reward eligibility for this exact artifact (#2041).
 *
 * Separate from `status` and from the score fields: the score, its rank and the
 * review history below all stand while a review is open. Absent while the
 * operator gate is off, which is every platform running the shipped posture. */
export interface RewardEligibilityDetail {
  state: string;
  /** The platform's own sentence. Rendered verbatim so this page and the board
   * cannot word the same withheld state differently. */
  reason: string;
  reward_eligible: boolean;
  posture_satisfied: boolean;
  /** "off" | "shadow" | "enforce". */
  enforcement: string;
  policy_revision?: number;
  window_start?: string;
  /** When a clear starts earning; never backdated. */
  activates_at?: string | null;
}

/** /public/agent/{id}/pipeline — the drawer's full history. */
export interface PipelinePayload {
  status?: string;
  reward_eligibility?: RewardEligibilityDetail | null;
  admission_retry?: AdmissionRetry | null;
  validator_retry?: ValidatorRetry | null;
  quorum?: number | null;
  score_count?: number | null;
  active_bench_version?: number | null;
  score_floor?: number | null;
  provisional_scores?: AcceptedScore[];
  confirmation_scores?: ConfirmationScore[];
  /** Seed-free per-wave medians, including agents absent from the leaderboard. */
  confirmation_sample_composites?: number[];
  validation_attempts?: ValidationAttempt[];
  inference_runs?: InferenceRun[];
  harness_memory?: HarnessMemory | null;
  screening_attempts?: ScreeningAttempt[];
  dispute?: Dispute | null;
  active_benchmarks?: BenchmarkProgress[];
}

// ── Run telemetry (digest-verified transcript sidecar) ───────

export interface TelemetryAttempt {
  attempt?: number | null;
  outcome?: string | null;
  duration_ms?: number | null;
  http_status?: number | null;
}

export interface TelemetryCaseExecution {
  terminal_outcome?: string | null;
  total_duration_ms?: number | null;
  attempts?: TelemetryAttempt[] | null;
}

export interface TelemetryCase {
  position?: number | string | null;
  execution?: TelemetryCaseExecution | null;
}

export interface TelemetryExecution {
  cases?: number | null;
  succeeded?: number | null;
  median_duration_ms?: number | null;
  p95_duration_ms?: number | null;
  max_duration_ms?: number | null;
  retried?: number | null;
  timed_out?: number | null;
  cancelled?: number | null;
  total_attempts?: number | null;
}

export interface TelemetryModelRelay {
  successes?: number | null;
  requests?: number | null;
  retries?: number | null;
  caller_cancellations?: number | null;
  infrastructure_failures?: number | null;
  upstream_attempts?: number | null;
}

export interface RunTelemetry {
  /** Must equal the requested transcript digest or the payload is rejected. */
  source_sha256?: string;
  execution?: TelemetryExecution | null;
  model_relay?: TelemetryModelRelay | null;
  cases?: TelemetryCase[] | null;
}
