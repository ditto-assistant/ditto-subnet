import { z } from 'zod'

// SN118 Proof of Product Improvement (PoPI / PoBI). Mirrors
// apps/platform/ditto/api_models/popi.py. Platform stays authoritative on
// validation, CAS version checks, and exact confirmation phrases.

const popiMode = z.enum(['off', 'shadow', 'hybrid', 'enforce'])
const popiTrack = z.enum(['agent', 'generator', 'mac_runner_security'])
const popiDisclosureChannel = z.enum([
  'public',
  'private_advisory_or_encrypted_submission',
])
const popiTaperCurve = z.enum(['power_law', 'exponential'])
const popiImpactTier = z.enum(['T1', 'T2', 'T3'])
const popiCouncilStatus = z.enum([
  'accepted',
  'rejected',
  'needs_tiebreaker',
  'needs_human_review',
  'gate_only',
])
const popiRejectionCode = z.enum([
  'BELOW_RESEARCHABILITY_GATE',
  'ALREADY_SHIPPED_IN_PRODUCT',
  'OVERFIT_OR_BENCH_SPECIFIC',
  'NO_MATERIAL_NOVELTY',
  'HARNESS_ONLY_OPTIMIZATION',
])
const popiCouncilBillingMode = z.enum([
  'hosted_openrouter',
  'direct_provider_key',
  'manual_local',
])
const popiCouncilCostSource = z.enum([
  'provider_usage_cost',
  'rate_card_estimate',
  'included_quota',
  'manual_local',
  'unmetered',
])
const popiEconomicsWindow = z.enum([
  'since_popi_enforce',
  '7h',
  '24h',
  '7d',
  '30d',
  'custom',
])
const infraCostCategory = z.enum([
  'platform',
  'inference_relay',
  'screener',
  'validator',
  'challenge_scorer',
  'cathedral',
  'storage',
  'database',
  'other',
])
const infraKey = z.string().regex(/^[a-z0-9][a-z0-9_-]{0,63}$/)

const sha256 = z.string().regex(/^[0-9a-f]{64}$/)
const slug = z.string().regex(/^[a-z0-9][a-z0-9_-]{1,95}$/)
const semver = z.string().regex(/^\d+\.\d+\.\d+$/)
const targetRepo = z
  .string()
  .regex(/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/)
  .max(200)

export const popiTrackInstructionSchema = z.object({
  title: z.string().min(1).max(200),
  summary: z.string().min(1).max(1000),
  submission_channel: z.string().min(1).max(128),
  submission_url: z.string().max(512).nullable().optional(),
  skill_repo_url: z.string().max(512).nullable().optional(),
  how_to_submit: z.array(z.string().min(1).max(500)).max(20).default([]),
  focus_areas: z.array(z.string().min(1).max(500)).max(20).default([]),
  instructions_markdown: z.string().max(16000).default(''),
})

const popiTrackInstructionPatchSchema = z
  .object({
    title: z.string().min(1).max(200),
    summary: z.string().min(1).max(1000),
    submission_channel: z.string().min(1).max(128),
    submission_url: z.string().max(512).nullable(),
    skill_repo_url: z.string().max(512).nullable(),
    how_to_submit: z.array(z.string().min(1).max(500)).max(20),
    focus_areas: z.array(z.string().min(1).max(500)).max(20),
    instructions_markdown: z.string().max(16000),
  })
  .partial()
  .strict()

export const popiTrackInstructionsMapSchema = z.object({
  agent: popiTrackInstructionSchema.optional(),
  generator: popiTrackInstructionSchema.optional(),
  mac_runner_security: popiTrackInstructionSchema.optional(),
})

// Impact rule for agent receipts. owner_confirmed records that the
// subnet owner approved the numbers.
const popiImpactThresholdsSchema = z.object({
  owner_confirmed: z.boolean(),
  min_sample_size: z.number().int().min(1).max(1000000),
  min_confidence_level: z.number().min(0.8).lt(1),
  min_gain: z.number().min(0).max(1),
  max_neutral_drop: z.number().gt(0).max(1),
  min_blind_comparisons: z.number().int().min(1).max(1000000),
  min_blind_preference: z.number().gt(0.5).max(1),
})

const githubUserId = z.number().int().min(1).max(Number.MAX_SAFE_INTEGER)

// Merged-contribution policy. Its numbers are pending owner confirmation until
// owner_confirmed is true, and Platform gives the bucket no share before that.
const popiContributionPolicySchema = z.object({
  owner_confirmed: z.boolean(),
  target_repos: z.array(targetRepo).min(1).max(32),
  hold_days: z.number().int().min(7).max(90),
  target_active_credits: z.number().gt(0).max(100000),
  max_active_credits_per_person: z.number().gt(0).max(100000),
  preview_share_bps: z.number().int().min(0).max(10000),
  staff_github_user_ids: z.array(githubUserId).max(200),
  operators: z
    .array(z.object({ actor: z.string().min(1).max(320), github_user_id: githubUserId }))
    .max(50),
})

export const popiSettingsValuesSchema = z.object({
  mode: popiMode,
  hybrid_popi_share_bps: z.number().int().min(0).max(10000),
  agent_popi_share_bps: z.number().int().min(0).max(10000),
  generator_pobi_share_bps: z.number().int().min(0).max(10000),
  security_popi_share_bps: z.number().int().min(0).max(10000),
  gate_slice_share_bps: z.number().int().min(0).max(10000),
  contribution_popi_share_bps: z.number().int().min(0).max(10000).optional(),
  agent_target_active_credits: z.number().gt(0).max(100000),
  generator_target_active_credits: z.number().gt(0).max(100000),
  security_target_active_credits: z.number().gt(0).max(100000),
  gate_target_active_submissions: z.number().int().min(1).max(10000),
  min_burn_bps: z.number().int().min(0).max(10000),
  taper_curve: popiTaperCurve,
  taper_tau_days: z.number().gt(0).max(3650),
  taper_power_p: z.number().gt(0).max(10),
  taper_half_life_days: z.number().gt(0).max(3650),
  tier_credits: z
    .object({
      T1: z.number().gt(0).max(1000),
      T2: z.number().gt(0).max(1000),
      T3: z.number().gt(0).max(1000),
    })
    .strict(),
  gate_window_days: z.number().int().min(1).max(365),
  agent_gate_quality_floor: z.number().min(0).max(1),
  generator_gate_discrimination_floor: z.number().min(0).max(1),
  disable_continual_retests: z.boolean(),
  disable_dueling_seasons: z.boolean(),
  disable_top5_confirmations: z.boolean(),
  single_pass_generator_gate: z.boolean(),
  council_loop_enabled: z.boolean().default(true),
  sla_auto_credit_enabled: z.boolean().default(false),
  sla_auto_credit_wait_hours: z.number().int().min(1).max(720).default(48),
  sla_auto_credit_daily_cap: z.number().int().min(1).max(500).default(25),
  agent_stage1_quorum: z.number().int().min(1).max(3),
  security_target_repos: z.array(targetRepo).min(1).max(32).optional(),
  track_instructions: popiTrackInstructionsMapSchema.optional(),
  impact_thresholds: popiImpactThresholdsSchema.optional(),
  contribution_policy: popiContributionPolicySchema.optional(),
})

export const popiSettingsViewSchema = z.object({
  version: z.number().int(),
  settings: popiSettingsValuesSchema,
  updated_by: z.string().nullable().optional(),
  updated_at: z.string().nullable().optional(),
  confirmation_hint: z.string(),
})

export const popiBucketUtilizationSchema = z.object({
  active_load: z.number().min(0),
  target: z.number().gt(0),
  utilization: z.number().min(0).max(1),
  paid_bps: z.number().int().min(0).max(10000),
  burned_bps: z.number().int().min(0).max(10000),
})

export const popiCouncilLoopRuntimeSchema = z.object({
  running: z.boolean().default(false),
  enabled: z.boolean().default(false),
  api_key_configured: z.boolean().default(false),
  interval_seconds: z.number().default(30),
  max_per_tick: z.number().int().default(10),
  concurrency: z.number().int().default(3),
  last_tick_started_at: z.string().nullable().optional(),
  last_tick_finished_at: z.string().nullable().optional(),
  last_skip_reason: z.string().nullable().optional(),
  last_tick_counters: z.record(z.string(), z.number().int()).default({}),
  last_tick_error: z.string().nullable().optional(),
  backoff_count: z.number().int().default(0),
})

export const popiSlaAutoCreditLoopRuntimeSchema = z.object({
  running: z.boolean().default(false),
  enabled: z.boolean().default(false),
  wait_hours: z.number().int().default(48),
  daily_cap: z.number().int().default(25),
  granted_last_24h: z.number().int().default(0),
  interval_seconds: z.number().default(300),
  last_tick_started_at: z.string().nullable().optional(),
  last_tick_finished_at: z.string().nullable().optional(),
  last_skip_reason: z.string().nullable().optional(),
  last_tick_counters: z.record(z.string(), z.number().int()).default({}),
  last_tick_error: z.string().nullable().optional(),
})

export const popiStatusResponseSchema = z.object({
  settings_view: popiSettingsViewSchema,
  as_of: z.string(),
  operator_proof: z.string().nullish(),
  operator_proof_mode: z.string().nullish(),
  unverified_writes_7d: z.record(z.string(), z.number()).nullish(),
  active_agent_receipts: z.number().int(),
  active_generator_receipts: z.number().int(),
  active_security_receipts: z.number().int().default(0),
  agent_receipts_impact_not_measured: z.number().int().optional(),
  agent_receipts_impact_override: z.number().int().optional(),
  revoked_receipts: z.number().int(),
  capabilities_count: z.number().int(),
  gate_slice_active_submissions: z.number().int(),
  pending_tiebreaker_count: z.number().int(),
  pending_human_review_count: z.number().int(),
  accepted_unminted_count: z.number().int(),
  accepted_declined_count: z.number().int().default(0),
  effective_bucket_shares: z.record(z.string(), z.number()),
  burn_fraction: z.number().min(0).max(1).default(0),
  effective_burn_bps: z.number().int().min(0).max(10000).default(0),
  bucket_utilization: z.record(z.string(), popiBucketUtilizationSchema).default({}),
  top_miners: z.array(z.record(z.string(), z.unknown())),
  shadow_vs_live_diff: z.array(z.record(z.string(), z.unknown())),
  shadow_l1_distance: z.number(),
  recent_audit: z.array(z.record(z.string(), z.unknown())),
  security_track_policy: z.record(z.string(), z.unknown()).optional(),
  council_loop: popiCouncilLoopRuntimeSchema.nullable().optional(),
  sla_auto_credit_loop: popiSlaAutoCreditLoopRuntimeSchema.nullable().optional(),
})

export const popiTracksResponseSchema = z.object({
  mode: popiMode,
  as_of: z.string(),
  taper_curve: popiTaperCurve,
  taper_tau_days: z.number(),
  taper_power_p: z.number(),
  taper_half_life_days: z.number(),
  burn_fraction: z.number().min(0).max(1).default(0),
  effective_burn_bps: z.number().int().min(0).max(10000).default(0),
  tier_credits: z.record(z.string(), z.number()),
  already_shipped_capabilities_url: z.string(),
  leaderboard_url: z.string(),
  receipts_url: z.string(),
  evaluations_url_template: z.string().optional(),
  security_policy_url: z.string().optional(),
  github_link_url: z.string(),
  tracks: z.array(z.record(z.string(), z.unknown())),
  tracks_by_id: z.record(z.string(), z.record(z.string(), z.unknown())),
})

export const popiReceiptPageSchema = z.object({
  items: z.array(z.record(z.string(), z.unknown())),
  count: z.number().int(),
  limit: z.number().int(),
  offset: z.number().int(),
})

export const popiImpactPageSchema = popiReceiptPageSchema

export const popiCapabilityPageSchema = z.object({
  items: z.array(z.record(z.string(), z.unknown())),
  count: z.number().int(),
  limit: z.number().int(),
  offset: z.number().int(),
})

export const popiEvaluationPageSchema = z.object({
  items: z.array(z.record(z.string(), z.unknown())),
  count: z.number().int(),
  limit: z.number().int(),
  offset: z.number().int(),
})

export const popiCapabilityRowSchema = z.record(z.string(), z.unknown())
export const popiReceiptRowSchema = z.record(z.string(), z.unknown())
export const popiReceiptAuditPageSchema = z.object({
  items: z.array(z.record(z.string(), z.unknown())),
  count: z.number().int(),
  limit: z.number().int(),
  offset: z.number().int(),
})
export const popiImpactRowSchema = z.record(z.string(), z.unknown())
export const popiEvaluationRowSchema = z.record(z.string(), z.unknown())

// --- Compact MCP tool input schemas (keep catalog JSON tight) ---

export const popiStatusInputSchema = z.object({}).strict()
export const popiTracksInputSchema = z.object({}).strict()

export const listPopiReceiptsInputSchema = z
  .object({
    track: popiTrack.optional(),
    minerColdkey: z.string().min(1).max(128).optional(),
    includeRevoked: z.boolean().default(false),
    limit: z.number().int().min(1).max(200).default(50),
    offset: z.number().int().min(0).max(100000).default(0),
  })
  .strict()

export const revokePopiReceiptInputSchema = z
  .object({
    receiptId: z.string().uuid(),
    reason: z.string().min(8),
    confirmation: z.string().min(1).max(128),
  })
  .strict()

export const listPopiCapabilitiesInputSchema = z
  .object({
    track: popiTrack.optional(),
    limit: z.number().int().min(1).max(200).default(50),
    offset: z.number().int().min(0).max(100000).default(0),
  })
  .strict()

export const listPopiEvaluationsInputSchema = z
  .object({
    track: popiTrack.optional(),
    councilStatus: popiCouncilStatus.optional(),
    submissionId: z.string().min(1).max(128).optional(),
    minerColdkey: z.string().min(1).max(128).optional(),
    includeSuperseded: z.boolean().default(false),
    limit: z.number().int().min(1).max(200).default(50),
    offset: z.number().int().min(0).max(100000).default(0),
  })
  .strict()

export const retryPopiEvaluationInputSchema = z
  .object({
    evaluationId: z.string().uuid(),
    reason: z.string().min(8),
    confirmation: z.string().min(1).max(128),
  })
  .strict()

export const decidePopiRewardInputSchema = z
  .object({
    evaluationId: z.string().uuid(),
    action: z.enum(['decline', 'undo']),
    featureSlug: slug.optional(),
    publicReason: z.string().min(8).max(500).optional(),
    reason: z.string().min(8),
    confirmation: z.string().min(1).max(256),
  })
  .strict()
  .refine((input) => (input.action === 'decline') === (input.publicReason !== undefined), {
    path: ['publicReason'],
    message: 'publicReason is required to decline and must be left out to undo',
  })

export const upsertPopiCapabilityInputSchema = z
  .object({
    slug,
    title: z.string().min(1).max(200),
    summary: z.string().min(1).max(2000),
    blog_post_url: z.string().min(1).max(512),
    track: popiTrack,
    generator_semver: semver.optional(),
    shipped_at: z.string().optional(),
  })
  .strict()

export const setPopiSettingsInputSchema = z
  .object({
    expectedVersion: z.number().int().min(0),
    settings: popiSettingsValuesSchema
      .omit({
        track_instructions: true,
        impact_thresholds: true,
        council_loop_enabled: true,
        sla_auto_credit_enabled: true,
        sla_auto_credit_wait_hours: true,
        sla_auto_credit_daily_cap: true,
        contribution_policy: true,
      })
      .extend({
        council_loop_enabled: z.boolean(),
        sla_auto_credit_enabled: z.boolean(),
        sla_auto_credit_wait_hours: z.number().int().min(1).max(720),
        sla_auto_credit_daily_cap: z.number().int().min(1).max(500),
        impact_thresholds: popiImpactThresholdsSchema.partial().strict(),
        contribution_policy: popiContributionPolicySchema.partial().strict(),
        track_instructions: z.partialRecord(
          popiTrack,
          popiTrackInstructionPatchSchema,
        ),
      })
      .partial(),
    reason: z.string().min(8),
    confirmation: z.string().min(1).max(128),
    contributionShareConfirmation: z.string().min(1).max(128).optional(),
  })
  .strict()

export const updatePopiTrackInstructionsInputSchema = z
  .object({
    expectedVersion: z.number().int().min(0),
    track: popiTrack,
    instruction: popiTrackInstructionPatchSchema,
    security_target_repos: z.array(targetRepo).min(1).max(32).optional(),
    reason: z.string().min(8),
    confirmation: z.string().min(1).max(128),
  })
  .strict()

export const councilVoteInputSchema = z
  .object({
    model_family: z.string().min(1).max(64),
    model_id: z.string().min(1).max(128),
    verdict: z.enum(['accept', 'reject']),
    novelty: z.number().int().min(1).max(5),
    generalizability: z.number().int().min(1).max(5),
    product_fit: z.number().int().min(1).max(5),
    impact_tier: popiImpactTier.optional(),
    rationale: z.string().min(1).max(1000),
    prompt_tokens: z.number().int().min(0).optional(),
    completion_tokens: z.number().int().min(0).optional(),
    reasoning_tokens: z.number().int().min(0).optional(),
    total_tokens: z.number().int().min(0).optional(),
    latency_ms: z.number().int().min(0).optional(),
    provider_cost_microusd: z.number().int().min(0).optional(),
    cost_microusd: z.number().int().min(0).optional(),
    cost_source: popiCouncilCostSource.optional(),
    billing_mode: popiCouncilBillingMode.optional(),
  })
  .strict()

export const recordPopiEvaluationInputSchema = z
  .object({
    track: popiTrack,
    submission_id: z.string().min(1).max(128),
    miner_coldkey: z.string().min(1).max(128),
    miner_hotkey: z.string().min(1).max(128),
    source_sha256: sha256,
    stage1_gate_passed: z.boolean(),
    stage1_score: z.number().min(0).max(1).optional(),
    council_votes: z.array(councilVoteInputSchema).default([]),
    council_billing_mode: popiCouncilBillingMode.optional(),
    override_status: popiCouncilStatus.optional(),
    override_tier: popiImpactTier.optional(),
    rejection_code: popiRejectionCode.optional(),
    public_rationale: z.string().max(2000).optional(),
    cited_blog_url: z.string().max(512).optional(),
    cited_submission_id: z.string().max(128).optional(),
    gate_slice_eligible: z.boolean().optional(),
    disclosure_channel: popiDisclosureChannel.optional(),
    reproducible_poc_required: z.boolean().optional(),
    target_repo: z.string().min(1).max(200).optional(),
    fix_merged: z.boolean().optional(),
  })
  .strict()

export const listPopiImpactInputSchema = z
  .object({
    submissionId: z.string().min(1).max(128).optional(),
    featureSlug: slug.optional(),
    includeSuperseded: z.boolean().default(true),
    limit: z.number().int().min(1).max(200).default(50),
    offset: z.number().int().min(0).max(100000).default(0),
  })
  .strict()

export const recordPopiImpactInputSchema = z
  .object({
    evaluation_id: z.string().uuid().optional(),
    receipt_id: z.string().uuid().optional(),
    feature_slug: slug,
    metric: slug,
    sample_size: z.number().int().min(1),
    off_value: z.number().min(0).max(1),
    on_value: z.number().min(0).max(1),
    interval_low: z.number().min(-1).max(1),
    interval_high: z.number().min(-1).max(1),
    confidence_level: z.number().gt(0).lt(1).default(0.95),
    blind_comparison: z
      .object({
        on_preferred: z.number().int().min(0),
        off_preferred: z.number().int().min(0),
        ties: z.number().int().min(0),
      })
      .strict()
      .optional(),
    eval_set_commitment: sha256,
    code_revision: z.string().regex(/^([0-9a-f]{40}|[0-9a-f]{64})$/),
    supersedes_id: z.string().uuid().optional(),
    correction_reason: z.string().min(8).max(2000).optional(),
    confirmation: z.string().min(1).max(128),
  })
  .strict()
  .refine((value) => value.interval_low <= value.interval_high, {
    message: 'interval_low must not be above interval_high',
    path: ['interval_low'],
  })

/** Backroom hashes this into the merge proof. Neither value leaves Backroom. */
const mergeProofSchema = z
  .object({
    repo: z.string().max(200).regex(/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/),
    commit: z.string().regex(/^[0-9a-fA-F]{40}$/, 'use the full 40-character merge commit'),
  })
  .strict()
export type MergeProof = z.infer<typeof mergeProofSchema>

export const mintPopiReceiptInputSchema = z
  .object({
    track: popiTrack,
    miner_coldkey: z.string().min(1).max(128),
    miner_hotkey: z.string().min(1).max(128),
    submission_id: z.string().min(1).max(128),
    source_sha256: sha256,
    feature_slug: slug,
    feature_title: z.string().min(1).max(200),
    feature_summary: z.string().min(1).max(2000),
    impact_tier: popiImpactTier,
    blog_post_url: z.string().min(1).max(512).optional(),
    merge: mergeProofSchema.optional(),
    council_verdict: z
      .object({
        consensus: z.enum(['unanimous_accept', 'tiebreaker_accept', 'human_override']),
        votes: z.array(councilVoteInputSchema).default([]),
        notes: z.string().max(1000).optional(),
      })
      .strict()
      .refine(
        (verdict) =>
          verdict.consensus !== 'unanimous_accept' ||
          (verdict.votes.length > 0 &&
            verdict.votes.every((vote) => vote.verdict === 'accept')),
        { message: 'unanimous_accept requires at least one accept vote and no reject votes' },
      ),
    shipped_at: z.string().optional(),
    disclosure_channel: popiDisclosureChannel.optional(),
    target_repo: z.string().min(1).max(200).optional(),
    generator_semver: semver.optional(),
    impact_override_reason: z.string().min(8).max(2000).optional(),
    impact_override_confirmation: z.string().max(128).optional(),
    reason: z.string().min(8).optional(),
    confirmation: z.string().min(1).max(128),
  })
  .strict()

export const listPopiReadyToRewardInputSchema = z
  .object({
    limit: z.number().int().min(1).max(200).default(50),
    offset: z.number().int().min(0).max(100000).default(0),
  })
  .strict()

export const popiReadyToRewardPageSchema = z.object({
  items: z.array(
    z.object({
      evaluation_id: z.string(),
      evaluated_at: z.string(),
      impact: z.object({
        impact_record_id: z.string(),
        metric: z.string(),
        sample_size: z.number(),
        off_value: z.number(),
        on_value: z.number(),
        effect: z.number(),
        interval_low: z.number(),
        interval_high: z.number(),
        label: z.string(),
        outcome_detail: z.string(),
      }),
      catalog_state: z.enum(['confirmed', 'merged', 'live']).nullish(),
      mint_request: z.object({
        track: z.literal('agent'),
        miner_coldkey: z.string(),
        miner_hotkey: z.string(),
        submission_id: z.string(),
        source_sha256: z.string(),
        feature_slug: z.string(),
        feature_title: z.string(),
        feature_summary: z.string(),
        impact_tier: popiImpactTier.nullish(),
        council_verdict: z.object({
          consensus: z.enum(['unanimous_accept', 'tiebreaker_accept', 'human_override']),
          votes: z.array(councilVoteInputSchema),
        }),
      }),
      confirmation: z.string(),
    }),
  ),
  count: z.number().int(),
  limit: z.number().int(),
  offset: z.number().int(),
})
export type PopiReadyToRewardPage = z.infer<typeof popiReadyToRewardPageSchema>
export type PopiReadyToRewardItem = PopiReadyToRewardPage['items'][number]

export const updatePopiReceiptInputSchema = z
  .object({
    receiptId: z.string().uuid(),
    expectedVersion: z.number().int().min(1),
    // Left out keeps the value; null clears it.
    blog_post_url: z.string().min(1).max(512).nullable().optional(),
    merge: mergeProofSchema.nullable().optional(),
    shipped_at: z.string().nullable().optional(),
    reason: z.string().min(8),
    confirmation: z.string().min(1).max(128),
  })
  .strict()

export const listPopiReceiptAuditInputSchema = z
  .object({
    receiptId: z.string().uuid().optional(),
    limit: z.number().int().min(1).max(200).default(50),
    offset: z.number().int().min(0).max(100000).default(0),
  })
  .strict()

// --- PoPI Economics, Fixed Infra Schedule & Desktop Pending Candidates ---

export const INFRA_COST_CONFIRMATION = 'APPLY INFRA COSTS'

export const infraCostItemSchema = z
  .object({
    key: infraKey,
    label: z.string().min(1).max(120),
    category: infraCostCategory.default('other'),
    monthly_usd_micros: z.number().int().min(0).max(1_000_000_000_000),
    notes: z.string().max(500).nullable().optional(),
    active: z.boolean().default(true),
  })
  .strict()

export const sn118InfraCostRevisionRowSchema = z.object({
  revision: z.number().int(),
  parent_revision: z.number().int(),
  configured: z.boolean(),
  monthly_total_usd_micros: z.number().int(),
  item_count: z.number().int(),
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
})

export const sn118InfraCostScheduleViewSchema = z.object({
  revision: z.number().int(),
  configured: z.boolean(),
  monthly_total_usd_micros: z.number().int(),
  items: z.array(infraCostItemSchema),
  updated_by: z.string().nullable().optional(),
  updated_at: z.string().nullable().optional(),
  confirmation_hint: z.string(),
  recent_revisions: z.array(sn118InfraCostRevisionRowSchema).default([]),
})

export const popiEconomicsSnapshotSchema = z.object({
  window: popiEconomicsWindow,
  window_start: z.string(),
  window_end: z.string(),
  window_hours: z.number(),
  popi_enforced_at: z.string().nullable().optional(),
  tao_usd: z.number().nullable().optional(),
  tao_usd_source: z.enum(['operator_override', 'live_spot', 'unavailable']),
  tao_usd_observed_at: z.string().nullable().optional(),
  fee_revenue: z.object({
    total_fees_rao: z.number().int(),
    total_fees_tao: z.number(),
    total_fees_usd_micros: z.number().int().nullable().optional(),
    agent_uploads_count: z.number().int(),
    agent_uploads_rao: z.number().int(),
    generator_uploads_count: z.number().int(),
    generator_uploads_rao: z.number().int(),
    readmissions_count: z.number().int(),
    readmissions_rao: z.number().int(),
    other_count: z.number().int().default(0),
    other_rao: z.number().int().default(0),
    buyback_obligation_rao: z.number().int(),
    buyback_obligation_usd_micros: z.number().int().nullable().optional(),
    net_retained_fees_rao: z.number().int(),
    net_retained_fees_tao: z.number(),
    net_retained_fees_usd_micros: z.number().int().nullable().optional(),
  }),
  variable_costs: z.object({
    hosted_inference: z.object({
      grants_count: z.number().int(),
      chat_calls: z.number().int(),
      chat_prompt_tokens: z.number().int(),
      chat_completion_tokens: z.number().int(),
      chat_cost_microusd: z.number().int(),
      embedding_calls: z.number().int(),
      embedding_tokens: z.number().int(),
      embedding_cost_microusd: z.number().int(),
      decision_calls: z.number().int(),
      decision_tokens: z.number().int(),
      decision_cost_microusd: z.number().int(),
      seed_chat_platform_calls: z.number().int(),
      seed_chat_platform_tokens: z.number().int(),
      seed_chat_platform_cost_microusd: z.number().int(),
      seed_chat_miner_paid_calls: z.number().int(),
      seed_chat_miner_paid_tokens: z.number().int(),
      seed_chat_miner_paid_cost_microusd: z.number().int(),
      platform_actual_cost_microusd: z.number().int(),
      miner_paid_seed_cost_microusd: z.number().int(),
      ledger_cost_microusd: z.number().int(),
      by_purpose: z
        .array(
          z.object({
            purpose: z.string(),
            classification_basis: z.string(),
            bench_version: z.number().int(),
            grants: z.number().int(),
            chat_calls: z.number().int(),
            prompt_tokens: z.number().int(),
            completion_tokens: z.number().int(),
            chat_cost_microusd: z.number().int(),
            embedding_calls: z.number().int(),
            embedding_tokens: z.number().int(),
            embedding_cost_microusd: z.number().int(),
            decision_calls: z.number().int().default(0),
            decision_tokens: z.number().int().default(0),
            decision_cost_microusd: z.number().int().default(0),
            seed_calls: z.number().int().default(0),
            seed_prompt_tokens: z.number().int().default(0),
            seed_completion_tokens: z.number().int().default(0),
            seed_cost_microusd: z.number().int().default(0),
            platform_seed_cost_microusd: z.number().int().default(0),
            miner_seed_cost_microusd: z.number().int().default(0),
            platform_actual_cost_microusd: z.number().int().default(0),
            ledger_cost_microusd: z.number().int().default(0),
          }),
        )
        .default([]),
    }),
    council_llm: z.object({
      evaluations_count: z.number().int(),
      total_votes: z.number().int(),
      metered_votes: z.number().int(),
      unmetered_votes: z.number().int(),
      prompt_tokens: z.number().int(),
      completion_tokens: z.number().int(),
      reasoning_tokens: z.number().int(),
      total_cost_microusd: z.number().int(),
      cash_cost_microusd: z.number().int(),
      by_billing_mode: z
        .array(
          z.object({
            billing_mode: z.string(),
            votes: z.number().int(),
            metered_votes: z.number().int(),
            unmetered_votes: z.number().int(),
            prompt_tokens: z.number().int(),
            completion_tokens: z.number().int(),
            reasoning_tokens: z.number().int(),
            total_cost_microusd: z.number().int(),
            cash_cost_microusd: z.number().int(),
          }),
        )
        .default([]),
      by_model_family: z
        .array(
          z.object({
            model_family: z.string(),
            votes: z.number().int(),
            metered_votes: z.number().int(),
            unmetered_votes: z.number().int(),
            prompt_tokens: z.number().int(),
            completion_tokens: z.number().int(),
            reasoning_tokens: z.number().int(),
            total_cost_microusd: z.number().int(),
            cash_cost_microusd: z.number().int(),
          }),
        )
        .default([]),
    }),
    cathedral_eval: z.object({
      bundles_count: z.number().int(),
      accepted_bundles_count: z.number().int(),
      unmetered_bundles_count: z.number().int(),
      total_cost_microusd: z.number().int(),
    }),
    total_variable_cost_actual_microusd: z.number().int(),
    total_variable_cost_ledger_microusd: z.number().int(),
  }),
  variable_profit: z.object({
    variable_profit_actual_usd_micros: z.number().int().nullable().optional(),
    variable_margin_actual_bps: z.number().int().nullable().optional(),
    variable_profit_ledger_usd_micros: z.number().int().nullable().optional(),
    variable_margin_ledger_bps: z.number().int().nullable().optional(),
  }),
  fixed_infra: z.object({
    revision: z.number().int(),
    configured: z.boolean(),
    monthly_total_usd_micros: z.number().int(),
    prorated_window_usd_micros: z.number().int(),
    items: z.array(infraCostItemSchema).default([]),
  }),
  net_profit: z.object({
    excludes_unconfigured_fixed_infra: z.boolean(),
    net_profit_actual_usd_micros: z.number().int().nullable().optional(),
    net_margin_actual_bps: z.number().int().nullable().optional(),
    net_profit_ledger_usd_micros: z.number().int().nullable().optional(),
    net_margin_ledger_bps: z.number().int().nullable().optional(),
  }),
  deferred_liability: z.object({
    paid_unscored_agents_count: z.number().int(),
    paid_unscored_generators_count: z.number().int(),
    agent_median_cost_microusd: z.number().int(),
    generator_median_cost_microusd: z.number().int(),
    estimated_agent_liability_microusd: z.number().int(),
    estimated_generator_liability_microusd: z.number().int(),
    total_estimated_liability_microusd: z.number().int(),
    basis_note: z.string(),
  }),
  pre_vs_post_popi: z.object({
    available: z.boolean(),
    pre_popi: z
      .object({
        window_start: z.string(),
        window_end: z.string(),
        window_hours: z.number(),
        daily_fees_rao: z.number().int(),
        daily_fees_usd_micros: z.number().int().nullable().optional(),
        daily_hosted_inference_actual_microusd: z.number().int(),
        daily_hosted_inference_ledger_microusd: z.number().int(),
      })
      .nullable()
      .optional(),
    post_popi: z
      .object({
        window_start: z.string(),
        window_end: z.string(),
        window_hours: z.number(),
        daily_fees_rao: z.number().int(),
        daily_fees_usd_micros: z.number().int().nullable().optional(),
        daily_hosted_inference_actual_microusd: z.number().int(),
        daily_hosted_inference_ledger_microusd: z.number().int(),
      })
      .nullable()
      .optional(),
    daily_fees_pct_change: z.number().nullable().optional(),
    daily_hosted_inference_actual_pct_change: z.number().nullable().optional(),
    daily_hosted_inference_ledger_pct_change: z.number().nullable().optional(),
  }),
  popi_context: z.object({
    mode: popiMode,
    effective_burn_bps: z.number().int(),
    active_agent_receipts: z.number().int(),
    active_generator_receipts: z.number().int(),
    active_security_receipts: z.number().int(),
    gate_slice_active_submissions: z.number().int(),
    council_loop_enabled: z.boolean(),
  }),
})

export const popiPendingCandidateSchema = z.object({
  track: popiTrack,
  submission_id: z.string(),
  miner_coldkey: z.string(),
  miner_hotkey: z.string(),
  source_sha256: z.string(),
  stage1_score: z.number().nullable().optional(),
  submitted_at: z.string().nullable().optional(),
  finalized_at: z.string().nullable().optional(),
  agent_name: z.string().nullable().optional(),
  agent_version: z.number().int().nullable().optional(),
  generator_module: z.string().nullable().optional(),
  is_retry: z.boolean().default(false),
  prior_superseded_evaluation_ids: z.array(z.string()).default([]),
})

export const popiPendingCandidatePageSchema = z.object({
  as_of: z.string(),
  mode: popiMode,
  council_loop_enabled: z.boolean(),
  items: z.array(popiPendingCandidateSchema),
  count: z.number().int(),
  has_more: z.boolean().default(false),
  next_cursor: z.string().nullable().optional(),
})

export const getPopiEconomicsInputSchema = z
  .object({
    window: popiEconomicsWindow.default('since_popi_enforce'),
    since: z.string().optional(),
    until: z.string().optional(),
    tao_usd: z.number().gt(0).max(1_000_000).optional(),
  })
  .strict()

export const getSn118InfraCostsInputSchema = z.object({}).strict()

export const setSn118InfraCostsInputSchema = z
  .object({
    expectedRevision: z.number().int().min(0),
    items: z.array(infraCostItemSchema).max(100),
    configured: z.boolean().default(true),
    reason: z.string().min(8),
    confirmation: z.string().min(1).max(128),
  })
  .strict()

export const listPopiPendingCandidatesInputSchema = z
  .object({
    track: popiTrack.optional(),
    limit: z.number().int().min(1).max(200).default(50),
    cursor: z.string().min(1).max(512).optional(),
  })
  .strict()

export type InfraCostItem = z.infer<typeof infraCostItemSchema>
export type Sn118InfraCostScheduleView = z.infer<typeof sn118InfraCostScheduleViewSchema>
export type PopiEconomicsSnapshot = z.infer<typeof popiEconomicsSnapshotSchema>
export type PopiPendingCandidatePage = z.infer<typeof popiPendingCandidatePageSchema>
