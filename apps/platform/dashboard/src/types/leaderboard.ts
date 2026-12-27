// Leaderboard, emissions fold, rollout, chain weights, and consensus-score
// wire shapes (/public/leaderboard, /public/bench/rollout, /public/weights,
// /public/agent/{id}/scores).

// ── Leaderboard (/public/leaderboard) ────────────────────────

/** Client-side annotation: revealed on-chain validator support for one row. */
export interface ChainWeightInfo {
  /** Vectors that assigned this miner any weight. */
  weighted: number;
  /** Vectors whose top revealed choice is this miner. */
  champion: number;
  /** Total revealed miner-bearing vectors in the snapshot. */
  vectors: number;
  /** Mean share of the revealed miner-weight mass across all miner-bearing
   * vectors (0–1; a vector that omits this miner contributes 0). */
  share: number;
}

export interface EmissionRecipient {
  agent_id?: string | null;
  miner_hotkey?: string | null;
  /** "champion" | "joint_champion" | "tail" */
  role?: string;
  share_of_miner_pool?: number;
  /** Present, and false, only on a provisional incumbent (protocol 28): it
   * holds this slot while its review is open and validators burn the share
   * instead of reassigning it. Absent means paid. */
  paid?: boolean;
  /** Clean-board burn (#2911): whether this exact artifact passed operator
   * board review. Absent when the policy was not evaluated. */
  attested?: boolean | null;
  /** The slot fraction the policy leaves unpaid (absent means 0). Published
   * in shadow too; only `clean_board_mode: "enforce"` applies it. */
  unpaid_fraction?: number | null;
  /** The slot fraction validators actually pay (absent means 1). */
  paid_fraction?: number | null;
  shared_seed_confirmations?: number | null;
}

/** Terminal-review reward eligibility for one exact artifact (#2041).
 *
 * Separate from `rank` and from champion role on purpose: a withheld artifact
 * keeps its score and its rank on the board, and this is the only thing that
 * says it is not being paid. Absent when the operator gate has nothing to
 * report, which is every platform running the shipped `off` posture. */
export interface RewardEligibility {
  /** "eligible" | "unresolved_review" | "review_inconclusive" |
   * "review_escalated" | "review_infrastructure_failed" | "review_missing" |
   * "review_rejected" | "awaiting_next_window". Read as a string, not a union:
   * Platform may add a class before this client ships. */
  state: string;
  /** Fixed miner-facing sentence published for `state`. Rendered verbatim so
   * the board and the submission page cannot word it differently. */
  reason: string;
  /** Earning under the CURRENT posture. True in shadow even when the posture
   * is not satisfied -- shadow publishes the finding without acting on it. */
  reward_eligible: boolean;
  /** The verdict enforcement would reach, independent of the posture. */
  posture_satisfied: boolean;
  /** "off" | "shadow" | "enforce". */
  enforcement: string;
  policy_revision: number;
  window_start: string;
  /** When a cleared artifact starts earning. Set only for
   * `awaiting_next_window`; a clear is never applied backwards. */
  activates_at?: string | null;
}

export interface RawLeaderDecision {
  /** "paired" | "duel" | "unpaired" | anything else reads as the fixed margin. */
  method?: string;
  challenger_lead: number;
  required_lead: number;
  margin_lead?: number;
  statistical_lead?: number | null;
  required_score?: number;
  score_ceiling?: number;
  /** Required score has passed the top of the score domain: nothing can win. */
  ceiling_deadlocked?: boolean;
  dethrones?: boolean;
  /** SEM of per-seed challenger-minus-champion diffs. Paired only. */
  paired_standard_error?: number | null;
  /** Shared confirmation seeds in the paired comparison. */
  shared_seed_count?: number | null;
  /** Per-seed challenger minus champion, sorted by seed id. */
  seed_differences?: number[] | null;
}

/** KOTH emissions fold parameters. Consensus constants are always read from
 * here, never hardcoded in copy. */
export interface EmissionsFold {
  /** The crowned agent is also being paid. False means the crown is held but
   * the 65% slot is unpaid rather than reassigned (#2041). */
  champion_reward_eligible?: boolean;
  /** The inverse, published under its own name because it is the word the
   * board renders. */
  provisional_champion?: boolean;
  /** "enforce" while the terminal-review gate is withholding from this
   * projection; absent when it is off or in shadow. */
  reward_eligibility_mode?: string | null;
  /** Clean-board burn (#2911): "enforce" when validators apply the unpaid
   * fractions, "shadow" when they are only published. */
  clean_board_mode?: "enforce" | "shadow" | null;
  clean_board_required_protocol?: number | null;
  /** Share of the miner pool the policy leaves unpaid across recipients. */
  unattested_burn_share?: number | null;
  margin?: number;
  dethrone_z?: number;
  champion_share?: number;
  tail_size?: number | null;
  rank_shares?: number[];
  tie_weighting_active?: boolean;
  tie_weighting_required_protocol?: number;
  /** Protocol 24: cap on how much of the remaining headroom the dethrone band
   * may consume, and whether the fleet has activated it. */
  ceiling_headroom_share?: number;
  ceiling_band_clamp_active?: boolean;
  ceiling_band_clamp_required_protocol?: number;
  champion_miner_hotkey?: string | null;
  champion_agent_id?: string | null;
  raw_leader_agent_id?: string | null;
  raw_leader_decision?: RawLeaderDecision | null;
  /** What the best rival needs. Unlike raw_leader_decision this survives the
   * champion also being the raw leader, which is when readers most want it. */
  champion_defense?: RawLeaderDecision | null;
  allocation_mode?: "ranked" | "score_ceiling_pool";
  score_ceiling_pool_size?: number;
  recipients?: EmissionRecipient[];
  /** Protocol 27: whether the fold defends the crown from the previous pin's
   * champion instead of re-deriving it from the earliest lineage each read. */
  crown_incumbent_active?: boolean;
  crown_incumbent_required_protocol?: number;
  crown_incumbent_agent_id?: string | null;
  /** The crown the next epoch pin would record from the live board. */
  next_pin_projection?: NextPinProjection | null;
  /** The epoch-pinned ledger validators are folding right now. */
  ledger_pin?: LedgerPin | null;
  /** Protocol 34 crown rules; absent from an older Platform. */
  crown_rules?: CrownRules | null;
  /** The single reigning King, as the crown rules see it. */
  king?: CrownKing | null;
  /** The next distinct miners in official order, each dueling the King. */
  challengers?: CrownChallenger[] | null;
}

/** `emissions.crown_rules`: shared-seed evidence and standing the crown needs. */
export interface CrownRules {
  /** Whether validators fold these rules yet (false while rolling out). */
  active: boolean;
  required_protocol?: number;
  min_dethrone_confirmations: number;
  champion_standing_rank: number;
}

export interface CrownKing {
  agent_id: string;
  miner_hotkey: string;
  /** Position in the board's official order (the rank column). */
  official_rank: number;
  /** The board's official_composite: quorum plus completed retest waves. */
  official_score: number;
  shared_seed_confirmations?: number;
}

/** "outside_standing" | "needs_confirmations" | "dueling" | "would_dethrone";
 * read as a string so a newer Platform status still renders. */
export type CrownChallengerStatus =
  | "outside_standing"
  | "needs_confirmations"
  | "dueling"
  | "would_dethrone"
  | (string & {});

export interface CrownChallenger {
  agent_id: string;
  miner_hotkey: string;
  official_rank: number;
  official_score: number;
  /** Seeds this challenger and the King were both scored on. */
  shared_seed_confirmations: number;
  required_confirmations: number;
  within_standing: boolean;
  /** Mean per-seed lead over the King on shared seeds; null under two seeds. */
  paired_lead?: number | null;
  required_lead?: number | null;
  lead_needed?: number | null;
  status: CrownChallengerStatus;
}

/** `emissions.ledger_pin`: identity of the frozen ledger the fleet folds this
 * chain epoch. The board above it is live and can move within the epoch;
 * weights only move at the next pin. */
export interface LedgerPin {
  mode?: "epoch" | "live";
  epoch_index?: number;
  last_epoch_block?: number;
  pinned_block?: number;
  pinned_at?: string;
  next_epoch_block?: number | null;
  bench_version?: number;
  entry_count?: number;
  ledger_digest?: string;
  champion_agent_id?: string | null;
  incumbent_agent_id?: string | null;
  crown_mode?: "incumbent" | null;
}

export interface NextPinProjection {
  champion_agent_id?: string;
  champion_miner_hotkey?: string;
  incumbent_agent_id?: string | null;
  changes_crown?: boolean;
  decision?: RawLeaderDecision | null;
}

// ── Pinned ledger history (/public/ledger-epochs) ────────────

export interface LedgerEpochActor {
  agent_id: string;
  miner_hotkey: string;
  agent_name?: string | null;
  agent_version?: number | null;
}

export interface LedgerEpochRecipient extends LedgerEpochActor {
  role: "champion" | "joint_champion" | "tail";
  share_of_miner_pool: number;
  /** False only on the pin's provisional incumbent, whose share burned. */
  paid?: boolean;
}

export interface LedgerEpoch {
  epoch_index: number;
  last_epoch_block?: number;
  pinned_block?: number;
  pinned_at?: string;
  bench_version?: number;
  entry_count?: number;
  ledger_digest?: string;
  crown_mode?: "incumbent" | null;
  champion?: LedgerEpochActor | null;
  incumbent?: LedgerEpochActor | null;
  crown_changed?: boolean;
  recipients?: LedgerEpochRecipient[];
}

export interface LedgerEpochsPayload {
  generated_at?: string;
  mode?: "epoch" | "live";
  count?: number;
  epochs?: LedgerEpoch[];
}

export interface PerCategoryScore {
  category: string;
  mean: number;
  count: number;
}

/** Anti-overfit / scoring-integrity telemetry for a run. */
export interface IntegrityTelemetry {
  paraphrase_applied?: number | null;
  paraphrase_attempted?: number | null;
  paraphrase_fallback?: number | null;
  lexical_gap_rewritten?: number | null;
  lexical_gap_questions?: number | null;
  lexical_gap_mean_before?: number | null;
  lexical_gap_mean_after?: number | null;
  capped_tool_cases?: number | null;
  seeding_waves?: number | null;
}

/** How the final composite was assembled from the base accuracy. */
export interface CompositeBreakdown {
  base_accuracy: number;
  benchmark_quality_multiplier: number;
  pre_token_composite: number;
  final_composite: number;
  token_penalty?: number | null;
  token_efficiency_multiplier?: number | null;
  maximum_token_penalty?: number | null;
}

export interface TokenEfficiency {
  observed_total_tokens?: number | null;
  baseline_total_tokens?: number | null;
  budget_percentile?: number;
}

/** One redacted per-case result (never the answer key). */
export interface CaseResult {
  /** "memory" | "tool" */
  kind: string;
  category: string;
  score: number;
  /** Memory cases: binary deterministic verdict. */
  correct?: boolean | null;
  /** Tool cases: continuous trajectory grade. */
  tool_score?: number | null;
  latency_ms?: number | null;
  notes?: string[] | null;
}

export interface LeaderboardFamilyMember {
  agent_id: string;
  agent_name: string;
  agent_version?: number | null;
  canonical_composite: number;
  /** Same estimator as the parent KOTH row. Prefer this over canonical_composite. */
  official_composite?: number | null;
  /** Match against the entry's crown_first_seen to find the generation that
   * supplies the fold anchor. May sit on a different hotkey than the winner. */
  submitted_at?: string | null;
  miner_hotkey?: string | null;
  /** Accepted continual-retest seeds belonging to this exact submission. */
  confirmation_seed_depth?: number;
}

export interface LeaderboardFamily {
  /** Only unranked children; the representative is the containing entry. */
  members: LeaderboardFamilyMember[];
}

export interface NameHandle {
  stem: string;
  /** "reserved" | "disputed" | "pending" */
  status: "reserved" | "disputed" | "pending" | string;
  claim_id: string;
}

/** @deprecated The Coding competition is retired; Platform never sends this. */
export interface CodingShadowScore {
  status: "scheduled" | "collecting" | "complete" | "stale";
  score?: number | null;
  result_count: number;
  score_quorum: 3;
  bench_version: number;
  coding_contract_version: 1;
  completed_at?: string | null;
  shadow_only: true;
  weight_eligible: false;
}

export interface LeaderboardEntry {
  miner_hotkey: string;
  agent_id?: string;
  agent_name?: string | null;
  name_handle?: NameHandle | null;
  avatar_url?: string | null;
  agent_version?: number | null;
  /** Minimal children for the expandable owner-family grouping. */
  submission_family?: LeaderboardFamily | null;
  /** @deprecated Coding is retired: always absent. Tolerated until the field is removed. */
  coding_shadow?: CodingShadowScore | null;
  /** Mean settled platform-metered validator lease cost on this score's bench version. */
  average_run_cost_microusd?: number | null;
  /** Settled leases included in average_run_cost_microusd. */
  inference_run_count?: number;
  composite: number;
  /** Bench v9 confirmation phase. Only full_confirmed can rank in enforce mode. */
  v9_confirmation_status?: "base_only" | "provisional" | "full_confirmed" | null;
  /** Independently verified full v9 composite; absent before confirmation. */
  v9_full_confirmed_composite?: number | null;
  /** Display-only 70/30 mix from completed shadow evidence. Not ranked. */
  v9_shadow_quality_composite?: number | null;
  /** Display-only LongMemEval mean from completed confirmation evidence. */
  v9_longmem_mean_composite?: number | null;
  v9_confirmation_evidence_sha256?: string | null;
  /** Display-only shadow router-track efficiency composite (dittobench router
   * shadow ledger). Never ranks, never earns emissions; weight_eligible is
   * always false on the router track. */
  router_shadow_composite?: number | null;
  /** Router shadow measurement phase for the muted placeholder vs. value. */
  router_shadow_status?: "queued" | "running" | "measured" | null;
  /** Authoritative quality and primary ranking key after continual aggregation. */
  official_composite?: number | null;
  /** Score after continual aggregation but before relative efficiency. */
  pre_efficiency_composite?: number | null;
  /** Frozen legacy curve-v1/v2 upside fraction, when that fold is active. */
  efficiency_bonus?: number | null;
  /** Frozen Bench-v9+ multiplier; supersedes efficiency_bonus when present. */
  efficiency_factor?: number | null;
  /** 3 = bounded linear headroom; 4 = unclamped asymptotic headroom. */
  efficiency_curve_version?: number | null;
  /** True when the surfaced curve-v3 tie-break or legacy fold is active. */
  efficiency_fold_applied?: boolean;
  /** Adjustment projection; curve v3 uses this only after exact quality equality. */
  effective_composite?: number | null;
  /** Settled active-version median shown mid-rollout (loose != null check). */
  settled_composite?: number | null;
  composite_stderr?: number | null;
  tool_mean: number;
  memory_mean: number;
  median_ms?: number | null;
  /** Cases scored; n >= 100 distinguishes a zero-scoring full run. */
  n?: number | null;
  first_seen?: string;
  /** The arrival the KOTH fold orders on: the lineage's earliest
   * submission within the dethrone margin, not this tarball's upload. Earlier than
   * first_seen means a sibling generation supplies it. */
  crown_first_seen?: string | null;
  bench_version?: number | null;
  /** Missing counts as eligible (older APIs omit it). */
  eligible?: boolean;
  /** Missing counts as finalized. */
  finalized?: boolean;
  /** Strict === true means registered; null/missing is UNKNOWN, not false. */
  registered?: boolean | null;
  emission_eligible?: boolean;
  reward_eligibility?: RewardEligibility | null;
  /** Bench v16+: set when this row's scores expired from the two-season window. */
  season_expiry?: SeasonExpiry | null;
  miner_uid?: number | null;
  score_count?: number;
  score_quorum?: number;
  rollout_score_count?: number | null;
  rollout_composite?: number | null;
  /** Composite trend, oldest first. */
  history?: number[];
  models?: { harness?: string | null; datagen?: string | null };
  per_category?: PerCategoryScore[];
  integrity?: IntegrityTelemetry | null;
  tokens?: number | null;
  dataset_sha256?: string | null;
  calibration_brier?: number | null;
  calibration_n?: number | null;
  transform_robustness?: number | null;
  audit_case_count?: number | null;
  case_results?: CaseResult[];
  token_efficiency?: TokenEfficiency | null;
  composite_breakdown?: CompositeBreakdown | null;
  /** Client-assigned display rank (finalized and provisional tiers count separately). */
  rank?: number | null;
  /** Client-side annotation from the emissions fold. */
  _emission?: EmissionRecipient | null;
  /** Client-side annotation from the chain weights snapshot. */
  _chainWeight?: ChainWeightInfo | null;
}

/**
 * Why a bench v16+ row is still on the board although its scores left the
 * live two-season window. Expiry is deliberate cost control: nothing is
 * re-scored. ``pinned_carry`` rows keep the rank and composite of the pin
 * validators fold until the next pin; ``expired`` rows are unranked reference.
 */
export interface SeasonExpiry {
  state: "pinned_carry" | "expired";
  score_dueling_season_ids: string[];
  window_dueling_season_ids: string[];
  in_window_score_count: number;
  last_valid_composite: number;
  pinned_epoch_index?: number | null;
  /** SN-486: whether a free platform re-test is queued, and if not, why. */
  retest?: SeasonRetest | null;
}

export interface SeasonRetest {
  state: "queued" | "not_queued";
  reason:
    | "rotation"
    | "board"
    | "board_overflow"
    | "off_board"
    | "ath_clear"
    | "retested"
    | "over_budget"
    | "board_cap"
    | "below_board_floor"
    | "owner_has_better_agent"
    | "superseded_rerun"
    | "already_retested"
    | "unranked"
    | "catchup_disabled"
    | "not_considered";
  dueling_season_id?: string | null;
  /** One plain sentence from Platform, shown as-is. */
  note: string;
}

export type V9GateResult =
  | "passed"
  | "below_threshold"
  | "zero_inference"
  | "insufficient_evidence"
  | "not_applicable";

export interface V9ModelUseGate {
  administered_cases: number;
  eligible_cases: number;
  successful_inference_cases: number;
  missing_inference_cases: number;
  observed_requests: number;
  successful_requests: number;
  request_coverage_bps: number;
  coverage_bps: number;
  threshold_bps: number;
  result: V9GateResult;
  factor_bps: 0 | 10000;
}

export interface V9AuthoritativeToolGate {
  expected_executions: number;
  matched_executions: number;
  missing_executions: number;
  unexpected_executions: number;
  observed_executions: number;
  coverage_bps: number;
  threshold_bps: number;
  result: V9GateResult;
  factor_bps: 0 | 10000;
}

/** Privacy-safe subset of the signature-bound v9 base evidence.
 *
 * The evidence stack was carried forward to v10 (#859), v11 (#861), v12 (#932)
 * and v13 (#1519); this union must track `V9EvidenceBenchVersion` in the shared
 * protocol package (`ditto/tests/test_bench_version_pins.py` diffs it).
 */
export interface V9BaseEvidence {
  bench_version: 9 | 10 | 11 | 12 | 13 | 14 | 15 | 16 | 17 | 18 | 19 | 20;
  score_gates: {
    rollout_mode: "shadow" | "enforce";
    model_use: V9ModelUseGate;
    authoritative_tool: V9AuthoritativeToolGate;
  };
}

/** Posture a bench v13+ gate ran under. `observe` is the twin post-pass's
 * name for shadow. */
export type GatePosture = "off" | "shadow" | "observe" | "enforce";

/** Run-level catalog-present gate summary (`details.catalog_gate`, sanitised). */
export interface CatalogGateSummary {
  posture?: GatePosture | null;
  tool_cases?: number;
  attributed_cases?: number;
  incomplete_capture_cases?: number;
  lower_bound_cases?: number;
  no_completion_cases?: number;
  catalog_absent_cases?: number;
  catalog_suppression_rate?: number | null;
  safe_harbor_cases?: number;
  restraint_without_offer?: number;
  expected_tool_not_offered?: number;
  swallowed_model_call?: number;
  zeroed_cases?: number;
  claim_uncorroborated_cases?: number;
  attribution_coverage_bps?: number | null;
}

/** Run-level claim-span / causal gate summary (`details.claim_provenance`). */
export interface ClaimProvenanceSummary {
  posture?: GatePosture | null;
  memory_cases?: number;
  attributed_cases?: number;
  applicable_cases?: number;
  settled_cases?: number;
  not_model_emitted_cases?: number;
  answer_in_prompt_cases?: number;
  no_model_completion_cases?: number;
  unsettled_cases?: number;
  zeroed_cases?: number;
  attribution_coverage_bps?: number | null;
}

/** Run-level twin / counterfactual post-pass summary (`details.twin_post_pass`). */
export interface TwinPostPassSummary {
  posture?: GatePosture | null;
  rule_requested?: string | null;
  rule?: string | null;
  honest_concordant_error_rate?: number | null;
  auto_fallback?: boolean;
  twin_groups?: number;
  twin_groups_concordant?: number;
  counterfactual_pairs?: number;
  counterfactual_insensitive?: number;
  cases_affected?: number;
  cases_affected_share?: number | null;
  applied?: boolean;
}

/** Run-level shadow cost-factor summary (`details.inference_cost`). */
export interface InferenceCostSummary {
  posture?: GatePosture | null;
  applied?: boolean;
  floor_bps?: number | null;
  cases?: number;
  attributed_cases?: number;
  cases_below_full_factor?: number;
  mean_factor_bps?: number | null;
}

/** Bench v16+ priced inference cost (`details.priced_cost`): whole-run
 * tokens priced at the contract's locked public rates, normalised to a
 * 350-case run, and the factor the composite carries. `rule_consistent` is
 * Platform's own recomputation of the factor. Mirrors `PricedCostSummary`. */
export interface PricedCostSummary {
  contract_id?: string | null;
  posture?: GatePosture | null;
  applied?: boolean;
  result?: "priced" | "insufficient_evidence" | null;
  window?: string | null;
  source?: string | null;
  cases?: number;
  prompt_tokens?: number;
  completion_tokens?: number;
  embedding_tokens?: number;
  decision_calls?: number;
  decision_input_tokens?: number;
  decision_output_tokens?: number;
  prompt_cost_nano_usd?: number;
  completion_cost_nano_usd?: number;
  embedding_cost_nano_usd?: number;
  decision_cost_nano_usd?: number;
  cost_nano_usd?: number;
  normalization_cases?: number;
  normalized_cost_nano_usd?: number;
  reference_nano_usd?: number;
  ratio_bps?: number;
  floor_bps?: number | null;
  factor_bps?: number | null;
  applied_factor_bps?: number | null;
  cost_usd?: number | null;
  normalized_cost_usd?: number | null;
  rule_consistent?: boolean | null;
}

/** One generator-slice column of a bench v16+ run (aggregates only: no
 * owner key, no generator submission id, no case text). `self_masked` means
 * the column's generator belongs to the scored agent's own owner, so the
 * composite dropped it. Mirrors `PublicDuelingColumn`. */
export interface DuelingColumn {
  column_id: string;
  grading_bench_version?: number | null;
  n: number;
  sum: number;
  mean: number;
  substituted: boolean;
  public_default: boolean;
  self_masked: boolean;
  contribution: number;
}

/** Bench v16+ dueling arithmetic, `gate x ((1 - w x |U|) x datagen + w x sum
 * col)` (from v19 `gate x q x (...)` with w = 0.15), projected by Platform from
 * the stored aggregates and the priced-cost gate evidence. Omitted below v16.
 * Mirrors `PublicDuelingBreakdown`. */
export interface DuelingBreakdown {
  formula: string;
  season_id: string;
  season_index: number;
  datagen_raw: number;
  datagen_gate: number;
  column_weight: number;
  /** Bench v19+ only: `min(1, datagen_raw / 0.8)`. */
  datagen_qualifier?: number | null;
  counted_columns: number;
  datagen_share: number;
  generator_sum: number;
  pre_gate_composite: number;
  composite: number;
  composite_stderr?: number | null;
  priced_cost_applied_factor_bps?: number | null;
  priced_cost_factor_bps?: number | null;
  priced_cost_factor?: number | null;
  priced_cost_posture?: string | null;
  priced_cost_result?: string | null;
  priced_cost_window?: string | null;
  other_gate_factor?: number | null;
  columns: DuelingColumn[];
}

/** Run-level bench v13+ gate verdict published beside a validator's score.
 *
 * Aggregates only: the per-case notes behind these counts are owner-only
 * (`/me/agents/{id}/gate-notes`). `posture` is the most severe posture any
 * gate ran under; `flagged_case_count` / `flagged_case_share` are the cases
 * the gates would zero at enforce (or did) plus those the shadow cost factor
 * would discount. Null below v13 and for a scorer that emitted no gate
 * telemetry. Mirrors `PublicGateEvidence`. */
export interface GateEvidence {
  bench_version: number;
  posture?: GatePosture | null;
  catalog_gate?: CatalogGateSummary | null;
  claim_provenance?: ClaimProvenanceSummary | null;
  twin_post_pass?: TwinPostPassSummary | null;
  inference_cost?: InferenceCostSummary | null;
  priced_cost?: PricedCostSummary | null;
  catalog_suppression_rate?: number | null;
  flagged_case_count?: number;
  flagged_case_share?: number | null;
  /** Gate finding -> cases it fired on (closed vocabulary). */
  gate_counts?: Record<string, number>;
}

/** Board-level state of the relative-efficiency adjustment.
 *
 * `active` means the frozen factors rank the board. `preview` means the
 * platform recomputed them read-only because the adjustment is switched off —
 * numbers to inspect, not numbers that count. Neither says the cohort actually
 * produced anything: an adjustment can be switched on and still assign no
 * factor, because curve v3 fails closed and only qualified agents join the
 * cohort. `cohort_size` against `n_min` is what distinguishes "off" from
 * "on but nothing qualified", which are otherwise identical on screen.
 */
export interface EfficiencyBoardState {
  active: boolean;
  preview?: boolean;
  bench_version: number;
  curve_version?: number;
  /** Qualified agents in the frozen cohort. Zero when nothing cleared the gates. */
  cohort_size?: number | null;
  /** Minimum qualified agents before a cohort can assign any factor. */
  n_min?: number | null;
  /** Neutral reference (factor 1.0): nearest-rank P25 of cohort token costs. */
  reference_p25_tokens?: number | null;
  factor_alpha?: number | null;
  minimum_factor?: number | null;
  maximum_factor?: number | null;
}

export interface LeaderboardPayload {
  entries?: LeaderboardEntry[];
  /** Active confirmation policy; only enforce changes rank and emissions authority. */
  v9_confirmation_mode?: "shadow" | "enforce" | null;
  /** Router track is shadow-only; present when any row carries a router shadow
   * measurement. It never changes rank or emissions — display-only, like the
   * LongMemEval shadow surface. */
  router_shadow_mode?: "shadow" | null;
  available_bench_versions?: number[];
  active_bench_version?: number | null;
  desired_bench_version?: number | null;
  /** @deprecated Use scoring_bench_version; same value, clearer name. */
  current_bench_version?: number | null;
  /** The version this board is ranked on (the one being collected). */
  scoring_bench_version?: number | null;
  /** The ledger pin: the version whose scores are paid right now. */
  emission_bench_version?: number | null;
  /** "current" | "historical" */
  selection_mode?: string;
  generated_at?: string;
  emissions?: EmissionsFold | null;
  efficiency?: EfficiencyBoardState | null;
  count?: number;
}

// ── Benchmark rollout (/public/bench/rollout) ────────────────

export interface RolloutMember {
  position?: number;
  score_count?: number;
}

/** `dueling_season` on /public/bench/rollout: whether the bench version the
 * queue scores at has an open dueling season. Null below bench v16. */
export interface DuelingSeasonState {
  open: boolean;
  bench_version: number;
  /** Approximate UTC time the next season opens; null when open or unknown. */
  next_opens_at?: string | null;
  next_round_epoch?: number | null;
}

export interface RolloutState {
  active_version?: number | null;
  desired_version?: number | null;
  /** "collecting" | "blocked_ineligible" | "superseded" | "activated" | "inactive" */
  status?: string | null;
  ranked_quorum_agents?: number | null;
  min_ranked_quorum_agents?: number | null;
  priority_cohort_size?: number | null;
  /** Priority members satisfying the barrier, counted as the gate counts them. */
  priority_cohort_ready_count?: number | null;
  priority_complete?: boolean;
  /** True while the desired version is collecting and does not pay yet. */
  promotion_pending?: boolean;
  /** Platform's sentence for the gates still holding emissions. */
  promotion_requirement?: string | null;
  cohort_size?: number | null;
  cohort_ready_count?: number | null;
  members?: RolloutMember[];
  blocked_reason?: string | null;
  qualification_blockers?: string[];
  qualification_converged?: boolean;
  canary_capable_validator_count?: number | null;
  dueling_season?: DuelingSeasonState | null;
}

// ── Chain weights (/public/weights) ──────────────────────────

export interface ChainWeight {
  hotkey: string;
  value: number;
  uid: number;
}

/** Whether a revealed vector matches the fold the current pin prescribes. */
export type PinAgreement = "current" | "previous" | "diverged" | "unknown";

/** What a validator reported folding on its latest signed heartbeat. */
export interface WeightsFold {
  epoch_index?: number | null;
  ledger_digest?: string | null;
  vector_digest?: string;
  champion_agent_id?: string | null;
  folded_at?: number;
}

export interface ChainWeightVector {
  validator_uid?: number;
  validator_hotkey?: string;
  weights?: ChainWeight[];
  fold?: WeightsFold | null;
  matches_pin?: PinAgreement;
}

/** `/public/weights` `pin_agreement`: how many revealed vectors match the
 * current pin's fold. Null until a pin exists. */
export interface PinAgreementSummary {
  epoch_index: number;
  previous_epoch_index?: number | null;
  matching: number;
  total: number;
}

/** /public/weights `epoch` — the subnet's position in its tempo cycle.
 *
 * Validators commit weights asynchronously, each held only to
 * `weights_rate_limit_blocks` between its own submissions, so there is no one
 * moment when "the validators set weights". The synchronised event is the
 * epoch tick: every `tempo_blocks` blocks Subtensor folds the revealed matrix
 * through Yuma and pays out the emission accrued since the last tick. That
 * tick is the same instant for every miner, and it is what "when do I get
 * emissions" actually asks about. */
export interface ChainEpoch {
  tempo_blocks?: number;
  block_seconds?: number;
  epoch_seconds?: number;
  last_epoch_block?: number;
  next_epoch_block?: number;
  blocks_since_last_epoch?: number;
  blocks_until_next_epoch?: number;
  /** Estimated UTC instant of the next tick, anchored on the snapshot block's
   * own on-chain timestamp. Absolute rather than a duration so a cached
   * response cannot hand out a countdown that is already spent. */
  next_epoch_at?: string;
  commit_reveal_enabled?: boolean | null;
  reveal_period_epochs?: number | null;
  weights_rate_limit_blocks?: number | null;
}

export interface ChainWeightsSnapshot {
  vectors?: ChainWeightVector[];
  owner_hotkey?: string | null;
  block?: number;
  pin_agreement?: PinAgreementSummary | null;
  /** Absent when the hyperparameter reads failed; the matrix is the endpoint's
   * contract and this decorates it, so its absence hides only the countdown. */
  epoch?: ChainEpoch | null;
}

/** /public/weights with the staleness markers the API adds when a chain
 * re-read is failing. */
export type WeightsSnapshot = ChainWeightsSnapshot & {
  stale?: boolean;
  age_seconds?: number | null;
};
