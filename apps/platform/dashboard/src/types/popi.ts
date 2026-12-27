// Wire shapes for SN118 Proof of Product Improvement (PoPI / PoBI) public APIs.
// Mirrors `apps/platform/ditto/api_models/popi.py`.

export type PopiMode = "off" | "shadow" | "hybrid" | "enforce";
export type PopiTrack = "agent" | "generator" | "mac_runner_security";
export type PopiReceiptTrack = PopiTrack | "merged_contribution";
export type PopiDisclosureChannel = "public" | "private_advisory_or_encrypted_submission";
export type PopiTaperCurve = "power_law" | "exponential";
export type PopiImpactTier = "T1" | "T2" | "T3";
export type PopiCouncilStatus =
  | "accepted"
  | "rejected"
  | "needs_tiebreaker"
  | "needs_human_review"
  | "gate_only";
export type PopiRejectionCode =
  | "BELOW_RESEARCHABILITY_GATE"
  | "ALREADY_SHIPPED_IN_PRODUCT"
  | "OVERFIT_OR_BENCH_SPECIFIC"
  | "NO_MATERIAL_NOVELTY"
  | "HARNESS_ONLY_OPTIMIZATION";

export interface PopiBucketUtilization {
  active_load: number;
  target: number;
  utilization: number;
  paid_bps: number;
  burned_bps: number;
}

export interface PopiSecurityRubricTier {
  tier: PopiImpactTier;
  credits: number;
  severity: string;
  summary: string;
}

export interface PopiSecurityTrackPolicy {
  track: "mac_runner_security";
  title: string;
  target_repo: string;
  target_repos?: string[];
  disclosure_channel: PopiDisclosureChannel;
  reproducible_poc_required: boolean;
  private_until_fix_merged: boolean;
  tier_rubric: PopiSecurityRubricTier[];
}

export interface PopiTrackInstruction {
  title: string;
  summary: string;
  submission_channel: string;
  submission_url: string | null;
  skill_repo_url: string | null;
  how_to_submit: string[];
  focus_areas: string[];
  instructions_markdown: string;
}

export interface PopiPublicTrackManifest {
  track: PopiTrack;
  bucket_key: string;
  title: string;
  summary: string;
  share_bps: number;
  active_load: number;
  target_credits: number;
  utilization: number;
  paid_bps: number;
  burned_bps: number;
  active_receipts: number;
  target_repos: string[];
  tier_credits: Record<string, number>;
  disclosure_channel: PopiDisclosureChannel;
  reproducible_poc_required: boolean;
  submission_channel: string;
  submission_url: string | null;
  skill_url: string;
  skill_repo_url: string | null;
  capabilities_url: string;
  receipts_url: string;
  how_to_submit: string[];
  focus_areas: string[];
  instructions_markdown: string;
}

export interface PopiImpactThresholds {
  owner_confirmed: boolean;
  min_sample_size: number;
  min_confidence_level: number;
  min_gain: number;
  max_neutral_drop: number;
  min_blind_comparisons: number;
  min_blind_preference: number;
}

export interface PopiPublicTracksResponse {
  mode: PopiMode;
  as_of: string;
  taper_curve: PopiTaperCurve;
  taper_tau_days: number;
  taper_power_p: number;
  taper_half_life_days: number;
  burn_fraction: number;
  effective_burn_bps: number;
  tier_credits: Record<string, number>;
  impact_thresholds?: PopiImpactThresholds;
  agent_gate_quality_floor?: number;
  generator_gate_discrimination_floor?: number;
  gate_window_days?: number;
  already_shipped_capabilities_url: string;
  leaderboard_url: string;
  receipts_url: string;
  evaluations_url_template?: string;
  security_policy_url?: string;
  github_link_url: string;
  tracks: PopiPublicTrackManifest[];
  tracks_by_id: Record<PopiTrack, PopiPublicTrackManifest>;
}

export interface PopiMinerWeightRow {
  miner_hotkey: string;
  miner_coldkey: string | null;
  agent_popi_weight: number;
  generator_pobi_weight: number;
  security_popi_weight?: number;
  gate_slice_weight: number;
  total_weight: number;
  active_agent_receipts: number;
  active_generator_receipts: number;
  active_security_receipts?: number;
  gate_slice_submissions: number;
}

export interface PopiPublicLeaderboardResponse {
  mode: PopiMode;
  as_of: string;
  taper_curve: PopiTaperCurve;
  taper_tau_days: number;
  taper_power_p: number;
  taper_half_life_days: number;
  bucket_shares_bps: Record<string, number>;
  burn_fraction: number;
  effective_burn_bps: number;
  bucket_utilization: Record<string, PopiBucketUtilization>;
  tier_credits: Record<string, number>;
  entries: PopiMinerWeightRow[];
  total_active_receipts: number;
  total_capabilities: number;
  security_track_policy?: PopiSecurityTrackPolicy;
  track_instructions?: Partial<Record<PopiTrack, PopiTrackInstruction>>;
}

export interface PopiCouncilVote {
  model_family: string;
  model_id: string;
  verdict: "accept" | "reject";
  novelty: number;
  generalizability: number;
  product_fit: number;
  impact_tier: PopiImpactTier | null;
  rationale: string;
}

export type PopiImpactOutcome = "gain" | "neutral" | "harm" | "not_measured";

export interface PopiImpactSummary {
  outcome: PopiImpactOutcome;
  label: string;
  feature_slug: string | null;
}

export type PopiReceiptState = "confirmed" | "merged" | "live";

export interface PopiContributionNote {
  code: string;
  message: string;
}

export interface PopiContributionPreviewEntry {
  pr_url: string;
  pr_number: number;
  github_login: string;
  task_slug: string;
  task_title: string;
  tier: PopiImpactTier;
  tier_basis: "proposed" | "approved" | "receipt";
  status: "blocked" | "waiting" | "ready";
  blockers: PopiContributionNote[];
  checked_at: string;
  merged_at: string;
  hold_ends_at?: string | null;
  hotkey?: string | null;
  hotkey_registered?: boolean | null;
  active_credit: number;
  counted_credit: number;
  would_have_received_share: number;
}

export interface PopiContributionPreview {
  as_of: string;
  label: string;
  notice: string;
  registration_notice: string;
  paid_share_bps: number;
  preview_share_bps: number;
  policy_owner_confirmed: boolean;
  agreement_published: boolean;
  target_repos: string[];
  hold_days: number;
  max_active_credits_per_person: number;
  target_active_credits: number;
  tier_credits: Record<PopiImpactTier, number>;
  open_tasks: number;
  awaiting_tier: number;
  entries: PopiContributionPreviewEntry[];
}

export interface PopiContributionTask {
  task_id: string;
  repo: string;
  issue_number: number;
  issue_url: string;
  slug: string;
  title: string;
  scope: string;
  acceptance_evidence: string;
  max_tier: PopiImpactTier;
  published_at: string;
}

export interface PopiContributionTaskPage {
  items: PopiContributionTask[];
  count: number;
  limit: number;
  offset: number;
}

export interface PopiReceiptRow {
  receipt_id: string;
  track: PopiReceiptTrack;
  miner_coldkey: string;
  miner_hotkey: string;
  submission_id: string;
  source_sha256: string;
  feature_slug: string;
  feature_title: string;
  feature_summary: string;
  impact_tier: PopiImpactTier;
  tier_credit: number;
  current_taper: number;
  current_effective_credit: number;
  /** Absent only from an API older than the optional shipping details. */
  state?: PopiReceiptState;
  state_label?: string;
  blog_post_url: string | null;
  private_merge_attestation_sha: string | null;
  council_verdict_json: Record<string, unknown>;
  shipped_at: string | null;
  taper_started_at?: string;
  version?: number;
  redacted_for_responsible_disclosure?: boolean;
  revoked_at: string | null;
  revocation_reason: string | null;
  disclosure_channel?: PopiDisclosureChannel | null;
  target_repo?: string | null;
  generator_semver?: string | null;
  impact?: PopiImpactSummary | null;
  impact_override?: boolean;
  impact_override_reason?: string | null;
  minted_by: string;
  created_at: string;
}

export interface PopiReceiptPage {
  items: PopiReceiptRow[];
  count: number;
  limit: number;
  offset: number;
}

export interface PopiReceiptChange {
  field: string;
  old: string | null;
  new: string | null;
}

export interface PopiReceiptAuditRow {
  id: number;
  receipt_id: string;
  receipt_version: number;
  action: "mint" | "update" | "revoke";
  changes: PopiReceiptChange[];
  reason: string;
  operator_role: string;
  backfilled: boolean;
  created_at: string;
}

export interface PopiReceiptAuditPage {
  items: PopiReceiptAuditRow[];
  count: number;
  limit: number;
  offset: number;
}

export interface PopiCapabilityRow {
  slug: string;
  title: string;
  summary: string;
  blog_post_url: string | null;
  track: PopiTrack;
  generator_semver?: string | null;
  state?: PopiReceiptState;
  state_label?: string;
  shipped_at: string | null;
  created_by: string;
  created_at: string;
}

export interface PopiCapabilityPage {
  items: PopiCapabilityRow[];
  count: number;
  limit: number;
  offset: number;
}

export interface PopiRewardDecline {
  label: string;
  covers: "submission" | "feature";
  public_reason: string;
  decided_at: string;
}

export interface PopiEvaluationRow {
  evaluation_id: string;
  track: PopiTrack;
  submission_id: string;
  miner_coldkey: string;
  miner_hotkey: string;
  source_sha256: string;
  stage1_gate_passed: boolean;
  stage1_score: number | null;
  council_status: PopiCouncilStatus;
  recommended_tier: PopiImpactTier | null;
  council_votes: PopiCouncilVote[];
  rejection_code: PopiRejectionCode | null;
  public_rationale: string | null;
  cited_blog_url: string | null;
  cited_submission_id: string | null;
  gate_slice_eligible: boolean;
  disclosure_channel?: PopiDisclosureChannel | null;
  reproducible_poc_required?: boolean;
  target_repo?: string | null;
  fix_merged?: boolean;
  redacted_for_responsible_disclosure?: boolean;
  recorded_by: string;
  evaluated_at: string;
  superseded_at?: string | null;
  superseded_by?: string | null;
  superseded_reason?: string | null;
  impact?: PopiImpactSummary[];
  not_rewarded?: PopiRewardDecline[];
}

export interface PopiEvaluationPage {
  items: PopiEvaluationRow[];
  count: number;
  limit: number;
  offset: number;
}
