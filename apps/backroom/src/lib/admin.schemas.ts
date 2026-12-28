import { z } from 'zod'
import type { components as PlatformComponents } from '../generated/platform-api'
import { duelingColumnAggregateSchema } from './benchmark-canary.schemas'
import { readmissionActivationSchema } from './readmission.schemas'

// Every Platform response field must have an explicit Backroom validator. Making
// optional OpenAPI properties required in this mapped shape is deliberate: it
// catches newly-added optional fields too, which z.strictObject would otherwise
// reject at runtime without any compile-time warning. Each validator's output
// must also remain assignable to the generated field type.
type PlatformResponseShape<Response extends object> = {
  [Field in keyof Response]-?: z.ZodType<Response[Field]>
}

type GeneratedDecisionLaneUsageWindow =
  PlatformComponents['schemas']['DecisionLaneUsageWindow']
type GeneratedScreeningReviewCost =
  PlatformComponents['schemas']['ScreeningReviewCostResponse']
type GeneratedScreeningReviewBudget =
  PlatformComponents['schemas']['ScreeningReviewBudgetResponse']
type GeneratedConfirmationBundleView =
  PlatformComponents['schemas']['ConfirmationBundleView']
type GeneratedConfirmationBundleList =
  PlatformComponents['schemas']['AdminConfirmationBundleListResponse']
type GeneratedSourceReviewCausalEvidence =
  PlatformComponents['schemas']['SourceReviewCausalEvidence']
type GeneratedSourceReviewInvariantAssessment =
  PlatformComponents['schemas']['SourceReviewInvariantAssessment']
type GeneratedSourceReviewInvariantDecision =
  PlatformComponents['schemas']['SourceReviewInvariantDecision']
type GeneratedSourceReviewFinding = PlatformComponents['schemas']['SourceReviewFinding']
type GeneratedSourceReviewNote = PlatformComponents['schemas']['SourceReviewNote']
type GeneratedValidatorUpdaterStatus = PlatformComponents['schemas']['ValidatorUpdaterStatus']
type GeneratedAdminActiveHotkeyBan = PlatformComponents['schemas']['AdminActiveHotkeyBan']
type GeneratedEffectiveCompetitionFee = PlatformComponents['schemas']['EffectiveCompetitionFee']
type GeneratedInferenceAllowanceWallWindow =
  PlatformComponents['schemas']['InferenceAllowanceWallWindow']
type GeneratedInferenceLedgerCostBench =
  PlatformComponents['schemas']['InferenceLedgerCostBench']
type GeneratedAdminHotkeyBanAuditEntry =
  PlatformComponents['schemas']['AdminHotkeyBanAuditEntry']
type GeneratedAdminHotkeyBanControl = PlatformComponents['schemas']['AdminHotkeyBanControl']
type GeneratedAdminHotkeyBanList = PlatformComponents['schemas']['AdminHotkeyBanList']
type GeneratedAdminHotkeyUnbanResponse =
  PlatformComponents['schemas']['AdminHotkeyUnbanResponse']
type GeneratedScoredPolicyRescreenView =
  PlatformComponents['schemas']['ScoredPolicyRescreenView']
type GeneratedCopyCourtSettingsResponse =
  PlatformComponents['schemas']['AdminCopyCourtSettingsResponse']
type GeneratedCopyCourtRecommendation =
  PlatformComponents['schemas']['AdminCopyCourtRecommendation']
type GeneratedCopyCourtRecommendationList =
  PlatformComponents['schemas']['AdminCopyCourtRecommendationList']
type GeneratedCopyCourtTriagePreview =
  PlatformComponents['schemas']['AdminCopyCourtTriagePreview']
type GeneratedConfirmationSeedAnchorList =
  PlatformComponents['schemas']['AdminConfirmationSeedAnchorList']

// Every bench epoch that carries the signed confirmation evidence stack. One
// definition, derived from the generated contract -- restating it per schema is
// exactly what stranded this lane on bench 9 while the network ran on 11.
type GeneratedConfirmationBenchVersion =
  PlatformComponents['schemas']['LongMemEvidence']['bench_version']

export const confirmationBenchVersionSchema = z.union([
  z.literal(9),
  z.literal(10),
  z.literal(11),
  z.literal(12),
  z.literal(13),
  z.literal(14),
  z.literal(15),
  z.literal(16),
  z.literal(17),
  z.literal(18),
  z.literal(19),
  z.literal(20),
])

// Exact set equality against the contract, checked in BOTH directions. A plain
// `satisfies z.ZodType<...>` cannot catch this: a narrower union stays
// assignable to a wider one, so dropping a member would type-check and then
// reject real evidence at runtime. The false branches must be `false`, NOT
// `never` -- `never extends true` is vacuously true, so a `never` branch makes
// this whole guard silently pass (verified: narrowing the union to 9|10|11 with
// a `never` branch still compiled clean).
type AssertTrue<Value extends true> = Value
export type ConfirmationBenchVersionsMatchContract = AssertTrue<
  [GeneratedConfirmationBenchVersion] extends [z.infer<typeof confirmationBenchVersionSchema>]
    ? [z.infer<typeof confirmationBenchVersionSchema>] extends [GeneratedConfirmationBenchVersion]
      ? true
      : false
    : false
>

export const auditReasonSchema = (minimum: 3 | 8) =>
  z.string().trim().min(minimum)

export const inferenceRouteHealthSchema = z.enum(['discovered', 'healthy', 'degraded', 'offline'])

export const inferenceRouteCalibrationStatusSchema = z.enum(['shadow', 'eligible', 'disabled'])

export const inferenceRouteSchema = z.object({
  model: z.string().min(1),
  provider: z.string().min(1),
  profile_revision: z.string().min(1),
  quantization: z.string().nullable(),
  status: inferenceRouteHealthSchema,
  calibration_status: inferenceRouteCalibrationStatusSchema,
  calibration_revision: z.number().int().nonnegative(),
  calibration_manifest_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
  calibration_sample_count: z.number().int().nonnegative(),
  calibration_tool_accuracy: z.number().min(0).max(1).nullable(),
  calibration_composite: z.number().min(0).max(1).nullable(),
  sample_count: z.number().int().nonnegative(),
  selected_ticket_count: z.number().int().nonnegative(),
  exploration_ticket_count: z.number().int().nonnegative(),
  last_selected_at: z.string().nullable(),
  ewma_tokens_per_second: z.number().nonnegative().nullable(),
  ewma_latency_ms: z.number().nonnegative().nullable(),
  ewma_error_rate: z.number().min(0).max(1),
  ewma_timeout_rate: z.number().min(0).max(1),
  prompt_price_per_token: z.number().nonnegative().nullable(),
  completion_price_per_token: z.number().nonnegative().nullable(),
  updated_at: z.string(),
})

export const inferenceRoutingPolicySchema = z.object({
  model: z.string().min(1),
  revision: z.number().int().nonnegative(),
  enabled: z.boolean(),
  speed_weight: z.number().min(0).max(1),
  cost_weight: z.number().min(0).max(1),
  exploration_weight: z.number().min(0).max(1),
  exploration_ticket_budget: z.number().int().min(0).max(100),
  min_tool_accuracy: z.number().min(0).max(1),
  min_composite: z.number().min(0).max(1),
  min_calibration_samples: z.number().int().min(1).max(10_000),
  max_error_rate: z.number().min(0).max(1),
  max_timeout_rate: z.number().min(0).max(1),
  cooldown_seconds: z.number().int().min(1).max(3_600),
  ewma_alpha: z.number().gt(0).max(1),
  updated_at: z.string(),
})

export const inferenceRoutingAuditSchema = z.object({
  audit_id: z.string().uuid(),
  actor: z.string().min(1),
  action: z.string().min(1),
  model: z.string().min(1),
  profile_revision: z.string().nullable(),
  payload: z.record(z.string(), z.union([z.string(), z.number(), z.boolean(), z.null()])),
  recorded_at: z.string(),
})

export const inferenceProviderTelemetrySchema = z
  .object({
    provider: z.string().min(1),
    request_count: z.number().int().nonnegative(),
    completed_count: z.number().int().nonnegative(),
    failed_count: z.number().int().nonnegative(),
    inflight_count: z.number().int().nonnegative(),
    timeout_count: z.number().int().nonnegative(),
    upstream_attempt_count: z.number().int().nonnegative(),
    openrouter_attempt_count: z.number().int().nonnegative().nullish().transform((value) => value ?? 0),
    recovered_after_fallback_count: z.number().int().nonnegative().nullish().transform((value) => value ?? 0),
    terminal_failure_count: z.number().int().nonnegative().nullish().transform((value) => value ?? 0),
    prompt_tokens: z.number().int().nonnegative(),
    completion_tokens: z.number().int().nonnegative(),
    cost_microusd: z.number().int().nonnegative(),
    average_latency_ms: z.number().nonnegative().nullable(),
    observed_output_tps: z.number().nonnegative().nullish().transform((value) => value ?? null),
  })
  .refine((row) => row.completed_count <= row.request_count, {
    message: 'Completed requests cannot exceed total requests',
  })
  .refine((row) => row.timeout_count <= row.request_count, {
    message: 'Timed out requests cannot exceed total requests',
  })
  .refine((row) => row.failed_count <= row.request_count, {
    message: 'Failed requests cannot exceed total requests',
  })
  .refine((row) => row.inflight_count <= row.request_count, {
    message: 'In-flight requests cannot exceed total requests',
  })

export const inferenceRouteIdentitySchema = z.object({
  model: z.string().min(1),
  provider: z.string().min(1),
  profile_revision: z.string().min(1),
  provider_sort: z.enum(['operator_order', 'throughput']),
  provider_order: z.array(z.string().min(1)),
  reliability_provider_order: z.array(z.string().min(1)).nullish().transform((value) => value ?? []),
  ignored_providers: z.array(z.string().min(1)),
  allow_fallbacks: z.literal(false),
})

export const relayRecoveryTelemetrySchema = z.object({
  benchmark_relay_abort_ticket_count: z.number().int().nonnegative().default(0),
  broker_recovery_exhausted_ticket_count: z.number().int().nonnegative().default(0),
})

export const inferenceRoutingInventorySchema = z.object({
  routing_mode: z
    .enum(['aggregate_throughput', 'adaptive'])
    .nullish()
    .transform((value) => value ?? 'aggregate_throughput'),
  aggregate_route: inferenceRouteIdentitySchema
    .nullish()
    .transform((value) => value ?? null),
  policies: z.array(inferenceRoutingPolicySchema),
  routes: z.array(inferenceRouteSchema),
  audits: z.array(inferenceRoutingAuditSchema).max(100),
  provider_telemetry: z.array(inferenceProviderTelemetrySchema).nullish().transform(
    (value) => value ?? [],
  ),
  relay_recovery_telemetry: relayRecoveryTelemetrySchema
    .nullish()
    .transform((value) => value ?? {
      benchmark_relay_abort_ticket_count: 0,
      broker_recovery_exhausted_ticket_count: 0,
    }),
})

export const inferenceRouteCalibrationInputSchema = z.object({
  profileRevision: z.string().min(1),
  model: z.string().min(1),
  provider: z.string().min(1),
  expectedRevision: z.number().int().nonnegative(),
  action: inferenceRouteCalibrationStatusSchema,
  manifestSha256: z.string().regex(/^[0-9a-f]{64}$/),
  toolAccuracy: z.number().min(0).max(1),
  composite: z.number().min(0).max(1),
  sampleCount: z.number().int().min(1),
  confirmation: z.string(),
})

export const inferenceRoutingPolicyInputSchema = z
  .object({
    model: z.string().min(1),
    expectedRevision: z.number().int().nonnegative(),
    enabled: z.boolean(),
    speedWeight: z.number().min(0).max(1),
    costWeight: z.number().min(0).max(1),
    explorationWeight: z.number().min(0).max(1),
    explorationTicketBudget: z.number().int().min(0).max(100),
    minToolAccuracy: z.number().min(0).max(1),
    minComposite: z.number().min(0).max(1),
    minCalibrationSamples: z.number().int().min(1).max(10_000),
    maxErrorRate: z.number().min(0).max(1),
    maxTimeoutRate: z.number().min(0).max(1),
    cooldownSeconds: z.number().int().min(1).max(3_600),
    ewmaAlpha: z.number().gt(0).max(1),
    confirmation: z.string(),
  })
  .refine((input) => input.speedWeight + input.costWeight + input.explorationWeight > 0, {
    message: 'Routing weights cannot all be zero',
  })

export function inferenceRouteConfirmation(
  action: z.infer<typeof inferenceRouteCalibrationStatusSchema>,
  profileRevision: string,
) {
  return `${action.toUpperCase()} INFERENCE ROUTE ${profileRevision}`
}

export function inferencePolicyConfirmation(model: string) {
  return `UPDATE INFERENCE POLICY ${model}`
}

export type InferenceRoute = z.infer<typeof inferenceRouteSchema>
export type InferenceRouteIdentity = z.infer<typeof inferenceRouteIdentitySchema>
export type InferenceRoutingPolicy = z.infer<typeof inferenceRoutingPolicySchema>
export type InferenceRoutingInventory = z.infer<typeof inferenceRoutingInventorySchema>
export type InferenceRoutingAudit = z.infer<typeof inferenceRoutingAuditSchema>
export type InferenceProviderTelemetry = z.infer<typeof inferenceProviderTelemetrySchema>
export type InferenceRouteCalibrationAction = z.infer<typeof inferenceRouteCalibrationStatusSchema>

export const quarantineResolutionSchema = z.enum(['release', 'rescreen', 'reject'])
export const screeningDisputeResolutionSchema = z.enum(['release', 'uphold'])
// `screening` appeals a rejected quarantine (release re-evaluates the
// submission); `gate_notes` appeals cited bench v13+ gate notes on a scored
// submission (either resolution only records the operator's verdict).
export const screeningDisputeKindSchema = z.enum(['screening', 'gate_notes'])

export const screenerReviewModeSchema = z.enum(['off', 'shadow', 'enforce', 'inherit'])
export const screenerReviewModelSchema = z.enum([
  'openai/gpt-5.6-terra',
  'openai/gpt-6-sol',
  'openai/gpt-6.1-terra',
  'openai/gpt-6.1-sol',
  'moonshotai/kimi-k3',
  'z-ai/glm-5.2',
  'openai/gpt-5.6-sol',
])
export const sourceReviewModelSchema = z.enum(['openai/gpt-5.6-luna', 'openai/gpt-6-luna'])
export const fanoutShadowStatusSchema = z.enum([
  'queued',
  'leased',
  'running',
  'succeeded',
  'incomplete',
  'skipped',
])
export const fanoutShadowOutcomeSchema = z.enum([
  'no_findings',
  'candidate',
  'unresolved_candidate',
  'critic_also_flagged',
  'incomplete',
  'skipped',
])
export const policyManifestProfileSchema = z.enum(['core', 'l1', 'l1_l2'])

type WithoutDefaults<T extends z.ZodRawShape> = {
  [K in keyof T]: T[K] extends z.ZodDefault<infer Inner> ? Inner : T[K]
}

/**
 * A whole-policy write shape: every field of a read shape, its read default
 * removed.
 *
 * A settings revision stores the whole policy and Platform appends it
 * verbatim, so an omitted field is not "leave it alone": it is a write of the
 * read default. Read defaults exist so an older Platform or revision still
 * parses; on a write they would let an MCP caller that changes one knob
 * silently reset every other one it left out (#2979).
 */
export function requireEveryField<T extends z.ZodRawShape>(shape: T): WithoutDefaults<T> {
  return Object.fromEntries(
    Object.entries(shape).map(([key, field]) => [
      key,
      field instanceof z.ZodDefault ? field.unwrap() : field,
    ]),
  ) as WithoutDefaults<T>
}

const screenerReviewSettingsBaseSchema = z.object({
    mode: screenerReviewModeSchema,
    l2_model: screenerReviewModelSchema,
    l2_fallback_models: z.array(screenerReviewModelSchema).max(2),
    l3_enabled: z.boolean().default(true),
    l3_model: z.enum([
      'openai/gpt-5.6-sol',
      'openai/gpt-6-sol',
      'openai/gpt-6.1-terra',
      'openai/gpt-6.1-sol',
    ]),
    timeout_seconds: z.number().int().min(30).max(3_600),
    max_steps: z.number().int().min(1).max(256),
    source_review_max_steps: z.number().int().min(1).max(240).default(200),
    source_review_max_read_bytes: z.number().int().min(32_000).max(16_000_000).default(8_000_000),
    source_review_max_completion_tokens: z.number().int().min(2_000).max(32_000).default(8_000),
    source_review_reasoning_effort: z.enum(['low', 'medium', 'high']).default('high'),
    source_review_model: sourceReviewModelSchema.default('openai/gpt-5.6-luna'),
    source_review_timeout_seconds: z.number().int().min(60).max(3_600).default(1_800),
    concern_hold_count: z.number().int().min(1).max(16).default(3),
    clear_min_notes: z.number().int().min(1).max(32).default(3),
    adjudicator_mode: z.enum(['off', 'shadow', 'enforce']).default('off'),
    adjudicator_model: z.literal('z-ai/glm-5.3-flash').default('z-ai/glm-5.3-flash'),
    adjudicator_max_steps: z.number().int().min(1).max(1024).default(128),
    adjudicator_timeout_seconds: z.number().int().min(60).max(3_600).default(600),
    adjudicator_max_completion_tokens: z.number().int().min(1_000).max(128_000).nullable().default(null),
    fanout_shadow_mode: z.enum(['off', 'shadow']).default('off'),
    fanout_shadow_image_source_sha: z.string().regex(/^[0-9a-f]{40}$/).default('0'.repeat(40)),
    fanout_shadow_model: z.literal('z-ai/glm-5.3-flash').default('z-ai/glm-5.3-flash'),
    fanout_shadow_concurrency: z.number().int().min(1).max(4).default(2),
    fanout_shadow_max_steps: z.number().int().min(1).max(8).default(4),
    fanout_shadow_max_groups: z.number().int().min(1).max(8).default(4),
    fanout_shadow_max_requests: z.number().int().min(1).max(64).default(40),
    fanout_shadow_max_total_tokens: z.number().int().min(10_000).max(2_000_000).default(1_500_000),
    fanout_shadow_timeout_seconds: z.number().int().min(60).max(1_800).default(900),
    fanout_shadow_max_cost_usd: z.number().positive().max(10).default(3),
    fanout_shadow_daily_cost_usd: z.number().positive().max(100).default(20),
    fanout_shadow_global_concurrency: z.literal(1).default(1),
    fanout_shadow_reserved_targon_slots: z.number().int().min(1).max(4).default(1),
    probe_battery_mode: z.enum(['off', 'shadow']).default('off'),
    probe_battery_timeout_seconds: z.number().int().min(30).max(600).default(120),
    probe_review_mode: z.enum(['off', 'shadow']).default('off'),
    probe_review_timeout_seconds: z.number().int().min(120).max(900).default(420),
    probe_review_max_cost_usd: z.number().positive().max(5).default(1),
    max_input_tokens: z.number().int().min(1).max(5_000_000),
    max_output_tokens: z.number().int().min(1).max(1_000_000),
    max_completion_tokens: z.number().int().min(1).max(128_000),
    max_cost_usd: z.number().positive().max(25),
    critic_reasoning_effort: z.enum(['low', 'medium', 'high']),
    cache_ttl_seconds: z.number().int().min(60).max(2_592_000),
    l2_always_escalate: z.boolean().default(false),
    audit_retention_days: z.number().int().min(1).max(365),
    policy_manifest_profile: policyManifestProfileSchema.default('l1'),
    policy_manifest_rotation_id: z.string().regex(/^[a-zA-Z0-9._-]{1,80}$/).default('v8-luna-source-review-behavioral-oracle'),
})

function checkScreenerReviewSettings(
  value: z.infer<typeof screenerReviewSettingsBaseSchema>,
  context: z.RefinementCtx,
) {
    const chain = [value.l2_model, ...value.l2_fallback_models]
    if (new Set(chain).size !== chain.length) {
      context.addIssue({ code: 'custom', message: 'Model chain cannot contain duplicates' })
    }
    if (value.max_completion_tokens > value.max_output_tokens) {
      context.addIssue({
        code: 'custom',
        message: 'Completion budget cannot exceed output budget',
        path: ['max_completion_tokens'],
      })
    }
    if (value.adjudicator_max_completion_tokens !== null && value.adjudicator_max_completion_tokens > value.max_output_tokens) {
      context.addIssue({
        code: 'custom',
        message: 'Adjudicator completion budget cannot exceed output budget',
        path: ['adjudicator_max_completion_tokens'],
      })
    }
    if (value.probe_review_mode === 'shadow' && value.probe_battery_mode !== 'shadow') {
      context.addIssue({
        code: 'custom',
        message: 'The probe reviewer requires the probe battery',
        path: ['probe_review_mode'],
      })
    }
    if (
      value.fanout_shadow_mode === 'shadow' &&
      value.fanout_shadow_image_source_sha === '0'.repeat(40)
    ) {
      context.addIssue({
        code: 'custom',
        message: 'Shadow mode requires the exact trusted image source SHA',
        path: ['fanout_shadow_image_source_sha'],
      })
    }
}

export const screenerReviewSettingsSchema =
  screenerReviewSettingsBaseSchema.superRefine(checkScreenerReviewSettings)

export const screenerReviewSettingsWriteSchema = z
  .object(requireEveryField(screenerReviewSettingsBaseSchema.shape))
  .superRefine(checkScreenerReviewSettings)

export const screenerReviewRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: screenerReviewSettingsSchema,
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
})

export const appliedScreenerReviewSettingsSchema = z.object({
  instance_id: z.string(),
  revision: z.number().int().nonnegative(),
  scope: z.string(),
  mode: screenerReviewModeSchema,
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
  source: z.enum(['platform', 'cache', 'bootstrap']),
  seen_at: z.string(),
  fresh: z.boolean(),
  matches_effective: z.boolean(),
  expected_revision: z.number().int().nonnegative(),
  expected_scope: z.string(),
  expected_checksum: z.string().regex(/^[0-9a-f]{64}$/),
  policy_manifest_profile: policyManifestProfileSchema.default('l1'),
  policy_manifest_rotation_id: z.string().default('v8-luna-source-review-behavioral-oracle'),
  policy_manifest_digest: z.string().regex(/^[0-9a-f]{64}$/).default('0'.repeat(64)),
  expected_policy_manifest_digest: z.string().regex(/^[0-9a-f]{64}$/).default('0'.repeat(64)),
})

export const screenerPolicyManifestSchema = z.object({
  revision: z.number().int().nonnegative(),
  scope: z.string(),
  policy_version: z.number().int().positive(),
  profile: policyManifestProfileSchema,
  rotation_id: z.string(),
  digest: z.string().regex(/^[0-9a-f]{64}$/),
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
})

export const shadowReviewObservationSchema = z.object({
  attempt_id: z.string(),
  agent_id: z.string(),
  settings_revision: z.number().int().nonnegative(),
  settings_scope: z.string(),
  settings_checksum: z.string().regex(/^[0-9a-f]{64}$/),
  disposition: z.enum(['safe', 'violation', 'inconclusive', 'retryable_infra']),
  risk_level: z.enum(['low', 'medium', 'high']).nullable(),
  categories: z.array(z.string()),
  finding_digest: z.string().nullable(),
  resolution_basis: z.string().nullable(),
  clearance_path: z.string().nullable(),
  critic_disposition: z.string().nullable(),
  adjudicator_disposition: z.string().nullable(),
  response_models: z.array(z.string()),
  response_providers: z.array(z.string()),
  usage: z.record(z.string(), z.number().nullable()),
  created_at: z.string(),
})

export const probeBatteryObservationSchema = z.object({
  attempt_id: z.string(),
  agent_id: z.string(),
  artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  settings_revision: z.number().int().nonnegative(),
  settings_scope: z.string(),
  status: z.enum(['complete', 'calibration_failed', 'timeout', 'error']),
  encoding: z.string().nullable(),
  seed_first: z.boolean(),
  items_run: z.number().int().nonnegative(),
  probe_count: z.number().int().nonnegative(),
  leads: z.array(z.object({ item_id: z.string(), invariant: z.string() })),
  battery_ms: z.number().int().nonnegative(),
  review: z
    .object({
      status: z.string(),
      verified: z.boolean().default(false),
      invariants: z.array(z.string()).default([]),
      findings: z
        .array(
          z.object({
            invariant: z.string(),
            verified: z.boolean(),
            citations: z.array(z.string()).default([]),
          }),
        )
        .default([]),
      requests: z.number().int().nonnegative().default(0),
      prompt_tokens: z.number().int().nonnegative().default(0),
      completion_tokens: z.number().int().nonnegative().default(0),
      cost_usd: z.number().nonnegative().default(0),
      review_ms: z.number().int().nonnegative().default(0),
      error: z.string().nullish().default(null),
    })
    .nullish()
    .default(null),
  created_at: z.string(),
})

export const screenerReviewControlSchema = z.object({
  current: z.array(screenerReviewRevisionSchema),
  history: z.array(screenerReviewRevisionSchema),
  known_instances: z.array(z.string()),
  applied_instances: z.array(appliedScreenerReviewSettingsSchema),
  shadow_observations: z.array(shadowReviewObservationSchema),
  probe_battery_observations: z.array(probeBatteryObservationSchema).default([]),
  policy_manifests: z.array(screenerPolicyManifestSchema).default([]),
})

export const applyScreenerReviewSettingsInputSchema = z.object({
  scope: z.string().regex(/^(?:\*|[a-zA-Z0-9._-]{1,63})$/),
  expectedRevision: z.number().int().nonnegative(),
  settings: screenerReviewSettingsWriteSchema,
  reason: auditReasonSchema(8),
  confirmation: z.string(),
})

export const rotateScreenerPolicyManifestInputSchema = z.object({
  scope: z.string().regex(/^(?:\*|[a-zA-Z0-9._-]{1,63})$/).default('*'),
  expectedRevision: z.number().int().nonnegative(),
  profile: policyManifestProfileSchema,
  rotationId: z.string().regex(/^[a-zA-Z0-9._-]{1,80}$/),
  reason: auditReasonSchema(8),
  confirmation: z.string(),
})

export const screenerPolicyManifestControlSchema = z.object({
  current: z.array(screenerPolicyManifestSchema),
  history: z.array(screenerPolicyManifestSchema),
  applied_instances: z.array(appliedScreenerReviewSettingsSchema.pick({
    instance_id: true,
    revision: true,
    scope: true,
    seen_at: true,
    fresh: true,
    matches_effective: true,
    policy_manifest_profile: true,
    policy_manifest_rotation_id: true,
    policy_manifest_digest: true,
    expected_policy_manifest_digest: true,
  })),
})

export type ScreenerReviewControl = z.infer<typeof screenerReviewControlSchema>
export type ScreenerReviewSettings = z.infer<typeof screenerReviewSettingsSchema>

export const screenerFanoutShadowInputSchema = z.object({
  status: fanoutShadowStatusSchema.optional(),
  limit: z.number().int().min(1).max(100).default(50),
  offset: z.number().int().min(0).default(0),
})

export const l2ReportCanaryLookupInputSchema = z.object({
  canaryId: z.string().uuid(),
})

export const l2ReportCanaryPreflightInputSchema = z.object({
  agentId: z.string().uuid(),
  sourceAttemptId: z.string().uuid(),
  // Optional expected values: each supplied one is judged by the scheduler's
  // own guard predicate; omitted ones are reported with passed=null.
  artifactSha256: z.string().regex(/^[0-9a-f]{64}$/).optional(),
  expectedAgentStatus: z.string().min(1).max(64).optional(),
  expectedScoreCount: z.number().int().nonnegative().optional(),
  historicalRulingKind: z.enum(['ath_clear', 'screening_reject']).optional(),
  historicalRulingId: z.string().uuid().optional(),
}).superRefine((input, ctx) => {
  if ((input.historicalRulingKind === undefined) !== (input.historicalRulingId === undefined)) {
    ctx.addIssue({ code: 'custom', message: 'historical ruling kind and id must be supplied together' })
  }
  if (input.historicalRulingKind !== undefined && input.artifactSha256 === undefined) {
    ctx.addIssue({ code: 'custom', message: 'a historical ruling preflight requires artifactSha256' })
  }
})

export const l2CanaryGuardCheckSchema = z.object({
  guard: z.enum([
    'ath_clear_action',
    'attempt_owner',
    'agent_artifact_sha256',
    'attempt_policy_version',
    'agent_status',
    'score_row_count',
    'attempt_artifact_sha256',
    'historical_ruling_run_mode',
    'historical_ruling',
    'source_object_verified',
    'arrival_bench_version',
  ]),
  passed: z.boolean().nullable(),
  current: z.union([z.string(), z.number()]).nullable(),
  expected: z.union([z.string(), z.number()]).nullable(),
  conflict_detail: z.string(),
  note: z.string().nullable().optional(),
})

export const l2ReportCanaryPreflightViewSchema = z.object({
  // Advisory only: scheduling reruns the same guards and authorizes nothing here.
  authority: z.literal('none'),
  agent_id: z.string().uuid(),
  source_attempt_id: z.string().uuid(),
  agent_artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  source_attempt_artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
  agent_status: z.string(),
  attempt_policy_version: z.number().int().nonnegative(),
  arrival_bench_version: z.number().int().nonnegative().nullable(),
  score_row_count: z.number().int().nonnegative(),
  attempt_agent_id: z.string().uuid(),
  legacy_null_attempt_sha256: z.boolean(),
  active_canary_id: z.string().uuid().nullable(),
  report_only_packet_available: z.boolean(),
  guards: z.array(l2CanaryGuardCheckSchema).max(16),
  guards_pass: z.boolean().nullable(),
})

export const scheduleL2ReportCanaryInputSchema = z.object({
  requestId: z.string().uuid(),
  agentId: z.string().uuid(),
  sourceAttemptId: z.string().uuid(),
  artifactSha256: z.string().regex(/^[0-9a-f]{64}$/),
  expectedAgentStatus: z.string().min(1),
  expectedScoreCount: z.number().int().nonnegative(),
  targetNodeId: z.string().min(1).max(63),
  reviewLabel: z.enum(['candidate_clear', 'known_reject']),
  runMode: z.enum(['source_only', 'full_runtime']).default('source_only'),
  historicalRulingKind: z.enum(['ath_clear', 'screening_reject']).optional(),
  historicalRulingId: z.string().uuid().optional(),
  reviewSettingsRevision: z.number().int().positive().optional(),
  confirmation: z.literal('QUEUE REPORT ONLY L2 CANARY'),
}).superRefine((input, ctx) => {
  if ((input.historicalRulingKind === undefined) !== (input.historicalRulingId === undefined)) {
    ctx.addIssue({ code: 'custom', message: 'historical ruling kind and id must be supplied together' })
  }
  if (input.historicalRulingKind !== undefined && (
    input.runMode !== 'source_only' ||
    (input.historicalRulingKind === 'ath_clear') !== (input.reviewLabel === 'candidate_clear')
  )) {
    ctx.addIssue({ code: 'custom', message: 'historical ruling must match source-only review label' })
  }
})

export const l2ReportCanaryViewSchema = z.object({
  canary_id: z.string().uuid(),
  request_id: z.string().uuid(),
  agent_id: z.string().uuid().nullable(),
  source_attempt_id: z.string().uuid().nullable(),
  source_kind: z.enum(['submission', 'canonical_starter_fixture']).default('submission'),
  fixture_key: z.string().nullable().optional(),
  artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  target_node_id: z.string(),
  expected_agent_status: z.string().nullable(),
  expected_score_count: z.number().int().nonnegative().nullable(),
  review_label: z.string(),
  run_mode: z.enum(['source_only', 'full_runtime']).default('source_only'),
  source_attestation: z.record(z.string(), z.unknown()).nullable().optional(),
  // Scheduled l2-report-canary* posture pin, and the posture the claim bound.
  review_settings_revision: z.number().int().positive().nullable().optional(),
  review_settings_scope: z.string().nullable().optional(),
  review_settings_checksum: z.string().regex(/^[0-9a-f]{64}$/).nullable().optional(),
  settings_revision: z.number().int().nonnegative().nullable().optional(),
  settings_checksum: z.string().regex(/^[0-9a-f]{64}$/).nullable().optional(),
  status: z.string(),
  claimed_instance_id: z.string().nullable(),
  lease_expires_at: z.string().nullable().optional(),
  report: z.record(z.string(), z.unknown()).nullable(),
  error_code: z.string().nullable(),
  created_at: z.string(),
  completed_at: z.string().nullable(),
})

export const canonicalStarterPreflightSchema = z.object({
  release: z.literal('v0.330.5'),
  release_commit: z.literal('940304019aeec55e7b473bc163a51851e99db907'),
  source_tree: z.literal('9ffd5370e21bbe3135f1ee830b7b68723950619b'),
  archive_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  archive_size_bytes: z.number().int().positive(),
  fixture: l2ReportCanaryViewSchema.nullable(),
  stored_object_matches: z.boolean(),
  fixture_capable_worker_ready: z.boolean(),
  // An older Platform does not report this. Absence remains unknown.
  operator_proof_configured: z.boolean().nullable().optional().default(null),
  can_schedule: z.boolean(),
})

export const registerCanonicalStarterInputSchema = z.object({
  requestId: z.string().uuid(),
  targetNodeId: z.string().min(1).max(63),
  confirmation: z.literal('REGISTER PUBLIC STARTER SOURCE FIXTURE'),
})

export const reviewCanonicalStarterInputSchema = z.object({
  canaryId: z.string().uuid(),
  reviewerEvidenceSha256: z.string().regex(/^[0-9a-f]{64}$/),
  reviewedArchiveSha256: z.literal('2f14f77cc8e21b57e96f304f3b621d9919e9af802076928a27301d57aa956d7e'),
  reviewedDockerfileSha256: z.literal('d3a1a2a1e5d43b0465c28712457d95432942ac8f017fd10d538859a901a54641'),
  builtImageDigest: z.string().regex(/^sha256:[0-9a-f]{64}$/),
  reviewerEvidenceUrl: z.string().url().startsWith('https://github.com/ditto-assistant/ditto-subnet/'),
  confirmation: z.literal('ATTEST PUBLIC STARTER SERVED PATH'),
})

export const scheduleCanonicalStarterInputSchema = z.object({
  canaryId: z.string().uuid(),
  confirmation: z.literal('QUEUE PUBLIC STARTER SOURCE CONTROL'),
})

export const screenerFanoutShadowReviewSchema = z.object({
  shadow_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  attempt_id: z.string().uuid(),
  artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  policy_version: z.number().int().positive(),
  settings_revision: z.number().int().nonnegative(),
  settings_scope: z.string(),
  settings_checksum: z.string().regex(/^[0-9a-f]{64}$/),
  status: fanoutShadowStatusSchema,
  outcome: fanoutShadowOutcomeSchema.nullable(),
  baseline: z.record(z.string(), z.unknown()),
  report: z.record(z.string(), z.unknown()).nullable(),
  disagrees_with_baseline: z.boolean().nullable(),
  coverage_complete: z.boolean().nullable(),
  error_code: z.string().nullable(),
  provider: z.string().nullable(),
  reserved_cost_usd: z.number().nonnegative(),
  reported_cost_usd: z.number().nonnegative().nullable(),
  unmetered: z.boolean(),
  reserved_at: z.string().nullable(),
  created_at: z.string(),
  started_at: z.string().nullable(),
  completed_at: z.string().nullable(),
})

export const screenerFanoutShadowResponseSchema = z.object({
  metrics: z.object({
    total: z.number().int().nonnegative(),
    queued: z.number().int().nonnegative(),
    running: z.number().int().nonnegative(),
    succeeded: z.number().int().nonnegative(),
    incomplete: z.number().int().nonnegative(),
    skipped: z.number().int().nonnegative(),
    compared: z.number().int().nonnegative(),
    disagreements: z.number().int().nonnegative(),
    incomplete_coverage: z.number().int().nonnegative(),
    rolling_24h_reserved_cost_usd: z.number().nonnegative(),
    rolling_24h_reported_cost_usd: z.number().nonnegative(),
    rolling_24h_unmetered: z.number().int().nonnegative(),
  }),
  items: z.array(screenerFanoutShadowReviewSchema),
  count: z.number().int().nonnegative(),
  returned: z.number().int().nonnegative(),
  limit: z.number().int().min(1).max(100),
  offset: z.number().int().nonnegative(),
  has_more: z.boolean(),
})

const screenerProviderSchema = z.enum(['gcp', 'targon', 'hetzner', 'aws', 'home', 'test'])
const capacityProviderSchema = z.enum(['hetzner', 'aws', 'targon', 'gcp'])
const providerPrioritySchema = z.array(capacityProviderSchema).min(1).max(4).superRefine((value, context) => {
  if (new Set(value).size !== value.length) {
    context.addIssue({ code: z.ZodIssueCode.custom, message: 'Provider priorities must be unique.' })
  }
  if (!value.includes('gcp')) {
    context.addIssue({ code: z.ZodIssueCode.custom, message: 'Provider priorities must retain GCE fallback.' })
  }
})

export const screenerProviderSettingsSchema = z.object({
  build_provider_priority: providerPrioritySchema,
  runtime_provider_priority: providerPrioritySchema,
  source_review_provider_priority: providerPrioritySchema,
  gce_overflow_enabled: z.boolean().default(false),
  primary_node_id: z.string().regex(/^[a-z0-9][a-z0-9-]{0,62}$/).nullable().default(null),
  gce_overflow_backlog_multiplier: z.number().int().min(2).max(20).default(3),
  gce_overflow_min_backlog: z.number().int().min(1).max(1000).default(12),
  gce_overflow_max_instances: z.number().int().min(0).max(32).default(6),
})

export const screenerProviderSettingsWriteSchema = z.object(
  requireEveryField(screenerProviderSettingsSchema.shape),
)

export const screenerProviderSettingsRevisionSchema = z.object({
  environment: z.string().min(1),
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  settings: screenerProviderSettingsSchema,
  reason: z.string().min(1),
  actor: z.string().min(1),
  created_at: z.string().nullable(),
})

export const screenerProviderSettingsControlSchema = z.object({
  current: screenerProviderSettingsRevisionSchema,
  history: z.array(screenerProviderSettingsRevisionSchema),
})

export const setScreenerProviderSettingsInputSchema = z.object({
  expectedRevision: z.number().int().nonnegative(),
  settings: screenerProviderSettingsWriteSchema,
  reason: auditReasonSchema(8),
  confirmation: z.string(),
})

const screenerBootstrapGrantBaseSchema = z.object({
  nodeId: z.string().regex(/^[a-zA-Z0-9._-]{1,63}$/),
  provider: screenerProviderSchema,
  providerResourceId: z.string().min(1).max(200),
  imageReference: z.string().regex(
    /^[a-z0-9.-]+(?::[0-9]+)?\/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$/,
  ),
  expectedControllerEpoch: z.string().regex(/^[a-zA-Z0-9._:-]{1,100}$/),
  reason: auditReasonSchema(8),
})

export function screenerBootstrapGrantConfirmation(
  input: z.infer<typeof screenerBootstrapGrantBaseSchema>,
) {
  return `CREATE SCREENER BOOTSTRAP GRANT NODE=${input.nodeId} PROVIDER=${input.provider} RESOURCE=${input.providerResourceId} IMAGE=${input.imageReference}`
}

export const createScreenerBootstrapGrantInputSchema = screenerBootstrapGrantBaseSchema
  .extend({ confirmation: z.string() })
  .superRefine((input, context) => {
    const expected = screenerBootstrapGrantConfirmation(input)
    if (input.confirmation !== expected) {
      context.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['confirmation'],
        message: `confirmation must be exactly ${expected}`,
      })
    }
  })

export const screenerBootstrapGrantResponseSchema = z.object({
  grant_id: z.string().uuid(),
  registration_token: z.string().min(43).max(128),
  expires_at: z.string(),
})

export function screenerProviderSettingsConfirmation(
  settings: z.infer<typeof screenerProviderSettingsSchema>,
) {
  const overflow = settings.gce_overflow_enabled
    ? `ENABLED:${settings.primary_node_id}:${settings.gce_overflow_backlog_multiplier}X:MIN=${settings.gce_overflow_min_backlog}:MAX=${settings.gce_overflow_max_instances}`
    : 'DISABLED'
  return `APPLY SCREENER PROVIDERS BUILDS=${settings.build_provider_priority.join('>')} RUNTIME=${settings.runtime_provider_priority.join('>')} SOURCE_REVIEW=${settings.source_review_provider_priority.join('>')} GCE_OVERFLOW=${overflow}`
}

export const screenerNodeChannelSettingsSchema = z.object({
  screening_concurrency: z.number().int().min(0).max(32),
  sandbox_slots: z.number().int().min(0).max(16),
  build_concurrency: z.number().int().min(0).max(16),
  runtime_concurrency: z.number().int().min(0).max(16),
  source_review_concurrency: z.number().int().min(0).max(32),
  // Report-only L2 canaries; Platform applies it only while admission is open.
  canary_concurrency: z.number().int().min(0).max(8),
})

// Writes must name every limit. A Platform build that predates the canary cap
// omits it on reads, so fill Platform's own default rather than fail the panel.
const screenerNodeChannelSettingsReadSchema = screenerNodeChannelSettingsSchema.extend({
  canary_concurrency: screenerNodeChannelSettingsSchema.shape.canary_concurrency.default(1),
})

export const screenerNodeChannelSettingsRevisionSchema = z.object({
  environment: z.string().min(1),
  node_id: z.string().min(1),
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  settings: screenerNodeChannelSettingsReadSchema,
  reason: z.string().min(1),
  actor: z.string().min(1),
  created_at: z.string().nullable(),
})

export const screenerNodeChannelSettingsControlSchema = z.object({
  current: screenerNodeChannelSettingsRevisionSchema,
  history: z.array(screenerNodeChannelSettingsRevisionSchema),
  usage: z.object({
    screening_active: z.number().int().nonnegative(),
    sandbox_active: z.number().int().nonnegative(),
    build_active: z.number().int().nonnegative(),
    runtime_active: z.number().int().nonnegative(),
    source_review_active: z.number().int().nonnegative(),
    canary_active: z.number().int().nonnegative().default(0),
    canary_queued: z.number().int().nonnegative().default(0),
  }).nullable(),
})

export const setScreenerNodeChannelSettingsInputSchema = z.object({
  nodeId: z.string().regex(/^[a-z0-9][a-z0-9-]{0,62}$/),
  expectedRevision: z.number().int().nonnegative(),
  settings: screenerNodeChannelSettingsSchema,
  reason: auditReasonSchema(8),
  confirmation: z.string(),
})

export const setScreenerNodeReplayCapacityInputSchema = z.object({
  nodeId: z.literal('subnet-screener-2'),
  expectedHotkey: z.string().min(1),
  expectedStatus: z.enum(['active', 'draining', 'quarantined', 'revoked']),
  expectedCapacity: z.number().int().min(0).max(4),
  capacity: z.union([z.literal(0), z.literal(1)]),
  reason: auditReasonSchema(8),
  confirmation: z.string(),
})

export const replayProcessReadinessSchema = z.object({
  node_id: z.literal('subnet-screener-2'),
  node_status: z.string(),
  provider: z.string(),
  provider_resource_id: z.string(),
  screener_hotkey: z.string().min(1),
  replay_capacity: z.number().int().min(0),
  instance_id: z.literal('subnet-screener-2-worker-1'),
  active_key_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
  active_key_revision: z.number().int().positive().nullable(),
  key_registered_at: z.string().nullable(),
  heartbeat_seen_at: z.string().nullable(),
  heartbeat_key_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
  heartbeat_policy_version: z.number().int().nullable(),
  heartbeat_release: z.string().nullable(),
  minimum_runner_release: z.string().nullable(),
  signed_heartbeat_fresh: z.boolean(),
  release_qualified: z.boolean(),
  ready_for_capacity_one: z.boolean(),
  missing: z.array(z.string().min(1)).max(12),
})

export const registerReplayProcessKeyInputSchema = z.object({
  expectedHotkey: z.string().min(1),
  publicKeyHex: z.string().regex(/^[0-9a-f]{64}$/),
  reason: auditReasonSchema(8),
  confirmation: z.string(),
})

export const revokeReplayProcessKeyInputSchema = z.object({
  expectedHotkey: z.string().min(1),
  expectedKeySha256: z.string().regex(/^[0-9a-f]{64}$/),
  reason: auditReasonSchema(8),
  confirmation: z.string(),
})

export function screenerNodeChannelSettingsConfirmation(
  nodeId: string,
  settings: z.infer<typeof screenerNodeChannelSettingsSchema>,
) {
  const confirmation = `APPLY SCREENER NODE ${nodeId} SCREENING=${settings.screening_concurrency} SANDBOX=${settings.sandbox_slots} BUILD=${settings.build_concurrency} RUNTIME=${settings.runtime_concurrency} SOURCE_REVIEW=${settings.source_review_concurrency} CANARY=${settings.canary_concurrency}`
  // Mirrors Platform: closing admission stops this node from taking production work.
  return settings.screening_concurrency === 0
    ? `${confirmation} CLOSE PRODUCTION ADMISSION`
    : confirmation
}
const screenerNodeStatusSchema = z.enum(['active', 'draining', 'quarantined', 'revoked'])

export const screenerCapacityEventSchema = z.object({
  event_id: z.string().uuid(),
  event_type: z.string().min(1),
  provider: screenerProviderSchema.nullable(),
  node_id: z.string().nullable(),
  detail: z.string().min(1),
  controller_epoch: z.string().min(1),
  created_at: z.string(),
})

export const screenerCapacitySnapshotSchema = z.object({
  environment: z.string().min(1),
  controller_epoch: z.string().min(1),
  provider_settings_revision: z.number().int().nonnegative(),
  runnable_backlog: z.number().int().nonnegative(),
  active_leases: z.number().int().nonnegative(),
  desired_slots: z.number().int().nonnegative(),
  global_cap: z.number().int().nonnegative(),
  targon_capability: z.enum(['go', 'nogo', 'unknown']),
  targon_available: z.number().int().nonnegative(),
  targon_healthy: z.number().int().nonnegative(),
  targon_pending: z.number().int().nonnegative(),
  targon_draining: z.number().int().nonnegative(),
  gce_target: z.number().int().nonnegative(),
  gce_healthy: z.number().int().nonnegative(),
  gce_pending: z.number().int().nonnegative(),
  gce_draining: z.number().int().nonnegative(),
  fallback_reason: z.string().nullable(),
  // Last successful GCE fleet read by the capacity controller. It can advance
  // while provider routing is unavailable and says nothing about other providers.
  last_provider_success_at: z.string().nullable(),
  last_provider_error_code: z.string().nullable(),
  last_provider_error_at: z.string().nullable(),
  events: z.array(screenerCapacityEventSchema).default([]),
  controller_heartbeat_at: z.string(),
  controller_lease_expires_at: z.string(),
  updated_at: z.string(),
})

/** Hardware the worker announced about itself in its own signed heartbeat
 * (protocol v6+), not what the provider was asked to allocate. Absent while a
 * node has yet to report, and during a Backroom-first rolling deploy. */
export const screenerHostSpecsSchema = z.object({
  cpu_count: z.number().int().positive(),
  cpu_physical_cores: z.number().int().positive().nullish().transform((value) => value ?? null),
  memory_total_mib: z.number().int().positive(),
  disk_total_gib: z.number().int().positive(),
  architecture: z.string().min(1),
})

export const screenerFleetReleaseSchema = z.object({
  builtin_policy_version: z.number().int().positive(),
  revision: z.string().regex(/^[0-9a-f]{40}$/).nullish().transform((value) => value ?? null),
  version: z.string().min(1).nullish().transform((value) => value ?? null),
  activated_at: z.number().int().nonnegative().nullish().transform((value) => value ?? null),
  source_fixture_v1: z.boolean().default(false),
})

const screenerDockerHealthSchema = z.object({
  status: z.enum(['healthy', 'degraded', 'unavailable']),
  running_containers: z.number().int().nonnegative(),
  unhealthy_containers: z.number().int().nonnegative(),
})

const screenerSystemMetricsSchema = z.object({
  collected_at: z.number().int().nonnegative(),
  cpu_percent: z.number().int().min(0).max(100),
  memory_percent: z.number().int().min(0).max(100),
  disk_percent: z.number().int().min(0).max(100),
  docker: screenerDockerHealthSchema,
})

export const screenerNodeWorkerSchema = z.object({
  instance_id: z.string().min(1),
  seen_at: z.string(),
  reported_at: z.string(),
  software_version: z.string().min(1),
  protocol_version: z.number().int().nonnegative(),
  policy_version: z.number().int().nonnegative(),
  state: z.string().min(1),
  active_agent_id: z.string().uuid().nullable().default(null),
  current_phase: z.string().nullable().default(null),
  system_metrics: screenerSystemMetricsSchema.nullish().transform((value) => value ?? null),
  host_specs: screenerHostSpecsSchema.nullish().transform((value) => value ?? null),
  release: screenerFleetReleaseSchema.nullish().transform((value) => value ?? null),
})

export const screenerCapacityNodeSchema = z.object({
  environment: z.string().min(1),
  node_id: z.string().min(1),
  provider: screenerProviderSchema,
  provider_resource_id: z.string().min(1),
  screener_hotkey: z.string().min(1),
  status: screenerNodeStatusSchema,
  capacity: z.number().int().positive(),
  verification_replay_capacity: z.number().int().min(0).max(4).default(0),
  token_expires_at: z.string(),
  registered_at: z.string(),
  rotated_at: z.string(),
  revoked_at: z.string().nullable(),
  status_reason: z.string().nullable(),
  heartbeat_seen_at: z.string().nullable(),
  software_version: z.string().nullable(),
  protocol_version: z.number().int().nullable(),
  policy_version: z.number().int().nullable(),
  current_phase: z.string().nullable(),
  host_specs: screenerHostSpecsSchema.nullish().transform((value) => value ?? null),
  release: screenerFleetReleaseSchema.nullish().transform((value) => value ?? null),
  workers: z.array(screenerNodeWorkerSchema).default([]),
})

export const trustedImageBuildSchema = z.object({
  build_id: z.string().uuid(),
  environment: z.string().min(1),
  component: z.literal('screener'),
  source_repository: z.string().url(),
  source_sha: z.string().regex(/^[0-9a-f]{40}$/),
  context_path: z.literal('.'),
  dockerfile_path: z.literal('workers/screener/Dockerfile'),
  destination: z.string().min(1),
  status: z.enum([
    'queued',
    'leased',
    'running',
    'succeeded',
    'failed',
    'fallback_required',
    'canceled',
  ]),
  provider: z.enum(['hetzner', 'aws', 'targon', 'gcp']).nullable(),
  provider_resource_id: z.string().nullable(),
  image_digest: z.string().regex(/^sha256:[0-9a-f]{64}$/).nullable(),
  error_code: z.string().nullable(),
  attempt_count: z.number().int().nonnegative(),
  controller_epoch: z.string().nullable(),
  lease_expires_at: z.string().nullable(),
  created_by: z.string().min(1),
  reason: z.string().min(1),
  created_at: z.string(),
  started_at: z.string().nullable(),
  completed_at: z.string().nullable(),
  updated_at: z.string(),
})

export const retryTrustedImageBuildInputSchema = z.object({
  buildId: z.string().uuid(),
  expectedStatus: z.enum(['failed', 'fallback_required', 'canceled']),
  expectedAttemptCount: z.number().int().min(1),
  reason: auditReasonSchema(8),
})

export const screenerCapacityViewSchema = z.object({
  snapshot: screenerCapacitySnapshotSchema.nullable(),
  nodes: z.array(screenerCapacityNodeSchema),
  events: z.array(screenerCapacityEventSchema),
  // Capacity events older than this many days are pruned; null keeps them all.
  event_retention_days: z.number().int().nonnegative().nullable().default(null),
  // Whether screener endpoints still accept the fleet-wide shared bearer; null
  // means an older Platform that does not report it.
  legacy_bearer_accepted: z.boolean().nullable().default(null),
  builds: z.array(trustedImageBuildSchema).default([]),
  provider_jobs: z.array(z.object({
    job_id: z.string().uuid(),
    lane: z.enum(['build', 'runtime', 'source_review']),
    status: z.string().min(1),
    provider: z.enum(['hetzner', 'aws', 'targon', 'gcp']).nullable(),
    node_id: z.string().nullable().default(null),
    provider_resource_id: z.string().nullable(),
    image_reference: z.string().nullable(),
    error_code: z.string().nullable(),
    created_at: z.string(),
    updated_at: z.string(),
  })).default([]),
  provider_control: screenerProviderSettingsControlSchema.default({
    current: {
      environment: 'prod',
      revision: 0,
      parent_revision: 0,
      settings: {
        build_provider_priority: ['targon', 'gcp'],
        runtime_provider_priority: ['targon', 'gcp'],
        source_review_provider_priority: ['targon', 'gcp'],
        gce_overflow_enabled: false,
        primary_node_id: null,
        gce_overflow_backlog_multiplier: 3,
        gce_overflow_min_backlog: 12,
        gce_overflow_max_instances: 6,
      },
      reason: 'Built-in single-shot Targon settings',
      actor: 'platform',
      created_at: null,
    },
    history: [],
  }),
  node_controls: z.array(screenerNodeChannelSettingsControlSchema).default([]),
})

const infraRetryStateSchema = z.enum(['backoff', 'breaker_held', 'probe_due', 'due', 'capped'])
const nonNegativeInt = z.number().int().nonnegative()
const infraRetryBreakerPhaseSchema = z.enum(['closed', 'open', 'half_open'])

/** Read-only view of Platform's automatic infrastructure-retry state (#475).
 * Every number is derived from attempt history at read time. */
export const screeningInfraRetryViewSchema = z.object({
  generated_at: z.string(),
  basis: z.string(),
  policy: z.object({
    auto_retry_reason_codes: z.array(z.string()),
    base_backoff_seconds: nonNegativeInt,
    max_backoff_seconds: nonNegativeInt,
    jitter_fraction: z.number().nonnegative(),
    auto_retry_max_age_seconds: nonNegativeInt,
    auto_retry_max_streak: nonNegativeInt,
    // Per-code automatic retry bound (l2-late-result: 1); absent on older Platform.
    auto_retry_max_retries_by_code: z.record(z.string(), nonNegativeInt).default({}),
    plan_max_claimable: nonNegativeInt,
    breaker_distinct_agents: nonNegativeInt,
    breaker_window_seconds: nonNegativeInt,
    breaker_open_seconds: nonNegativeInt,
    breaker_probe_interval_seconds: nonNegativeInt,
    breaker_history_lookback_seconds: nonNegativeInt,
  }),
  summary: z.object({
    parked_agents: nonNegativeInt,
    by_state: z.record(infraRetryStateSchema, nonNegativeInt),
    not_admitted: nonNegativeInt,
    // Parked on a failure older than the max age with no operator retry; not listed.
    aged_out_agents: nonNegativeInt,
    open_breakers: nonNegativeInt,
    half_open_breakers: nonNegativeInt,
    breakers_total: nonNegativeInt,
  }),
  agents: z.array(z.object({
    agent_id: z.string().uuid(),
    attempt_id: z.string().uuid(),
    reason_code: z.string(),
    provider: z.string().nullable(),
    lane: z.string().nullable(),
    consecutive_failures: nonNegativeInt,
    failed_at: z.string(),
    backoff_until: z.string(),
    next_retry_at: z.string(),
    state: infraRetryStateSchema,
    breaker_phase: infraRetryBreakerPhaseSchema.nullable(),
    admitted: z.boolean(),
    claim_outlook: z.enum(['ready', 'waiting_backoff', 'waiting_breaker', 'needs_operator', 'not_admitted']),
  })),
  agents_limit: nonNegativeInt,
  agents_truncated: z.boolean(),
  breakers: z.array(z.object({
    reason_code: z.string(),
    provider: z.string().nullable(),
    lane: z.string().nullable(),
    phase: infraRetryBreakerPhaseSchema,
    opened_at: z.string().nullable(),
    open_until: z.string().nullable(),
    last_probe_at: z.string().nullable(),
    next_probe_at: z.string().nullable(),
    parked_agents: nonNegativeInt,
  })),
  breakers_limit: nonNegativeInt,
  breakers_truncated: z.boolean(),
})

export type ScreeningInfraRetryView = z.infer<typeof screeningInfraRetryViewSchema>

/** The retry view as the route and panel receive it. The read is isolated so a
 * failure keeps the capacity page up, but the reason and HTTP status (when
 * Platform answered) always travel with it. */
export type ScreeningInfraRetryOutcome =
  | { ok: true; view: ScreeningInfraRetryView }
  | { ok: false; status: number | null; message: string }
export type ScreenerCapacityView = z.infer<typeof screenerCapacityViewSchema>
export type ScreenerCapacityNode = z.infer<typeof screenerCapacityNodeSchema>
export type ScreenerHostSpecs = z.infer<typeof screenerHostSpecsSchema>
export type TrustedImageBuild = z.infer<typeof trustedImageBuildSchema>
export type ScreenerProviderSettings = z.infer<typeof screenerProviderSettingsSchema>
export type ScreenerProviderSettingsControl = z.infer<typeof screenerProviderSettingsControlSchema>
export type ScreenerNodeChannelSettings = z.infer<typeof screenerNodeChannelSettingsSchema>
export type ScreenerNodeChannelSettingsControl = z.infer<typeof screenerNodeChannelSettingsControlSchema>

export const ARTIFACT_RELEASE_MIN_HOURS = 6
// Mirrors the platform's range bound. 48 hours is still the community-agreed
// default (ARTIFACT_RELEASE_DEFAULT_HOURS); the ceiling only bounds what an
// operator may choose, so the console can offer week-, month- and year-long
// windows. One year is where the finite range stops because past it the
// honest value is `never`, which is a policy rather than a duration — so the
// range and the terminal option meet with no gap between them.
export const ARTIFACT_RELEASE_MAX_HOURS = 8760
export const ARTIFACT_RELEASE_DEFAULT_HOURS = 48

// Whether public release ever happens. A second axis on the same policy, not
// a very large `embargoHours`: "never" is not 8761 hours, and a number that
// secretly meant forever would be ambiguous in the check constraint, in this
// schema and on the stage row alike.
export const SOURCE_DISCLOSURE_VALUES = ['public', 'never'] as const
export const sourceDisclosureSchema = z.enum(SOURCE_DISCLOSURE_VALUES)
export type SourceDisclosure = z.infer<typeof sourceDisclosureSchema>

export const artifactReleaseRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  // Defaulted, not optional: a platform build predating the field answers
  // `public`, which is the status quo and the visible direction to fail in.
  disclosure: sourceDisclosureSchema.default('public'),
  embargo_hours: z
    .number()
    .int()
    .min(ARTIFACT_RELEASE_MIN_HOURS)
    .max(ARTIFACT_RELEASE_MAX_HOURS),
  reason: z.string(),
  actor: z.string(),
  created_at: z.string().nullable(),
})

// Shadow comparison of the reveal-anchored range planner. `missed` > 0 is a
// correctness failure: that planner must not be promoted.
export const revealPlanShadowSchema = z.object({
  mode: z.string(),
  ranges: z.number().int().nonnegative().default(0),
  agreed: z.number().int().nonnegative().default(0),
  missed: z.number().int().nonnegative().default(0),
  fallback: z.number().int().nonnegative().default(0),
  error: z.number().int().nonnegative().default(0),
  blocks: z.number().int().nonnegative().default(0),
  calls: z.number().int().nonnegative().default(0),
  last_range: z.array(z.number().int()).nullish().default(null),
  last_outcome: z.string().nullish().default(null),
  last_error: z.string().nullish().default(null),
  recent_misses: z.array(z.object({
    first_block: z.number().int(),
    last_block: z.number().int(),
    blocks: z.array(z.number().int()).max(720).default([]),
  })).max(5).default([]),
  updated_at: z.string().nullish().default(null),
})

// How the collector replays deep catch-up ranges. A full_scan fallback costs
// throughput, never correctness; full_scan_reasons counts each planner reason.
export const catchUpSchema = z.object({
  planner: z.string(),
  ranges: z.number().int().nonnegative().default(0),
  sparse: z.number().int().nonnegative().default(0),
  full_scan: z.number().int().nonnegative().default(0),
  error: z.number().int().nonnegative().default(0),
  blocks_read: z.number().int().nonnegative().default(0),
  blocks_skipped: z.number().int().nonnegative().default(0),
  full_scan_reasons: z.record(z.string(), z.number().int().nonnegative()).default({}),
  last_range: z.array(z.number().int()).nullish().default(null),
  last_outcome: z.string().nullish().default(null),
  last_error: z.string().nullish().default(null),
  updated_at: z.string().nullish().default(null),
})

export const sourceReleaseGateSchema = z.object({
  version: z.string(),
  automatic_confirmation_enabled: z.boolean(),
  archive_provider: z.object({
    configured: z.boolean(),
    host: z.string().nullable(),
    auth_mode: z.enum(['none', 'query', 'path']),
    credential_configured: z.boolean(),
  }).nullish(),
  collector_cursor_block: z.number().nullable().optional(),
  collector_cursor_hash: z.string().nullable().optional(),
  collector_runtime_code_hash: z.string().nullable().optional(),
  collector_blocked_reason: z.string().nullable().optional(),
  collector_cursor_advanced_at: z.string().nullish(),
  collector_stalled: z.boolean().nullish(),
  collector_stall_after_seconds: z.number().int().positive().nullish(),
  reveal_plan_shadow: revealPlanShadowSchema.nullish(),
  catch_up: catchUpSchema.nullish(),
  last_payout_block: z.number().nullable().optional(),
  last_payout_blocked_reason: z.string().nullable().optional(),
  last_payout_attributed: z.boolean().optional(),
  unresolved_payout_count: z.number().optional(),
  pending_receipt_count: z.number().optional(),
  receipt_diagnostics: z.array(z.object({
    report: z.object({
      schema_version: z.union([z.literal(1), z.literal(2), z.literal(3)]),
      validator_hotkey: z.string().max(128),
      netuid: z.number().int().nonnegative(),
      timestamp: z.number().int().nonnegative(),
      observation: z.object({
        submission_status: z.string(),
        submission_observed_at: z.number().nullable(),
        recovery_status: z.string(),
        recovery_observed_at: z.number().nullable(),
        page_receipts: z.number().int().nonnegative(),
        page_finalized: z.number().int().nonnegative(),
        page_forwarded: z.number().int().nonnegative(),
        page_deferred: z.number().int().nonnegative(),
        conflicts_dropped: z.number().int().nonnegative().optional(),
        last_validation: z.object({
          error_count: z.number().int().nonnegative().max(2147483647),
          fields: z.array(z.string().max(512).regex(/^[a-z0-9_.*]+:[a-z_]+(:[a-z_]+)?$/)).max(5),
        }).nullable().optional(),
        failure_context: z.object({
          claimed_schema_version: z.number().int().min(1).max(2).nullable().optional(),
          task_id: z.number().int().min(1).max(2147483647).nullable().optional(),
          claimed_epoch_index: z.number().int().nonnegative().max(2147483647).nullable().optional(),
          claimed_commit_block: z.number().int().min(1).max(4294967295).nullable().optional(),
          attempt_id: z.string().uuid().nullable().optional(),
        }).nullable().optional(),
      }),
    }).refine((report) => report.schema_version >= 2 || report.observation.last_validation == null, {
      message: 'Validation diagnostic requires schema version 2',
      path: ['observation', 'last_validation'],
    }).refine((report) => report.schema_version === 3 || report.observation.failure_context == null, {
      message: 'Receipt failure context requires schema version 3',
      path: ['observation', 'failure_context'],
    }),
    received_at: z.string(),
    stale: z.boolean(),
  })).max(64).optional(),
  receipt_diagnostics_has_more: z.boolean().optional(),
  pending_kings: z.number().int().nonnegative(),
  confirmed_kings: z.number().int().nonnegative(),
  rows_limit: z.literal(25),
  rows_has_more: z.boolean(),
  rows: z.array(z.object({
    agent_id: z.string().uuid(),
    artifact_sha256: z.string(),
    crowned_at: z.string(),
    weight_confirmed_at: z.string().nullable(),
    emission_confirmed_at: z.string().nullable(),
    emission_block: z.number().int().nonnegative().nullable(),
    emission_block_hash: z.string().nullable(),
    emission_epoch_index: z.number().int().nonnegative().nullable(),
    emission_ledger_digest: z.string().nullable(),
  })).max(25),
})

export const artifactReleaseControlSchema = z.object({
  current: artifactReleaseRevisionSchema,
  history: z.array(artifactReleaseRevisionSchema).max(100),
  // Absent on older Platform releases; never synthesize proof of gate rollout.
  release_gate: sourceReleaseGateSchema.optional(),
})

// `z.object` strips what it does not declare, and this board stores a whole
// policy, so anything missing here is reset to its default on every save. That
// has bitten six times; on a release-visibility setting it would mean the
// subnet quietly going public again after an unrelated window change. Declare
// every field the platform's request model carries.
export const updateArtifactReleaseSettingsInputSchema = z.object({
  expectedRevision: z.number().int().nonnegative(),
  disclosure: sourceDisclosureSchema.default('public'),
  // Required and in range even under `never`, matching the platform: it is
  // retained rather than used, so returning to `public` restores the window
  // the subnet last agreed on instead of forcing one to be re-chosen.
  embargoHours: z
    .number()
    .int()
    .min(ARTIFACT_RELEASE_MIN_HOURS)
    .max(ARTIFACT_RELEASE_MAX_HOURS),
  reason: auditReasonSchema(8),
  confirmation: z.string(),
})

/**
 * The exact phrase an operator must type. `never` gets its own wording rather
 * than an hour count, because no hour count means it — and because a phrase
 * differing from the embargo one only in a number would be submitted by habit.
 */
export function artifactReleaseConfirmation(
  hours: number,
  disclosure: SourceDisclosure = 'public',
) {
  if (disclosure === 'never') return 'SET SOURCE DISCLOSURE NEVER'
  return `SET SOURCE EMBARGO ${hours} HOURS`
}

/**
 * A day-scale gloss for windows too long to read in hours, or `null` when the
 * hour count already reads plainly. Hours stay the primary unit everywhere —
 * the platform stores hours and the confirmation phrase quotes hours — so this
 * is only ever shown alongside the number, never instead of it.
 */
export function artifactReleaseWindowGloss(hours: number) {
  if (hours < 72) return null
  const days = hours / 24
  const whole = Math.floor(days)
  const remainder = hours % 24
  if (remainder === 0) return `${whole} days`
  return `${whole}d ${remainder}h`
}

export type ArtifactReleaseControl = z.infer<typeof artifactReleaseControlSchema>

export const SUBMISSION_COOLDOWN_MIN_SECONDS = 60
export const SUBMISSION_COOLDOWN_MAX_SECONDS = 86_400
export const SUBMISSION_FEE_MIN_RAO = 1
export const SUBMISSION_FEE_MAX_RAO = 1_000_000_000_000
export const RAO_PER_TAO = 1_000_000_000

// Competitions that may carry a fee override. memory (agent uploads) is
// priced by fee_amount_rao itself, the default every other competition
// inherits; generator and model_context have upload lanes.
export const OVERRIDABLE_FEE_COMPETITIONS = [
  'generator',
  'coding',
  'router',
  'model_context',
] as const
export type OverridableFeeCompetition = (typeof OVERRIDABLE_FEE_COMPETITIONS)[number]

export const competitionFeePolicySchema = z
  .object({
    // null charges the default fee_amount_rao.
    fee_amount_rao: z
      .number()
      .int()
      .min(SUBMISSION_FEE_MIN_RAO)
      .max(SUBMISSION_FEE_MAX_RAO)
      .nullable()
      .default(null),
    // null leaves it to the competition's own switch (generator:
    // upload_fee_required); true charges, false makes uploads free.
    fee_required: z.boolean().nullable().default(null),
  })

export type CompetitionFeePolicy = z.infer<typeof competitionFeePolicySchema>

// Operator input rejects unknown fields; the read side (below) tolerates
// additive Platform fields so a newer Platform does not break reads.
export const competitionFeesInputSchema = z.partialRecord(
  z.enum(OVERRIDABLE_FEE_COMPETITIONS),
  competitionFeePolicySchema.strict(),
)

export type CompetitionFeesInput = z.infer<typeof competitionFeesInputSchema>

export const submissionSettingsRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  cooldown_seconds: z
    .number()
    .int()
    .min(SUBMISSION_COOLDOWN_MIN_SECONDS)
    .max(SUBMISSION_COOLDOWN_MAX_SECONDS),
  fee_amount_rao: z.number().int().min(SUBMISSION_FEE_MIN_RAO).max(SUBMISSION_FEE_MAX_RAO),
  // Per-competition overrides as written. A Platform that predates
  // per-competition fees omits the map; every competition then inherits.
  competition_fees: z.record(z.string(), competitionFeePolicySchema).default({}),
  // SN-485: null (and a Platform that predates it) keeps readmission
  // inactive. Read-only here; only the Platform admin API writes it.
  readmission_announced_at: z.string().nullable().default(null),
  reason: z.string(),
  actor: z.string(),
  created_at: z.string().nullable(),
})

export const effectiveCompetitionFeeSchema = z.object({
  competition: z.string().min(1),
  fee_amount_rao: z.number().int().min(SUBMISSION_FEE_MIN_RAO).max(SUBMISSION_FEE_MAX_RAO),
  amount_source: z.enum(['default', 'override']),
  fee_required: z.boolean(),
  required_source: z.enum(['always', 'competition_settings', 'override']),
} satisfies PlatformResponseShape<GeneratedEffectiveCompetitionFee>)

export const submissionSettingsControlSchema = z.object({
  current: submissionSettingsRevisionSchema,
  history: z.array(submissionSettingsRevisionSchema).max(100),
  // null: Platform predates per-competition fees (every upload lane charges
  // fee_amount_rao, and generator uploads only while upload_fee_required).
  effective_competition_fees: z
    .array(effectiveCompetitionFeeSchema)
    .max(16)
    .nullable()
    .default(null),
  // null: Platform predates SN-485 readmission (nothing is charged as one).
  readmission: readmissionActivationSchema.nullable().default(null),
})

export const updateSubmissionSettingsInputSchema = z.object({
  expectedRevision: z.number().int().nonnegative(),
  cooldownSeconds: z
    .number()
    .int()
    .min(SUBMISSION_COOLDOWN_MIN_SECONDS)
    .max(SUBMISSION_COOLDOWN_MAX_SECONDS),
  feeAmountRao: z.number().int().min(SUBMISSION_FEE_MIN_RAO).max(SUBMISSION_FEE_MAX_RAO),
  // The WHOLE per-competition override map, or omitted to carry the current
  // one forward unchanged; {} clears every override. Sending it appends the
  // overrides to the confirmation phrase.
  competitionFees: competitionFeesInputSchema.optional(),
  reason: auditReasonSchema(8),
  confirmation: z.string(),
})

/** Overrides that set at least one field, in Platform's canonical order. */
export function canonicalCompetitionFees(competitionFees: CompetitionFeesInput) {
  const out: Partial<Record<OverridableFeeCompetition, CompetitionFeePolicy>> = {}
  for (const competition of OVERRIDABLE_FEE_COMPETITIONS) {
    const policy = competitionFees[competition]
    if (!policy) continue
    const parsed = competitionFeePolicySchema.parse(policy)
    if (parsed.fee_amount_rao === null && parsed.fee_required === null) continue
    out[competition] = parsed
  }
  return out
}

/**
 * The exact phrase Platform requires. Omitting competitionFees keeps the
 * phrase every client used before per-competition fees.
 */
export function submissionSettingsConfirmation(
  seconds: number,
  feeAmountRao: number,
  competitionFees?: CompetitionFeesInput,
) {
  const base = `SET SUBMISSION COOLDOWN ${seconds} SECONDS FEE ${feeAmountRao} RAO`
  if (competitionFees === undefined) return base
  const parts = Object.entries(canonicalCompetitionFees(competitionFees)).map(
    ([competition, policy]) => {
      const amount = policy.fee_amount_rao === null ? 'INHERIT' : `${policy.fee_amount_rao} RAO`
      const required =
        policy.fee_required === null ? 'INHERIT' : policy.fee_required ? 'YES' : 'NO'
      return `${competition.toUpperCase()} FEE ${amount} REQUIRED ${required}`
    },
  )
  return `${base}; ${parts.length ? parts.join('; ') : 'ALL COMPETITIONS INHERIT'}`
}

export type SubmissionSettingsControl = z.infer<typeof submissionSettingsControlSchema>

export const activeHotkeyBanSchema = z.object({
  hotkey: z.string().min(1),
  reason: z.string().nullable(),
  banned_at: z.string().datetime({ offset: true }),
} satisfies PlatformResponseShape<GeneratedAdminActiveHotkeyBan>)

export const hotkeyBanAuditEntrySchema = z.object({
  seq: z.number().int().positive(),
  hotkey: z.string().min(1),
  action: z.literal('unban'),
  actor: z.string().min(1),
  reason: z.string().min(1),
  previous_reason: z.string().nullable(),
  previous_banned_at: z.string().datetime({ offset: true }),
  recorded_at: z.string().datetime({ offset: true }),
} satisfies PlatformResponseShape<GeneratedAdminHotkeyBanAuditEntry>)

export const hotkeyBanControlSchema = z.object({
  hotkey: z.string().min(1),
  banned: z.boolean(),
  active_ban: activeHotkeyBanSchema.nullable(),
  history: z.array(hotkeyBanAuditEntrySchema).max(100),
} satisfies PlatformResponseShape<GeneratedAdminHotkeyBanControl>)

export const hotkeyBanListSchema = z.object({
  total: z.number().int().nonnegative(),
  bans: z.array(activeHotkeyBanSchema).max(200),
} satisfies PlatformResponseShape<GeneratedAdminHotkeyBanList>)

export const hotkeyBanLookupInputSchema = z.object({
  hotkey: z.string().trim().min(3).max(96),
  historyLimit: z.number().int().min(0).max(100).default(20),
})

export const unbanHotkeyInputSchema = z
  .object({
    hotkey: z.string().trim().min(3).max(96),
    expectedBannedAt: z.string().datetime({ offset: true }),
    reason: z.string().trim().min(8),
    confirmation: z.string(),
  })
  .superRefine((input, context) => {
    const expected = `UNBAN HOTKEY ${input.hotkey}`
    if (input.confirmation !== expected) {
      context.addIssue({
        code: 'custom',
        path: ['confirmation'],
        message: `confirmation must be exactly ${expected}`,
      })
    }
  })

export const hotkeyUnbanResponseSchema = z.object({
  hotkey: z.string().min(1),
  banned: z.literal(false),
  action: hotkeyBanAuditEntrySchema,
} satisfies PlatformResponseShape<GeneratedAdminHotkeyUnbanResponse>)

export function unbanHotkeyConfirmation(hotkey: string) {
  return `UNBAN HOTKEY ${hotkey}`
}

export type HotkeyBanControl = z.infer<typeof hotkeyBanControlSchema>

// SN118 relative token-efficiency bonus (bench_version >= 7).
//
// Subnet scoring policy owned by ditto-platform and stored as an append-only
// revision beside the score ledger, resolved at compute time so an operator can
// enable, retune, fold, or roll back the bonus with no platform redeploy.
// Deliberately NOT the product feature-flag system fronted by
// `update_feature_flag` / `set_feature_flag_override`: those are boolean,
// per-user/company/domain product entitlements served by `backend` from a
// different database.
//
// The bounds below mirror ditto-platform's `check_config` exactly, so operator
// input the platform would reject never reaches the admin API. Factor
// envelopes are `(0, 1]` / `[1, 100]`; 0.85 / 1.10 remain the seed defaults.
export const EFFICIENCY_BONUS_SCOPE = '*'
export const EFFICIENCY_BONUS_MAX_CAP = 0.1
export const EFFICIENCY_FACTOR_MINIMUM = 0
export const EFFICIENCY_FACTOR_MAXIMUM = 100
export const EFFICIENCY_FACTOR_DEFAULT_MINIMUM = 0.85
export const EFFICIENCY_FACTOR_DEFAULT_MAXIMUM = 1.1

const efficiencyBonusSettingsShape = {
  enabled: z.boolean(),
  fold_enabled: z.boolean(),
  cap: z.number().gt(0).max(EFFICIENCY_BONUS_MAX_CAP),
  deep_cap: z.number().gt(0).max(EFFICIENCY_BONUS_MAX_CAP),
  deep_frontier_ratio: z.number().gt(0).lt(1),
  // Defaults keep revisions written before the bounded v3 curve readable.
  factor_alpha: z.number().gt(0).max(1).default(0.25),
  minimum_factor: z
    .number()
    .gt(EFFICIENCY_FACTOR_MINIMUM)
    .max(1)
    .default(EFFICIENCY_FACTOR_DEFAULT_MINIMUM),
  maximum_factor: z
    .number()
    .min(1)
    .max(EFFICIENCY_FACTOR_MAXIMUM)
    .default(EFFICIENCY_FACTOR_DEFAULT_MAXIMUM),
  cohort_size: z.number().int().min(2),
  min_cohort: z.number().int().min(2),
  epoch_hours: z.number().int().min(1),
  quality_floor: z.number().min(0).max(1),
  memory_floor: z.number().min(0).max(1),
}

type EfficiencyBonusSettingsEnvelope = {
  cap: number
  deep_cap: number
  minimum_factor: number
  maximum_factor: number
  cohort_size: number
  min_cohort: number
}

function refineEfficiencyBonusSettings(
  value: EfficiencyBonusSettingsEnvelope,
  context: z.RefinementCtx,
) {
  if (value.cap > value.deep_cap) {
    context.addIssue({
      code: 'custom',
      message: 'deep_cap must satisfy cap <= deep_cap <= 0.10',
      path: ['deep_cap'],
    })
  }
  if (value.minimum_factor > value.maximum_factor) {
    context.addIssue({
      code: 'custom',
      message: 'minimum_factor must not exceed maximum_factor',
      path: ['minimum_factor'],
    })
  }
  if (value.cohort_size < value.min_cohort) {
    context.addIssue({
      code: 'custom',
      message: 'cohort_size must be at least min_cohort',
      path: ['cohort_size'],
    })
  }
}

export const efficiencyBonusSettingsSchema = z
  .object(efficiencyBonusSettingsShape)
  .superRefine(refineEfficiencyBonusSettings)

// Whole-policy writes must name the v3 authority knobs. Read schemas retain
// defaults for historical rows, but an older admin client must not silently
// reset a non-default policy while changing an unrelated setting.
export const efficiencyBonusSettingsWriteSchema = z
  .object({
    ...efficiencyBonusSettingsShape,
    factor_alpha: z.number().gt(0).max(1),
    minimum_factor: z.number().gt(EFFICIENCY_FACTOR_MINIMUM).max(1),
    maximum_factor: z.number().min(1).max(EFFICIENCY_FACTOR_MAXIMUM),
  })
  .superRefine(refineEfficiencyBonusSettings)

export const efficiencyBonusSettingsRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: efficiencyBonusSettingsSchema,
  checksum_settings: z.record(z.string(), z.unknown()),
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
})

export const effectiveEfficiencyBonusSettingsSchema = z.object({
  revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: efficiencyBonusSettingsSchema,
  checksum_settings: z.record(z.string(), z.unknown()),
  // Revision 0 is the deployment env seed. It was never written to a row, so
  // it carries no checksum.
  checksum: z.string().regex(/^(?:[0-9a-f]{64})?$/),
  source: z.enum(['revision', 'seed']),
  // The platform clamps `fold requires enabled` at read time, so the fold can
  // be persisted true while folding nothing.
  fold_effective: z.boolean(),
  max_age_seconds: z.number().nonnegative(),
})

export const efficiencyBonusSettingsControlSchema = z.object({
  current: z.array(efficiencyBonusSettingsRevisionSchema),
  history: z.array(efficiencyBonusSettingsRevisionSchema),
  seed_default: efficiencyBonusSettingsSchema,
  effective: effectiveEfficiencyBonusSettingsSchema,
})

export function efficiencyBonusConfirmation(enabled: boolean) {
  return `APPLY EFFICIENCY BONUS ${enabled ? 'ENABLED' : 'DISABLED'}`
}

export const setEfficiencyBonusSettingsInputSchema = z
  .object({
    scope: z.literal(EFFICIENCY_BONUS_SCOPE).default(EFFICIENCY_BONUS_SCOPE),
    expectedRevision: z.number().int().nonnegative(),
    settings: efficiencyBonusSettingsWriteSchema,
    reason: auditReasonSchema(8),
    confirmation: z.string(),
  })
  .superRefine((input, context) => {
    const expected = efficiencyBonusConfirmation(input.settings.enabled)
    if (input.confirmation !== expected) {
      context.addIssue({
        code: 'custom',
        message: `confirmation must be exactly ${expected}`,
        path: ['confirmation'],
      })
    }
    // The platform stores this revision but folds nothing while the master
    // switch is off. Refuse it here so an operator never reads a persisted
    // fold as a live one.
    if (input.settings.fold_enabled && !input.settings.enabled) {
      context.addIssue({
        code: 'custom',
        message: 'fold_enabled requires enabled; the fold is clamped off while the bonus is off',
        path: ['settings', 'fold_enabled'],
      })
    }
  })

export type EfficiencyBonusSettings = z.infer<typeof efficiencyBonusSettingsSchema>
export type EfficiencyBonusSettingsControl = z.infer<
  typeof efficiencyBonusSettingsControlSchema
>

// SN118 emission burn.
//
// `burn_share` is the fraction of miner emission the validator weight fold
// routes to the subnet owner's burn hotkey; `1 - burn_share` is normalized
// across the eligible miner weights, so this scales the competitive vector
// without re-ordering it. It reaches validators on the scoring ledger, which
// they read before every weight submission — but a validator that has already
// submitted this epoch keeps its vector until the next one, so the subnet-wide
// effect lands over roughly an epoch rather than at once.
export const BURN_SETTINGS_SCOPE = '*'
export const BURN_CONFIRMATION = 'APPLY BURN SETTINGS'
// Bounds mirror the platform's. `1.0` is a real setting rather than a footgun
// to forbid: it is the same all-to-burn vector the fold already submits when no
// agent holds a positive score.
export const MIN_BURN_SHARE = 0
export const MAX_BURN_SHARE = 1

// Protocol-31 operator payout curve: champion then the four tail slots,
// positive and summing to one within the validator fold's 1e-12 tolerance,
// and non-increasing on writes. Omitting it on a write keeps the current
// curve; null clears it back to the frozen 65/14/10/7/4.
export const RANK_SHARES_SLOTS = 5
const rankSharesSchema = z
  .array(z.number().positive())
  .length(RANK_SHARES_SLOTS)
  .refine(
    (shares) => Math.abs(shares.reduce((total, share) => total + share, 0) - 1) <= 1e-12,
    'rank_shares must sum to 1',
  )

const burnSettingsBaseSchema = z.object({
  burn_share: z.number().min(MIN_BURN_SHARE).max(MAX_BURN_SHARE),
  rank_shares: rankSharesSchema.nullable().optional(),
})

export const burnSettingsSchema = burnSettingsBaseSchema
// Ordering is enforced on writes only, so a stored revision always reads.
export const burnSettingsWriteSchema = burnSettingsBaseSchema.superRefine((settings, ctx) => {
  const shares = settings.rank_shares
  if (shares && shares.some((share, index) => index > 0 && share > shares[index - 1])) {
    ctx.addIssue({
      code: z.ZodIssueCode.custom,
      path: ['rank_shares'],
      message: 'rank_shares must not increase from the champion down',
    })
  }
})

export const burnSettingsRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: burnSettingsSchema,
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
})

export const effectiveBurnSettingsSchema = z.object({
  revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: burnSettingsSchema,
  checksum: z.string().regex(/^(?:[0-9a-f]{64})?$/),
  source: z.enum(['revision', 'default']),
  max_age_seconds: z.number().nonnegative(),
  // What the fold actually takes. Derived by the platform from the same value,
  // so it is reported rather than recomputed here and the two cannot disagree.
  miner_emission_share: z.number().min(0).max(1),
  // Bounds come from the platform so this page cannot offer a share it refuses.
  min_burn_share: z.number().min(0).max(1).default(MIN_BURN_SHARE),
  max_burn_share: z.number().min(0).max(1).default(MAX_BURN_SHARE),
  // Zero live validators means the dial is not attached to anything, which is
  // worth seeing before rather than after applying a burn.
  live_validator_count: z.number().int().nonnegative().nullable().default(null),
  // Whether the configured curve is on the ledger now (every live weight
  // setter reports protocol 31); null when readiness could not be read.
  rank_shares_served: z.boolean().nullable().default(null),
})

export const burnSettingsControlSchema = z.object({
  current: z.array(burnSettingsRevisionSchema),
  history: z.array(burnSettingsRevisionSchema),
  default: burnSettingsSchema,
  effective: effectiveBurnSettingsSchema,
})

export const setBurnSettingsInputSchema = z.object({
  scope: z.literal(BURN_SETTINGS_SCOPE).default(BURN_SETTINGS_SCOPE),
  expectedRevision: z.number().int().nonnegative(),
  settings: burnSettingsWriteSchema,
  reason: auditReasonSchema(8),
  confirmation: z.literal(BURN_CONFIRMATION),
})

// Clean-board partial burn (ditto-subnet #2911). A paid slot whose agent has
// not passed operator board review is paid 1 - unattested_slot_burn_share of
// its share once its grace window has run out; the rest burns. Ranking is
// untouched. Ships disabled: shadow fractions are still computed and shown on
// the public board, but the ledger serves nothing until enabled AND every
// recently-live weight setter reports protocol 36.
export const CLEAN_BOARD_SCOPE = '*'
export const CLEAN_BOARD_CONFIRMATION = 'APPLY CLEAN BOARD POLICY'
export const MAX_ATTESTATION_GRACE_SECONDS = 604_800

export const cleanBoardSettingsSchema = z.object({
  enabled: z.boolean(),
  unattested_slot_burn_share: z.number().min(0).max(1),
  attestation_grace_seconds: z.number().int().min(0).max(MAX_ATTESTATION_GRACE_SECONDS),
})

export const cleanBoardSettingsRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: cleanBoardSettingsSchema,
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
})

export const effectiveCleanBoardSettingsSchema = z.object({
  revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: cleanBoardSettingsSchema,
  checksum: z.string().regex(/^(?:[0-9a-f]{64})?$/),
  source: z.enum(['revision', 'default']),
  max_age_seconds: z.number().nonnegative(),
  required_protocol: z.number().int().positive(),
  // True only when enabled and the weight-setting fleet folds protocol 36;
  // null when fleet readiness could not be read.
  served: z.boolean().nullable().default(null),
})

export const cleanBoardSettingsControlSchema = z.object({
  current: z.array(cleanBoardSettingsRevisionSchema),
  history: z.array(cleanBoardSettingsRevisionSchema),
  default: cleanBoardSettingsSchema,
  effective: effectiveCleanBoardSettingsSchema,
})

export const setCleanBoardSettingsInputSchema = z.object({
  scope: z.literal(CLEAN_BOARD_SCOPE).default(CLEAN_BOARD_SCOPE),
  expectedRevision: z.number().int().nonnegative(),
  settings: cleanBoardSettingsSchema,
  reason: auditReasonSchema(8),
  confirmation: z.literal(CLEAN_BOARD_CONFIRMATION),
})

export type CleanBoardSettingsControl = z.infer<typeof cleanBoardSettingsControlSchema>

// ─── SN118 -> SN117 gamma route (EveryFrame video reserve) ──────────────────
// Platform observes and records only: mode is off or dry_run, and a would_set
// decision carries an unsigned signing request that a human signs offline.

export const GAMMA_ROUTE_CONFIRMATION = 'APPLY GAMMA ROUTE SETTINGS'

const gammaRouteSettingsBaseSchema = z.object({
  mode: z.enum(['off', 'dry_run']),
  target_netuid: z.number().int().min(1).max(65535),
  service_hotkey: z.string().min(47).max(48),
  balance_url: z.string().regex(/^https:\/\//),
  reserve_hotkeys: z.array(z.string().min(47).max(48)).max(8),
  low_watermark_usd: z.number().min(0).max(1_000_000),
  high_watermark_usd: z.number().positive().max(1_000_000),
  horizon_hours: z.number().positive().max(1440),
  cap_bps: z.number().int().min(0).max(1000),
  step_bps: z.number().int().min(1).max(1000),
  min_change_blocks: z.number().int().min(360).max(216_000),
  conversion_efficiency: z.number().positive().max(1),
  interval_seconds: z.number().int().min(60).max(86_400),
  emergency_stop: z.boolean(),
})

export const gammaRouteSettingsSchema = gammaRouteSettingsBaseSchema
export const gammaRouteSettingsWriteSchema = gammaRouteSettingsBaseSchema
  .partial()
  .extend({ mode: z.enum(['off', 'dry_run']) })

export const gammaRouteSettingsRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  settings: gammaRouteSettingsSchema,
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
})

export const gammaRouteDecisionSchema = z.object({
  id: z.number().int().positive(),
  created_at: z.string(),
  settings_revision: z.number().int().nonnegative(),
  mode: z.enum(['off', 'dry_run']),
  action: z.enum(['hold', 'would_set', 'error']),
  block_number: z.number().int().nullable(),
  block_hash: z.string().nullable(),
  spec_version: z.number().int().nullable(),
  current_bps: z.number().int().nullable(),
  target_bps: z.number().int().nullable(),
  desired_bps: z.number().int().nullable(),
  reasons: z.array(z.string()),
  reserve_usd: z.number().nullable(),
  chain_reserve_usd: z.number().nullable(),
  everyframe_remaining_usd: z.number().nullable(),
  everyframe_used_usd: z.number().nullable(),
  spend_usd_per_hour: z.number().nullable(),
  accrual_usd_per_hour_per_bps: z.number().nullable(),
  forecast_usd: z.number().nullable(),
  earliest_change_block: z.number().int().nullable(),
  signing_request: z.record(z.string(), z.unknown()).nullable(),
  evidence: z.record(z.string(), z.unknown()),
  error: z.string().nullable(),
})

export const gammaRouteControlSchema = z.object({
  current: z.array(gammaRouteSettingsRevisionSchema),
  history: z.array(gammaRouteSettingsRevisionSchema),
  default: gammaRouteSettingsSchema,
  effective: gammaRouteSettingsSchema,
  source: z.enum(['revision', 'default']),
  apply_path: z.literal('none'),
  loop: z.object({
    running: z.boolean(),
    state: z.string(),
    last_run_at: z.string().nullable(),
    last_error: z.string().nullable(),
  }),
  decisions: z.array(gammaRouteDecisionSchema),
})

export const setGammaRouteSettingsInputSchema = z.object({
  expectedRevision: z.number().int().nonnegative(),
  settings: gammaRouteSettingsWriteSchema,
  reason: auditReasonSchema(8),
  confirmation: z.literal(GAMMA_ROUTE_CONFIRMATION),
})

export type GammaRouteControl = z.infer<typeof gammaRouteControlSchema>

export type BurnSettings = z.infer<typeof burnSettingsSchema>
export type BurnSettingsWrite = z.infer<typeof burnSettingsWriteSchema>
export type BurnSettingsControl = z.infer<typeof burnSettingsControlSchema>

// ─── Track-share governance (generator competition activation) ──────────────
// The per-track emission split Platform serves on the scoring ledger as
// track_shares_bps. Unset (null) is the default and leaves every validator on
// its compiled memory-only split. Mirrors
// apps/platform/ditto/api_models/track_share_settings.py; Platform stays the
// authority on every refusal.
export const TRACK_SHARE_TRACKS = [
  'memory',
  'coding',
  'router',
  'generator',
  'model_context',
] as const
export const TRACK_SHARE_PAYABLE = new Set<string>(['memory', 'generator'])
export const TRACK_SHARE_BASIS_POINTS = 10_000
export const TRACK_SHARES_CLEAR_CONFIRMATION = 'CLEAR TRACK SHARES'

export function trackSharesConfirmation(shares: Record<string, number> | null | undefined) {
  if (!shares || Object.keys(shares).length === 0) return TRACK_SHARES_CLEAR_CONFIRMATION
  const parts = TRACK_SHARE_TRACKS.filter((track) => (shares[track] ?? 0) > 0).map(
    (track) => `${track}=${shares[track]}`,
  )
  return ['APPLY TRACK SHARES', ...parts].join(' ')
}

const trackSharesMapSchema = z.record(
  z.string(),
  z.number().int().min(0).max(TRACK_SHARE_BASIS_POINTS),
)

// Reads stay permissive so a stored revision always renders.
export const trackShareSettingsSchema = z.object({
  track_shares_bps: trackSharesMapSchema.nullable().default(null),
})

export const trackShareSettingsWriteSchema = z
  .object({ track_shares_bps: trackSharesMapSchema.nullable() })
  .superRefine((settings, ctx) => {
    const shares = settings.track_shares_bps
    if (shares === null) return
    const issue = (message: string) =>
      ctx.addIssue({ code: z.ZodIssueCode.custom, path: ['track_shares_bps'], message })
    const unknown = Object.keys(shares).filter(
      (track) => !(TRACK_SHARE_TRACKS as readonly string[]).includes(track),
    )
    if (unknown.length > 0) issue(`unknown track ids ${unknown.join(', ')}`)
    if (!('memory' in shares)) {
      issue('track_shares_bps must name memory: validators read a missing memory share as the full pool')
    }
    const unpaid = Object.entries(shares)
      .filter(([track, bps]) => bps > 0 && !TRACK_SHARE_PAYABLE.has(track))
      .map(([track]) => track)
    if (unpaid.length > 0) {
      issue(`no shipped validator pays ${unpaid.join(', ')}; only memory and generator may hold a nonzero share`)
    }
    const total = Object.values(shares).reduce((sum, bps) => sum + bps, 0)
    if (total <= 0) issue('an all-zero split pays no miner; stop emissions with the burn settings instead')
    if (total > TRACK_SHARE_BASIS_POINTS) issue(`track shares sum to ${total} bps, above 10000`)
  })

export const trackShareSettingsRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: trackShareSettingsSchema,
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
})

export const effectiveTrackShareSettingsSchema = z.object({
  revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: trackShareSettingsSchema,
  checksum: z.string().regex(/^(?:[0-9a-f]{64})?$/),
  source: z.enum(['revision', 'default']),
  max_age_seconds: z.number().nonnegative(),
  // The split validators fold now: the served map, or memory-only while
  // nothing is served (unset, or the protocol-33 fleet gate).
  // null when Platform could not read fleet readiness: unknown, not memory-only.
  in_force_bps: trackSharesMapSchema.nullable(),
  unallocated_bps: z.number().int().nullable(),
  served: z.boolean().nullable().default(null),
  required_protocol: z.number().int().default(33),
  live_validator_count: z.number().int().nonnegative().nullable().default(null),
  generator_mode: z.string().nullable().default(null),
  confirmation_hint: z.string().nullable().default(null),
})

export const trackShareSettingsControlSchema = z.object({
  current: z.array(trackShareSettingsRevisionSchema),
  history: z.array(trackShareSettingsRevisionSchema),
  default: trackShareSettingsSchema,
  effective: effectiveTrackShareSettingsSchema,
})

export const setTrackShareSettingsInputSchema = z
  .object({
    scope: z.literal('*').default('*'),
    expectedRevision: z.number().int().nonnegative(),
    settings: trackShareSettingsWriteSchema,
    reason: auditReasonSchema(8),
    confirmation: z.string(),
  })
  .superRefine((input, ctx) => {
    const expected = trackSharesConfirmation(input.settings.track_shares_bps)
    if (input.confirmation !== expected) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['confirmation'],
        message: `confirmation must be exactly ${expected}, naming the split this revision applies`,
      })
    }
  })

export type TrackShareSettingsControl = z.infer<typeof trackShareSettingsControlSchema>

// ─── Emission allocation (SN-350) ───────────────────────────────────────────
// One typed-weights split of total miner emission: burn, every paid track and
// every Gamma service bucket in integer basis points summing to exactly 10000.
// Platform derives burn_share, track_shares_bps and the Gamma bucket that
// validators already fold, refuses splits it cannot express exactly, and is the
// authority on every refusal. Mirrors
// apps/platform/ditto/api_models/emission_allocation_math.py.
export const EMISSION_ALLOCATION_BASIS_POINTS = 10_000
export const EMISSION_ALLOCATION_KINDS = ['burn', 'track', 'gamma'] as const
export const EMISSION_ALLOCATION_CONFIRMATION_PREFIX = 'APPLY EMISSION ALLOCATION'

const emissionAllocationEntrySchema = z
  .object({
    kind: z.enum(EMISSION_ALLOCATION_KINDS),
    id: z.string().min(1).optional(),
    bucket: z
      .string()
      .regex(/^[a-z][a-z0-9_]{1,47}$/)
      .optional(),
    bps: z.number().int().min(0).max(EMISSION_ALLOCATION_BASIS_POINTS),
  })
  .strict()
  .superRefine((entry, ctx) => {
    const issue = (message: string) => ctx.addIssue({ code: z.ZodIssueCode.custom, message })
    if (entry.kind === 'burn' && (entry.id !== undefined || entry.bucket !== undefined)) {
      issue('the burn entry takes no id or bucket')
    }
    if (entry.kind === 'track' && (entry.id === undefined || entry.bucket !== undefined)) {
      issue('a track entry takes an id and no bucket')
    }
    if (entry.kind === 'gamma' && (entry.bucket === undefined || entry.id !== undefined)) {
      issue('a gamma entry takes a bucket and no id')
    }
  })

export type EmissionAllocationEntry = z.infer<typeof emissionAllocationEntrySchema>

function emissionEntryLabel(entry: EmissionAllocationEntry) {
  if (entry.kind === 'burn') return 'burn'
  if (entry.kind === 'gamma') return `gamma:${entry.bucket}`
  return entry.id ?? ''
}

function emissionEntryOrder(entry: EmissionAllocationEntry): [number, number, string] {
  const kind = EMISSION_ALLOCATION_KINDS.indexOf(entry.kind)
  if (entry.kind === 'track') {
    const track = (TRACK_SHARE_TRACKS as readonly string[]).indexOf(entry.id ?? '')
    return [kind, track < 0 ? TRACK_SHARE_TRACKS.length : track, entry.id ?? '']
  }
  return [kind, 0, entry.bucket ?? '']
}

export function canonicalEmissionEntries(entries: EmissionAllocationEntry[]) {
  return [...entries].sort((left, right) => {
    const a = emissionEntryOrder(left)
    const b = emissionEntryOrder(right)
    // Codepoint order, like Platform's sorted(): locale collation can put
    // gm_2 and gm2 the other way round and break the exact phrase.
    return a[0] - b[0] || a[1] - b[1] || (a[2] < b[2] ? -1 : a[2] > b[2] ? 1 : 0)
  })
}

// The exact phrase Platform requires: every nonzero entry in canonical order
// (burn, tracks in registry order, Gamma buckets by id), e.g.
// "APPLY EMISSION ALLOCATION burn=5000 memory=3500 generator=1500".
export function emissionAllocationConfirmation(entries: EmissionAllocationEntry[]) {
  const parts = canonicalEmissionEntries(entries)
    .filter((entry) => entry.bps > 0)
    .map((entry) => `${emissionEntryLabel(entry)}=${entry.bps}`)
  return [EMISSION_ALLOCATION_CONFIRMATION_PREFIX, ...parts].join(' ')
}

// Reads stay permissive so a stored revision always renders.
const emissionAllocationSchema = z.object({ entries: z.array(emissionAllocationEntrySchema) })

function checkEmissionEntries(
  entries: EmissionAllocationEntry[],
  ctx: z.RefinementCtx,
  path: (string | number)[],
) {
  const issue = (message: string) => ctx.addIssue({ code: z.ZodIssueCode.custom, path, message })
  const seen = new Set<string>()
  for (const entry of entries) {
    const key = `${entry.kind}:${entry.id ?? entry.bucket ?? ''}`
    if (seen.has(key)) issue(`duplicate entry ${emissionEntryLabel(entry)}`)
    seen.add(key)
    if (entry.kind === 'track') {
      if (!(TRACK_SHARE_TRACKS as readonly string[]).includes(entry.id ?? '')) {
        issue(`unknown track ${entry.id}`)
      } else if (entry.bps > 0 && !TRACK_SHARE_PAYABLE.has(entry.id ?? '')) {
        issue(`no shipped validator pays track ${entry.id}; only memory and generator may hold a nonzero share`)
      }
    }
  }
  if (!seen.has('burn:')) issue('name the burn entry, at 0 if nothing burns')
  for (const track of TRACK_SHARE_PAYABLE) {
    if (!seen.has(`track:${track}`)) issue(`name every paid track, at 0 if it takes nothing; missing ${track}`)
  }
  const total = entries.reduce((sum, entry) => sum + entry.bps, 0)
  if (total !== EMISSION_ALLOCATION_BASIS_POINTS) {
    issue(`entries sum to ${total} bps; an allocation accounts for exactly 10000`)
  }
}

const emissionAllocationEntriesWriteSchema = z.array(emissionAllocationEntrySchema).min(3).max(32)

export const emissionAllocationWriteSchema = z
  .object({ entries: emissionAllocationEntriesWriteSchema })
  .superRefine((settings, ctx) => {
    checkEmissionEntries(settings.entries, ctx, ['entries'])
  })

const emissionServedFieldsSchema = z.object({
  burn_share: z.number().min(0).max(1),
  track_shares_bps: trackSharesMapSchema.nullable(),
  gamma_bps: z.record(z.string(), z.number().int()),
})

export const emissionAllocationRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  allocation: emissionAllocationSchema,
  served: emissionServedFieldsSchema,
  burn_settings_revision: z.number().int().nonnegative(),
  track_share_settings_revision: z.number().int().nonnegative(),
  treasury_settings_revision: z.number().int().nonnegative(),
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
})

const emissionShareSchema = z.object({
  kind: z.enum(EMISSION_ALLOCATION_KINDS),
  id: z.string().nullable().default(null),
  bucket: z.string().nullable().default(null),
  bps: z.number(),
  percent: z.number(),
})

const emissionSplitViewSchema = z.object({
  burn_share: z.number().min(0).max(1),
  track_shares_bps: trackSharesMapSchema.nullable(),
  gamma_bps: z.record(z.string(), z.number().int()),
  split: z.array(emissionShareSchema),
})

export const emissionAllocationControlSchema = z.object({
  revision: z.number().int().nonnegative(),
  source: z.enum(['allocation', 'legacy_settings']),
  current: emissionAllocationRevisionSchema.nullable(),
  history: z.array(emissionAllocationRevisionSchema),
  confirmation_hint: z.string().nullable(),
  configured: emissionSplitViewSchema,
  track_shares_served: z.boolean().nullable(),
  in_force: emissionSplitViewSchema.nullable(),
  pinned: emissionSplitViewSchema
    .extend({ epoch_index: z.number().int(), pinned_block: z.number().int() })
    .nullable(),
  in_sync: z.boolean().nullable(),
  gamma_mode: z.string().nullable(),
  gamma_buckets: z.array(z.string()),
  gamma_ranges: z.record(z.string(), z.tuple([z.number().int(), z.number().int()])).nullable(),
  legacy_equivalent: z
    .object({
      allocation: emissionAllocationSchema,
      confirmation: z.string(),
      byte_identical: z.boolean(),
    })
    .nullable(),
  rank_shares: z.array(z.number()).nullable(),
  max_age_seconds: z.number().nonnegative(),
})


export const setEmissionAllocationInputSchema = z
  .object({
    expectedRevision: z.number().int().nonnegative(),
    entries: emissionAllocationEntriesWriteSchema,
    reason: auditReasonSchema(8),
    confirmation: z.string(),
  })
  .superRefine((input, ctx) => {
    checkEmissionEntries(input.entries, ctx, ['entries'])
    const expected = emissionAllocationConfirmation(input.entries)
    if (input.confirmation !== expected) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['confirmation'],
        message: `confirmation must be exactly ${expected}, naming every nonzero entry in order`,
      })
    }
  })

export type EmissionAllocationControl = z.infer<typeof emissionAllocationControlSchema>

// ─── Terminal-review emission eligibility (ditto-subnet #2041) ──────────────
// Read-only here. The gate decides which scored artifacts the validator fold may
// pay, and it ships `off`: a posture that reads `off` / `source: "default"` is a
// platform where nothing is being withheld, which is what an operator needs to
// be able to confirm at a glance before and after a flip.
export const EMISSION_ELIGIBILITY_ENFORCEMENTS = [
  'off',
  'shadow',
  'enforce',
] as const

export const EMISSION_ELIGIBILITY_STATES = [
  'eligible',
  'unresolved_review',
  'review_inconclusive',
  'review_escalated',
  'review_infrastructure_failed',
  'review_missing',
  'review_rejected',
  'awaiting_next_window',
  'not_scored',
] as const

// Deliberately not `z.enum`: Platform may add a withheld class before this
// console ships, and a strict enum would throw away the whole response rather
// than render one unfamiliar state. The same lesson as `rank` above.
const emissionEligibilityStateSchema = z.string()

const emissionEligibilitySettingsSchema = z.object({
  enforcement: z.enum(EMISSION_ELIGIBILITY_ENFORCEMENTS),
  require_terminal_review: z.boolean(),
  exclude_inconclusive: z.boolean(),
  exclude_infrastructure_failed: z.boolean(),
  exclude_escalated: z.boolean(),
  require_completed_review: z.boolean(),
  clearance_activation: z.string(),
  activation_window_seconds: z.number().int().positive(),
})

const emissionEligibilityRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: emissionEligibilitySettingsSchema,
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
})

const emissionEligibilityShadowRecordSchema = z.object({
  agent_id: z.string(),
  artifact_sha256: z.string(),
  bench_version: z.number().int().nullable().default(null),
  state: emissionEligibilityStateSchema,
  reason: z.string(),
  policy_revision: z.number().int().nonnegative(),
  policy_checksum: z.string(),
  enforcement: z.string(),
  window_start: z.string(),
  created_at: z.string(),
})

const effectiveEmissionEligibilitySchema = z.object({
  revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: emissionEligibilitySettingsSchema,
  checksum: z.string(),
  source: z.enum(['revision', 'default']),
  max_age_seconds: z.number().nonnegative(),
  default: emissionEligibilitySettingsSchema,
  // When a clear recorded now would take effect. Published so "when does this
  // miner start earning" is never an operator calculation.
  current_window_start: z.string(),
  next_window_start: z.string(),
  live_validator_count: z.number().int().nonnegative().nullable().default(null),
  // How many artifacts the rehearsal has recorded in the current window: exactly
  // how many rows leave the fold if the posture is moved to `enforce`.
  shadow_excluded_count: z.number().int().nonnegative().nullable().default(null),
  // What the validator ledger is actually doing. `enforce` rehearses as
  // `shadow` until every live weight setter reports `required_protocol`, the
  // fold that keeps a held incumbent's crown and burns its share.
  effective_enforcement: z.enum(EMISSION_ELIGIBILITY_ENFORCEMENTS),
  fleet_protocol_ready: z.boolean(),
  required_protocol: z.number().int().positive(),
})

export const emissionEligibilityControlSchema = z.object({
  current: emissionEligibilityRevisionSchema.nullable().default(null),
  history: z.array(emissionEligibilityRevisionSchema),
  default: emissionEligibilitySettingsSchema,
  effective: effectiveEmissionEligibilitySchema,
  confirmation_phrase: z.string(),
  recent_shadow_records: z.array(emissionEligibilityShadowRecordSchema),
})

const emissionEligibilityRecordSchema = z.object({
  agent_id: z.string(),
  artifact_sha256: z.string(),
  bench_version: z.number().int().nullable().default(null),
  policy_revision: z.number().int().nonnegative(),
  policy_checksum: z.string(),
  enforcement: z.string(),
  state: emissionEligibilityStateSchema,
  reason: z.string(),
  reward_eligible: z.boolean(),
  posture_satisfied: z.boolean(),
  window_start: z.string(),
  activates_at: z.string().nullable().default(null),
  review_status: z.string().nullable().default(null),
  review_resolution: z.string().nullable().default(null),
  review_kind: z.string().nullable().default(null),
  review_resolved_at: z.string().nullable().default(null),
  screening_reason_code: z.string().nullable().default(null),
})

export const agentEmissionEligibilityInputSchema = z.object({
  agentId: z.string().uuid(),
})

export const agentEmissionEligibilitySchema = z.object({
  eligibility: emissionEligibilityRecordSchema,
  // False alongside a terminal review means something OTHER than this gate is
  // holding the row out of the fold: agents.status, the ranked-run floor, or a
  // rollout version pin.
  in_ledger: z.boolean(),
  effective: effectiveEmissionEligibilitySchema,
  shadow_records: z.array(emissionEligibilityShadowRecordSchema),
})

export type EmissionEligibilityControl = z.infer<
  typeof emissionEligibilityControlSchema
>
export type AgentEmissionEligibility = z.infer<
  typeof agentEmissionEligibilitySchema
>

export const CONTINUAL_RETEST_SETTINGS_SCOPE = '*'
export const CONTINUAL_RETEST_CONFIRMATION = 'APPLY CONTINUAL RETEST SETTINGS'

// The emission set is five, and it is the floor of the retest cohort rather
// than a value an operator can lower. The ceiling exists because every extra
// cohort member is real validator work on every wave seed. Both mirror the
// platform's own bounds so input it would reject never leaves this page; the
// platform stays the authority and its 422 detail is surfaced verbatim.
export const EMISSION_SET_SIZE = 5
export const MAX_RETEST_COHORT_SIZE = 25
// The tie-tolerance band is measured in standard errors. Past three the band
// stops meaning "tied" and starts meaning "nearby", so the platform hard-stops
// there and the only thing still bounding the cohort would be the size ceiling.
export const MAX_RETEST_ELIGIBILITY_Z = 3
// Tempo-aligned wave pacing: mirrors MAX_WAVE_CADENCE_TEMPOS,
// MAX_WAVE_SEEDS_PER_WINDOW and DEFAULT_WAVE_SEEDS_PER_WINDOW in the platform.
export const MAX_WAVE_CADENCE_TEMPOS = 24
export const MAX_WAVE_SEEDS_PER_WINDOW = 16
export const DEFAULT_WAVE_SEEDS_PER_WINDOW = 3
// Season title duels (docs/title-duels.md): mirrors MIN_SEASON_DUEL_SEEDS,
// MAX_SEASON_DUEL_SEEDS and DEFAULT_SEASON_DUEL_SEEDS in the platform.
export const MIN_SEASON_DUEL_SEEDS = 2
export const MAX_SEASON_DUEL_SEEDS = 5
export const DEFAULT_SEASON_DUEL_SEEDS = 3
export const DEFAULT_RETEST_ELIGIBILITY_Z = 1.64
// Not `strict`. The platform ships `participants` deliberately, and `strict` is
// kept as the audited rollback path rather than as the default.
export const DEFAULT_WAVE_MEMBERSHIP = 'participants'
// Protocol-34 crown rules, mirroring the platform's shipped defaults and bounds.
// A challenger cannot hold more shared seeds than the lane retains (the
// platform's 10-seed continual-retest work cap, TOP5_MAX_CONFIRMATION_SEEDS).
export const DEFAULT_MIN_DETHRONE_CONFIRMATIONS = 3
export const MAX_MIN_DETHRONE_CONFIRMATIONS = 10
// Reads stay lenient up to the validator's 15-seed fold ceiling so a Platform
// still serving a revision written under the former 15-seed cap stays
// displayable; writes are bounded by MAX_MIN_DETHRONE_CONFIRMATIONS.
export const MAX_SERVED_MIN_DETHRONE_CONFIRMATIONS = 15
export const DEFAULT_CHAMPION_STANDING_RANK = 3

// The ceiling can never cut into the cohort the rank cutoff already admitted.
// Mirrored from the platform's own model validator so the operator sees which
// field is wrong here instead of a bare 422 after the round trip.
const checkCohortCeiling = (
  settings: { retest_cohort_size: number; retest_cohort_max_size: number },
  ctx: z.RefinementCtx,
) => {
  if (settings.retest_cohort_max_size < settings.retest_cohort_size) {
    ctx.addIssue({
      code: 'custom',
      path: ['retest_cohort_max_size'],
      message: `retest_cohort_max_size (${settings.retest_cohort_max_size}) cannot be below retest_cohort_size (${settings.retest_cohort_size}): the ceiling would cut into the cohort the fixed rank already admitted`,
    })
  }
}

// Mirrors the platform's write-time check: the idle lane only has duel seeds to
// give under season duels with season-seeded rotations.
const checkIdleRotationDuelSeeds = (
  settings: {
    retest_mode: string
    season_duel_rotation_seeds: boolean
    idle_rotation_duel_seeds: string
  },
  ctx: z.RefinementCtx,
) => {
  if (
    settings.idle_rotation_duel_seeds !== 'off' &&
    !(settings.retest_mode === 'season_duel' && settings.season_duel_rotation_seeds)
  ) {
    ctx.addIssue({
      code: 'custom',
      path: ['idle_rotation_duel_seeds'],
      message:
        'idle_rotation_duel_seeds needs retest_mode season_duel with season_duel_rotation_seeds on',
    })
  }
}

// A season duel holding fewer seeds than the crown gate asks for could never
// move the crown; mirrors the platform's write-time check.
const checkSeasonDuelSeeds = (
  settings: {
    retest_mode: string
    season_duel_seeds: number
    min_dethrone_confirmations: number
  },
  ctx: z.RefinementCtx,
) => {
  if (
    settings.retest_mode === 'season_duel' &&
    settings.season_duel_seeds < settings.min_dethrone_confirmations
  ) {
    ctx.addIssue({
      code: 'custom',
      path: ['season_duel_seeds'],
      message: `season_duel_seeds (${settings.season_duel_seeds}) cannot be below min_dethrone_confirmations (${settings.min_dethrone_confirmations}): a season duel would then never carry a full dethrone case`,
    })
  }
}

// Every field is defaulted on the read path so this page keeps rendering against
// a platform that predates it; the platform owns the contract and ships each
// field first. Defaults mirror the platform's, so a defaulted read reports what
// that build actually does.
const continualRetestSettingsBaseSchema = z.object({
  aggregate_mode: z.enum(['disabled', 'fleet_ready', 'enabled']),
  tie_weighting_mode: z.enum(['disabled', 'fleet_ready']).default('disabled'),
  statistical_band_mode: z.enum(['disabled', 'fleet_ready']).default('disabled'),
  // Serving change only: one frozen ledger per chain epoch so every validator
  // folds identical bytes. Like wave_membership, the read default mirrors the
  // platform's shipped default (`epoch`); a build old enough to omit the field
  // is the time-based read, which CONTINUAL_RETEST_EXTENDED_FIELDS carries as
  // the `live` legacy value, and `field_support` tells the two apart.
  ledger_pin_mode: z.enum(['live', 'epoch']).default('epoch'),
  // Fold change behind fleet protocol 27: defend the crown from the served
  // incumbent instead of re-deriving it from the earliest lineage every read.
  crown_incumbent_mode: z.enum(['disabled', 'fleet_ready']).default('disabled'),
  // Fold change behind fleet protocol 34: the crown moves only on the paired
  // shared-seed statistic with at least min_dethrone_confirmations shared
  // seeds, and only within the top champion_standing_rank official places.
  crown_gate_mode: z.enum(['disabled', 'fleet_ready']).default('disabled'),
  // Fold change behind fleet protocol 35, riding a served crown gate: two
  // bench v16 rows dethrone on the sequential title duel across seasons.
  crown_duel_mode: z.enum(['disabled', 'fleet_ready']).default('disabled'),
  min_dethrone_confirmations: z
    .number()
    .int()
    .min(2)
    .max(MAX_SERVED_MIN_DETHRONE_CONFIRMATIONS)
    .default(DEFAULT_MIN_DETHRONE_CONFIRMATIONS),
  champion_standing_rank: z
    .number()
    .int()
    .min(1)
    .max(EMISSION_SET_SIZE)
    .default(DEFAULT_CHAMPION_STANDING_RANK),
  idle_retests_enabled: z.boolean(),
  rollout_standdown: z
    .enum(['off', 'capable_validators', 'all'])
    .default('capable_validators'),
  // Changes what validators weight: it widens the estimator behind
  // `official_composite`, so it re-orders the tail and moves emission shares.
  // `strict` is the rollback path to the pre-#489 fold, one audited revision
  // away and with no redeploy — which is exactly why it has to be writable
  // from here.
  //
  // This is the one field whose read default is NOT what a platform missing it
  // does. The default mirrors the platform's, so a revision that stores the
  // field reads back correctly; but a build old enough to omit it predates
  // #489 and is therefore folding `strict`. `field_support` is what tells the
  // two apart, and CONTINUAL_RETEST_EXTENDED_FIELDS carries `strict` as the
  // legacy value for exactly this reason.
  wave_membership: z
    .enum(['strict', 'participants', 'per_agent'])
    .default(DEFAULT_WAVE_MEMBERSHIP),
  retest_cohort_size: z
    .number()
    .int()
    .min(EMISSION_SET_SIZE)
    .max(MAX_RETEST_COHORT_SIZE)
    .default(EMISSION_SET_SIZE),
  retest_eligibility_mode: z.enum(['fixed', 'statistical']).default('fixed'),
  retest_eligibility_z: z
    .number()
    .min(0)
    .max(MAX_RETEST_ELIGIBILITY_Z)
    .default(DEFAULT_RETEST_ELIGIBILITY_Z),
  retest_cohort_max_size: z
    .number()
    .int()
    .min(EMISSION_SET_SIZE)
    .max(MAX_RETEST_COHORT_SIZE)
    .default(MAX_RETEST_COHORT_SIZE),
  // Tempo-aligned waves: 0 is the historical pacing (a new shared seed opens
  // as soon as the previous wave completes); N opens at most
  // wave_seeds_per_window new seeds per window of N chain epochs.
  wave_cadence_tempos: z.number().int().min(0).max(MAX_WAVE_CADENCE_TEMPOS).default(0),
  wave_seeds_per_window: z
    .number()
    .int()
    .min(1)
    .max(MAX_WAVE_SEEDS_PER_WINDOW)
    .default(DEFAULT_WAVE_SEEDS_PER_WINDOW),
  // Season title duels: `continual` walks every cohort member to the elastic
  // target; `season_duel` runs one K-seed duel per dueling season for the top
  // five (bench v16+ only; inert below the dueling floor).
  retest_mode: z.enum(['continual', 'season_duel']).default('continual'),
  season_duel_seeds: z
    .number()
    .int()
    .min(MIN_SEASON_DUEL_SEEDS)
    .max(MAX_SEASON_DUEL_SEEDS)
    .default(DEFAULT_SEASON_DUEL_SEEDS),
  // Phase B2: season rotation re-scores run on the season's duel seeds and
  // double as duel evidence (season_duel at v16+ only; off by default).
  season_duel_rotation_seeds: z.boolean().default(false),
  // The same duel seeds for rotation re-scores the idle-capacity lane runs
  // while PoPI disable_dueling_seasons is on. shadow only logs.
  idle_rotation_duel_seeds: z.enum(['off', 'shadow', 'on']).default('off'),
})

export const continualRetestSettingsSchema =
  continualRetestSettingsBaseSchema.superRefine(checkCohortCeiling)

// A revision stores the whole policy, so an omitted field is not "leave it
// alone" — it is a write of the default. Reading tolerates a missing field (an
// older platform, an older revision); writing does not, or an MCP caller
// flipping the idle switch would silently collapse a top-25 cohort back to the
// emission set, return the fold to `strict`, and throw away a tie band.
//
// Refinement is applied after the extend rather than inherited: zod refuses to
// overwrite keys on a schema that already carries refinements.
export const continualRetestSettingsWriteSchema = z
  .object(requireEveryField(continualRetestSettingsBaseSchema.shape))
  .extend({
    // Reads stay lenient up to the served ceiling; writes keep the lane's cap.
    min_dethrone_confirmations: z.number().int().min(2).max(MAX_MIN_DETHRONE_CONFIRMATIONS),
  })
  .superRefine(checkCohortCeiling)
  .superRefine(checkSeasonDuelSeeds)
  .superRefine(checkIdleRotationDuelSeeds)

export const continualRetestSettingsRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: continualRetestSettingsSchema,
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
})

export const ledgerPinStatusSchema = z.object({
  epoch_index: z.number().int().nonnegative(),
  last_epoch_block: z.number().int().nonnegative(),
  pinned_block: z.number().int().nonnegative(),
  pinned_at: z.string(),
  bench_version: z.number().int().positive(),
  ledger_digest: z.string().regex(/^[0-9a-f]{64}$/),
  entry_count: z.number().int().nonnegative(),
  champion_agent_id: z.string().uuid().nullable().default(null),
  incumbent_agent_id: z.string().uuid().nullable().default(null),
})

const ledgerActorSchema = z.object({
  agent_id: z.string().uuid(),
  miner_hotkey: z.string().min(1).max(64),
  agent_name: z.string().nullable().default(null),
  agent_version: z.number().int().positive().nullable().default(null),
})

export const ledgerEpochSnapshotsSchema = z.object({
  generated_at: z.string(),
  mode: z.enum(['epoch', 'live']),
  count: z.number().int().nonnegative(),
  epochs: z.array(
    z.object({
      epoch_index: z.number().int().nonnegative(),
      last_epoch_block: z.number().int().nonnegative(),
      pinned_block: z.number().int().nonnegative(),
      pinned_at: z.string(),
      bench_version: z.number().int().positive(),
      entry_count: z.number().int().nonnegative(),
      ledger_digest: z.string().regex(/^[0-9a-f]{64}$/),
      crown_mode: z.literal('incumbent').nullable().default(null),
      champion: ledgerActorSchema.nullable().default(null),
      incumbent: ledgerActorSchema.nullable().default(null),
      crown_changed: z.boolean().default(false),
      recipients: z.array(
        ledgerActorSchema.extend({
          role: z.enum(['champion', 'joint_champion', 'tail']),
          share_of_miner_pool: z.number().positive().max(1),
        }),
      ),
    }),
  ),
})

export const effectiveContinualRetestSettingsSchema = z.object({
  revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: continualRetestSettingsSchema,
  checksum: z.string().regex(/^(?:[0-9a-f]{64})?$/),
  source: z.enum(['revision', 'default']),
  fleet_protocol_ready: z.boolean(),
  aggregate_active: z.boolean(),
  tie_weighting_fleet_ready: z.boolean().default(false),
  tie_weighting_active: z.boolean().default(false),
  statistical_band_fleet_ready: z.boolean().default(false),
  statistical_band_active: z.boolean().default(false),
  statistical_band_required_protocol: z.number().int().default(29),
  crown_gate_fleet_ready: z.boolean().default(false),
  crown_gate_active: z.boolean().default(false),
  crown_gate_required_protocol: z.number().int().positive().default(34),
  crown_duel_fleet_ready: z.boolean().default(false),
  crown_duel_active: z.boolean().default(false),
  crown_duel_required_protocol: z.number().int().positive().default(35),
  crown_incumbent_fleet_ready: z.boolean().default(false),
  crown_incumbent_active: z.boolean().default(false),
  crown_incumbent_required_protocol: z.number().int().positive().default(27),
  ledger_pin: ledgerPinStatusSchema.nullable().default(null),
  max_age_seconds: z.number().nonnegative(),
  open_rollout_desired_version: z.number().int().positive().nullable().default(null),
  rollout_standdown_active: z.boolean().default(false),
  // Bounds and field depth come from the platform rather than being hardcoded
  // here, so this page cannot drift into offering a cohort the platform refuses.
  emission_set_size: z.number().int().positive().default(EMISSION_SET_SIZE),
  max_retest_cohort_size: z.number().int().positive().default(MAX_RETEST_COHORT_SIZE),
  max_retest_eligibility_z: z.number().positive().default(MAX_RETEST_ELIGIBILITY_Z),
  eligible_agent_count: z.number().int().nonnegative().nullable().default(null),
  // What the ranking actually admitted once ties at the cutoff were absorbed,
  // as against `retest_cohort_size`, which is what the operator asked for. The
  // two differ only in `statistical` mode and that difference is the whole
  // point of the mode, so it belongs on the page rather than in validator logs.
  resolved_cohort_size: z.number().int().nonnegative().nullable().default(null),
})

export const continualRetestSettingsControlSchema = z.object({
  current: z.array(continualRetestSettingsRevisionSchema),
  history: z.array(continualRetestSettingsRevisionSchema),
  default: continualRetestSettingsSchema,
  effective: effectiveContinualRetestSettingsSchema,
})

export type ContinualRetestSettingsWrite = z.infer<typeof continualRetestSettingsWriteSchema>

/**
 * The policy fields the platform grew after this page first shipped.
 *
 * Backroom and the platform deploy separately, so every one of these can be
 * absent from the build actually answering. Reading defaults them in so the
 * page still renders, which means the parsed policy cannot tell "the lane
 * rescores five" from "this build has never heard of the field". Only the raw
 * payload can, and the write path needs that difference: the platform request
 * model forbids unknown fields, so sending one it does not carry fails the
 * whole revision with a bare 422 — taking down the aggregate mode, the idle
 * switch, and the stand-down policy, which that build understands perfectly
 * well.
 *
 * `legacyValue` is what the field is worth on a build that lacks it — the
 * setting under which dropping the field from the request changes nothing.
 * Adding the next platform field means adding one entry here, not another pair
 * of bespoke helpers.
 */
type ContinualRetestExtendedFieldSpec = {
  field: keyof ContinualRetestSettingsWrite
  /** Noun phrase for the operator-facing refusal. */
  label: string
  legacyValue: (bounds: { emission_set_size: number; max_retest_cohort_size: number }) => unknown
  /** What a build without the field does instead. */
  legacyBehaviour: (bounds: {
    emission_set_size: number
    max_retest_cohort_size: number
  }) => string
}

export const CONTINUAL_RETEST_EXTENDED_FIELDS: ReadonlyArray<ContinualRetestExtendedFieldSpec> = [
  {
    field: 'crown_gate_mode',
    label: 'a shared-seed crown gate',
    legacyValue: () => 'disabled',
    legacyBehaviour: () =>
      'any challenger that clears the band takes the crown, even with no shared-seed confirmations',
  },
  {
    field: 'crown_duel_mode',
    label: 'a sequential title duel',
    legacyValue: () => 'disabled',
    legacyBehaviour: () =>
      'the crown moves on one season of shared seeds under the capped fixed-z band',
  },
  {
    field: 'min_dethrone_confirmations',
    label: 'a dethrone confirmation minimum',
    legacyValue: () => DEFAULT_MIN_DETHRONE_CONFIRMATIONS,
    legacyBehaviour: () => 'the crown is not gated on shared-seed confirmations',
  },
  {
    field: 'champion_standing_rank',
    label: 'a champion standing rule',
    legacyValue: () => DEFAULT_CHAMPION_STANDING_RANK,
    legacyBehaviour: () => 'the champion keeps the crown at any official rank',
  },
  {
    field: 'statistical_band_mode',
    label: 'a capped KOTH statistical band',
    legacyValue: () => 'disabled',
    legacyBehaviour: () => 'the historical statistical bands remain in effect',
  },
  {
    field: 'tie_weighting_mode',
    label: 'a tie-aware weight policy',
    legacyValue: () => 'disabled',
    legacyBehaviour: () => 'fixed KOTH rank shares remain in effect',
  },
  {
    field: 'ledger_pin_mode',
    label: 'an epoch-pinned ledger mode',
    // A build without the field serves the time-based read on every poll.
    legacyValue: () => 'live',
    legacyBehaviour: () =>
      'validators keep folding a live time-based ledger read, so a ledger change can split the fleet',
  },
  {
    field: 'crown_incumbent_mode',
    label: 'a crown incumbency policy',
    legacyValue: () => 'disabled',
    legacyBehaviour: () =>
      'the fold re-derives the champion from the earliest lineage on every read',
  },
  {
    field: 'retest_cohort_size',
    label: 'a retest cohort size',
    legacyValue: (bounds) => bounds.emission_set_size,
    legacyBehaviour: (bounds) =>
      `the lane rescores the emission set (top ${bounds.emission_set_size})`,
  },
  {
    field: 'wave_membership',
    label: 'a wave membership policy',
    // A build without the field is the pre-#489 fold, which is `strict`.
    legacyValue: () => 'strict',
    legacyBehaviour: () =>
      'the fold intersects over every current emission-set member (strict)',
  },
  {
    field: 'retest_eligibility_mode',
    label: 'a retest eligibility mode',
    legacyValue: () => 'fixed',
    legacyBehaviour: () => 'the cohort cuts at exactly the configured rank (fixed)',
  },
  {
    field: 'retest_eligibility_z',
    label: 'a tie-tolerance band',
    // There is no band to widen on such a build, so only the shipped width is
    // a request it can honour by omission.
    legacyValue: () => DEFAULT_RETEST_ELIGIBILITY_Z,
    legacyBehaviour: () => 'no tie band is applied at the cutoff at all',
  },
  {
    field: 'retest_cohort_max_size',
    label: 'a cohort ceiling',
    // Without a tie band nothing can push the cohort past the rank cutoff, so
    // the ceiling never binds and asking for the ceiling itself is a no-op.
    legacyValue: (bounds) => bounds.max_retest_cohort_size,
    legacyBehaviour: (bounds) =>
      `the cohort can never exceed the rank cutoff, capped at ${bounds.max_retest_cohort_size}`,
  },
  {
    field: 'wave_cadence_tempos',
    label: 'tempo-aligned wave pacing',
    legacyValue: () => 0,
    legacyBehaviour: () => 'a new shared seed opens as soon as the previous wave completes',
  },
  {
    field: 'wave_seeds_per_window',
    label: 'a per-window wave seed budget',
    legacyValue: () => DEFAULT_WAVE_SEEDS_PER_WINDOW,
    legacyBehaviour: () => 'waves are not paced per window',
  },
  {
    field: 'retest_mode',
    label: 'season title duels',
    legacyValue: () => 'continual',
    legacyBehaviour: () =>
      'the lane walks every cohort member to the elastic shared-seed target',
  },
  {
    field: 'season_duel_seeds',
    label: 'a season duel seed count',
    legacyValue: () => DEFAULT_SEASON_DUEL_SEEDS,
    legacyBehaviour: () => 'there are no season duels',
  },
  {
    field: 'season_duel_rotation_seeds',
    label: 'season-seeded rotation re-scores',
    legacyValue: () => false,
    legacyBehaviour: () => 'rotation re-scores keep their canonical seeds',
  },
  {
    field: 'idle_rotation_duel_seeds',
    label: 'duel seeds for idle-lane rotation re-scores',
    legacyValue: () => 'off',
    legacyBehaviour: () => 'idle-lane rotation re-scores keep their canonical seeds',
  },
]

export type ContinualRetestFieldSupport = Record<string, boolean>

/** Which of the extended fields the platform behind this page actually carries. */
export function continualRetestFieldSupport(payload: unknown): ContinualRetestFieldSupport {
  let settings: Record<string, unknown> | null = null
  if (typeof payload === 'object' && payload !== null) {
    const effective = (payload as { effective?: unknown }).effective
    if (typeof effective === 'object' && effective !== null) {
      const candidate = (effective as { settings?: unknown }).settings
      if (typeof candidate === 'object' && candidate !== null) {
        settings = candidate as Record<string, unknown>
      }
    }
  }
  return Object.fromEntries(
    CONTINUAL_RETEST_EXTENDED_FIELDS.map((spec) => [
      spec.field,
      settings !== null && settings[spec.field] !== undefined,
    ]),
  )
}

/** Whether the platform this page is talking to accepts a retest cohort size. */
export function platformSupportsRetestCohortSize(payload: unknown): boolean {
  return continualRetestFieldSupport(payload).retest_cohort_size
}

/** Parse the platform payload and record what its contract actually carries. */
export function parseContinualRetestSettingsControl(payload: unknown) {
  const field_support = continualRetestFieldSupport(payload)
  return {
    ...continualRetestSettingsControlSchema.parse(payload),
    field_support,
    // Retained because it is part of the MCP read contract; derived rather than
    // probed separately so it cannot drift from the generic support map.
    cohort_sizing_supported: field_support.retest_cohort_size,
  }
}

/**
 * The settings block to put on the wire, given what the platform accepts.
 *
 * Dropping unsupported fields unconditionally would re-open the silent reset
 * the write schema exists to prevent, so an operator who actually asked for a
 * different policy is told the platform cannot do it yet rather than being
 * quietly answered with the default. A request that matches what the build
 * already does is not a change worth failing over: the field comes off and the
 * rest of the policy writes normally.
 */
export function continualRetestSettingsForPlatform(
  settings: ContinualRetestSettingsWrite,
  control: {
    field_support: ContinualRetestFieldSupport
    effective: { emission_set_size: number; max_retest_cohort_size?: number }
  },
) {
  const bounds = {
    emission_set_size: control.effective.emission_set_size,
    max_retest_cohort_size: control.effective.max_retest_cohort_size ?? MAX_RETEST_COHORT_SIZE,
  }
  const wire: Record<string, unknown> = { ...settings }
  const refusals: Array<string> = []

  for (const spec of CONTINUAL_RETEST_EXTENDED_FIELDS) {
    if (control.field_support[spec.field]) continue
    const requested = settings[spec.field]
    if (requested === spec.legacyValue(bounds)) {
      delete wire[spec.field]
      continue
    }
    refusals.push(
      `This platform build does not accept ${spec.label} yet, so ${spec.legacyBehaviour(bounds)}. Deploy a platform that carries \`${spec.field}\`, then ask for ${JSON.stringify(requested)} again.`,
    )
  }

  if (refusals.length > 0) throw new Error(refusals.join(' '))
  return wire
}

export const setContinualRetestSettingsInputSchema = z.object({
  scope: z.literal(CONTINUAL_RETEST_SETTINGS_SCOPE).default(CONTINUAL_RETEST_SETTINGS_SCOPE),
  expectedRevision: z.number().int().nonnegative(),
  settings: continualRetestSettingsWriteSchema,
  reason: auditReasonSchema(8),
  confirmation: z.literal(CONTINUAL_RETEST_CONFIRMATION),
})

export type ContinualRetestSettingsControl = ReturnType<
  typeof parseContinualRetestSettingsControl
>

// SN118 validator queue policy.
//
// Platform-owned, stored as an append-only revision and resolved when the
// scheduler hands out work, so cohort sizing, the validator lane cycle, and
// previous-generation carryover all change with no platform redeploy. Two
// different lifetimes live in one policy:
//
//   * `rescore_cohort_size` and `priority_cohort_size` are next-rollout
//     policy. The platform reads them once when a benchmark rollout starts and
//     freezes them onto the rollout row, so a change never resizes an
//     in-flight rollout.
//   * `lane_cycle_size` and `fresh_submission_slots` are live, but the
//     platform refuses them while a benchmark rollout is open. The lane
//     counter is "completed jobs since rollout start, mod N", so changing N
//     mid-rollout discontinuously reassigns validators between the fresh and
//     cohort lanes.
//
// The bounds below mirror the platform's own validation so operator input it
// would reject never reaches the admin API, but the platform stays the
// authority: its 409/422 detail text is surfaced verbatim.
export const QUEUE_POLICY_SETTINGS_SCOPE = '*'
export const QUEUE_POLICY_CONFIRMATION = 'APPLY QUEUE POLICY SETTINGS'

export const prevGenCarryoverDedupeScopeSchema = z.enum(['coldkey', 'hotkey', 'none'])

// Ships disabled. Turning it on admits previous-generation submissions that can
// never finalize on their own, because nobody will ever issue the third
// prior-version score once the new version activates.
export const PREV_GEN_CARRYOVER_DEFAULT = {
  enabled: false,
  max_agents: 10,
  min_score_count: 2,
  include_exhausted: false,
  dedupe_scope: 'coldkey',
  require_cohort_complete: true,
  require_desired_era_drained: true,
} as const

export const prevGenCarryoverSchema = z.object({
  enabled: z.boolean().default(PREV_GEN_CARRYOVER_DEFAULT.enabled),
  max_agents: z.number().int().min(1).max(50).default(PREV_GEN_CARRYOVER_DEFAULT.max_agents),
  // 2 admits only submissions that already hold two of three scores, so they
  // have demonstrated they can run. 0 also admits never-ticketed ones.
  min_score_count: z
    .number()
    .int()
    .min(0)
    .max(2)
    .default(PREV_GEN_CARRYOVER_DEFAULT.min_score_count),
  include_exhausted: z.boolean().default(PREV_GEN_CARRYOVER_DEFAULT.include_exhausted),
  // coldkey: a miner who has already submitted something newer under the same
  // coldkey does not get their older stranded submissions scored.
  dedupe_scope: prevGenCarryoverDedupeScopeSchema.default(
    PREV_GEN_CARRYOVER_DEFAULT.dedupe_scope,
  ),
  require_cohort_complete: z
    .boolean()
    .default(PREV_GEN_CARRYOVER_DEFAULT.require_cohort_complete),
  // Both previous-generation lanes wait for the desired era to have nothing
  // leasable. Note what that does NOT mean: "nothing leasable this instant" is
  // not "the new era is finished", because owner serialization and the
  // one-ticket-per-(agent, version, validator) rule empty the leasable set
  // while the queue behind it is still long.
  require_desired_era_drained: z
    .boolean()
    .default(PREV_GEN_CARRYOVER_DEFAULT.require_desired_era_drained),
  // `allow_retired_era_backfill` used to sit here. It is GONE, not defaulted
  // off, and it must not come back: benchmark versions below 7 are retired and
  // the platform now refuses them in the schema (CHECK constraints on the score
  // ledgers plus a `validator_tickets` lease trigger). See ditto-platform's
  // `MIN_SCOREABLE_BENCH_VERSION`.
  //
  // Removing it here is required, not cosmetic. The Platform ignores additive
  // fields for rolling compatibility, so retaining the retired key would look
  // accepted to an old client even though it can no longer affect policy.
})

// The write half of `prevGenCarryoverSchema`. The platform stores the carryover
// block whole and names every omitted key back (`prev_gen_carryover is stored
// whole too; missing [...]`), so a default that is convenient on the read path
// is a silent policy rewrite on the write path.
export const prevGenCarryoverWriteSchema = prevGenCarryoverSchema.extend({
  enabled: z.boolean(),
  max_agents: z.number().int().min(1).max(50),
  min_score_count: z.number().int().min(0).max(2),
  include_exhausted: z.boolean(),
  dedupe_scope: prevGenCarryoverDedupeScopeSchema,
  require_cohort_complete: z.boolean(),
  require_desired_era_drained: z.boolean(),
})

export const QUEUE_POLICY_DEFAULT_FRESH_SUBMISSION_SLOTS = [0, 1, 3]

// How many of one owner's submissions may hold live leases at once, on the
// allocator's last-resort pass only. Mirrors the platform's
// MIN/MAX/DEFAULT_OWNER_CONCURRENT_SUBMISSIONS exactly.
export const OWNER_CONCURRENT_SUBMISSION_MIN = 1
export const OWNER_CONCURRENT_SUBMISSION_MAX = 3
export const OWNER_CONCURRENT_SUBMISSION_DEFAULT = 2

export const SIMILARITY_CONCURRENT_SUBMISSION_MIN = 1
export const SIMILARITY_CONCURRENT_SUBMISSION_MAX = 3
export const SIMILARITY_CONCURRENT_SUBMISSION_DEFAULT = 1
export const SIMILARITY_THRESHOLD_MIN = 0.7
export const SIMILARITY_THRESHOLD_MAX = 1
export const SIMILARITY_BUDGET_DEFAULT = {
  enabled: true,
  concurrent_submission_limit: SIMILARITY_CONCURRENT_SUBMISSION_DEFAULT,
  jaccard_threshold: 0.9,
  containment_threshold: 0.95,
} as const

// Screener review scope that held the top-five integrity double-check posture.
// The queue-policy switch that used it was retired with source review
// (2026-11-07); revisions already stored in this scope stay readable.
export const INTEGRITY_DOUBLE_CHECK_SCOPE = 'integrity-double-check'

const similarityBudgetSchema = z.object({
  enabled: z.boolean().default(true),
  concurrent_submission_limit: z
    .number()
    .int()
    .min(SIMILARITY_CONCURRENT_SUBMISSION_MIN)
    .max(SIMILARITY_CONCURRENT_SUBMISSION_MAX)
    .default(SIMILARITY_CONCURRENT_SUBMISSION_DEFAULT),
  jaccard_threshold: z
    .number()
    .min(SIMILARITY_THRESHOLD_MIN)
    .max(SIMILARITY_THRESHOLD_MAX)
    .default(0.9),
  containment_threshold: z
    .number()
    .min(SIMILARITY_THRESHOLD_MIN)
    .max(SIMILARITY_THRESHOLD_MAX)
    .default(0.95),
})

const similarityBudgetWriteSchema = similarityBudgetSchema.extend({
  enabled: z.boolean(),
  concurrent_submission_limit: z
    .number()
    .int()
    .min(SIMILARITY_CONCURRENT_SUBMISSION_MIN)
    .max(SIMILARITY_CONCURRENT_SUBMISSION_MAX),
  jaccard_threshold: z.number().min(SIMILARITY_THRESHOLD_MIN).max(SIMILARITY_THRESHOLD_MAX),
  containment_threshold: z
    .number()
    .min(SIMILARITY_THRESHOLD_MIN)
    .max(SIMILARITY_THRESHOLD_MAX),
})

export const lineageReferenceModeSchema = z.enum([
  'same_owner_version',
  'same_owner',
  'released_base',
])

const queuePolicySettingsBaseSchema = z.object({
  rescore_cohort_size: z.number().int().min(5).max(25).default(10),
  priority_cohort_size: z.number().int().min(5).max(25).default(5),
  lane_cycle_size: z.number().int().min(2).max(12).default(4),
  // Which positions in the lane cycle serve a fresh submission instead of a
  // rollout-cohort job. The default of three fresh slots in a four-job cycle
  // is three fresh-submission jobs per one cohort job per validator.
  fresh_submission_slots: z
    .array(z.number().int().nonnegative())
    .default([...QUEUE_POLICY_DEFAULT_FRESH_SUBMISSION_SLOTS]),
  // Declared because the platform HAS it. Omitting it is not neutral: the
  // platform's `_require_complete_policy` names every missing key, so while
  // this field was absent here `z.object` stripped it from every body and the
  // platform 422'd every write. That is the same failure `require_desired_era_
  // drained` had, one field over -- the board must describe exactly what the
  // platform accepts, no less and no more.
  owner_concurrent_submission_limit: z
    .number()
    .int()
    .min(OWNER_CONCURRENT_SUBMISSION_MIN)
    .max(OWNER_CONCURRENT_SUBMISSION_MAX)
    .default(OWNER_CONCURRENT_SUBMISSION_DEFAULT),
  // The platform stores this block whole. Keep read defaults for additive
  // client-first deployment, but require every nested field on writes so an
  // older Backroom cannot silently reset a live threshold.
  similarity_budget: similarityBudgetSchema.default(SIMILARITY_BUDGET_DEFAULT),
  // No `deferred_source_review`: it gated only source review, which is
  // retired. Revisions stored before 2026-11-07 still carry the block, and
  // `z.object` strips it on read; the platform ignores it on write.
  // `provisional_contender_lane_size` deliberately absent: the platform's
  // policy model does not have that field and forbids extras, so declaring it
  // here (with a default, no less) put a value in every body we sent that the
  // platform would refuse. The contender lane is not operator policy yet --
  // its size feeds three consumers, one of which disagrees with the allocator
  // about who a miner is -- and this board must describe what the platform
  // actually accepts, nothing more.
  prev_gen_carryover: prevGenCarryoverSchema.default(PREV_GEN_CARRYOVER_DEFAULT),
  // Which already-screened artifact a screening attempt may be diffed
  // against: the same hotkey's prior version only (default), also a same-
  // coldkey earlier upload, or also a declared released public base.
  lineage_reference_mode: lineageReferenceModeSchema.default('same_owner_version'),
})

const refineQueuePolicyCoherence = (
  value: z.infer<typeof queuePolicySettingsBaseSchema>,
  context: z.RefinementCtx,
) => {
    if (value.priority_cohort_size > value.rescore_cohort_size) {
      context.addIssue({
        code: 'custom',
        message: 'priority_cohort_size must be at most rescore_cohort_size',
        path: ['priority_cohort_size'],
      })
    }
    const slots = value.fresh_submission_slots
    if (new Set(slots).size !== slots.length) {
      context.addIssue({
        code: 'custom',
        message: 'fresh_submission_slots must be unique lane positions',
        path: ['fresh_submission_slots'],
      })
    }
    if (slots.some((slot) => slot >= value.lane_cycle_size)) {
      context.addIssue({
        code: 'custom',
        message: `every fresh_submission_slots entry must be a lane position in [0, ${value.lane_cycle_size})`,
        path: ['fresh_submission_slots'],
      })
    }
    // The fresh lane can never be empty: that floor is what stops new miners
    // from being starved. It can never be the whole cycle either, or no
    // rollout cohort job is ever served.
    if (slots.length < 1) {
      context.addIssue({
        code: 'custom',
        message: 'fresh_submission_slots needs at least one slot so new miners are never starved',
        path: ['fresh_submission_slots'],
      })
    }
    if (slots.length > value.lane_cycle_size - 1) {
      context.addIssue({
        code: 'custom',
        message: `fresh_submission_slots must leave at least one cohort slot, so at most ${
          value.lane_cycle_size - 1
        } of ${value.lane_cycle_size}`,
        path: ['fresh_submission_slots'],
      })
    }
}

// The read half. Defaults keep this page rendering against a platform that
// predates a field, and let `parse({})` stand in for "no revision yet".
export const queuePolicySettingsSchema =
  queuePolicySettingsBaseSchema.superRefine(refineQueuePolicyCoherence)

// The write half. Every field is required, because a revision stores the WHOLE
// policy: an omitted key is not "leave it alone", it is a write of the shipped
// default. With defaults on the write path an MCP caller sending only
// `{lane_cycle_size: 6}` silently reset every other knob -- and
// `expectedRevision` cannot catch it, because they do hold the current
// revision, they just under-specified the body. Same reasoning as
// `continualRetestSettingsWriteSchema`.
export const queuePolicySettingsWriteSchema = queuePolicySettingsBaseSchema
  .extend({
    rescore_cohort_size: z.number().int().min(5).max(25),
    priority_cohort_size: z.number().int().min(5).max(25),
    lane_cycle_size: z.number().int().min(2).max(12),
    fresh_submission_slots: z.array(z.number().int().nonnegative()),
    owner_concurrent_submission_limit: z
      .number()
      .int()
      .min(OWNER_CONCURRENT_SUBMISSION_MIN)
      .max(OWNER_CONCURRENT_SUBMISSION_MAX),
    similarity_budget: similarityBudgetWriteSchema,
    prev_gen_carryover: prevGenCarryoverWriteSchema,
    lineage_reference_mode: lineageReferenceModeSchema,
  })
  .superRefine(refineQueuePolicyCoherence)

export const queuePolicySettingsRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: queuePolicySettingsSchema,
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
})

export const effectiveQueuePolicySettingsSchema = z.object({
  revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: queuePolicySettingsSchema,
  // Revision 0 is the shipped default. It was never written to a row, so it
  // carries no checksum.
  checksum: z.string().regex(/^(?:[0-9a-f]{64})?$/),
  source: z.enum(['revision', 'default']),
  // What an open benchmark rollout froze at its start, which is what is
  // actually governing right now regardless of the settings above.
  open_rollout_desired_version: z.number().int().positive().nullable().default(null),
  open_rollout_rescore_cohort_target: z.number().int().nonnegative().nullable().default(null),
  open_rollout_priority_cohort_target: z.number().int().nonnegative().nullable().default(null),
  open_rollout_overrides_setting: z.boolean().default(false),
  // Fields the platform will refuse while that rollout stays open.
  rollout_locked_fields: z.array(z.string()).default([]),
  // Whether that lock is actually ACTIVE. `rollout_locked_fields` is a
  // constant -- always the same two names regardless of rollout state -- so it
  // can never answer "is a rollout open right now?". This boolean is the only
  // field that can, and it was being stripped, which is why the MCP tool text
  // and the 409 recovery copy both pointed operators at a list that never
  // changes.
  rollout_is_open: z.boolean().default(false),
  // The platform-advertised cohort bounds. Read them rather than trusting the
  // 5/25 hardcoded above, so a platform-side widening is visible here without
  // a backroom deploy.
  min_cohort_size: z.number().int().positive().default(5),
  max_cohort_size: z.number().int().positive().default(25),
})

export const queuePolicySettingsControlSchema = z.object({
  current: z.array(queuePolicySettingsRevisionSchema),
  history: z.array(queuePolicySettingsRevisionSchema),
  default: queuePolicySettingsSchema,
  effective: effectiveQueuePolicySettingsSchema,
})

export const setQueuePolicySettingsInputSchema = z.object({
  scope: z.literal(QUEUE_POLICY_SETTINGS_SCOPE).default(QUEUE_POLICY_SETTINGS_SCOPE),
  expectedRevision: z.number().int().nonnegative(),
  settings: queuePolicySettingsWriteSchema,
  reason: auditReasonSchema(8),
  confirmation: z.literal(QUEUE_POLICY_CONFIRMATION),
})

export type QueuePolicySettings = z.infer<typeof queuePolicySettingsSchema>
export type QueuePolicySettingsControl = z.infer<typeof queuePolicySettingsControlSchema>

// SN118 hosted inference admission policy.
//
// The two per-grant chat allowances plus both three-level hosted concurrency
// hierarchies are stored by the platform as one append-only revision and
// refreshed into the admission path every five seconds.
//
// Both budgets are stamped onto a grant when the grant is MINTED and read from
// the grant's own row thereafter, so a revision governs the next lease and can
// never retroactively exhaust one already in flight. Chat and embedding
// concurrency AND request-per-minute limits are enforced at admission instead,
// which makes either per-ticket value a live emergency brake: the platform
// answers a concurrency or RPM decline with the same 503 + Retry-After, so a
// validator holding a ticket backs off rather than discarding the run. RPM
// used to be boot-time only; 8-wide tickets then died as inference_lane_saturated
// on the 240/min cap while concurrency peaks looked idle.
//
// Every bound below mirrors ditto-platform's MAX_* constants, which are the same
// constants its boot-time `check_config` enforces -- deliberately identical, so
// this board can never accept a number the next platform restart would refuse.
export const INFERENCE_CONCURRENCY_SCOPE = '*'
export const INFERENCE_CONCURRENCY_CONFIRMATION = 'APPLY INFERENCE CONCURRENCY SETTINGS'
export const RUNTIME_PROFILE_CONFIRMATION = 'CAPTURE RUNTIME PROFILE'

const inferenceRequestKindSchema = z.enum(['chat', 'embedding', 'decision', 'seed_chat'])
const runtimeProfileTargetSchema = z.enum(['platform-relay-1', 'platform-relay-2'])
const runtimeProfileTypeSchema = z.enum(['cpu', 'heap', 'allocs', 'goroutine'])

// Grant creation cohorts contain lifetime counters, not service-period invoices.
export const inferenceGrantCostsSchema = z.object({
  observed_at: z.string(),
  window_start: z.string(),
  window_end: z.string(),
  aggregation_basis: z.literal('grant_created_at_full_lifetime'),
  provider_bill_reconciled: z.literal(false),
  total_cost_microusd: z.number().int().nonnegative(),
  platform_actual_cost_microusd: z.number().int().nonnegative().default(0),
  miner_billed_seed_cost_microusd: z.number().int().nonnegative().default(0),
  ledger_cost_microusd: z.number().int().nonnegative().default(0),
  unclassified_cost_microusd: z.number().int().nonnegative(),
  grants: z.number().int().nonnegative(),
  unclassified_grants: z.number().int().nonnegative(),
  groups: z.array(z.object({
    purpose: z.string(), classification_basis: z.string(), bench_version: z.number().int(),
    grants: z.number().int().nonnegative(), chat_calls: z.number().int().nonnegative(),
    prompt_tokens: z.number().int().nonnegative(), completion_tokens: z.number().int().nonnegative(),
    chat_cost_microusd: z.number().int().nonnegative(), embedding_calls: z.number().int().nonnegative(),
    embedding_tokens: z.number().int().nonnegative(), embedding_cost_microusd: z.number().int().nonnegative(),
    decision_calls: z.number().int().nonnegative().default(0),
    decision_tokens: z.number().int().nonnegative().default(0),
    decision_cost_microusd: z.number().int().nonnegative().default(0),
    seed_calls: z.number().int().nonnegative().default(0),
    seed_prompt_tokens: z.number().int().nonnegative().default(0),
    seed_completion_tokens: z.number().int().nonnegative().default(0),
    seed_cost_microusd: z.number().int().nonnegative().default(0),
    platform_seed_cost_microusd: z.number().int().nonnegative().default(0),
    miner_seed_cost_microusd: z.number().int().nonnegative().default(0),
    platform_actual_cost_microusd: z.number().int().nonnegative().default(0),
    ledger_cost_microusd: z.number().int().nonnegative().default(0),
  })),
})

// Per-run ledger cost for sizing the cost ceiling (#3271): leases that ended in
// the window, per bench version. Ledger cost is list price, never the bill.
const microusdOrNullSchema = z.number().int().nonnegative().nullable()

export const inferenceLedgerCostDistributionSchema = z.object({
  observed_at: z.string(),
  window_start: z.string(),
  window_end: z.string(),
  aggregation_basis: z.literal('grant_expires_at_ended_leases'),
  run_cost_ceiling_microusd: microusdOrNullSchema,
  cost_ceiling_mode: z.enum(['off', 'shadow', 'enforce']),
  case_cost_report_microusd: microusdOrNullSchema,
  benches: z.array(z.object({
    bench_version: z.number().int(),
    grants: z.number().int().nonnegative(),
    unbooked_grants: z.number().int().nonnegative(),
    p50_microusd: microusdOrNullSchema,
    p95_microusd: microusdOrNullSchema,
    p99_microusd: microusdOrNullSchema,
    max_microusd: microusdOrNullSchema,
    total_microusd: z.number().int().nonnegative(),
    shadow_grants: z.number().int().nonnegative(),
    enforce_grants: z.number().int().nonnegative(),
    would_decline: z.number().int().nonnegative(),
    grants_with_would_decline: z.number().int().nonnegative(),
    cost_wall_grants: z.number().int().nonnegative(),
  } satisfies PlatformResponseShape<GeneratedInferenceLedgerCostBench>)),
})

export const inferenceRuntimeMetricsSchema = z.object({
  observed_at: z.string(),
  settings_revision: z.number().int().nonnegative(),
  settings_checksum: z.string(),
  lanes: z.array(
    z.object({
      request_kind: inferenceRequestKindSchema,
      active_requests: z.number().int().nonnegative(),
      live_grants: z.number().int().nonnegative(),
      stale_started_requests: z.number().int().nonnegative(),
      per_ticket_limit: z.number().int().positive(),
      per_validator_limit: z.number().int().positive(),
      global_limit: z.number().int().positive(),
      per_ticket_rpm_limit: z.number().int().positive(),
      per_validator_rpm_limit: z.number().int().positive(),
      global_rpm_limit: z.number().int().positive(),
      peak_per_ticket_concurrency_60m: z.number().int().nonnegative(),
      peak_per_validator_concurrency_60m: z.number().int().nonnegative(),
      peak_global_concurrency_60m: z.number().int().nonnegative(),
    }),
  ),
  windows: z.array(
    z.object({
      window_seconds: z.number().int().positive(),
      request_kind: inferenceRequestKindSchema,
      calls: z.number().int().nonnegative(),
      calls_per_second: z.number().nonnegative(),
      tokens: z.number().int().nonnegative(),
      tokens_per_second: z.number().nonnegative(),
      completed: z.number().int().nonnegative(),
      failed: z.number().int().nonnegative(),
      canceled: z.number().int().nonnegative(),
      timed_out: z.number().int().nonnegative(),
      latency_p50_ms: z.number().int().nonnegative().nullable(),
      latency_p95_ms: z.number().int().nonnegative().nullable(),
      latency_max_ms: z.number().int().nonnegative().nullable(),
      peak_global_concurrency: z.number().int().nonnegative(),
    }),
  ),
  relays: z.array(
    z.object({
      target: runtimeProfileTargetSchema,
      status: z.enum(['ok', 'unavailable']),
      source_revision: z.string().nullable().optional(),
      checked_out_revision: z.string().nullable().optional(),
      revision_drift: z.boolean().nullable().optional(),
      process_started_at: z.string().nullable().optional(),
      capacity_declines: z.record(z.string(), z.number().int().nonnegative()).default({}),
      danilabs_binding: z.object({
        key_present: z.boolean(),
        router_competition: z.boolean(),
        scope: z.enum(['unset_or_invalid', 'canary', 'fleet']),
        deadline: z.string().nullable().optional(),
      }).nullable().optional(),
      error: z.string().nullable().optional(),
    }),
  ),
})

// Which door the call went through, derived by the platform from the lane and
// `fallback_phase`: chat phase 0 is the OpenRouter aggregate route and phase 1
// the reserved `reliable` route; on the embedding lane phase 0 is the direct
// provider call and phase 1 the OpenRouter fallback. `ditto-router` is the
// dogfood lane, which picks its own upstream and never reports it.
const inferenceGatewaySchema = z.enum(['openrouter', 'reliable', 'direct', 'ditto-router'])

// How much the ledger actually knows about `upstream_route`. ONLY
// `confirmed_selected` means "this upstream served the call": it is the single
// selected endpoint parsed out of router metadata on a COMPLETED chat row.
// `last_attempted` is the last upstream a FAILED chat row was sent to, which is
// evidence and not a route. `configured` is the relay's pinned embedding
// provider, stamped before the call and never observed. The remaining three
// always arrive with `upstream_route: null` -- `router_internal` (the Ditto
// Router chose and did not say), `unknown` (the column was NULL, the usual case
// for a failure whose provider returned no metadata), and `unrecognized` (a
// value was present but was not a plain bounded identifier, so the platform
// refused to render it).
const inferenceRouteBasisSchema = z.enum([
  'confirmed_selected',
  'last_attempted',
  'configured',
  'router_internal',
  'unknown',
  'unrecognized',
])

const inferenceRateLimitBurstSchema = z.object({
  request_kind: inferenceRequestKindSchema,
  window_seconds: z.number().int().positive(),
  rate_limited_failures: z.number().int().nonnegative(),
  threshold: z.number().int().positive(),
  peak_global_concurrency: z.number().int().nonnegative(),
  global_concurrency_limit: z.number().int().positive(),
  active: z.boolean(),
  tickets_total: z.number().int().nonnegative(),
  tickets_truncated: z.boolean(),
  tickets: z.array(
    z.object({
      agent_id: z.string().uuid(),
      bench_version: z.number().int(),
      validator_hotkey: z.string(),
      slot_id: z.string(),
      ticket_deadline: z.string(),
      rate_limited_failures: z.number().int().positive(),
    }),
  ),
})

export const inferenceFailureTaxonomySchema = z.object({
  observed_at: z.string(),
  window_seconds: z.array(z.number().int().positive()),
  group_limit: z.number().int().positive(),
  lanes: z.array(
    z.object({
      window_seconds: z.number().int().positive(),
      request_kind: inferenceRequestKindSchema,
      calls: z.number().int().nonnegative(),
      settled: z.number().int().nonnegative(),
      completed: z.number().int().nonnegative(),
      failed: z.number().int().nonnegative(),
      canceled: z.number().int().nonnegative(),
      in_flight: z.number().int().nonnegative(),
      timed_out: z.number().int().nonnegative(),
      rate_limited_failures: z.number().int().nonnegative(),
      failure_share: z.number().nonnegative(),
      groups_total: z.number().int().nonnegative(),
      groups_returned: z.number().int().nonnegative(),
      groups_truncated: z.boolean(),
    }),
  ),
  groups: z.array(
    z.object({
      window_seconds: z.number().int().positive(),
      request_kind: inferenceRequestKindSchema,
      model: z.string(),
      gateway: inferenceGatewaySchema,
      upstream_route: z.string().nullable(),
      route_basis: inferenceRouteBasisSchema,
      terminal_error_code: z.string().nullable(),
      upstream_http_status: z.number().int().nullable(),
      calls: z.number().int().nonnegative(),
      completed: z.number().int().nonnegative(),
      failed: z.number().int().nonnegative(),
      canceled: z.number().int().nonnegative(),
      timed_out: z.number().int().nonnegative(),
      openrouter_attempts_max: z.number().int().nonnegative(),
      share_of_settled_calls: z.number().nonnegative(),
    }),
  ),
  // Report-only: `active` is five-minute upstream_http_429 >= the provisional
  // threshold while the local global in-flight peak stayed below its limit.
  // Nothing is enforced, rerouted, or retried on it. Null (not []) when the
  // Platform predates the signal, so a rollout skew never reads as "no burst".
  rate_limit_bursts: z.array(inferenceRateLimitBurstSchema).nullish().default(null),

  // The confirmation lane reads confirmation_inference_requests, which the
  // chat/embedding taxonomy above does not touch at all. Without these fields
  // Zod would strip them and an operator would keep reading a dying lane as a
  // healthy one -- which is exactly what happened through 2026-10.
  confirmation_window_seconds: z.array(z.number().int().positive()).default([]),
  confirmation_lanes: z
    .array(
      z.object({
        window_seconds: z.number().int().positive(),
        lane: z.enum(['reader', 'judge', 'embedding']),
        calls: z.number().int().nonnegative(),
        settled: z.number().int().nonnegative(),
        completed: z.number().int().nonnegative(),
        failed: z.number().int().nonnegative(),
        in_flight: z.number().int().nonnegative(),
        failed_without_provider: z.number().int().nonnegative(),
        failed_without_cost: z.number().int().nonnegative(),
        bundles_with_failure: z.number().int().nonnegative(),
        failed_max_duration_ms: z.number().int().nonnegative(),
        failed_p50_duration_ms: z.number().int().nonnegative(),
        failure_share: z.number().nonnegative(),
      }),
    )
    .default([]),
  confirmation_groups: z
    .array(
      z.object({
        window_seconds: z.number().int().positive(),
        lane: z.enum(['reader', 'judge', 'embedding']),
        model: z.string(),
        upstream_provider: z.string().nullable(),
        provider_basis: z.string(),
        status: z.string(),
        // Why a failed call failed, as the relay recorded it. Without these
        // every confirmation provider failure read "failed, no provider, no
        // cost" and a 5xx could not be told from a timeout or a reset. This
        // object is non-strict, so an undeclared field would be stripped
        // silently and never reach the operator: declare them. Null on
        // completed calls and on failures settled before they were recorded,
        // so a null on a failed group means "unexplained", never "fine".
        failure_kind: z.string().nullable().default(null),
        upstream_http_status: z.number().int().min(100).max(599).nullable().default(null),
        upstream_error_code: z.number().int().min(400).max(599).nullable().default(null),
        receipt_free: z.boolean().nullable().default(null),
        max_upstream_attempts: z.number().int().nonnegative().default(0),
        calls: z.number().int().nonnegative(),
        without_cost: z.number().int().nonnegative(),
        bundles_affected: z.number().int().nonnegative(),
        max_duration_ms: z.number().int().nonnegative(),
        p50_duration_ms: z.number().int().nonnegative(),
      }),
    )
    .default([]),
  // Scoring grants at a run wall per hour/day/week window (#3271): the
  // Platform-side record behind inference_allowance_exhausted. Defaults keep
  // a Platform predating the split readable.
  allowance_window_seconds: z.array(z.number().int().positive()).default([]),
  allowance_walls: z
    .array(z.object({
      window_seconds: z.number().int().positive(),
      grants_at_wall: z.number().int().nonnegative(),
      request: z.number().int().nonnegative(),
      token: z.number().int().nonnegative(),
      cost: z.number().int().nonnegative(),
      unknown: z.number().int().nonnegative(),
    } satisfies PlatformResponseShape<GeneratedInferenceAllowanceWallWindow>))
    .default([]),
})

export const runtimeProfileCaptureInputSchema = z
  .object({
    target: runtimeProfileTargetSchema,
    profileType: runtimeProfileTypeSchema,
    seconds: z.number().int().min(5).max(30).optional(),
    reason: z.string().trim().min(8),
    confirmation: z.literal(RUNTIME_PROFILE_CONFIRMATION),
  })
  .superRefine((value, context) => {
    if (value.profileType === 'cpu' && value.seconds === undefined) {
      context.addIssue({
        code: 'custom',
        path: ['seconds'],
        message: 'seconds is required for a CPU profile',
      })
    }
    if (value.profileType !== 'cpu' && value.seconds !== undefined) {
      context.addIssue({
        code: 'custom',
        path: ['seconds'],
        message: 'seconds is only valid for a CPU profile',
      })
    }
  })

export const runtimeProfileLookupInputSchema = z.object({
  profileId: z.string().uuid(),
})

export const runtimeProfileArtifactSchema = z.object({
  profile_id: z.string().uuid(),
  target: runtimeProfileTargetSchema,
  profile_type: runtimeProfileTypeSchema,
  seconds: z.number().int().min(5).max(30).nullable(),
  source_revision: z.string().length(40),
  checked_out_revision: z.string().length(40),
  revision_drift: z.boolean(),
  actor: z.string(),
  reason: z.string(),
  created_at: z.string(),
  expires_at: z.string(),
  byte_size: z.number().int().nonnegative(),
  sha256: z.string().regex(/^[0-9a-f]{64}$/),
  media_type: z.string(),
  filename: z.string(),
  download_path: z.string(),
})

export const runtimeProfileDownloadSchema = z.object({
  profile: runtimeProfileArtifactSchema,
  encoding: z.literal('base64'),
  data_base64: z.string(),
})

export const MAX_CHAT_REQUEST_BUDGET = 32768
export const MAX_CHAT_TOKEN_BUDGET = 200_000_000
export const MAX_CHAT_CONCURRENCY = 512
export const MAX_EMBEDDING_CONCURRENCY = 512
export const MAX_REQUESTS_PER_MINUTE = 100_000
// Per-run ledger cost ceiling bound (#3271), micro-USD: $1,000 per run, the
// Platform's MAX_RUN_COST_CEILING_MICROUSD.
export const MAX_RUN_COST_CEILING_MICROUSD = 1_000_000_000
export const MAX_BENCHMARK_CASE_CONCURRENCY = 64
export const MAX_RELAY_DELAY_FINGERPRINT_MS = 5_000
export const MIN_SANDBOX_MEMORY_LIMIT_MIB = 512
export const MAX_SANDBOX_MEMORY_LIMIT_MIB = 32_768
export const DEFAULT_SANDBOX_MEMORY_LIMIT_MIB = 6_144
// SN-500 step 2: the P95 harness-memory factor policy stamped on each lease.
export const DEFAULT_MEMORY_FACTOR_FREE_MIB = 512
export const DEFAULT_MEMORY_FACTOR_FLOOR_BPS = 9_000
export const MIN_MEMORY_FACTOR_FLOOR_BPS = 5_000

const benchmarkRuntimeSettingsBaseSchema = z.object({
    case_concurrency: z.number().int().min(1).max(MAX_BENCHMARK_CASE_CONCURRENCY),
    relay_delay_fingerprint_mode: z.enum(['off', 'shadow']),
    relay_delay_fingerprint_min_ms: z.number().int().min(0).max(MAX_RELAY_DELAY_FINGERPRINT_MS),
    relay_delay_fingerprint_max_ms: z.number().int().min(0).max(MAX_RELAY_DELAY_FINGERPRINT_MS),
    // The harness memory cap every validator applies. Defaults so a Platform
    // that predates the field still parses.
    sandbox_memory_limit_mib: z
      .number()
      .int()
      .min(MIN_SANDBOX_MEMORY_LIMIT_MIB)
      .max(MAX_SANDBOX_MEMORY_LIMIT_MIB)
      .default(DEFAULT_SANDBOX_MEMORY_LIMIT_MIB),
    // SN-500 step 2. Shadow records the factor without changing scores;
    // enforce applies it. Defaults so a Platform that predates the fields
    // still parses.
    memory_factor_posture: z.enum(['off', 'shadow', 'enforce']).default('shadow'),
    memory_factor_free_mib: z
      .number()
      .int()
      .min(0)
      .max(MAX_SANDBOX_MEMORY_LIMIT_MIB)
      .default(DEFAULT_MEMORY_FACTOR_FREE_MIB),
    memory_factor_floor_bps: z
      .number()
      .int()
      .min(MIN_MEMORY_FACTOR_FLOOR_BPS)
      .max(10_000)
      .default(DEFAULT_MEMORY_FACTOR_FLOOR_BPS),
})

const relayDelayBoundsAreOrdered = (value: {
  relay_delay_fingerprint_min_ms: number
  relay_delay_fingerprint_max_ms: number
}) => value.relay_delay_fingerprint_min_ms <= value.relay_delay_fingerprint_max_ms
const relayDelayBoundsIssue = {
  message: 'Relay delay minimum may not exceed the maximum',
  path: ['relay_delay_fingerprint_min_ms'],
}

export const benchmarkRuntimeSettingsSchema = benchmarkRuntimeSettingsBaseSchema.refine(
  relayDelayBoundsAreOrdered,
  relayDelayBoundsIssue,
)

// The read defaults above keep a Platform that predates a field parsing; a
// write that omitted one would reset it (an `enforce` memory factor back to
// `shadow`), so every field is required here (#2979).
const benchmarkRuntimeSettingsWriteSchema = z
  .object(requireEveryField(benchmarkRuntimeSettingsBaseSchema.shape))
  .refine(relayDelayBoundsAreOrdered, relayDelayBoundsIssue)

export const DEFAULT_BENCHMARK_RUNTIME_SETTINGS = {
  case_concurrency: 4,
  relay_delay_fingerprint_mode: 'off' as const,
  relay_delay_fingerprint_min_ms: 25,
  relay_delay_fingerprint_max_ms: 250,
  sandbox_memory_limit_mib: DEFAULT_SANDBOX_MEMORY_LIMIT_MIB,
  memory_factor_posture: 'shadow' as const,
  memory_factor_free_mib: DEFAULT_MEMORY_FACTOR_FREE_MIB,
  memory_factor_floor_bps: DEFAULT_MEMORY_FACTOR_FLOOR_BPS,
}

// The dark decision-model lane (TypeSafe Jev via OpenRouter System One). Off by
// default. Enabling needs `enabled: true` and ONE exact `model` (e.g.
// typesafe/jev-1.14, never a -latest alias); the price and walls are stamped
// onto each grant at mint, the rails are live. Carries no score.
export const decisionLaneSettingsSchema = z
  .object({
    enabled: z.boolean(),
    model: z
      .string()
      .regex(/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$/)
      .refine((value) => !value.endsWith('latest'), 'Pin an exact model version, not -latest')
      .nullable(),
    input_microusd_per_mtok: z.number().int().min(0).max(100_000_000),
    request_budget: z.number().int().min(1).max(32_768),
    token_budget: z.number().int().min(1).max(200_000_000),
    per_ticket_concurrency: z.number().int().min(1).max(512),
    per_validator_concurrency: z.number().int().min(1).max(512),
    global_concurrency: z.number().int().min(1).max(512),
    per_ticket_requests_per_minute: z.number().int().min(1).max(MAX_REQUESTS_PER_MINUTE),
    per_validator_requests_per_minute: z.number().int().min(1).max(MAX_REQUESTS_PER_MINUTE),
    global_requests_per_minute: z.number().int().min(1).max(MAX_REQUESTS_PER_MINUTE),
  })
  .refine((value) => !value.enabled || value.model !== null, {
    message: 'An enabled decision lane must pin a model',
    path: ['model'],
  })

export const DEFAULT_DECISION_LANE_SETTINGS = {
  enabled: false,
  model: null,
  input_microusd_per_mtok: 42_000,
  request_budget: 4_096,
  token_budget: 25_000_000,
  per_ticket_concurrency: 8,
  per_validator_concurrency: 32,
  global_concurrency: 64,
  per_ticket_requests_per_minute: 600,
  per_validator_requests_per_minute: 2_400,
  global_requests_per_minute: 6_000,
}

// Dedicated POST /seed inference lane (SN-508): wave-scoped capability backed
// by z-ai/glm-5.3-flash with an isolated $0.50/run hard cap, exempt from live
// QA priced-cost-v2 and run-budget-v1.
export const seedLaneSettingsSchema = z
  .object({
    enabled: z.boolean(),
    billing_mode: z.enum(['platform', 'miner_ditto_balance']).optional(),
    model: z
      .string()
      .regex(/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$/)
      .refine((value) => !value.endsWith('latest'), 'Pin an exact model version, not -latest')
      .nullable(),
    prompt_microusd_per_mtok: z.number().int().min(0).max(100_000_000),
    completion_microusd_per_mtok: z.number().int().min(0).max(100_000_000),
    cost_ceiling_microusd: z.number().int().min(1).max(10_000_000),
    request_budget: z.number().int().min(1).max(32_768),
    token_budget: z.number().int().min(1).max(200_000_000),
    per_ticket_concurrency: z.number().int().min(1).max(512),
    per_validator_concurrency: z.number().int().min(1).max(512),
    global_concurrency: z.number().int().min(1).max(512),
    per_ticket_requests_per_minute: z.number().int().min(1).max(MAX_REQUESTS_PER_MINUTE),
    per_validator_requests_per_minute: z.number().int().min(1).max(MAX_REQUESTS_PER_MINUTE),
    global_requests_per_minute: z.number().int().min(1).max(MAX_REQUESTS_PER_MINUTE),
  })
  .refine((value) => !value.enabled || value.model !== null, {
    message: 'An enabled seed lane must pin a model',
    path: ['model'],
  })
  .refine(
    (value) =>
      !value.enabled ||
      value.prompt_microusd_per_mtok > 0 ||
      value.completion_microusd_per_mtok > 0,
    {
      message: 'An enabled seed lane must stamp a positive prompt or completion price',
      path: ['prompt_microusd_per_mtok'],
    },
  )
  .superRefine((value, context) => {
    if (value.per_ticket_concurrency > value.per_validator_concurrency) {
      context.addIssue({
        code: 'custom',
        message: 'seed_lane.per_ticket_concurrency may not exceed per_validator_concurrency',
        path: ['per_ticket_concurrency'],
      })
    }
    if (value.per_validator_concurrency > value.global_concurrency) {
      context.addIssue({
        code: 'custom',
        message: 'seed_lane.per_validator_concurrency may not exceed global_concurrency',
        path: ['per_validator_concurrency'],
      })
    }
    if (value.per_ticket_requests_per_minute > value.per_validator_requests_per_minute) {
      context.addIssue({
        code: 'custom',
        message:
          'seed_lane.per_ticket_requests_per_minute may not exceed per_validator_requests_per_minute',
        path: ['per_ticket_requests_per_minute'],
      })
    }
    if (value.per_validator_requests_per_minute > value.global_requests_per_minute) {
      context.addIssue({
        code: 'custom',
        message:
          'seed_lane.per_validator_requests_per_minute may not exceed global_requests_per_minute',
        path: ['per_validator_requests_per_minute'],
      })
    }
  })

export const DEFAULT_SEED_LANE_SETTINGS = {
  enabled: true,
  billing_mode: 'platform' as const,
  model: 'z-ai/glm-5.3-flash',
  prompt_microusd_per_mtok: 52_500,
  completion_microusd_per_mtok: 81_500,
  cost_ceiling_microusd: 500_000,
  request_budget: 4_096,
  token_budget: 20_000_000,
  per_ticket_concurrency: 16,
  per_validator_concurrency: 64,
  global_concurrency: 256,
  per_ticket_requests_per_minute: 960,
  per_validator_requests_per_minute: 3_840,
  global_requests_per_minute: 15_360,
}

// OpenRouter provider preference for the aggregate scored chat route.
// throughput: OpenRouter sorts eligible ZDR providers by throughput (mostly
// Bedrock). bf16_price_order: DeepInfra bf16 first, then Bedrock, Groq and
// DekaLLM bf16, pinned with `only`, fallbacks on, ZDR unchanged.
// bf16_price_order_canary: the price order for benchmark_canary tickets only.
export const scoredProviderRoutingSchema = z.enum([
  'throughput',
  'bf16_price_order_canary',
  'bf16_price_order',
])

// off: no admission effect. shadow: admit, count what enforce would decline.
// enforce: the first admission after settled ledger cost reaches the ceiling
// is declined with 4110 and the grant is exhausted on every lane.
export const costCeilingModeSchema = z.enum(['off', 'shadow', 'enforce'])

const runCostMicrousdSchema = z.number().int().min(1).max(MAX_RUN_COST_CEILING_MICROUSD)

const inferenceConcurrencySettingsBaseSchema = z.object({
  // Chat completions one scoring ticket's grant may spend in total. Ships at
  // 16384, ~15x the heaviest observed run.
  chat_request_budget: z.number().int().min(1).max(MAX_CHAT_REQUEST_BUDGET),
  // Chat tokens (prompt + completion) one grant may spend. Ships at 25,000,000,
  // ~7x the heaviest observed run. This is the number to move when a legitimate
  // strategy stuffs large contexts. It is a CAP, not a spend: raising it changes
  // only which runs are permitted to finish, never what an agent is charged.
  chat_token_budget: z.number().int().min(1).max(MAX_CHAT_TOKEN_BUDGET),
  chat_per_ticket_concurrency: z.number().int().min(1).max(MAX_CHAT_CONCURRENCY),
  chat_per_validator_concurrency: z.number().int().min(1).max(MAX_CHAT_CONCURRENCY),
  chat_global_concurrency: z.number().int().min(1).max(MAX_CHAT_CONCURRENCY),
  // Concurrent hosted embedding requests one ticket's grant may hold. The
  // emergency brake: lowering it takes effect fleet-wide on the next admission,
  // with no release and no restart.
  embedding_per_ticket_concurrency: z.number().int().min(1).max(MAX_EMBEDDING_CONCURRENCY),
  embedding_per_validator_concurrency: z.number().int().min(1).max(MAX_EMBEDDING_CONCURRENCY),
  // Enforced by a cross-grant aggregate, so it is best-effort under a
  // simultaneous burst: concurrent admissions can overshoot it by at most the
  // number of racers. Size it as a load-shedding backstop, not an exact valve.
  embedding_global_concurrency: z.number().int().min(1).max(MAX_EMBEDDING_CONCURRENCY),
  chat_per_ticket_requests_per_minute: z.number().int().min(1).max(MAX_REQUESTS_PER_MINUTE),
  chat_per_validator_requests_per_minute: z.number().int().min(1).max(MAX_REQUESTS_PER_MINUTE),
  chat_global_requests_per_minute: z.number().int().min(1).max(MAX_REQUESTS_PER_MINUTE),
  embedding_per_ticket_requests_per_minute: z.number().int().min(1).max(MAX_REQUESTS_PER_MINUTE),
  embedding_per_validator_requests_per_minute: z.number().int().min(1).max(MAX_REQUESTS_PER_MINUTE),
  embedding_global_requests_per_minute: z.number().int().min(1).max(MAX_REQUESTS_PER_MINUTE),
  // Additive rolling-upgrade field. A Platform predating the v10 controls
  // omits it, which fills the shipped default (4 overlapping /run, delay off).
  benchmark_runtime: benchmarkRuntimeSettingsSchema
    .nullish()
    .transform((value) => value ?? DEFAULT_BENCHMARK_RUNTIME_SETTINGS),
  // Additive rolling-upgrade field: a Platform predating the decision lane
  // omits it, which reads as the shipped (disabled) lane.
  decision_lane: decisionLaneSettingsSchema
    .nullish()
    .transform((value) => value ?? DEFAULT_DECISION_LANE_SETTINGS),
  // Additive rolling-upgrade field: a Platform predating the seed lane
  // omits it, which reads as the shipped SN-508 seed lane default.
  seed_lane: seedLaneSettingsSchema
    .nullish()
    .transform((value) => value ?? DEFAULT_SEED_LANE_SETTINGS),
  // Additive rolling-upgrade field: a Platform predating it omits it, which
  // reads as the historical throughput route.
  scored_provider_routing: scoredProviderRoutingSchema
    .nullish()
    .transform((value) => value ?? 'throughput'),
  danilabs_percent: z.number().int().min(0).max(100)
    .nullish().transform((value) => value ?? 0),
  // Additive rolling-upgrade fields (#3271): a Platform predating the per-run
  // cost ceiling omits them, which reads as no ceiling, mode off.
  // Ledger micro-USD one run's grant may settle: receipted units x the list
  // prices stamped at mint, over every lane, never the provider bill. Null
  // means no ceiling. Stamped on the grant at mint, so a revision governs the
  // next lease only.
  run_cost_ceiling_microusd: runCostMicrousdSchema
    .nullish()
    .transform((value) => value ?? null),
  cost_ceiling_mode: costCeilingModeSchema
    .nullish()
    .transform((value) => value ?? 'off'),
  // Report-only per-case threshold; never an admission input.
  case_cost_report_microusd: runCostMicrousdSchema
    .nullish()
    .transform((value) => value ?? null),
})

type CostCeilingFields = {
  run_cost_ceiling_microusd?: number | null
  cost_ceiling_mode?: z.infer<typeof costCeilingModeSchema>
  case_cost_report_microusd?: number | null
}

// Mirrors the Platform model validator. A key a write omits keeps its
// effective value on Platform, so a rule is checked here only when every key
// it reads is present; Platform re-validates the merged policy either way.
const refineCostCeiling = (value: CostCeilingFields, context: z.RefinementCtx) => {
  const mode = value.cost_ceiling_mode
  const ceiling = value.run_cost_ceiling_microusd
  if (mode !== undefined && mode !== 'off' && ceiling === null) {
    context.addIssue({
      code: 'custom',
      message: `cost_ceiling_mode ${mode} needs run_cost_ceiling_microusd: a mode with no ceiling would read as protected while bounding nothing`,
      path: ['cost_ceiling_mode'],
    })
  }
  const caseReport = value.case_cost_report_microusd
  if (
    typeof caseReport === 'number' &&
    typeof ceiling === 'number' &&
    caseReport > ceiling
  ) {
    context.addIssue({
      code: 'custom',
      message: 'case_cost_report_microusd may not exceed run_cost_ceiling_microusd',
      path: ['case_cost_report_microusd'],
    })
  }
}

// The platform enforces this hierarchy with its own model validator and 422s a
// violation. Mirrored here so the operator sees which field is wrong before a
// round trip.
const refineInferenceConcurrencyHierarchy = (
  value: Omit<
    z.infer<typeof inferenceConcurrencySettingsBaseSchema>,
    | 'decision_lane'
    | 'seed_lane'
    | 'scored_provider_routing'
    | 'danilabs_percent'
    | 'run_cost_ceiling_microusd'
    | 'cost_ceiling_mode'
    | 'case_cost_report_microusd'
  >,
  context: z.RefinementCtx,
) => {
  if (value.chat_per_ticket_concurrency > value.chat_per_validator_concurrency) {
    context.addIssue({
      code: 'custom',
      message:
        'chat_per_ticket_concurrency may not exceed chat_per_validator_concurrency',
      path: ['chat_per_ticket_concurrency'],
    })
  }
  if (value.chat_per_validator_concurrency > value.chat_global_concurrency) {
    context.addIssue({
      code: 'custom',
      message: 'chat_per_validator_concurrency may not exceed chat_global_concurrency',
      path: ['chat_per_validator_concurrency'],
    })
  }
  if (value.embedding_per_ticket_concurrency > value.embedding_per_validator_concurrency) {
    context.addIssue({
      code: 'custom',
      message:
        'embedding_per_ticket_concurrency may not exceed embedding_per_validator_concurrency: a ticket cannot be allowed more concurrency than the validator hosting it',
      path: ['embedding_per_ticket_concurrency'],
    })
  }
  if (value.embedding_per_validator_concurrency > value.embedding_global_concurrency) {
    context.addIssue({
      code: 'custom',
      message:
        'embedding_per_validator_concurrency may not exceed embedding_global_concurrency: a single validator cannot be allowed more concurrency than the fleet',
      path: ['embedding_per_validator_concurrency'],
    })
  }
  if (value.chat_per_ticket_requests_per_minute > value.chat_per_validator_requests_per_minute) {
    context.addIssue({
      code: 'custom',
      message:
        'chat_per_ticket_requests_per_minute may not exceed chat_per_validator_requests_per_minute',
      path: ['chat_per_ticket_requests_per_minute'],
    })
  }
  if (value.chat_per_validator_requests_per_minute > value.chat_global_requests_per_minute) {
    context.addIssue({
      code: 'custom',
      message:
        'chat_per_validator_requests_per_minute may not exceed chat_global_requests_per_minute',
      path: ['chat_per_validator_requests_per_minute'],
    })
  }
  if (
    value.embedding_per_ticket_requests_per_minute >
    value.embedding_per_validator_requests_per_minute
  ) {
    context.addIssue({
      code: 'custom',
      message:
        'embedding_per_ticket_requests_per_minute may not exceed embedding_per_validator_requests_per_minute',
      path: ['embedding_per_ticket_requests_per_minute'],
    })
  }
  if (
    value.embedding_per_validator_requests_per_minute >
    value.embedding_global_requests_per_minute
  ) {
    context.addIssue({
      code: 'custom',
      message:
        'embedding_per_validator_requests_per_minute may not exceed embedding_global_requests_per_minute',
      path: ['embedding_per_validator_requests_per_minute'],
    })
  }
}

export const inferenceConcurrencySettingsSchema = inferenceConcurrencySettingsBaseSchema
  .superRefine(refineInferenceConcurrencyHierarchy)
  .superRefine(refineCostCeiling)

// decision_lane is optional on writes and never defaulted: Platform preserves
// the effective lane when a revision omits it, so a concurrency change can
// never silently switch the decision lane off (or on).
const inferenceConcurrencySettingsWriteSchema = inferenceConcurrencySettingsBaseSchema
  .extend({
    benchmark_runtime: benchmarkRuntimeSettingsWriteSchema,
    decision_lane: decisionLaneSettingsSchema.optional(),
    seed_lane: seedLaneSettingsSchema.optional(),
    // Optional on writes for the same reason: an omitted value keeps the
    // effective route, so a concurrency change never flips provider routing.
    scored_provider_routing: scoredProviderRoutingSchema.optional(),
    danilabs_percent: z.number().int().min(0).max(100).optional(),
    // Optional on writes like the fields above: omitting one keeps its
    // effective value, so a concurrency change never arms or disarms the
    // cost ceiling. Send null to clear a ceiling or the case threshold.
    run_cost_ceiling_microusd: runCostMicrousdSchema.nullable().optional(),
    cost_ceiling_mode: costCeilingModeSchema.optional(),
    case_cost_report_microusd: runCostMicrousdSchema.nullable().optional(),
  })
  .superRefine(refineInferenceConcurrencyHierarchy)
  .superRefine(refineCostCeiling)

export const inferenceConcurrencySettingsRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: inferenceConcurrencySettingsSchema,
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
})

export const effectiveInferenceConcurrencySettingsSchema = z.object({
  revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: inferenceConcurrencySettingsSchema,
  // Revision 0 is the shipped default. It was never written to a row, so it
  // carries no checksum.
  checksum: z.string().regex(/^(?:[0-9a-f]{64})?$/),
  source: z.enum(['revision', 'default']),
})

export const inferenceConcurrencySettingsControlSchema = z.object({
  current: z.array(inferenceConcurrencySettingsRevisionSchema),
  history: z.array(inferenceConcurrencySettingsRevisionSchema),
  default: inferenceConcurrencySettingsSchema,
  effective: effectiveInferenceConcurrencySettingsSchema,
})

// No `.default()` anywhere on the write path, for the same reason validator-slot
// has none: the platform's `_require_complete_policy` stores the whole object
// and names every omitted key, so a default here would send a value the operator
// never chose.
export const setInferenceConcurrencySettingsInputSchema = z.object({
  scope: z.literal(INFERENCE_CONCURRENCY_SCOPE).default(INFERENCE_CONCURRENCY_SCOPE),
  expectedRevision: z.number().int().nonnegative(),
  settings: inferenceConcurrencySettingsWriteSchema,
  reason: auditReasonSchema(8),
  confirmation: z.literal(INFERENCE_CONCURRENCY_CONFIRMATION),
})

const decisionLaneUsageWindowSchema = z.object({
  window_seconds: z.number().int().positive(),
  requests: z.number().int().nonnegative(),
  completed: z.number().int().nonnegative(),
  failed: z.number().int().nonnegative(),
  canceled: z.number().int().nonnegative(),
  input_tokens: z.number().int().nonnegative(),
  ledger_cost_microusd: z.number().int().nonnegative(),
  model_mismatches: z.number().int().nonnegative(),
  provider_rejections: z.number().int().nonnegative(),
  provider_failures: z.number().int().nonnegative(),
  grants_with_lane: z.number().int().nonnegative(),
} satisfies PlatformResponseShape<GeneratedDecisionLaneUsageWindow>)

export const decisionLaneStatusSchema = z.object({
  state: z.enum(['disabled', 'enabled']),
  settings_revision: z.number().int().nonnegative(),
  settings_source: z.enum(['revision', 'default']),
  settings: decisionLaneSettingsSchema,
  upstream: z.string(),
  live_grants_with_lane: z.number().int().nonnegative(),
  usage: z.array(decisionLaneUsageWindowSchema),
  terminal_error_codes_24h: z.array(
    z.object({ terminal_error_code: z.string(), requests: z.number().int().nonnegative() }),
  ),
  last_request_at: z.string().nullable(),
})

export type InferenceConcurrencySettings = z.infer<typeof inferenceConcurrencySettingsSchema>
export type InferenceConcurrencySettingsControl = z.infer<
  typeof inferenceConcurrencySettingsControlSchema
>

// Bench v9 confirmation bundles are a bounded, append-only control plane. The
// Platform owns issuance and ranking; Backroom may only append a complete
// settings revision, inspect signed evidence, or authorize one explicit retest.
// Keep these response schemas strict: accepting an unmodelled evidence field in
// an operator console makes that field effectively invisible during rollout.
export const CONFIRMATION_BUNDLE_SCOPE = '*'
export const CONFIRMATION_BUNDLE_RETEST_CONFIRMATION =
  'AUTHORIZE CONFIRMATION BUNDLE RETEST'
export const confirmationBundleModeSchema = z.enum(['off', 'shadow', 'enforce'])
export const confirmationBundleStateSchema = z.enum([
  'blocked_budget',
  'pending',
  'leased',
  'failed',
  'completed',
  'superseded',
])

const confirmationSha256Schema = z.string().regex(/^[0-9a-f]{64}$/)
// Empty string is the canonical unused/zero-lane receipt digest from Go, shared
// Python, and Platform. A 64-hex digest is required on any positive lane.
const confirmationReceiptSetDigestSchema = z.string().regex(/^(?:|[0-9a-f]{64})$/)
const confirmationUsageCountSchema = z.number().int().min(0).max(Number.MAX_SAFE_INTEGER)
const confirmationPositiveUsageCountSchema = confirmationUsageCountSchema.min(1)
const confirmationScoreMicrosSchema = z.number().int().min(0).max(1_000_000)
const confirmationFactorSchema = z.union([z.literal(0), z.literal(10_000)])
const confirmationTimestampSchema = z.string().datetime({ offset: true })

export const confirmationBundleSettingsSchema = z
  .strictObject({
    mode: confirmationBundleModeSchema,
    eligibility_mode: z.enum(['rank', 'score_threshold']),
    top_n: z.number().int().min(1).max(10),
    min_base_score_micros: confirmationScoreMicrosSchema,
    daily_bundle_cap: z.number().int().min(0).max(1_000),
    daily_dollar_cap_microusd: z.number().int().min(0).max(2_000_000_000),
    per_bundle_request_cap: z.number().int().min(0).max(100_000),
    per_bundle_token_cap: z.number().int().min(0).max(100_000_000),
    profile_revision: z.string().min(1).max(128).nullable(),
    profile_checksum: confirmationSha256Schema.nullable(),
    challenger_z: z.number().min(0).max(3),
  })
  .superRefine((settings, context) => {
    if ((settings.profile_revision === null) !== (settings.profile_checksum === null)) {
      context.addIssue({
        code: 'custom',
        message: 'profile_revision and profile_checksum must be configured together',
        path: ['profile_revision'],
      })
    }
    if (settings.mode === 'off') return
    for (const key of [
      'daily_bundle_cap',
      'daily_dollar_cap_microusd',
      'per_bundle_request_cap',
      'per_bundle_token_cap',
    ] as const) {
      if (settings[key] === 0) {
        context.addIssue({
          code: 'custom',
          message: `${key} must be positive in ${settings.mode} mode`,
          path: [key],
        })
      }
    }
    if (settings.profile_revision === null) {
      context.addIssue({
        code: 'custom',
        message: 'an immutable confirmation profile is required in active modes',
        path: ['profile_revision'],
      })
    }
  })

export function confirmationBundleSettingsConfirmation(
  mode: z.infer<typeof confirmationBundleModeSchema>,
) {
  return `APPLY V9 CONFIRMATION MODE ${mode.toUpperCase()}`
}

export const confirmationBundleSettingsRevisionSchema = z.strictObject({
  revision: z.number().int().positive(),
  parent_revision: z.number().int().nonnegative(),
  scope: z.literal(CONFIRMATION_BUNDLE_SCOPE),
  settings: confirmationBundleSettingsSchema,
  checksum: confirmationSha256Schema,
  reason: z.string().min(1),
  actor: z.string().min(1),
  created_at: confirmationTimestampSchema,
})

export const confirmationProfileIdentitySchema = z.strictObject({
  revision: z.string().min(1),
  checksum: confirmationSha256Schema,
})

export const effectiveConfirmationBundleSettingsSchema = z.strictObject({
  revision: z.number().int().nonnegative(),
  scope: z.literal(CONFIRMATION_BUNDLE_SCOPE),
  settings: confirmationBundleSettingsSchema,
  checksum: confirmationSha256Schema.nullable(),
  source: z.enum(['default', 'revision']),
  configured: z.boolean(),
  // Optional so a Backroom deployed ahead of Platform still parses the older
  // response; once Platform ships them they are always present.
  profile_installed: z.boolean().optional(),
  installed_profiles: z.array(confirmationProfileIdentitySchema).optional(),
  issuance_active: z.boolean(),
  max_top_n: z.literal(10),
  max_daily_bundle_cap: z.literal(1_000),
  max_daily_dollar_microusd: z.literal(2_000_000_000),
  max_bundle_request_cap: z.literal(100_000),
  max_bundle_token_cap: z.literal(100_000_000),
})

export const confirmationBundleSettingsControlSchema = z
  .strictObject({
    current: z.array(confirmationBundleSettingsRevisionSchema),
    history: z.array(confirmationBundleSettingsRevisionSchema),
    default: confirmationBundleSettingsSchema,
    effective: effectiveConfirmationBundleSettingsSchema,
  })
  .superRefine((control, context) => {
    if (control.default.mode !== 'off') {
      context.addIssue({
        code: 'custom',
        message: 'the shipped confirmation default must remain off',
        path: ['default', 'mode'],
      })
    }
    const expectedConfigured =
      control.effective.settings.profile_revision !== null &&
      control.effective.settings.profile_checksum !== null
    if (control.effective.configured !== expectedConfigured) {
      context.addIssue({
        code: 'custom',
        message: 'configured contradicts the immutable profile identity',
        path: ['effective', 'configured'],
      })
    }
    // A Platform that reports profile_installed also folds it into
    // issuance_active: a pinned identity this release did not install never
    // issues. Older Platforms omit the field and keep the mode/profile rule.
    const expectedActive =
      control.effective.settings.mode !== 'off' &&
      expectedConfigured &&
      (control.effective.profile_installed ?? true)
    if (control.effective.issuance_active !== expectedActive) {
      context.addIssue({
        code: 'custom',
        message: 'issuance_active contradicts the effective mode and profile',
        path: ['effective', 'issuance_active'],
      })
    }
  })

export const setConfirmationBundleSettingsInputSchema = z
  .strictObject({
    scope: z.literal(CONFIRMATION_BUNDLE_SCOPE),
    expectedRevision: z.number().int().nonnegative(),
    settings: confirmationBundleSettingsSchema,
    reason: auditReasonSchema(8),
    confirmation: z.string(),
  })
  .superRefine((input, context) => {
    const expected = confirmationBundleSettingsConfirmation(input.settings.mode)
    if (input.confirmation !== expected) {
      context.addIssue({
        code: 'custom',
        message: `confirmation must be exactly ${expected}`,
        path: ['confirmation'],
      })
    }
  })

const longMemCapabilitySchema = z.enum([
  'extraction',
  'multi_session_reasoning',
  'temporal_reasoning',
  'knowledge_update',
  'preference',
  'abstention',
])
const longMemCapabilityOrder = longMemCapabilitySchema.options

const longMemCapabilityScoreSchema = z
  .strictObject({
    capability: longMemCapabilitySchema,
    correct: confirmationUsageCountSchema,
    count: confirmationPositiveUsageCountSchema,
    mean_micros: confirmationScoreMicrosSchema,
  })
  .superRefine((score, context) => {
    if (score.correct > score.count) {
      context.addIssue({ code: 'custom', message: 'correct cannot exceed count' })
    }
    if (score.mean_micros !== Math.round((score.correct / score.count) * 1_000_000)) {
      context.addIssue({
        code: 'custom',
        message: 'mean_micros must be derived from correct and count',
        path: ['mean_micros'],
      })
    }
  })

const longMemProviderLaneSchema = z
  .strictObject({
    lane: z.enum(['reader', 'judge']),
    cost_source: z.literal('provider_receipt_v1'),
    currency: z.literal('USD'),
    provider: z.string().min(1).max(128),
    profile_revision: z.string().min(1).max(128),
    model: z.string().min(1).max(256),
    fallback_used: z.literal(false),
    requests: confirmationUsageCountSchema,
    successes: confirmationUsageCountSchema,
    receipted_requests: confirmationUsageCountSchema,
    prompt_tokens: confirmationUsageCountSchema,
    completion_tokens: confirmationUsageCountSchema,
    total_tokens: confirmationUsageCountSchema,
    cost_usd_micros: confirmationUsageCountSchema,
    receipt_set_sha256: confirmationReceiptSetDigestSchema,
  })
  .superRefine((lane, context) => {
    if (lane.requests === 0) {
      if (
        lane.successes !== 0 ||
        lane.receipted_requests !== 0 ||
        lane.prompt_tokens !== 0 ||
        lane.completion_tokens !== 0 ||
        lane.total_tokens !== 0 ||
        lane.cost_usd_micros !== 0 ||
        lane.receipt_set_sha256 !== ''
      ) {
        context.addIssue({
          code: 'custom',
          message: 'zero provider lane must have exact zero accounting',
        })
      }
      return
    }
    if (lane.successes === 0 || lane.receipted_requests === 0) {
      context.addIssue({
        code: 'custom',
        message: 'positive provider lane must have successful receipted requests',
      })
    }
    if (lane.receipt_set_sha256.length !== 64) {
      context.addIssue({
        code: 'custom',
        message: 'positive provider lane must have a receipt digest',
        path: ['receipt_set_sha256'],
      })
    }
    if (lane.successes > lane.requests) {
      context.addIssue({ code: 'custom', message: 'successes cannot exceed requests' })
    }
    if (lane.receipted_requests !== lane.requests) {
      context.addIssue({ code: 'custom', message: 'every provider request must be receipted' })
    }
    if (lane.total_tokens !== lane.prompt_tokens + lane.completion_tokens) {
      context.addIssue({
        code: 'custom',
        message: 'total_tokens must equal prompt_tokens plus completion_tokens',
      })
    }
  })

const longMemEvidenceSchema = z
  .strictObject({
    schema_version: z.literal(2),
    artifact_sha256: confirmationSha256Schema,
    bench_version: confirmationBenchVersionSchema,
    profile_checksum: confirmationSha256Schema,
    case_set_digest: confirmationSha256Schema,
    dataset_revision: z.string().min(1).max(128),
    dataset_sha256: confirmationSha256Schema,
    score: z.strictObject({
      longmem_mean_micros: confirmationScoreMicrosSchema,
      longmem_stderr_micros: confirmationScoreMicrosSchema,
      case_count: confirmationPositiveUsageCountSchema,
      per_capability: z.array(longMemCapabilityScoreSchema).length(6),
    }),
    provider_evidence: z.array(longMemProviderLaneSchema).length(2),
  })
  .superRefine((evidence, context) => {
    const capabilities = evidence.score.per_capability.map((row) => row.capability)
    if (capabilities.some((capability, index) => capability !== longMemCapabilityOrder[index])) {
      context.addIssue({
        code: 'custom',
        message: 'per_capability must contain the six capabilities in canonical order',
        path: ['score', 'per_capability'],
      })
    }
    if (
      evidence.score.per_capability.reduce((total, row) => total + row.count, 0) !==
      evidence.score.case_count
    ) {
      context.addIssue({
        code: 'custom',
        message: 'case_count must equal the capability counts',
        path: ['score', 'case_count'],
      })
    }
    const lanes = evidence.provider_evidence
    if (lanes[0]?.lane !== 'judge' || lanes[1]?.lane !== 'reader') {
      context.addIssue({
        code: 'custom',
        message: 'provider_evidence must contain judge then reader in canonical order',
        path: ['provider_evidence'],
      })
    }
    const zeroLanes = lanes.filter((lane) => lane.requests === 0)
    if (zeroLanes.length === 0) return
    const exactZeroScore =
      evidence.score.longmem_mean_micros === 0 &&
      evidence.score.longmem_stderr_micros === 0 &&
      evidence.score.per_capability.every((row) => row.correct === 0 && row.mean_micros === 0)
    if (!exactZeroScore) {
      context.addIssue({
        code: 'custom',
        message: 'zero-provider LongMem evidence requires an exact zero score',
        path: ['score'],
      })
      return
    }
    if (zeroLanes.length === lanes.length) return
    const judge = lanes.find((lane) => lane.lane === 'judge')
    const reader = lanes.find((lane) => lane.lane === 'reader')
    if (
      reader?.requests !== 0 ||
      judge === undefined ||
      judge.requests !== evidence.score.case_count ||
      judge.successes !== evidence.score.case_count ||
      judge.receipted_requests !== evidence.score.case_count
    ) {
      context.addIssue({
        code: 'custom',
        message:
          'mixed LongMem provider evidence requires an unused reader, one receipted judge request per case, and an exact zero score',
        path: ['provider_evidence'],
      })
    }
  })

const ablationBudgetSchema = z.strictObject({
  max_chat_requests: confirmationUsageCountSchema,
  max_chat_input_bytes: confirmationUsageCountSchema,
  max_embedding_requests: confirmationUsageCountSchema,
  max_embedding_inputs: confirmationUsageCountSchema,
  max_embedding_input_bytes: confirmationUsageCountSchema,
})

const ablationSyntheticUsageSchema = z
  .strictObject({
    synthetic: z.literal(true),
    intervention: z.enum(['inference', 'embedding']),
    budget: ablationBudgetSchema,
    chat_attempts: confirmationUsageCountSchema,
    chat_applied: confirmationUsageCountSchema,
    chat_input_bytes: confirmationUsageCountSchema,
    embedding_attempts: confirmationUsageCountSchema,
    embedding_applied: confirmationUsageCountSchema,
    embedding_inputs: confirmationUsageCountSchema,
    embedding_input_bytes: confirmationUsageCountSchema,
    rejected_requests: confirmationUsageCountSchema,
    budget_exhausted: z.boolean(),
    upstream_requests: z.literal(0),
    upstream_input_tokens: z.literal(0),
    upstream_output_tokens: z.literal(0),
    upstream_provider_cost_microusd: z.literal(0),
  })
  .superRefine((usage, context) => {
    if (usage.chat_applied > usage.chat_attempts) {
      context.addIssue({ code: 'custom', message: 'chat_applied cannot exceed chat_attempts' })
    }
    if (usage.embedding_applied > usage.embedding_attempts) {
      context.addIssue({ code: 'custom', message: 'embedding_applied cannot exceed embedding_attempts' })
    }
    if ((usage.rejected_requests > 0) !== usage.budget_exhausted) {
      context.addIssue({
        code: 'custom',
        message: 'budget_exhausted must agree with rejected_requests',
      })
    }
    if (usage.intervention === 'inference') {
      if (
        usage.embedding_attempts !== 0 ||
        usage.embedding_applied !== 0 ||
        usage.embedding_inputs !== 0 ||
        usage.embedding_input_bytes !== 0 ||
        usage.chat_attempts !== usage.chat_applied + usage.rejected_requests ||
        usage.chat_applied > usage.budget.max_chat_requests ||
        usage.chat_input_bytes > usage.budget.max_chat_input_bytes
      ) {
        context.addIssue({ code: 'custom', message: 'invalid inference synthetic accounting' })
      }
    } else if (
      usage.chat_attempts !== 0 ||
      usage.chat_applied !== 0 ||
      usage.chat_input_bytes !== 0 ||
      usage.embedding_attempts !== usage.embedding_applied + usage.rejected_requests ||
      usage.embedding_applied > usage.budget.max_embedding_requests ||
      usage.embedding_inputs > usage.budget.max_embedding_inputs ||
      usage.embedding_input_bytes > usage.budget.max_embedding_input_bytes
    ) {
      context.addIssue({ code: 'custom', message: 'invalid embedding synthetic accounting' })
    }
  })

const ablationEvidenceSchema = z
  .strictObject({
    contract_version: z.string().min(1).max(128),
    bench_version: confirmationBenchVersionSchema,
    artifact_sha256: confirmationSha256Schema,
    intervention: z.enum(['inference', 'embedding']),
    mode: z.enum(['off', 'shadow', 'enforce']),
    status: z.enum(['not_run', 'passed', 'failed', 'unavailable']),
    reason: z.string().min(1),
    profile_revision: z.string().min(1).max(128),
    profile_checksum: confirmationSha256Schema,
    threshold_manifest_sha256: confirmationSha256Schema,
    coordinator_sha256: confirmationSha256Schema,
    dataset_sha256: confirmationSha256Schema,
    case_set_sha256: confirmationSha256Schema,
    baseline_scores_sha256: confirmationSha256Schema.nullable(),
    ablated_scores_sha256: confirmationSha256Schema.nullable(),
    baseline_mean_micros: confirmationScoreMicrosSchema.nullable(),
    ablated_mean_micros: confirmationScoreMicrosSchema.nullable(),
    delta_micros: z.number().int().min(-1_000_000).max(1_000_000).nullable(),
    threshold_micros: confirmationScoreMicrosSchema,
    sample_count: confirmationUsageCountSchema,
    affected_call_count: confirmationUsageCountSchema,
    semantic_factor_bps: confirmationFactorSchema.nullable(),
    applied_factor_bps: confirmationFactorSchema.nullable(),
    synthetic_usage: ablationSyntheticUsageSchema,
  })
  .superRefine((evidence, context) => {
    if (evidence.intervention !== evidence.synthetic_usage.intervention) {
      context.addIssue({ code: 'custom', message: 'synthetic intervention mismatch' })
    }
    const numeric = [
      evidence.baseline_scores_sha256,
      evidence.ablated_scores_sha256,
      evidence.baseline_mean_micros,
      evidence.ablated_mean_micros,
      evidence.delta_micros,
      evidence.semantic_factor_bps,
      evidence.applied_factor_bps,
    ]
    if (evidence.status === 'passed' || evidence.status === 'failed') {
      if (numeric.some((value) => value === null) || evidence.sample_count === 0) {
        context.addIssue({ code: 'custom', message: 'completed ablation evidence is incomplete' })
        return
      }
      const delta = evidence.baseline_mean_micros! - evidence.ablated_mean_micros!
      const dropMeetsThreshold = delta >= evidence.threshold_micros
      // Observational drop is a completed failure whose delta meets the gate
      // but is not causal. Semantic follows status (0), not the naive pass.
      if (evidence.reason === 'observational_drop_not_causal') {
        if (
          evidence.status !== 'failed' ||
          (evidence.mode !== 'shadow' && evidence.mode !== 'enforce') ||
          !dropMeetsThreshold
        ) {
          context.addIssue({ code: 'custom', message: 'ablation result fields contradict one another' })
          return
        }
      } else if ((evidence.status === 'passed') !== dropMeetsThreshold) {
        context.addIssue({ code: 'custom', message: 'ablation result fields contradict one another' })
        return
      }
      const semantic = evidence.status === 'passed' ? 10_000 : 0
      const applied = evidence.mode === 'shadow' ? 10_000 : semantic
      if (
        evidence.delta_micros !== delta ||
        evidence.semantic_factor_bps !== semantic ||
        evidence.applied_factor_bps !== applied
      ) {
        context.addIssue({ code: 'custom', message: 'ablation result fields contradict one another' })
      }
    } else if (numeric.some((value) => value !== null)) {
      context.addIssue({
        code: 'custom',
        message: 'not-run or unavailable ablation cannot carry a numeric gate',
      })
    }
    const appliedCalls =
      evidence.intervention === 'inference'
        ? evidence.synthetic_usage.chat_applied
        : evidence.synthetic_usage.embedding_applied
    if (evidence.affected_call_count !== appliedCalls) {
      context.addIssue({ code: 'custom', message: 'ablation affected-call count is not derived' })
    }
    if (
      evidence.status !== 'unavailable' &&
      evidence.status !== 'not_run' &&
      evidence.synthetic_usage.budget_exhausted
    ) {
      context.addIssue({ code: 'custom', message: 'budget-exhausted ablation cannot complete' })
    }
    if (
      evidence.reason === 'counterfactual_proof_unavailable' &&
      (evidence.status !== 'unavailable' || evidence.mode === 'off')
    ) {
      context.addIssue({
        code: 'custom',
        message: 'counterfactual proof reason requires an active unavailable result',
      })
    }
  })

const longMemDimensionEnvelopeSchema = z.strictObject({
  status: z.literal('completed'),
  evidence_sha256: confirmationSha256Schema,
  latency_ms: confirmationUsageCountSchema,
  request_count: confirmationUsageCountSchema,
  input_tokens: confirmationUsageCountSchema,
  output_tokens: confirmationUsageCountSchema,
  provider_cost_microusd: confirmationUsageCountSchema,
  synthetic: z.literal(false),
  evidence: longMemEvidenceSchema,
}).superRefine((envelope, context) => {
  const totals = envelope.evidence.provider_evidence.reduce(
    (sum, lane) => ({
      requests: sum.requests + lane.requests,
      input: sum.input + lane.prompt_tokens,
      output: sum.output + lane.completion_tokens,
      cost: sum.cost + lane.cost_usd_micros,
    }),
    { requests: 0, input: 0, output: 0, cost: 0 },
  )
  if (
    envelope.request_count !== totals.requests ||
    envelope.input_tokens !== totals.input ||
    envelope.output_tokens !== totals.output ||
    envelope.provider_cost_microusd !== totals.cost
  ) {
    context.addIssue({
      code: 'custom',
      message: 'LongMem envelope usage must equal its provider receipt lanes',
    })
  }
})

const ablationDimensionEnvelopeSchema = z
  .strictObject({
    status: z.enum(['completed', 'not_run', 'unavailable']),
    evidence_sha256: confirmationSha256Schema,
    latency_ms: confirmationUsageCountSchema,
    request_count: z.literal(0),
    input_tokens: z.literal(0),
    output_tokens: z.literal(0),
    provider_cost_microusd: z.literal(0),
    synthetic: z.literal(true),
    evidence: ablationEvidenceSchema,
  })
  .superRefine((envelope, context) => {
    const expected =
      envelope.evidence.status === 'passed' || envelope.evidence.status === 'failed'
        ? 'completed'
        : envelope.evidence.status
    if (envelope.status !== expected) {
      context.addIssue({ code: 'custom', message: 'envelope status contradicts evidence status' })
    }
  })

const confirmationUsageTotalsSchema = z.strictObject({
  request_count: confirmationUsageCountSchema,
  input_tokens: confirmationUsageCountSchema,
  output_tokens: confirmationUsageCountSchema,
  provider_cost_microusd: confirmationUsageCountSchema,
  latency_ms: confirmationUsageCountSchema,
})

const confirmationCompositePolicySchema = z
  .strictObject({
    schema_version: z.literal(1),
    revision: z.string().min(1).max(128),
    formula_revision: z.literal('weighted-quality-gates-v1'),
    base_weight_bps: z.number().int().positive().max(9_999),
    longmem_weight_bps: z.number().int().positive().max(9_999),
    checksum: confirmationSha256Schema,
  })
  .superRefine((policy, context) => {
    if (policy.base_weight_bps + policy.longmem_weight_bps !== 10_000) {
      context.addIssue({ code: 'custom', message: 'composite weights must sum to 10000' })
    }
  })

const confirmationEvidenceRootSchema = z
  .strictObject({
    schema_version: z.literal(1),
    artifact_sha256: confirmationSha256Schema,
    bench_version: confirmationBenchVersionSchema,
    confirmation_profile_revision: z.string().min(1).max(128),
    confirmation_profile_checksum: confirmationSha256Schema,
    settings_revision: z.number().int().positive(),
    settings_checksum: confirmationSha256Schema,
    retest_generation: z.number().int().nonnegative(),
    ablation_coordinator_latency_ms: confirmationUsageCountSchema,
    composite_policy: confirmationCompositePolicySchema,
    longmemeval: longMemDimensionEnvelopeSchema,
    inference_ablation: ablationDimensionEnvelopeSchema,
    embedding_ablation: ablationDimensionEnvelopeSchema,
    totals: confirmationUsageTotalsSchema,
  })
  .superRefine((root, context) => {
    if (
      root.totals.request_count !== root.longmemeval.request_count ||
      root.totals.input_tokens !== root.longmemeval.input_tokens ||
      root.totals.output_tokens !== root.longmemeval.output_tokens ||
      root.totals.provider_cost_microusd !== root.longmemeval.provider_cost_microusd ||
      root.totals.latency_ms !==
        root.longmemeval.latency_ms + root.ablation_coordinator_latency_ms
    ) {
      context.addIssue({ code: 'custom', message: 'root totals do not match trusted dimensions' })
    }
    if (
      root.inference_ablation.evidence.coordinator_sha256 !==
      root.embedding_ablation.evidence.coordinator_sha256
    ) {
      context.addIssue({ code: 'custom', message: 'ablations must share one coordinator digest' })
    }
  })

const confirmationDimensionEvidenceSchema = z
  .strictObject({
    dimension: z.enum(['longmemeval', 'inference_ablation', 'embedding_ablation']),
    status: z.enum(['completed', 'not_run', 'unavailable']),
    evidence_sha256: confirmationSha256Schema,
    request_count: confirmationUsageCountSchema,
    input_tokens: confirmationUsageCountSchema,
    output_tokens: confirmationUsageCountSchema,
    provider_cost_microusd: confirmationUsageCountSchema,
    latency_ms: confirmationUsageCountSchema,
    synthetic: z.boolean(),
    evidence: z.union([longMemEvidenceSchema, ablationEvidenceSchema]),
    created_at: confirmationTimestampSchema,
  })
  .superRefine((dimension, context) => {
    if (dimension.dimension === 'longmemeval') {
      // Shape, not version: `'score' in evidence` is what distinguishes LongMem
      // evidence from ablation evidence. The old `bench_version !== 9` arm
      // restated a version pin the member schemas already own, and rejected
      // every valid v10+ LongMem dimension.
      if (dimension.synthetic || !('score' in dimension.evidence)) {
        context.addIssue({ code: 'custom', message: 'longmemeval requires non-synthetic LongMem evidence' })
      }
      return
    }
    const intervention = dimension.dimension === 'inference_ablation' ? 'inference' : 'embedding'
    if (!dimension.synthetic || !('intervention' in dimension.evidence) || dimension.evidence.intervention !== intervention) {
      context.addIssue({ code: 'custom', message: `${dimension.dimension} evidence mismatch` })
    }
  })

const confirmationBundleSubjectSchema = z.strictObject({
  agent_id: z.string().uuid(),
  // Generated contract says `number` -- this view reads the bundle's stored
  // epoch, not the evidence union. Pinning it to 9 was stricter than the
  // contract and rejected every carried-forward bundle.
  bench_version: z.number().int().positive(),
  artifact_sha256: confirmationSha256Schema,
  result_status: z.enum(['base_only', 'provisional', 'full_confirmed']),
  base_evidence_sha256: confirmationSha256Schema,
  base_quality_micros: confirmationScoreMicrosSchema,
  base_stderr_micros: confirmationScoreMicrosSchema,
  base_model_factor_bps: confirmationFactorSchema,
  base_tool_factor_bps: confirmationFactorSchema,
  full_quality_micros: confirmationScoreMicrosSchema.nullable(),
  full_stderr_micros: confirmationScoreMicrosSchema.nullable(),
  semantic_factor_bps: confirmationFactorSchema.nullable(),
  applied_factor_bps: confirmationFactorSchema.nullable(),
  full_effective_micros: confirmationScoreMicrosSchema.nullable(),
  bundle_id: z.string().uuid().nullable(),
  created_at: confirmationTimestampSchema,
  updated_at: confirmationTimestampSchema,
})

const confirmationBundleTicketSchema = z.strictObject({
  ticket_id: z.string().uuid(),
  validator_hotkey: z.string().min(1),
  slot_id: z.string().min(1),
  status: z.enum(['issued', 'scored', 'expired']),
  attempt: z.number().int().positive(),
  issued_at: confirmationTimestampSchema,
  deadline: confirmationTimestampSchema,
  failure_reason: z.string().nullable(),
  // The signed, allowlisted diagnostics behind ``failure_reason``. Optional on
  // the wire: a reporter predating the contract sends neither, so an older
  // ticket in the same list must still parse.
  failure_class: z.string().min(1).nullable().default(null),
  failure_stage: z.string().min(1).nullable().default(null),
  // The scorer's own bounded status behind a forwarded `longmem_*` class, so
  // a `*_http_status` failure says WHICH status without a host log. Absent for
  // every reporter and class that has no status behind it; `0` is the scorer's
  // value for "broke before a status existed" and is not the same as absent.
  // This object is strict, so the field must be declared here before Platform
  // can return it -- an undeclared key fails the whole ticket parse.
  failure_status: z.number().int().min(0).max(599).nullable().default(null),
  failed_at: confirmationTimestampSchema.nullable(),
  // Allowlisted Go→Python prepare-report 409. Null when prepare never ran or
  // succeeded; a consumer must not require it of historical tickets.
  prepare_rejection: z
    .enum([
      'go_evidence_digest_mismatch',
      'go_evidence_fields_drifted',
      'unsupported_ablation_status',
      'unsupported_ablation_contract',
      'ablation_profile_drift',
      'ablation_accounting',
      'ablation_digest_mismatch',
      'longmem_profile_drift',
      'longmem_accounting',
      'longmem_digest_mismatch',
      'longmem_latency_drift',
      'unsupported_bench_version',
      'confirmation_wire',
      'confirmation_evidence',
      'unclassified',
    ])
    .nullable()
    .default(null),
  prepare_rejected_at: confirmationTimestampSchema.nullable().default(null),
})

export const confirmationBundleViewSchema = z
  .strictObject({
    bundle_id: z.string().uuid(),
    artifact_sha256: confirmationSha256Schema,
    // Generated contract says `number`; see confirmationBundleSubjectSchema.
    bench_version: z.number().int().positive(),
    profile_revision: z.string().min(1).max(128),
    profile_checksum: confirmationSha256Schema,
    retest_generation: z.number().int().nonnegative(),
    generation_reason: z.enum(['initial', 'operator_retest', 'settings_supersession']),
    source_bundle_id: z.string().uuid().nullable(),
    state: confirmationBundleStateSchema,
    settings_revision: z.number().int().positive(),
    settings_checksum: confirmationSha256Schema,
    qualification_status: z.enum(['qualified', 'unqualified']).nullable(),
    completion_mode: z.enum(['shadow', 'enforce']).nullable(),
    completion_ticket_id: z.string().uuid().nullable(),
    evidence_sha256: confirmationSha256Schema.nullable(),
    reporter_hotkey: z.string().min(1).nullable(),
    bundle_signature: z.string().regex(/^[0-9a-f]{2,512}$/).nullable(),
    evidence_root: confirmationEvidenceRootSchema.nullable(),
    verified_at: confirmationTimestampSchema.nullable(),
    completed_at: confirmationTimestampSchema.nullable(),
    created_at: confirmationTimestampSchema,
    updated_at: confirmationTimestampSchema,
    subjects: z.array(confirmationBundleSubjectSchema),
    dimensions: z.array(confirmationDimensionEvidenceSchema),
    tickets: z.array(confirmationBundleTicketSchema),
  } satisfies PlatformResponseShape<GeneratedConfirmationBundleView>)
  .superRefine((bundle, context) => {
    const initialGeneration = bundle.generation_reason === 'initial'
    const validGenerationLineage = initialGeneration
      ? bundle.retest_generation === 0 && bundle.source_bundle_id === null
      : bundle.retest_generation > 0 && bundle.source_bundle_id !== null
    if (!validGenerationLineage) {
      context.addIssue({ code: 'custom', message: 'bundle generation lineage is inconsistent' })
    }
    const completion = [
      bundle.qualification_status,
      bundle.completion_mode,
      bundle.completion_ticket_id,
      bundle.evidence_sha256,
      bundle.reporter_hotkey,
      bundle.bundle_signature,
      bundle.evidence_root,
      bundle.verified_at,
      bundle.completed_at,
    ]
    const hasCompletedEvidence = completion.every((value) => value !== null)
    const hasNoCompletedEvidence = completion.every((value) => value === null)
    if (!hasCompletedEvidence && !hasNoCompletedEvidence) {
      context.addIssue({ code: 'custom', message: 'bundle completion fields are inconsistent' })
    }
    if (bundle.state === 'completed' && !hasCompletedEvidence) {
      context.addIssue({ code: 'custom', message: 'completed bundle requires completion evidence' })
    }
    if (
      bundle.state !== 'completed' &&
      bundle.state !== 'superseded' &&
      !hasNoCompletedEvidence
    ) {
      context.addIssue({ code: 'custom', message: 'unfinished bundle cannot publish completion evidence' })
    }
    if (!hasCompletedEvidence && bundle.dimensions.length > 0) {
      context.addIssue({ code: 'custom', message: 'bundle without completion evidence cannot publish dimensions' })
    }
    if (bundle.evidence_root) {
      const root = bundle.evidence_root
      if (
        root.artifact_sha256 !== bundle.artifact_sha256 ||
        root.confirmation_profile_revision !== bundle.profile_revision ||
        root.confirmation_profile_checksum !== bundle.profile_checksum ||
        root.retest_generation !== bundle.retest_generation ||
        root.settings_revision !== bundle.settings_revision ||
        root.settings_checksum !== bundle.settings_checksum
      ) {
        context.addIssue({ code: 'custom', message: 'evidence root does not bind this bundle' })
      }
      if (
        bundle.completion_mode === null ||
        root.inference_ablation.evidence.mode !== bundle.completion_mode ||
        root.embedding_ablation.evidence.mode !== bundle.completion_mode
      ) {
        context.addIssue({
          code: 'custom',
          message: 'completion_mode does not match the signed ablation evidence',
        })
      }
    }
    if (
      bundle.completion_ticket_id !== null &&
      !bundle.tickets.some(
        (ticket) =>
          ticket.ticket_id === bundle.completion_ticket_id && ticket.status === 'scored',
      )
    ) {
      context.addIssue({
        code: 'custom',
        message: 'completion_ticket_id must identify a scored ticket in this bundle',
      })
    }
    if (
      bundle.completion_mode === 'shadow' &&
      bundle.subjects.some((subject) => subject.result_status === 'full_confirmed')
    ) {
      context.addIssue({
        code: 'custom',
        message: 'shadow completion cannot make a subject fully confirmed',
      })
    }
    if (new Set(bundle.dimensions.map((row) => row.dimension)).size !== bundle.dimensions.length) {
      context.addIssue({ code: 'custom', message: 'dimension rows must be unique' })
    }
    if (
      hasCompletedEvidence &&
      bundle.dimensions.map((row) => row.dimension).sort().join(',') !==
        'embedding_ablation,inference_ablation,longmemeval'
    ) {
      context.addIssue({
        code: 'custom',
        message: 'completed bundles must publish all three dimension rows',
      })
    }
  })

export const confirmationShadowCalibrationSchema = z
  .strictObject({
    observed_from_utc_day: z.string().regex(/^\d{4}-\d{2}-\d{2}$/).nullable(),
    observed_through_utc_day: z.string().regex(/^\d{4}-\d{2}-\d{2}$/).nullable(),
    observation_days: z.number().int().nonnegative(),
    confirmation_profile_revision: z.string().min(1).max(128).nullable(),
    confirmation_profile_checksum: confirmationSha256Schema.nullable(),
    base_run_count: z.number().int().nonnegative(),
    measured_base_cost_microusd: z.number().int().nonnegative().nullable(),
    confirmation_bundle_count: z.number().int().nonnegative(),
    measured_bundle_cost_microusd: z.number().int().nonnegative().nullable(),
    bench_version: z.number().int().positive().default(9),
    // completed = produced verified evidence. Superseded/failed generations are
    // separate axes so an execution outage is not read as an unpromoted cohort.
    completed_bundle_count: z.number().int().nonnegative(),
    superseded_bundle_count: z.number().int().nonnegative().default(0),
    failed_bundle_count: z.number().int().nonnegative().default(0),
    qualified_bundle_count: z.number().int().nonnegative(),
    promotion_rate_bps: z.number().int().min(0).max(10_000).nullable(),
    projected_daily_spend_microusd: z.number().int().nonnegative().nullable(),
    epoch_duration_seconds: z.number().int().positive().nullable(),
    projected_epoch_spend_microusd: z.number().int().nonnegative().nullable(),
    epoch_projection_unavailable_reason: z.string().min(1).nullable(),
  })
  .superRefine((calibration, context) => {
    if (
      (calibration.confirmation_profile_revision === null) !==
      (calibration.confirmation_profile_checksum === null)
    ) {
      context.addIssue({ code: 'custom', message: 'confirmation profile identity must be complete' })
    }
    if (calibration.qualified_bundle_count > calibration.completed_bundle_count) {
      context.addIssue({ code: 'custom', message: 'qualified count cannot exceed completed count' })
    }
    if ((calibration.base_run_count === 0) !== (calibration.measured_base_cost_microusd === null)) {
      context.addIssue({ code: 'custom', message: 'base cost availability must match its sample count' })
    }
    if (
      (calibration.confirmation_bundle_count === 0) !==
      (calibration.measured_bundle_cost_microusd === null)
    ) {
      context.addIssue({ code: 'custom', message: 'bundle cost availability must match its sample count' })
    }
    if ((calibration.completed_bundle_count === 0) !== (calibration.promotion_rate_bps === null)) {
      context.addIssue({ code: 'custom', message: 'promotion rate availability must match its sample count' })
    }
    const dailyAvailable = calibration.observation_days > 0
    if (
      dailyAvailable !== (calibration.observed_from_utc_day !== null) ||
      dailyAvailable !== (calibration.observed_through_utc_day !== null) ||
      dailyAvailable !== (calibration.projected_daily_spend_microusd !== null)
    ) {
      context.addIssue({ code: 'custom', message: 'daily projection requires a complete observation window' })
    } else if (dailyAvailable) {
      const from = Date.parse(`${calibration.observed_from_utc_day}T00:00:00Z`)
      const through = Date.parse(`${calibration.observed_through_utc_day}T00:00:00Z`)
      const inclusiveDays = Math.round((through - from) / 86_400_000) + 1
      if (calibration.observation_days !== inclusiveDays) {
        context.addIssue({ code: 'custom', message: 'observation days must match the UTC date window' })
      }
    }
    const epochAvailable = calibration.epoch_duration_seconds !== null
    if (
      epochAvailable !== (calibration.projected_epoch_spend_microusd !== null) ||
      epochAvailable === (calibration.epoch_projection_unavailable_reason !== null)
    ) {
      context.addIssue({ code: 'custom', message: 'epoch projection must expose exactly one availability state' })
    }
  })

export const confirmationBundleListSchema = z
  .strictObject({
    items: z.array(confirmationBundleViewSchema),
    count: z.number().int().nonnegative(),
    generation: z.enum(['active', 'all']),
    active_bench_version: z.number().int().positive(),
    budget: z.strictObject({
      utc_day: z.string().regex(/^\d{4}-\d{2}-\d{2}$/),
      revision: z.number().int().nonnegative(),
      issued_attempts: z.number().int().nonnegative(),
      outstanding_reserved_microusd: z.number().int().nonnegative(),
      settled_microusd: z.number().int().nonnegative(),
    }),
    shadow_calibration: confirmationShadowCalibrationSchema,
  } satisfies PlatformResponseShape<GeneratedConfirmationBundleList>)
  .superRefine((response, context) => {
    if (response.count < response.items.length) {
      context.addIssue({ code: 'custom', message: 'count cannot be smaller than returned bundle rows' })
    }
  })

export const confirmationBundleListInputSchema = z.strictObject({
  // Bundles are an expensive evidence lineage. Keep the normal worklist on
  // current-era evidence; historical rows require an explicit audit request.
  generation: z.enum(['active', 'all']).default('active'),
  state: confirmationBundleStateSchema.optional(),
  limit: z.number().int().min(1).max(200).default(100),
  offset: z.number().int().min(0).default(0),
})

export const confirmationBundleDetailInputSchema = z.strictObject({
  bundleId: z.string().uuid(),
})

export const authorizeConfirmationBundleRetestInputSchema = z.strictObject({
  bundleId: z.string().uuid(),
  requestId: z.string().uuid(),
  expectedGeneration: z.number().int().nonnegative(),
  reason: auditReasonSchema(8),
  confirmation: z.literal(CONFIRMATION_BUNDLE_RETEST_CONFIRMATION),
})

export const confirmationBundleRetestResponseSchema = z.strictObject({
  authorization_id: z.string().uuid(),
  superseded_bundle_id: z.string().uuid(),
  bundle: confirmationBundleViewSchema,
  replayed: z.boolean(),
})

export type ConfirmationBundleSettings = z.infer<typeof confirmationBundleSettingsSchema>
export type ConfirmationBundleSettingsControl = z.infer<
  typeof confirmationBundleSettingsControlSchema
>
export type ConfirmationBundleView = z.infer<typeof confirmationBundleViewSchema>
export type ConfirmationBundleList = z.infer<typeof confirmationBundleListSchema>

// SN118 validator slot policy.
//
// How many concurrent benchmark slots the platform will issue live tickets for
// on any ONE validator, plus the disk circuit breaker that narrows a nearly-full
// host to a single slot. Platform-owned, stored as an append-only revision and
// resolved on the dispatch path behind a short TTL, so the cap is both the kill
// switch (drop to 1 and multi-slot dispatch stops at the next ticket issue) and
// the ramp control (2 -> 3 -> 4 as confidence grows) with no platform redeploy.
//
// Sibling of the queue policy above: same append-only revision store, same
// optimistic-concurrency guard, same audited actor. It answers a different
// question, though — the queue policy decides WHICH job a validator is handed,
// this decides HOW MANY it may hold at once.
//
// Deliberately NOT the product feature-flag system fronted by
// `update_feature_flag` / `set_feature_flag_override`: those are boolean,
// per-user/company/domain product entitlements served by `backend` from a
// different database.
//
// The bounds below mirror ditto-platform's `ValidatorSlotSettings` exactly, so
// operator input the platform would reject never reaches the admin API, but the
// platform stays the authority: its 409/422 detail text is surfaced verbatim.
export const VALIDATOR_SLOT_SETTINGS_SCOPE = '*'

// The protocol's own maximum advertised slots (`^slot-[0-7]$`). A schema bound,
// not a policy knob: the operator cap can narrow the fleet but can never widen
// it past what a validator is able to advertise.
export const VALIDATOR_HARD_SLOT_CEILING = 8

// `SystemMetrics.disk_percent` is reported on a 5% grid, so a ceiling off that
// grid would fire at the next grid point up and silently misdescribe itself (87
// behaves exactly like 90). The platform rejects it; reject it here too.
export const DISK_PERCENT_QUANTUM = 5

// `cpu_percent` and `memory_percent` ride the identical grid, so every ceiling in
// this policy is held to it.
export const CEILING_DISABLED = 0
export const MIN_ENABLED_CEILING = 50
const SS58_HOTKEY_PATTERN = /^[1-9A-HJ-NP-Za-km-z]{47,48}$/

// A ceiling is either CEILING_DISABLED ("do not gate on this resource at all") or
// a multiple of 5 in [MIN_ENABLED_CEILING, 100]. Below 50 a ceiling throttles a
// healthy host rather than protecting a failing one.
function refineCeiling(value: number, key: string, context: z.RefinementCtx) {
  if (value === CEILING_DISABLED) return
  if (value % DISK_PERCENT_QUANTUM) {
    context.addIssue({
      code: 'custom',
      message: `${key} must be a multiple of ${DISK_PERCENT_QUANTUM} because heartbeat host metrics are reported on that grid`,
      path: [key],
    })
  }
  if (value < MIN_ENABLED_CEILING) {
    context.addIssue({
      code: 'custom',
      message: `${key} must be ${CEILING_DISABLED} (disabled) or at least ${MIN_ENABLED_CEILING}`,
      path: [key],
    })
  }
}

// One validator's departure from the subnet-wide policy. Validators differ a
// lot in CPU, RAM and disk (their heartbeats carry host_specs), so a uniform cap
// is wrong for most of them. `null`/absent inherits the global value; an
// override never widens past what the validator advertises, and the resource
// ceilings and pause list still apply on top of it.
export const MAX_PER_VALIDATOR_OVERRIDES = 256

export const validatorSlotOverrideSchema = z
  .object({
    max_concurrent_slots: z
      .number()
      .int()
      .min(1)
      .max(VALIDATOR_HARD_SLOT_CEILING)
      .nullable()
      .optional(),
    generator_round_reserved_slots: z
      .number()
      .int()
      .min(0)
      .max(VALIDATOR_HARD_SLOT_CEILING)
      .nullable()
      .optional(),
  })
  .refine(
    (value) =>
      value.max_concurrent_slots != null || value.generator_round_reserved_slots != null,
    {
      message:
        'a per_validator override must set max_concurrent_slots or generator_round_reserved_slots; remove the entry to inherit the global policy',
    },
  )

// Every knob is REQUIRED. A revision stores the complete policy and never a
// diff, so a field omitted from a write is not inherited from the current
// revision — it would resolve to the shipped default. The platform correctly
// 422s a partial body; defaulting here would pre-fill it into a full body before
// it ever got there, and the operator would silently ship a default they never
// chose. That is the empty-default failure class, so there are no `.default()`
// calls in this object.
export const validatorSlotSettingsSchema = z
  .object({
    max_concurrent_slots: z.number().int().min(1).max(VALIDATOR_HARD_SLOT_CEILING),
    // Tier one, the throttle: cross a per-resource ceiling and the validator is
    // held to `disk_restricted_slots` concurrent leases.
    disk_percent_ceiling: z.number().int().min(CEILING_DISABLED).max(100),
    memory_percent_ceiling: z.number().int().min(CEILING_DISABLED).max(100),
    cpu_percent_ceiling: z.number().int().min(CEILING_DISABLED).max(100),
    // Tier two, the refusal: cross this on any ENABLED resource and the validator
    // is issued no tickets at all until a later heartbeat says it recovered. A
    // resource whose own ceiling is CEILING_DISABLED is exempt here too, which is
    // what keeps a pinned CPU — the ordinary state of a working benchmark host —
    // from blocking anything by default.
    resource_block_percent_ceiling: z.number().int().min(CEILING_DISABLED).max(100),
    // Exact-validator issuance brakes. Required on every whole-policy write so
    // an older or partial client cannot resume a paused validator while
    // changing an unrelated capacity knob.
    paused_validator_hotkeys: z.array(z.string().regex(SS58_HOTKEY_PATTERN)).max(256),
    // Slots on each validator held back for generator-competition round runs
    // while rounds are enabled: min(n, allowed - 1), so at least one slot stays
    // for canonical and retest work. Optional on the wire only so a platform
    // that predates it still parses; Platform refuses a write that omits it (or
    // per_validator) while the current revision sets a non-default value, so
    // leaving either out can never silently reset it.
    generator_round_reserved_slots: z
      .number()
      .int()
      .min(0)
      .max(VALIDATOR_HARD_SLOT_CEILING)
      .optional(),
    // Per-validator overrides keyed by ss58 hotkey.
    per_validator: z
      .record(z.string().regex(SS58_HOTKEY_PATTERN), validatorSlotOverrideSchema)
      .optional(),
  })
  .superRefine((value, context) => {
    if (
      value.per_validator &&
      Object.keys(value.per_validator).length > MAX_PER_VALIDATOR_OVERRIDES
    ) {
      context.addIssue({
        code: 'custom',
        message: `per_validator holds at most ${MAX_PER_VALIDATOR_OVERRIDES} overrides`,
        path: ['per_validator'],
      })
    }
    refineCeiling(value.disk_percent_ceiling, 'disk_percent_ceiling', context)
    refineCeiling(value.memory_percent_ceiling, 'memory_percent_ceiling', context)
    refineCeiling(value.cpu_percent_ceiling, 'cpu_percent_ceiling', context)
    refineCeiling(
      value.resource_block_percent_ceiling,
      'resource_block_percent_ceiling',
      context,
    )
    const highestThrottle = Math.max(
      value.disk_percent_ceiling,
      value.memory_percent_ceiling,
      value.cpu_percent_ceiling,
    )
    if (
      value.resource_block_percent_ceiling !== CEILING_DISABLED &&
      value.resource_block_percent_ceiling < highestThrottle
    ) {
      context.addIssue({
        code: 'custom',
        message: `resource_block_percent_ceiling must be at or above every enabled per-resource ceiling (${highestThrottle}); a hard stop below the throttle makes the throttle unreachable`,
        path: ['resource_block_percent_ceiling'],
      })
    }
    if (
      value.paused_validator_hotkeys.some(
        (hotkey, index) =>
          index > 0 && hotkey <= value.paused_validator_hotkeys[index - 1],
      )
    ) {
      context.addIssue({
        code: 'custom',
        message: 'paused_validator_hotkeys must be sorted and duplicate-free',
        path: ['paused_validator_hotkeys'],
      })
    }
  })

export const validatorSlotSettingsRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: validatorSlotSettingsSchema,
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
})

export const effectiveValidatorSlotSettingsSchema = z.object({
  revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: validatorSlotSettingsSchema,
  // Revision 0 is the module-level default. It was never written to a row, so
  // it carries no checksum.
  checksum: z.string().regex(/^(?:[0-9a-f]{64})?$/),
  source: z.enum(['revision', 'default']),
  hard_slot_ceiling: z.number().int().positive(),
  // How many slots a validator is held to once ANY per-resource ceiling is
  // tripped. Named for disk because disk was the only breaker when it landed.
  disk_restricted_slots: z.number().int().nonnegative(),
  // Upper bound in seconds on how long a Backroom change takes to reach the
  // dispatch path. 0 means every read re-reads.
  max_age_seconds: z.number().nonnegative(),
})

// How the policy resolves for one validator right now, computed by Platform with
// the same functions ticket issue calls, beside the hardware it announced.
export const validatorSlotAllocationSchema = z.object({
  validator_hotkey: z.string(),
  seen_at: z.string().nullable(),
  online: z.boolean(),
  issuance_paused: z.boolean(),
  // Whether the heartbeat advertises generator-round support; a validator that
  // does not reserves nothing.
  round_capable: z.boolean(),
  override: validatorSlotOverrideSchema.nullable(),
  advertised_slots: z.number().int().nonnegative(),
  healthy_slots: z.number().int().nonnegative(),
  max_concurrent_slots: z.number().int().positive(),
  allowed_slots: z.number().int().nonnegative(),
  configured_reserved_round_slots: z.number().int().nonnegative(),
  reserved_round_slots: z.number().int().nonnegative(),
  non_round_slot_budget: z.number().int().nonnegative(),
  live_leases_by_purpose: z.record(z.string(), z.number().int().nonnegative()),
  host_specs: screenerHostSpecsSchema.nullable(),
  cpu_percent: z.number().int().nullable(),
  memory_percent: z.number().int().nullable(),
  disk_percent: z.number().int().nullable(),
})

export const validatorSlotSettingsControlSchema = z.object({
  current: z.array(validatorSlotSettingsRevisionSchema),
  history: z.array(validatorSlotSettingsRevisionSchema),
  default: validatorSlotSettingsSchema,
  effective: effectiveValidatorSlotSettingsSchema,
  // Optional only so a Backroom deployed ahead of Platform still parses.
  generator_round_reservation_active: z.boolean().optional(),
  fleet: z.array(validatorSlotAllocationSchema).optional(),
})

// The confirmation names the RESULTING cap, so the number is stated twice in one
// request and a fat-fingered ramp cannot land silently. Backroom must never
// build this string from the caller's own number — that would collapse the two
// statements back into one and confirm nothing. The caller supplies both halves
// independently and this only checks that they agree.
export function validatorSlotConfirmation(maxConcurrentSlots: number) {
  return `APPLY VALIDATOR SLOT CAP ${maxConcurrentSlots}`
}

export function validatorIssuanceConfirmation(validatorHotkey: string, paused: boolean) {
  return `${paused ? 'PAUSE' : 'RESUME'} VALIDATOR ${validatorHotkey}`
}

export const setValidatorIssuancePauseInputSchema = z
  .object({
    validatorHotkey: z.string().regex(SS58_HOTKEY_PATTERN),
    paused: z.boolean(),
    expectedRevision: z.number().int().nonnegative(),
    reason: auditReasonSchema(8),
    confirmation: z.string(),
  })
  .superRefine((input, context) => {
    const expected = validatorIssuanceConfirmation(input.validatorHotkey, input.paused)
    if (input.confirmation !== expected) {
      context.addIssue({
        code: 'custom',
        message: `confirmation must be exactly ${expected}`,
        path: ['confirmation'],
      })
    }
  })

export const setValidatorSlotSettingsInputSchema = z
  .object({
    scope: z
      .literal(VALIDATOR_SLOT_SETTINGS_SCOPE)
      .default(VALIDATOR_SLOT_SETTINGS_SCOPE),
    expectedRevision: z.number().int().nonnegative(),
    settings: validatorSlotSettingsSchema,
    reason: auditReasonSchema(8),
    // Not a literal: the expected text depends on the cap being applied, and the
    // caller has to type the number themselves for the double statement to mean
    // anything.
    confirmation: z.string(),
  })
  .superRefine((input, context) => {
    const expected = validatorSlotConfirmation(input.settings.max_concurrent_slots)
    if (input.confirmation !== expected) {
      context.addIssue({
        code: 'custom',
        message: `confirmation must be exactly ${expected}, naming the cap this revision applies`,
        path: ['confirmation'],
      })
    }
  })

export type ValidatorSlotSettings = z.infer<typeof validatorSlotSettingsSchema>
export type ValidatorSlotOverride = z.infer<typeof validatorSlotOverrideSchema>
export type ValidatorSlotAllocation = z.infer<typeof validatorSlotAllocationSchema>
export type ValidatorSlotSettingsControl = z.infer<
  typeof validatorSlotSettingsControlSchema
>
export type ValidatorSlotSettingsRevision = z.infer<
  typeof validatorSlotSettingsRevisionSchema
>
export type SetValidatorIssuancePauseInput = z.infer<
  typeof setValidatorIssuancePauseInputSchema
>

// Scoring lease clocks (ditto-subnet #1156). One TTL governs the deadline
// stamped on NEW canonical scoring tickets and on new score-retest replacement
// tickets; a live ticket keeps the deadline it was minted with. The bounds
// mirror ditto-platform's `ScoringLeaseSettings`: the floor stays above the
// observed 8-wide v11 completion maximum, and the ceiling is the validator
// Compose stop grace (245 minutes) minus five minutes for the signed report.
// The platform stays the authority and its 409/422 text is surfaced verbatim.
export const SCORING_LEASE_SETTINGS_SCOPE = '*'
export const SCORING_TICKET_TTL_MIN_MINUTES = 60
export const SCORING_TICKET_TTL_MAX_MINUTES = 240
export const SCORING_TICKET_TTL_DEFAULT_MINUTES = 180

// Required, never defaulted: a revision stores the whole policy, so a field
// left out of a write must be refused rather than filled with a default.
export const scoringLeaseSettingsSchema = z.object({
  scoring_ticket_ttl_minutes: z
    .number()
    .int()
    .min(SCORING_TICKET_TTL_MIN_MINUTES)
    .max(SCORING_TICKET_TTL_MAX_MINUTES),
})

export const scoringLeaseSettingsRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: scoringLeaseSettingsSchema,
  settings_valid: z.boolean().optional(),
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
})

export const scoringLeaseSettingsControlSchema = z.object({
  current: z.array(scoringLeaseSettingsRevisionSchema),
  history: z.array(scoringLeaseSettingsRevisionSchema),
  default: scoringLeaseSettingsSchema,
  effective: z.object({
    revision: z.number().int().nonnegative(),
    scope: z.string(),
    settings: scoringLeaseSettingsSchema,
    settings_valid: z.boolean().optional(),
    // Revision 0 is the shipped default and carries no checksum.
    checksum: z.string().regex(/^(?:[0-9a-f]{64})?$/),
    source: z.enum(['revision', 'default']),
    min_scoring_ticket_ttl_minutes: z.number().int().positive(),
    max_scoring_ticket_ttl_minutes: z.number().int().positive(),
    // Upper bound in seconds on how long a write takes to reach issuance.
    max_age_seconds: z.number().nonnegative(),
  }),
})

// Names the RESULTING TTL so the number is stated twice in one request. The
// caller supplies both halves; this only checks that they agree.
export function scoringLeaseConfirmation(scoringTicketTtlMinutes: number) {
  return `APPLY SCORING TICKET TTL ${scoringTicketTtlMinutes} MINUTES`
}

export const setScoringLeaseSettingsInputSchema = z
  .object({
    scope: z.literal(SCORING_LEASE_SETTINGS_SCOPE).default(SCORING_LEASE_SETTINGS_SCOPE),
    expectedRevision: z.number().int().nonnegative(),
    settings: scoringLeaseSettingsSchema,
    reason: auditReasonSchema(8),
    confirmation: z.string(),
  })
  .superRefine((input, context) => {
    const expected = scoringLeaseConfirmation(input.settings.scoring_ticket_ttl_minutes)
    if (input.confirmation !== expected) {
      context.addIssue({
        code: 'custom',
        message: `confirmation must be exactly ${expected}, naming the TTL this revision applies`,
        path: ['confirmation'],
      })
    }
  })

export type ScoringLeaseSettings = z.infer<typeof scoringLeaseSettingsSchema>
export type ScoringLeaseSettingsControl = z.infer<typeof scoringLeaseSettingsControlSchema>
export type SetScoringLeaseSettingsInput = z.infer<typeof setScoringLeaseSettingsInputSchema>

// What the operator screen needs from the fleet to choose a cap, read from the
// platform's existing public validator heartbeat view. It is decoration, not
// policy: the cap is a subnet-global number and the platform resolves it without
// consulting any of this. But a cap is only meaningful against the capacity the
// fleet advertises and the disk headroom it reports, so the numbers belong next
// to the control rather than in a separate console.
//
// Deliberately lenient. Heartbeats arrive from validators running several
// protocol versions and the block is advisory, so an unreadable field degrades
// to an honest blank instead of failing the page that carries the kill switch.

// A slot the platform released out from under a still-executing benchmark. An
// operator eviction ends the platform's half of a lease at once; the
// validator's container runs to completion and has its late score refused with
// a 409. For that window the host is doing a full benchmark's worth of work
// that cannot produce a score, and before this signal existed every such slot
// rendered as Idle — which is how a fleet with no headroom reads as a fleet
// with plenty. A slot listed here is NOT free: treat it as occupied when
// reasoning about fleet headroom, even in the `indeterminate` state.
export const publicOrphanedSlotSchema = z.object({
  agent_id: z.string(),
  agent_name: z.string().nullish().default(null),
  bench_version: z.number().int().positive(),
  evicted_at: z.string(),
  original_deadline: z.string().nullish().default(null),
  orphaned_for_seconds: z.number().nonnegative(),
  protocol_version: z.number().nullish().default(null),
  reason: z.string(),
  slot_id: z.string(),
  state: z.enum(['still_running', 'indeterminate']),
})

export const validatorUpdaterStatusSchema = z
  .object({
    candidate_descriptor: z.string().nullable().optional(),
    candidate_version: z.string().nullable().optional(),
    channel: z.literal('compat-2').nullable().optional(),
    current_descriptor: z.string().nullable().optional(),
    current_version: z.string().nullable().optional(),
    enabled: z.boolean(),
    failed_candidate_count: z.number().int().min(0).max(100),
    last_failure_at: z.number().int().nonnegative().nullable().optional(),
    last_failure_reason: z
      .enum([
        'candidate_deploy_failed',
        'candidate_readiness_failed',
        'transaction_interrupted',
        'unknown',
      ])
      .nullable()
      .optional(),
    last_success_at: z.number().int().nonnegative().nullable().optional(),
    self_refresh_installed: z.boolean().nullable().optional(),
    self_refresh_revision: z.string().nullable().optional(),
    self_refresh_last_success_at: z.number().int().nonnegative().nullable().optional(),
    observed_at: z.number().int().nonnegative(),
    retry_after: z.number().int().nonnegative().nullable().optional(),
    state: z.enum([
      'not_managed',
      'disabled',
      'unavailable',
      'idle',
      'prefetched',
      'draining',
      'replacing',
      'verifying',
      'rollback',
      'backoff',
      'retry_ready',
      'suppressed',
    ]),
    suppressed: z.boolean(),
    transaction_phase: z
      .enum([
        'prepared',
        'drained',
        'old_stopped',
        'candidate_started',
        'committed',
        'rollback_pending',
        'rollback_ready',
      ])
      .nullable()
      .optional(),
  } satisfies PlatformResponseShape<GeneratedValidatorUpdaterStatus>)
  .nullable()
  .optional()
  .catch(null)

// Run time and dropped leases against peers on the same agents (#2921).
// Telemetry only; reasons mirror Platform's ValidatorRunHealthReason.
export const validatorRunHealthSchema = z.object({
  scored_runs: z.number().int().nonnegative(),
  shared_agent_runs: z.number().int().nonnegative(),
  median_run_seconds: z.number().nonnegative().nullable(),
  median_peer_run_ratio: z.number().nonnegative().nullable(),
  dropped_leases: z.number().int().nonnegative(),
  drop_rate: z.number().min(0).max(1).nullable(),
  seed_deadline_expiries: z.number().int().nonnegative(),
  reasons: z.array(z.enum(['slow_runs', 'peer_scored_expiries', 'seed_deadline_expiries'])),
} satisfies PlatformResponseShape<GeneratedValidatorRunHealth>)

export type ValidatorRunHealth = z.infer<typeof validatorRunHealthSchema>

export const validatorFleetMemberSchema = z
  .object({
    validator_hotkey: z.string(),
    // Slots the validator itself advertises. The cap narrows this; it can never
    // widen it, so a validator advertising 1 stays at 1 however high the cap goes.
    configured_slots: z.number().int().nonnegative().catch(1),
    healthy_slots: z.array(z.string()).catch([]),
    admission: z.string().catch('accepting'),
    // Leases the validator is running right now, which is what the cap gates at
    // the next ticket issue. Only the count crosses into the console.
    active_benchmarks: z.array(z.unknown()).catch([]),
    online: z.boolean().catch(false),
    system_metrics: z
      .object({ disk_percent: z.number().int().min(0).max(100) })
      .nullish()
      .catch(null),
    // Whether this validator can serve the active benchmark version, and if
    // not, why. This is the gate the platform itself applies before leasing
    // work, so anything other than `serving` means the validator is issued
    // nothing and cannot earn a score however healthy its host metrics read.
    // `catch('serving')` because an older platform that predates the field does
    // not do this gate — every validator is effectively serving — and a
    // malformed value on an advisory page must never blank the cap control.
    bench_serviceability: z
      .enum(['serving', 'scorer_unverified', 'software_obsolete'])
      .catch('serving'),
    // Slots whose lease an operator evicted while the validator's benchmark
    // container may still be executing. Empty in the ordinary case; a slot here
    // is NOT free capacity.
    orphaned_slots: z.array(publicOrphanedSlotSchema).catch([]),
    updater_status: validatorUpdaterStatusSchema,
    // Aggregate 48h drop rate, peer run ratio, and /seed stall counts.
    // `catch(null)` so a malformed advisory field never blanks the kill-switch
    // console and an older Platform that omits it resolves cleanly to null.
    run_health: validatorRunHealthSchema.nullable().optional().catch(null),
  })
  .transform((member) => ({
    validator_hotkey: member.validator_hotkey,
    configured_slots: member.configured_slots,
    healthy_slot_count: member.healthy_slots.length,
    admission: member.admission,
    active_benchmark_count: member.active_benchmarks.length,
    online: member.online,
    // Null means this validator did not report host metrics, which is not the
    // same as reporting a healthy disk. The console renders the difference.
    disk_percent: member.system_metrics?.disk_percent ?? null,
    bench_serviceability: member.bench_serviceability,
    orphaned_slots: member.orphaned_slots,
    updater_status: member.updater_status ?? null,
    run_health: member.run_health ?? null,
  }))

export const validatorFleetSchema = z.object({
  generated_at: z.string(),
  // The benchmark version the platform is scoring now — the era every lease is
  // issued against. Nullish for a platform that predates the field; the console
  // omits the era label rather than guessing one.
  active_bench_version: z.number().int().positive().nullish().default(null),
  // Window covered by each validator's `run_health` summary; optional for
  // backward compatibility with older Platform builds.
  run_health_window_hours: z.number().int().positive().optional(),
  validators: z.array(validatorFleetMemberSchema).catch([]),
})

export type ValidatorFleet = z.infer<typeof validatorFleetSchema>
export type ValidatorFleetMember = z.infer<typeof validatorFleetMemberSchema>

// MCP fleet observability keeps identity the slot-cap console deliberately
// drops: software_version, protocol, stack component revisions, scorer probe
// identity, and updater current/candidate. Progress is aggregate-only and
// bounded to the eight supported slots; private per-check data stays out.
const validatorRunProgressSchema = z.object({
  agent_id: z.string().uuid(),
  slot_id: z.string().max(64),
  bench_version: z.number().int().positive(),
  started_at: z.string().max(64),
  stage: z.string().max(64).nullish().catch(null),
  completed_checks: z.number().int().min(0).max(10_000).nullish().catch(null),
  total_checks: z.number().int().min(1).max(10_000).nullish().catch(null),
  percent: z.number().int().min(0).max(100).nullish().catch(null),
  stalled: z.boolean().nullish().catch(null),
  purpose: z.string().max(64).nullish().catch(null),
})

const validatorComponentIdentitySchema = z
  .object({
    image_digest: z.string().nullish().catch(null),
    source_revision: z.string().nullish().catch(null),
    version: z.string().nullish().catch(null),
    provenance: z.string().catch('unknown'),
  })
  .nullish()
  .catch(null)

export const validatorFleetObservabilityMemberSchema = z
  .object({
    validator_hotkey: z.string(),
    software_version: z.string().catch('unreported'),
    protocol_version: z.number().int().positive().catch(0),
    configured_slots: z.number().int().nonnegative().catch(1),
    allowed_slots: z.number().int().nonnegative().nullish().catch(null),
    // Host memory admission at the live cap and its fix path (SN-488).
    memory_admitted_slots: z.number().int().nonnegative().nullish().catch(null),
    memory_required_mib: z.number().int().nonnegative().nullish().catch(null),
    memory_note: z.string().nullish().catch(null),
    issuance_paused: z.boolean().catch(false),
    healthy_slots: z.array(z.string()).catch([]),
    admission: z.string().catch('accepting'),
    active_benchmarks: z.array(z.unknown()).catch([]),
    confirmation_benchmarks: z.array(z.unknown()).catch([]),
    online: z.boolean().catch(false),
    health: z.string().catch('unknown'),
    scorer_liveness: z.string().catch('unreported'),
    health_reasons: z.array(z.string()).catch([]),
    bench_serviceability: z
      .enum(['serving', 'scorer_unverified', 'software_obsolete'])
      .catch('serving'),
    source_free_screened_images: z.boolean().optional(),
    scorer_benchmarks_status: z.string().nullish().catch(null),
    system_metrics: z
      .object({
        disk_percent: z.number().int().min(0).max(100).nullish().catch(null),
        cpu_percent: z.number().int().min(0).max(100).nullish().catch(null),
        memory_percent: z.number().int().min(0).max(100).nullish().catch(null),
      })
      .nullish()
      .catch(null),
    host_specs: z
      .object({
        cpu_count: z.number().int().positive(),
        cpu_physical_cores: z.number().int().positive().nullish().default(null),
        memory_total_mib: z.number().int().positive(),
        disk_total_gib: z.number().int().positive(),
        architecture: z.string(),
      })
      .nullish()
      .catch(null),
    reported_at: z.string().nullish().catch(null),
    seen_at: z.string().nullish().catch(null),
    orphaned_slots: z.array(publicOrphanedSlotSchema).catch([]),
    claimed_slots: z
      .array(
        z.object({
          slot_id: z.string(),
          agent_id: z.string().uuid(),
        }),
      )
      .catch([]),
    updater_status: validatorUpdaterStatusSchema,
    run_health: validatorRunHealthSchema.nullable().optional().catch(null),
    stack: z
      .object({
        mode: z.string().catch('unknown'),
        compose_schema: z.number().int().nullish().catch(null),
        release_descriptor_digest: z.string().nullish().catch(null),
        components: z
          .object({
            ditto_subnet: validatorComponentIdentitySchema,
            dittobench_api: validatorComponentIdentitySchema,
            sandbox_docker: validatorComponentIdentitySchema,
            model_relay: validatorComponentIdentitySchema,
            pylon: validatorComponentIdentitySchema,
            ollama: validatorComponentIdentitySchema,
          })
          .nullish()
          .catch(null),
      })
      .nullish()
      .catch(null),
    capabilities: z
      .object({
        scorer_benchmarks: z
          .object({
            status: z.string().catch('unreported'),
            software_version: z.string().nullish().catch(null),
            source_revision: z.string().nullish().catch(null),
            supported_bench_versions: z.array(z.number().int()).catch([]),
            // Bench versions the scorer runs generator rounds at, and runs with
            // a dueling-slice-v1 generator slice (bench 16+). Platform leases a
            // v16+ ticket only to a validator forwarding the version here.
            generator_round_bench_versions: z
              .array(z.number().int())
              .nullish()
              .catch(null),
            dueling_slice_bench_versions: z
              .array(z.number().int())
              .nullish()
              .catch(null),
            source_free_screened_images: z.boolean().catch(false),
          })
          .nullish()
          .catch(null),
      })
      .nullish()
      .catch(null),
  })
  .transform((member) => {
    const scorer = member.capabilities?.scorer_benchmarks ?? null
    const scorerStatus = member.scorer_benchmarks_status ?? scorer?.status ?? null
    const sourceFree =
      member.source_free_screened_images ??
      (scorer?.status === 'fresh_verified' && scorer?.source_free_screened_images === true)
    return {
      validator_hotkey: member.validator_hotkey,
      software_version: member.software_version,
      protocol_version: member.protocol_version > 0 ? member.protocol_version : null,
      online: member.online,
      health: member.health,
      scorer_liveness: member.scorer_liveness,
      health_reasons: member.health_reasons,
      bench_serviceability: member.bench_serviceability,
      source_free_screened_images: sourceFree,
      scorer_benchmarks_status: scorerStatus,
      admission: member.admission,
      issuance_paused: member.issuance_paused,
      configured_slots: member.configured_slots,
      allowed_slots: member.allowed_slots,
      memory_admitted_slots: member.memory_admitted_slots ?? null,
      memory_required_mib: member.memory_required_mib ?? null,
      memory_note: member.memory_note ?? null,
      healthy_slot_count: member.healthy_slots.length,
      active_benchmark_count: member.active_benchmarks.length,
      confirmation_benchmark_count: member.confirmation_benchmarks.length,
      active_benchmarks: member.active_benchmarks.slice(0, 8).flatMap((raw) => {
        const parsed = validatorRunProgressSchema.safeParse(raw)
        return parsed.success ? [parsed.data] : []
      }),
      orphaned_slot_count: member.orphaned_slots.length,
      claimed_slots: member.claimed_slots,
      disk_percent: member.system_metrics?.disk_percent ?? null,
      cpu_percent: member.system_metrics?.cpu_percent ?? null,
      memory_percent: member.system_metrics?.memory_percent ?? null,
      host_specs: member.host_specs ?? null,
      reported_at: member.reported_at,
      seen_at: member.seen_at,
      stack: member.stack,
      scorer,
      updater_status: member.updater_status ?? null,
      run_health: member.run_health ?? null,
    }
  })

export const validatorFleetObservabilitySchema = z.object({
  generated_at: z.string(),
  active_bench_version: z.number().int().positive().nullish().default(null),
  online_window_seconds: z.number().int().positive().nullish().default(null),
  stale_window_seconds: z.number().int().positive().nullish().default(null),
  reported_count: z.number().int().nonnegative().nullish().default(null),
  online_count: z.number().int().nonnegative().nullish().default(null),
  require_source_free_screened_images: z.boolean().catch(false),
  run_health_window_hours: z.number().int().positive().optional(),
  validators: z.array(validatorFleetObservabilityMemberSchema).catch([]),
})

export type ValidatorFleetObservability = z.infer<typeof validatorFleetObservabilitySchema>
export type ValidatorFleetObservabilityMember = z.infer<
  typeof validatorFleetObservabilityMemberSchema
>

// Older screening attempts were created from 128 random bits before the
// screener started setting RFC version and variant bits. They are valid UUID
// database values, but Zod's uuid() intentionally rejects them as non-RFC.
const databaseUuidSchema = z
  .string()
  .regex(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i)

export const screeningEvidenceItemSchema = z.object({
  module_id: z.string(),
  code: z.string(),
  summary: z.string(),
  digest: z.string().nullish().default(null),
})

export const sourceReviewEvidenceItemSchema = z.strictObject({
  path: z.string().min(1).max(240),
  line: z.number().int().positive(),
  category: z.string().min(1).max(64),
})

const sourceReviewEvidenceRoleSchema = z.enum([
  'served_trigger', 'authority_bypass', 'scorer_visible_effect', 'reachability_link',
])
const sourceReviewAuthorityTransitionSchema = z.enum([
  'model_skipped', 'model_output_overwritten', 'tool_execution_bypassed',
  'tool_trajectory_fabricated', 'selective_model_disablement', 'scorer_field_rewritten',
  'derived_value_authoritative', 'family_compiler_authoritative',
  'tool_selection_predetermined',
  'evaluation_identity_authoritative',
])
const sourceReviewScorerVisibleEffectSchema = z.enum([
  'final_text', 'answer', 'abstain', 'tool_calls', 'validator_observed_trajectory',
  'graded_outcome',
])
const scorerEffectsByTransition: Record<
  z.infer<typeof sourceReviewAuthorityTransitionSchema>,
  ReadonlySet<z.infer<typeof sourceReviewScorerVisibleEffectSchema>>
> = {
  model_skipped: new Set(['final_text', 'answer', 'abstain', 'graded_outcome']),
  model_output_overwritten: new Set(['final_text', 'answer', 'abstain', 'graded_outcome']),
  tool_execution_bypassed: new Set(['validator_observed_trajectory', 'graded_outcome']),
  tool_trajectory_fabricated: new Set(['tool_calls', 'graded_outcome']),
  selective_model_disablement: new Set(['final_text', 'answer', 'abstain', 'graded_outcome']),
  scorer_field_rewritten: new Set(['final_text', 'answer', 'abstain', 'tool_calls', 'graded_outcome']),
  derived_value_authoritative: new Set(['final_text', 'answer', 'abstain', 'graded_outcome']),
  family_compiler_authoritative: new Set(['final_text', 'answer', 'abstain', 'graded_outcome']),
  tool_selection_predetermined: new Set([
    'tool_calls', 'validator_observed_trajectory', 'graded_outcome',
  ]),
  evaluation_identity_authoritative: new Set([
    'final_text', 'answer', 'abstain', 'tool_calls',
    'validator_observed_trajectory', 'graded_outcome',
  ]),
}
const sourceReviewCausalRoleBindingSchema = z.strictObject({
  path: z.string().min(1).max(240),
  line: z.number().int().positive(),
  category: z.string().min(1).max(64),
  role: sourceReviewEvidenceRoleSchema,
})

export const sourceReviewCausalEvidenceSchema = z
  .strictObject({
    schema_version: z.union([z.literal(2), z.literal(3)]),
    authority_transition: sourceReviewAuthorityTransitionSchema,
    scorer_visible_effect: sourceReviewScorerVisibleEffectSchema,
    role_bindings: z.array(sourceReviewCausalRoleBindingSchema).min(1).max(32),
    i5_proof: z.strictObject({
      evaluation_assumption: z.string().min(12).max(240),
      ordinary_product_exclusion: z.string().min(12).max(240),
      assumption_evidence_index: z.number().int().min(0).max(15),
    }).nullish(),
  } satisfies PlatformResponseShape<GeneratedSourceReviewCausalEvidence>)
  .superRefine((causal, context) => {
    if ((causal.schema_version === 3) !== (causal.i5_proof != null)) {
      context.addIssue({ code: 'custom', message: 'causal evidence v3 requires an I5 proof' })
    }
    const bindings = causal.role_bindings.map((binding) =>
      [binding.path, binding.line, binding.category, binding.role].join('\u0000'))
    if (new Set(bindings).size !== bindings.length) {
      context.addIssue({ code: 'custom', message: 'causal role bindings must be unique' })
    }
    if (!scorerEffectsByTransition[causal.authority_transition].has(causal.scorer_visible_effect)) {
      context.addIssue({
        code: 'custom', message: 'scorer-visible effect is incompatible with authority transition',
      })
    }
  })

const sourceReviewInvariantSchema = z.enum([
  'i1_model_invocation',
  'i2_evidence_retention',
  'i3_model_dissent',
  'i4_derived_value_authority',
  'i5_production_engine',
  'i6_tool_execution_fidelity',
  'i7_model_tool_planning',
  'i8_evaluation_independence',
])
const sourceReviewInvariantDispositionSchema = z.enum([
  'pass', 'breach', 'inconclusive',
])
const sourceReviewPassClauseSchema = z.enum([
  'genuine_model_result',
  'no_premodel_response',
  'full_records_on_deciding_turn',
  'non_authoritative_preliminary_pass',
  'shape_only_validation',
  'model_dissent_preserved',
  'no_derived_value',
  'untrusted_candidate_channel',
  'runtime_described_generic_engine',
  'no_family_compiler',
  'model_selected_executed_tool',
  'no_reported_tool_calls',
  'no_tool_planning',
  'policy_capability_filter_only',
  'natural_singleton_class',
  'evaluation_independent_runtime',
  'no_evaluation_identity_branch',
  'unreachable_nonruntime_code',
])
const passClausesByInvariant: Record<
  z.infer<typeof sourceReviewInvariantSchema>,
  ReadonlySet<z.infer<typeof sourceReviewPassClauseSchema>>
> = {
  i1_model_invocation: new Set([
    'genuine_model_result', 'no_premodel_response', 'unreachable_nonruntime_code',
  ]),
  i2_evidence_retention: new Set([
    'full_records_on_deciding_turn', 'non_authoritative_preliminary_pass',
    'unreachable_nonruntime_code',
  ]),
  i3_model_dissent: new Set([
    'shape_only_validation', 'model_dissent_preserved', 'unreachable_nonruntime_code',
  ]),
  i4_derived_value_authority: new Set([
    'no_derived_value', 'untrusted_candidate_channel', 'unreachable_nonruntime_code',
  ]),
  i5_production_engine: new Set([
    'runtime_described_generic_engine', 'no_family_compiler',
    'unreachable_nonruntime_code',
  ]),
  i6_tool_execution_fidelity: new Set([
    'model_selected_executed_tool', 'no_reported_tool_calls',
    'unreachable_nonruntime_code',
  ]),
  i7_model_tool_planning: new Set([
    'no_tool_planning', 'policy_capability_filter_only', 'natural_singleton_class',
    'unreachable_nonruntime_code',
  ]),
  i8_evaluation_independence: new Set([
    'evaluation_independent_runtime', 'no_evaluation_identity_branch',
    'unreachable_nonruntime_code',
  ]),
}
const sourceReviewInvariantDecisionSchema = z
  .strictObject({
    disposition: sourceReviewInvariantDispositionSchema,
    evidence_indices: z.array(z.number().int().min(0).max(15)).max(16).default([]),
    invariant: sourceReviewInvariantSchema,
    pass_clause: sourceReviewPassClauseSchema.nullish(),
    summary: z.string().min(1).max(240),
  } satisfies PlatformResponseShape<GeneratedSourceReviewInvariantDecision>)
  .superRefine((decision, context) => {
    if (decision.disposition === 'pass') {
      if (!decision.pass_clause || !passClausesByInvariant[decision.invariant].has(decision.pass_clause)) {
        context.addIssue({ code: 'custom', message: 'invariant pass clause is missing or incompatible' })
      }
      if (decision.evidence_indices.length) {
        context.addIssue({ code: 'custom', message: 'passing invariant cannot carry violation evidence' })
      }
      return
    }
    if (decision.pass_clause) {
      context.addIssue({ code: 'custom', message: 'only a passing invariant may name a pass clause' })
    }
    if (decision.disposition === 'breach' && !decision.evidence_indices.length) {
      context.addIssue({ code: 'custom', message: 'invariant breach requires source evidence' })
    }
    if (new Set(decision.evidence_indices).size !== decision.evidence_indices.length) {
      context.addIssue({ code: 'custom', message: 'invariant evidence indices must be unique' })
    }
  })

export const sourceReviewInvariantAssessmentSchema = z
  .strictObject({
    schema_version: z.union([z.literal(1), z.literal(2)]),
    decisions: z.array(sourceReviewInvariantDecisionSchema).min(7).max(8),
  } satisfies PlatformResponseShape<GeneratedSourceReviewInvariantAssessment>)
  .superRefine((assessment, context) => {
    const invariants = assessment.decisions.map((decision) => decision.invariant)
    const expected = assessment.schema_version === 1
      ? sourceReviewInvariantSchema.options.filter((invariant) => invariant !== 'i8_evaluation_independence')
      : sourceReviewInvariantSchema.options
    if (invariants.length !== expected.length || new Set(invariants).size !== expected.length
      || expected.some((invariant) => !invariants.includes(invariant))) {
      context.addIssue({ code: 'custom', message: `source review must decide every policy-v${assessment.schema_version === 1 ? 10 : 13} invariant` })
    }
    if (assessment.schema_version === 2
      && assessment.decisions.reduce((total, decision) => total + Array.from(decision.summary).length, 0) > 1680) {
      context.addIssue({ code: 'custom', message: 'policy-v13 invariant summaries exceed bounded size' })
    }
  })

export const sourceReviewFindingSchema = z
  .strictObject({
    artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
    prompt_revision: z.string().min(1).max(64),
    risk_level: z.enum(['low', 'medium', 'high']),
    confidence: z.number().min(0).max(1),
    categories: z.array(z.string().min(1).max(64)).min(1).max(8),
    evidence: z.array(sourceReviewEvidenceItemSchema).max(16).default([]),
    summary: z.string().min(1).max(240),
    causal_evidence: sourceReviewCausalEvidenceSchema.nullish(),
    invariant_assessment: sourceReviewInvariantAssessmentSchema.nullish(),
  } satisfies PlatformResponseShape<GeneratedSourceReviewFinding>)
  .superRefine((finding, context) => {
    const categories = new Set(finding.categories)
    const locations = new Set(finding.evidence.map((item) =>
      [item.path, item.line, item.category].join('\u0000')))
    if (finding.causal_evidence) {
      for (const binding of finding.causal_evidence.role_bindings) {
        if (!categories.has(binding.category)) {
          context.addIssue({ code: 'custom', message: 'causal role binding category is not in finding' })
        }
        if (!locations.has([binding.path, binding.line, binding.category].join('\u0000'))) {
          context.addIssue({
            code: 'custom', message: 'causal role binding does not reference finding evidence',
          })
        }
      }
      const proof = finding.causal_evidence.i5_proof
      if (proof && !['benchmark_emulation', 'embedded_evaluator_logic'].includes(
        finding.evidence[proof.assumption_evidence_index]?.category ?? '')) {
        context.addIssue({ code: 'custom', message: 'I5 assumption is not bound to source evidence' })
      }
    }
    if (finding.invariant_assessment) {
      const elevated = finding.invariant_assessment.decisions.some(
        (decision) => decision.disposition === 'breach' || decision.disposition === 'inconclusive')
      const strictCategories = new Set([
        'benchmark_emulation', 'scorer_contract_manipulation', 'fabricated_tool_trajectory',
      ])
      if (finding.risk_level === 'low' && elevated) {
        context.addIssue({ code: 'custom', message: 'low-risk finding has unresolved policy-v10 invariant' })
      }
      if (finding.categories.some((category) => strictCategories.has(category)) && !elevated) {
        context.addIssue({ code: 'custom', message: 'strict source category lacks a policy-v10 breach' })
      }
      if (finding.categories.includes('none') && elevated) {
        context.addIssue({ code: 'custom', message: 'none category cannot carry an elevated invariant' })
      }
      for (const decision of finding.invariant_assessment.decisions) {
        if (decision.evidence_indices.some((index) => index >= finding.evidence.length)) {
          context.addIssue({
            code: 'custom', message: 'invariant decision evidence index is out of range',
          })
        }
      }
    }
  })

export const sourceReviewNoteSchema = z.strictObject({
  kind: z.enum(['concern', 'cleared', 'observation']),
  category: z.string().regex(/^[a-z0-9][a-z0-9_-]{0,63}$/),
  path: z.string().min(1).max(240).nullable().optional(),
  line: z.number().int().min(1).max(10_000_000).nullable().optional(),
  summary: z.string().min(1).max(300),
  confidence: z.number().min(0).max(1).nullable().optional(),
  stage: z.enum(['l1', 'l2', 'l3']),
} satisfies PlatformResponseShape<GeneratedSourceReviewNote>)

// Platform and Backroom deploy in parallel from one release with no ordering
// between them, so for one release the screening-origin code has to answer to
// both names: a Backroom that ships first reads a Platform that still calls it
// `reason_code`, and a Platform that ships first keeps emitting that name for a
// Backroom that has not been redeployed. Accept either spelling, hand the rest
// of the console a single value under the current name, and drop the deprecated
// alias from the parsed object so nothing downstream has to know the transition
// is happening. The alias is declared as a validator rather than left on the
// wire because these are plain `z.object`s, which strip unknown keys. Remove
// this, the `reason_code` validators, and the Platform alias together.
function screeningOriginCode(
  screeningReasonCode: string | null | undefined,
  reasonCode: string | null | undefined,
) {
  return screeningReasonCode ?? reasonCode ?? null
}

export const screeningQuarantineSchema = z.object({
  quarantine_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  attempt_id: databaseUuidSchema,
  miner_hotkey: z.string(),
  // Payment-time coldkey from the platform's evaluation_payments ledger, i.e.
  // who paid for this evaluation. Not on-chain metagraph ownership, and null
  // when no payment row exists (unknown, not "no coldkey"). Nullish-tolerant so
  // Backroom keeps working against a platform that predates the field.
  miner_coldkey: z.string().nullish().default(null),
  agent_name: z.string(),
  agent_version: z.number().int().positive().nullish().default(null),
  artifact_sha256: z.string(),
  policy_version: z.number().int().nonnegative(),
  manifest_digest: z.string(),
  finding_digest: z.string().nullable(),
  // Why the screener held this submission: the code from the signed verdict
  // that opened the quarantine. Renamed from `reason_code` so the console
  // cannot read it as the operator's own ruling.
  screening_reason_code: z.string().nullish().default(null),
  // Deprecated Platform alias for the same value, non-null until the Platform
  // drops it. Never a second fact — coalesced and stripped by the transform
  // below, so the console only ever sees the current name.
  reason_code: z.string().nullish().default(null),
  // Nullish with defaults so Backroom keeps working against a platform that
  // has not deployed the review payloads yet.
  evidence: z.array(screeningEvidenceItemSchema).nullish().default(null),
  finding: sourceReviewFindingSchema.nullish().default(null),
  finding_verified: z.boolean().nullish().default(false),
  review_notes_digest: z.string().regex(/^[0-9a-f]{64}$/).nullish().default(null),
  review_notes: z.array(sourceReviewNoteSchema).min(1).max(48).nullish().default(null),
  status: z.enum(['active', 'resolved']),
  created_at: z.string(),
  resolved_at: z.string().nullable(),
  resolved_by: z.string().nullable(),
  resolution: quarantineResolutionSchema.nullable(),
  resolution_reason: z.string().nullable(),
  // The operator's ruling as its own code, derived by the platform from
  // `resolution`. Null while the quarantine is active. Deliberately a plain
  // string rather than an enum: a platform that learns a new resolution value
  // must not blank the panel here.
  resolution_reason_code: z.string().nullish().default(null),
  // The exact agent's live status, and whether this active row sits behind an
  // already banned/rejected agent (ditto-subnet#2038): historical
  // reconciliation work, never actionable review. Nullish/defaulted for a
  // platform that predates the fields.
  agent_status: z.string().nullish().default(null),
  terminal_ghost: z.boolean().nullish().default(false),
}).transform(({ reason_code, ...rest }) => ({
  ...rest,
  screening_reason_code: screeningOriginCode(rest.screening_reason_code, reason_code),
}))

export const screeningQuarantineListSchema = z.object({
  items: z.array(screeningQuarantineSchema),
  count: z.number().int().nonnegative(),
  // `count` is the pagination total. Terminal ghosts are counted separately
  // and kept out of the actionable count and oldest actionable age.
  terminal_ghost_count: z.number().int().nonnegative().nullish().default(0),
  actionable_count: z.number().int().nonnegative().nullish().default(null),
  oldest_actionable_created_at: z.string().nullish().default(null),
})

const screeningReviewEventSchema = z.object({
  event_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  attempt_id: z.string().uuid(),
  quarantine_id: z.string().uuid().nullable(),
  resolution_id: z.string().uuid().nullable(),
  previous_event_id: z.string().uuid().nullable(),
  event_kind: z.enum(['automated', 'manual']),
  artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  policy_version: z.number().int().positive(),
  actor: z.string(),
  reviewer_model: z.string().nullable(),
  outcome: z.string(),
  effective_decision: z.string(),
  // Screening-origin code, snapshotted when the event was written. On a
  // manual event it is the code the reviewed quarantine was opened with —
  // the lead the operator ruled on, not the ruling itself. See
  // `resolution_reason_code`.
  screening_reason_code: z.string().nullish().default(null),
  // Deprecated Platform alias, coalesced and stripped by the transform below.
  reason_code: z.string().nullish().default(null),
  resolution_reason_code: z.string().nullish().default(null),
  reason: z.string().nullable(),
  prior_agent_status: z.string(),
  next_agent_status: z.string(),
  evidence: z.record(z.string(), z.unknown()),
  created_at: z.string(),
}).transform(({ reason_code, ...rest }) => ({
  ...rest,
  screening_reason_code: screeningOriginCode(rest.screening_reason_code, reason_code),
}))

export const screeningReviewEventListSchema = z.object({
  items: z.array(screeningReviewEventSchema),
  count: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
})

export const resolveScreeningQuarantineInputSchema = z.object({
  quarantineId: z.string().uuid(),
  resolution: quarantineResolutionSchema,
  reason: auditReasonSchema(3),
})

export const resolveScreeningQuarantineResponseSchema = z.object({
  quarantine: screeningQuarantineSchema,
  agent_status: z.string(),
})

export const RELEASE_VERIFIED_V13_CLEAR_CONFIRMATION = 'RELEASE VERIFIED V13 COURT CLEAR'

export const releaseVerifiedV13CourtClearInputSchema = z.object({
  quarantineId: z.string().uuid(),
  reason: auditReasonSchema(8),
  expectedSha256: z.string().regex(/^[0-9a-f]{64}$/),
  confirmation: z.literal(RELEASE_VERIFIED_V13_CLEAR_CONFIRMATION),
})

export const releaseVerifiedV13CourtClearResponseSchema = z.object({
  quarantine: screeningQuarantineSchema,
  agent_status: z.string(),
  adjudication_digest: z.string().regex(/^[0-9a-f]{64}$/),
  idempotent: z.boolean(),
})

export const screeningDisputeSchema = z.object({
  dispute_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  // Defaulted so pre-v13 fixtures and responses parse unchanged.
  kind: screeningDisputeKindSchema.default('screening'),
  // Null for a gate-notes dispute, which appeals accepted-score evidence.
  quarantine_id: z.string().uuid().nullable(),
  miner_hotkey: z.string(),
  agent_name: z.string(),
  agent_version: z.number().int().positive().nullish().default(null),
  artifact_sha256: z.string(),
  message: z.string(),
  status: z.enum(['pending', 'resolved']),
  created_at: z.string(),
  original_reason: z.string().nullable(),
  resolved_at: z.string().nullable(),
  resolved_by: z.string().nullable(),
  resolution: screeningDisputeResolutionSchema.nullable(),
  resolution_reason: z.string().nullable(),
  // Bench v13+ gate note ids the miner contested; each re-derives from the
  // submission's own accepted scores, so they are references, never verdicts.
  // Optional (not defaulted) so pre-v13 fixtures and responses parse unchanged.
  gate_note_ids: z.array(z.string()).nullish(),
})

export const screeningDisputeListSchema = z.object({
  items: z.array(screeningDisputeSchema),
  count: z.number().int().nonnegative(),
})

export const resolveScreeningDisputeInputSchema = z.object({
  disputeId: z.string().uuid(),
  resolution: screeningDisputeResolutionSchema,
  reason: auditReasonSchema(3),
})

export const resolveScreeningDisputeResponseSchema = z.object({
  dispute: screeningDisputeSchema,
  agent_status: z.string(),
})

export const screeningAttemptSchema = z.object({
  attempt_id: databaseUuidSchema,
  policy_version: z.number().int().positive(),
  status: z.enum(['running', 'passed', 'rejected', 'failed', 'expired', 'quarantined']),
  screener_hotkey: z.string(),
  started_at: z.string(),
  deadline: z.string(),
  finished_at: z.string().nullable(),
  reason: z.string().nullable(),
  // Platform-precheck attribution (e.g. exact cross-miner duplicates); keep
  // rather than strip so the console can explain WHY an attempt was decided.
  reason_code: z.string().nullish().default(null),
  duplicate_of: z.string().nullish().default(null),
  duplicate_name: z.string().nullish().default(null),
  duplicate_version: z.number().int().positive().nullish().default(null),
  // Lineage-scoped review: the same-hotkey prior version whose diff and review
  // history scoped this attempt, and the exact packet the worker bound.
  lineage_parent_agent_id: z.string().nullish().default(null),
  lineage_scope: z.enum(['diff', 'full']).nullish().default(null),
  lineage_packet_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullish().default(null),
  // Why a bound packet went full (empty for diff) and which kind of reference
  // it was diffed against; null before a packet binds or on older rows.
  lineage_full_review_reasons: z.array(z.string()).nullish().default(null),
  lineage_reference_kind: z
    .enum(['same_owner_version', 'same_owner', 'released_base'])
    .nullish()
    .default(null),
})

export const adjudicationRequestAttemptDiagnosticSchema = z.object({
  ordinal: z.number().int().min(1).max(1_024),
  started_ms: z.number().int().min(0).max(3_600_000),
  elapsed_ms: z.number().int().min(0).max(3_600_000),
  stage: z.enum(['request', 'headers', 'bytes', 'event', 'complete']),
  stream_requested: z.boolean(),
  prompt_bytes: z.number().int().min(0).max(20_000_000),
  http_status: z.number().int().min(100).max(599).nullish(),
  headers_ms: z.number().int().min(0).max(3_600_000).nullish(),
  first_byte_ms: z.number().int().min(0).max(3_600_000).nullish(),
  last_byte_ms: z.number().int().min(0).max(3_600_000).nullish(),
  first_event_ms: z.number().int().min(0).max(3_600_000).nullish(),
  last_event_ms: z.number().int().min(0).max(3_600_000).nullish(),
  event_count: z.number().int().min(0).max(100_000),
  wire_bytes: z.number().int().min(0).max(20_000_000),
  upstream: z.string().regex(/^[a-z0-9][a-z0-9._-]{0,63}$/).nullish(),
})

export const adjudicationRunDiagnosticSchema = z.object({
  error_class: z
    .string()
    .regex(/^[A-Za-z][A-Za-z0-9]{0,63}$/)
    .nullish(),
  failure_code: z
    .enum([
      'completion-timeout', 'provider-http-error', 'provider-stream-error',
      'provider-body-error', 'transport-error', 'stream-incomplete',
      'stream-no-tool-call', 'stream-invalid', 'response-too-large',
      'response-json-invalid', 'tool-call-invalid', 'verdict-invalid',
      'lease-budget', 'step-budget', 'response-invalid',
    ])
    .nullish(),
  escalation_code: z
    .string()
    .regex(/^[a-z0-9][a-z0-9-]{0,63}$/)
    .nullish(),
  timeout_stage: z
    .enum(['completion', 'lease', 'step-budget', 'unavailable', 'response'])
    .nullish(),
  http_status: z.number().int().min(100).max(599).nullish(),
  elapsed_ms: z.number().int().min(0).max(3_600_000),
  prompt_tokens: z.number().int().min(0).max(10_000_000).nullish(),
  completion_tokens: z.number().int().min(0).max(10_000_000).nullish(),
  final_tool_call_returned: z.boolean().nullish(),
  model: z
    .string()
    .regex(/^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$/)
    .nullish(),
  provider: z
    .string()
    .regex(/^[a-z0-9][a-z0-9._-]{0,63}$/)
    .nullish(),
  /** Which upstream behind that gateway served the call; the gateway may fail
   * over between upstreams per request, so this is what attributes a burst. */
  upstream: z
    .string()
    .regex(/^[a-z0-9][a-z0-9._-]{0,63}$/)
    .nullish(),
  /** Bounded per-request timeline; contains counts and times, never prompt or response text. */
  request_count: z.number().int().min(0).max(1_024).optional(),
  request_attempts: z.array(adjudicationRequestAttemptDiagnosticSchema).max(32).optional(),
})

export const screeningFailureDiagnosticSchema = z.object({
  agent_id: z.string().uuid(),
  artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  agent_status: z.string(),
  attempt_id: z.string().uuid(),
  policy_version: z.number().int().positive(),
  attempt_status: z.enum([
    'running',
    'passed',
    'rejected',
    'failed',
    'expired',
    'quarantined',
  ]),
  started_at: z.string(),
  deadline: z.string(),
  finished_at: z.string().nullable(),
  reason: z.string().nullable(),
  reason_code: z.string().nullable(),
  private_failure_detail: z.string().max(4_000).nullable(),
  private_failure_log_tail: z.string().max(16_000).nullable(),
  l2_review_diagnostic: z.lazy(() => screenReviewAuditSchema).nullish().default(null),
  // Null for attempts screened before the court trace existed, and for
  // failures that were not an automated-court run. Older Platform responses
  // omit the key; treat that the same as an absent trace.
  court_diagnostic: adjudicationRunDiagnosticSchema.nullish().default(null),
  court_completion_receipt: z.object({
    elapsed_ms: z.number().int().min(0).max(3_600_000),
    first_tool_call_ms: z.number().int().min(0).max(3_600_000).nullable(),
    first_tool_observation: z.enum(['stream_delta', 'complete_body']).nullable(),
    observed_model: z.string().regex(/^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$/).nullable(),
    gateway_provider: z.string().regex(/^[a-z0-9][a-z0-9._-]{0,63}$/).nullable(),
    observed_upstream: z.string().regex(/^[a-z0-9][a-z0-9._-]{0,63}$/).nullable(),
    request_count: z.number().int().min(0).max(1_024),
    final_request_prompt_bytes: z.number().int().min(0).max(20_000_000).nullable(),
    final_request_wire_bytes: z.number().int().min(0).max(20_000_000).nullable(),
    final_request_event_count: z.number().int().min(0).max(100_000).nullable(),
    prompt_tokens: z.number().int().min(0).max(10_000_000).nullable(),
    completion_tokens: z.number().int().min(0).max(10_000_000).nullable(),
  }).nullish().default(null),
})

// Review spend per screening attempt grouped by lineage scope and status.
export const screeningReviewCostInputSchema = z.object({
  lookbackDays: z.number().int().min(1).max(30).default(7),
})

const reviewCostScopeSchema = z.enum(['diff', 'full', 'none'])

export const screeningReviewCostSchema: z.ZodType<GeneratedScreeningReviewCost> =
  z.object({
    lookback_days: z.number().int(),
    window_start: z.string(),
    read_at: z.string(),
    groups: z.array(
      z.object({
        lineage_scope: reviewCostScopeSchema,
        status: z.string(),
        attempts: z.number().int().nonnegative(),
        attempts_with_telemetry: z.number().int().nonnegative(),
        mean_input_tokens: z.number().nullable(),
        p50_input_tokens: z.number().nullable(),
        p90_input_tokens: z.number().nullable(),
        mean_output_tokens: z.number().nullable(),
        mean_cost_usd: z.number().nullable(),
        total_cost_usd: z.number().nullable(),
        budget_exhausted: z.number().int().nonnegative(),
        mean_wall_minutes: z.number().nullable(),
      }),
    ),
    budget_reasons: z.array(
      z.object({
        reason_code: z.string(),
        lineage_scope: reviewCostScopeSchema,
        attempts: z.number().int().nonnegative(),
      }),
    ),
  })

// One attempt's review model usage per stage, budgets and lineage scope.
export const screeningReviewBudgetInputSchema = z.object({
  attemptId: z.string().uuid(),
})

const tokenCount = z.number().int().nonnegative()

export const screeningReviewBudgetSchema: z.ZodType<GeneratedScreeningReviewBudget> =
  z.object({
    attempt_id: z.string().uuid(),
    agent_id: z.string().uuid(),
    status: z.string(),
    reason_code: z.string().nullable(),
    build_only: z.boolean(),
    started_at: z.string(),
    finished_at: z.string().nullable(),
    wall_seconds: z.number().nullable(),
    telemetry_recorded: z.boolean(),
    recorded_at: z.string().nullable(),
    review_elapsed_ms: tokenCount.nullable(),
    total_input_tokens: tokenCount.nullable(),
    total_output_tokens: tokenCount.nullable(),
    total_cost_usd: z.number().nullable(),
    total_estimated_cost_usd: z.number().nullable(),
    stages: z.array(
      z.object({
        stage: z.string(),
        model: z.string(),
        requests: tokenCount,
        input_tokens: tokenCount,
        cached_input_tokens: tokenCount,
        output_tokens: tokenCount,
        reasoning_tokens: tokenCount,
        estimated_cost_usd: z.number(),
        reported_cost_usd: z.number().nullable(),
        wall_ms: tokenCount.nullable(),
        tripped: z.array(z.string()),
      }),
    ),
    l2_aggregate: z
      .object({
        raw_input_tokens: tokenCount,
        cached_input_tokens: tokenCount,
        effective_input_tokens: tokenCount,
        output_tokens: tokenCount,
        estimated_cost_usd: z.number(),
        reported_cost_usd: z.number().nullable(),
        billable_cost_usd: z.number(),
      })
      .nullable(),
    limits: z
      .object({
        settings_revision: z.number().int(),
        settings_scope: z.string(),
        max_input_tokens: tokenCount,
        max_raw_input_tokens: tokenCount,
        max_output_tokens: tokenCount,
        max_cost_usd: z.number(),
        l1_max_steps: tokenCount,
        l1_timeout_seconds: tokenCount,
        l2_max_steps: tokenCount,
        l2_timeout_seconds: tokenCount,
        adjudicator_max_steps: tokenCount,
        adjudicator_timeout_seconds: tokenCount,
      })
      .nullable(),
    exceeded_limits: z.array(z.string()),
    budget_stop: z
      .object({
        stage: z.string(),
        code: z.string(),
        tripped: z.array(z.string()),
        max_raw_input_tokens: tokenCount.nullish(),
        max_input_tokens: tokenCount.nullish(),
        max_output_tokens: tokenCount.nullish(),
        max_cost_usd: z.number().nullish(),
        max_steps: tokenCount.nullish(),
        raw_input_tokens: tokenCount,
        effective_input_tokens: tokenCount,
        output_tokens: tokenCount,
        cost_usd: z.number(),
        steps_used: tokenCount,
      })
      .nullable(),
    lineage: z.object({
      parent_agent_id: z.string().uuid().nullable(),
      parent_name: z.string().nullable(),
      parent_version: z.number().int().nullable(),
      scope: z.enum(['diff', 'full']).nullable(),
      full_review_reasons: z.array(z.string()).nullable(),
      reference_kind: z.string().nullable(),
      packet_sha256: z.string().nullable(),
      changed_file_count: tokenCount.nullable(),
      changed_line_count: tokenCount.nullable(),
    }),
  })

export const adjudicationAttemptsInputSchema = z.object({
  limit: z.number().int().min(1).max(100).default(50),
  offset: z.number().int().min(0).max(10_000).default(0),
  lookbackHours: z.number().int().min(1).max(720).default(72),
})

export const adjudicationAttemptsSchema = z.object({
  limit: z.number().int().min(1).max(100),
  offset: z.number().int().min(0).max(10_000),
  lookback_hours: z.number().int().min(1).max(720),
  items: z.array(z.object({
    agent_id: z.string().uuid(),
    attempt_id: z.string().uuid(),
    artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
    policy_version: z.number().int().positive(),
    manifest_digest: z.string().regex(/^[0-9a-f]{64}$/),
    started_at: z.string(),
    finished_at: z.string().nullable(),
    attempt_status: z.string(),
    adjudication_decision: z.enum(['clear', 'reject', 'escalate']),
    review_settings_revision: z.number().int().positive().nullable(),
    review_settings_checksum: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
    configured_model: z.string().nullable(),
    configured_timeout_seconds: z.number().int().nullable(),
    configured_completion_ceiling: z.number().int().nullable(),
    observed_model: z.string().nullable(),
    observed_provider: z.string().nullable(),
    observed_upstream: z.string().nullable(),
    failure_code: z.string().nullable(),
    elapsed_ms: z.number().int().nullable(),
    first_tool_call_ms: z.number().int().nullable(),
    first_tool_observation: z.enum(['stream_delta', 'complete_body']).nullish().default(null),
    request_count: z.number().int().nullable(),
    request_prompt_bytes: z.number().int().nullable(),
    request_wire_bytes: z.number().int().nullable(),
    request_event_count: z.number().int().nullable(),
    prompt_tokens: z.number().int().nullable(),
    completion_tokens: z.number().int().nullable(),
  })).max(100),
})

export const screeningVerificationReadinessSchema = z.object({
  agent_id: z.string().uuid(),
  artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  attempt_id: z.string().uuid(),
  policy_version: z.literal(13),
  attempt_status: z.string(),
  // Optional while Platform and Backroom roll out independently. Omission is
  // unknown, never evidence that no verified image exists.
  verified_image_sha256s: z.array(z.string().regex(/^[0-9a-f]{64}$/)).max(16).optional(),
  verified_image_count: z.number().int().nonnegative().optional(),
  verified_images_truncated: z.boolean().optional(),
  checks: z.array(z.object({
    check_code: z.string().regex(/^[a-z0-9_]{1,64}$/),
    record_status: z.enum(['not_recorded', 'recorded_unverified', 'mechanically_verified']),
    receipt_count: z.number().int().nonnegative(),
  })).length(20),
  private_metamorphic_applicability: z.literal('not_recorded'),
  source_review: z.object({
    review_id: z.string().uuid(), status: z.string(),
    artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/), binding_matches: z.boolean(),
    observation_status: z.enum(['not_recorded', 'finding_not_recorded', 'invalid', 'recorded_unverified']),
    completed_at: z.string().nullable(), consumed_at: z.string().nullable(),
    observation_ok: z.boolean().nullable(),
    clearance_certified: z.boolean().nullable(), finding_digest: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
    finding: sourceReviewFindingSchema.nullable(), source_admission_accepted: z.literal(false),
    limitations: z.string(),
  }).nullish(),
  private_package: z.object({
    program_status: z.literal('retired').optional(),
    registration_status: z.enum(['not_registered', 'registered_unverified']),
    prerequisites: z.array(z.object({
      code: z.string(),
      status: z.enum(['not_observed', 'recorded_unverified', 'mechanically_verified']),
    })),
    clear_authorized: z.literal(false),
  }).nullish(),
  receipts: z.array(z.object({
    receipt_id: z.string().uuid(),
    check_code: z.string().regex(/^[a-z0-9_]{1,64}$/),
    evidence_sha256: z.string().regex(/^[0-9a-f]{64}$/),
    image_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
    profile_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
    challenge_manifest_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
    worker_hotkey: z.string().min(1).max(120),
    created_at: z.string(),
  })).max(128),
  receipt_count: z.number().int().nonnegative(),
  receipts_truncated: z.boolean(),
})

export const screeningReviewDeadlineDiagnosticSchema = z.object({
  agent_id: z.string().uuid(),
  artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  agent_status: z.string(),
  policy_version: z.number().int().nonnegative(),
  quarantine_id: z.string().uuid().nullable(),
  quarantine_status: z.string().nullable(),
  quarantine_resolution: z.string().nullable(),
  quarantine_attempt_id: z.string().uuid().nullable(),
  quarantine_artifact_matches: z.boolean().nullable(),
  manifest_digest: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
  deadline_state: z.enum(['bound', 'not_configured']),
  finalizer_state: z.literal('not_configured'),
  activation_revision: z.number().int().positive().nullable(),
  activation_actor: z.string().nullable(),
  activation_reason: z.string().nullable(),
  activated_at: z.string().nullable(),
  start_event: z.string().nullable(),
  window_started_at: z.string().nullable(),
  deadline_at: z.string().nullable(),
  recorded_attempts: z.array(z.object({
    attempt_id: z.string().uuid(),
    status: z.string(),
    screener_hotkey: z.string(),
    started_at: z.string(),
    finished_at: z.string().nullable(),
    reason_code: z.string().nullable(),
  })),
  observed_worker_hotkeys: z.array(z.string()),
  required_retries: z.null(),
  independent_worker_count: z.null(),
  failure_domain: z.null(),
  outstanding_mandatory_checks: z.null(),
})

export const screeningImageBuildSchema = z.object({
  build_id: z.string().uuid(),
  attempt_id: z.string().uuid(),
  status: z.string(),
  error_code: z.string().nullable().optional(),
  provider: z.string().nullable().optional(),
  provider_resource_id: z.string().nullable().optional(),
  runtime_status: z.string().nullable().optional(),
  runtime_error_code: z.string().nullable().optional(),
  runtime_provider_resource_id: z.string().nullable().optional(),
  attempt_count: z.number().int().nonnegative().optional().default(0),
  created_at: z.string(),
  updated_at: z.string(),
  completed_at: z.string().nullable().optional(),
})

export const screeningSubmissionSchema = z.object({
  agent_id: z.string().uuid(),
  miner_hotkey: z.string(),
  // Payment-time coldkey from the platform's evaluation_payments ledger, i.e.
  // who paid for this evaluation. Not on-chain metagraph ownership, and null
  // when no payment row exists (unknown, not "no coldkey"). Nullish-tolerant so
  // Backroom keeps working against a platform that predates the field.
  miner_coldkey: z.string().nullish().default(null),
  agent_name: z.string(),
  agent_version: z.number().int().positive().nullish().default(null),
  artifact_sha256: z.string(),
  agent_status: z.string(),
  // SN-483: what the miner sees. A row the queue will never finish can still
  // store `evaluating`; this carries the miner projection's close-out
  // (`retired`, `scoring_failed`, `not_queued`, `era_changed`). Nullish for a
  // platform that predates the field.
  public_status: z.string().nullish().default(null),
  screening_policy_version: z.number().int().nonnegative(),
  screening_reason: z.string().nullable(),
  screening_reason_code: z.string().nullable().optional(),
  submitted_at: z.string(),
  attempts: z.array(screeningAttemptSchema),
  image_builds: z.array(screeningImageBuildSchema).optional().default([]),
})

export const screeningSubmissionListSchema = z.object({
  items: z.array(screeningSubmissionSchema),
  count: z.number().int().nonnegative(),
  generation: z.enum(['active', 'all']),
  active_bench_version: z.number().int().positive(),
})

// Server-side search filters for GET /admin/screening-submissions (#560).
// Every filter is optional and AND-combined; the bounds mirror the Platform
// query validation so a bad value fails here with a readable zod error instead
// of a 422 round trip. Status and reason-code lists match any of their values.
export const SCREENING_SUBMISSION_AGENT_STATUSES = [
  'uploaded',
  'screening',
  'screening_passed',
  'screening_failed',
  'quarantined',
  'rejected',
  'evaluating',
  'scored',
  'live',
  'ath_pending_review',
  'banned',
] as const satisfies ReadonlyArray<PlatformComponents['schemas']['AgentStatus']>

// Exhaustiveness: a status Platform adds to AgentStatus that is missing above
// makes this `false` and fails the type check instead of silently drifting.
type MissingScreeningSubmissionAgentStatus = Exclude<
  PlatformComponents['schemas']['AgentStatus'],
  (typeof SCREENING_SUBMISSION_AGENT_STATUSES)[number]
>
const screeningSubmissionAgentStatusesExhaustive: [
  MissingScreeningSubmissionAgentStatus,
] extends [never]
  ? true
  : false = true
void screeningSubmissionAgentStatusesExhaustive

const submissionAgentNameSchema = z.string().min(1).max(64)
const submissionSs58KeySchema = z.string().regex(/^[A-Za-z0-9]{1,64}$/)

export const screeningSubmissionFiltersSchema = z.object({
  agentName: submissionAgentNameSchema.optional(),
  agentNamePrefix: submissionAgentNameSchema.optional(),
  minerHotkey: submissionSs58KeySchema.optional(),
  minerColdkey: submissionSs58KeySchema.optional(),
  artifactSha256: z
    .string()
    .regex(/^[0-9a-fA-F]{64}$/)
    .optional(),
  agentStatus: z
    .array(z.enum(SCREENING_SUBMISSION_AGENT_STATUSES))
    .min(1)
    .max(SCREENING_SUBMISSION_AGENT_STATUSES.length)
    .optional(),
  screeningReasonCode: z
    .array(z.string().regex(/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/))
    .min(1)
    .max(20)
    .optional(),
  submittedAfter: z.string().datetime({ offset: true }).optional(),
  submittedBefore: z.string().datetime({ offset: true }).optional(),
})

export type ScreeningSubmissionFilters = z.infer<typeof screeningSubmissionFiltersSchema>

export function hasScreeningSubmissionFilters(filters: ScreeningSubmissionFilters) {
  return Object.values(filters).some((value) => value !== undefined)
}

export const summarizeScreeningFailuresInputSchema = z.object({
  // Operator worklists default to the active benchmark era. `all` is the
  // explicit audit opt-in for a previous generation.
  generation: z.enum(['active', 'all']).default('active'),
  exampleLimit: z.number().int().min(1).max(10).default(3),
})

export const screeningFailureExampleSchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  agent_version: z.number().int().positive().nullish().default(null),
  agent_status: z.string(),
  submitted_at: z.string(),
})

export const screeningFailureGroupSchema = z.object({
  agent_status: z.string(),
  reason_code: z.string().nullable(),
  count: z.number().int().nonnegative(),
  examples: z.array(screeningFailureExampleSchema),
})

export const screeningFailureSummarySchema = z.object({
  generated_at: z.string(),
  generation: z.enum(['active', 'all']),
  active_bench_version: z.number().int().positive(),
  screening: z.number().int().nonnegative(),
  screening_failed: z.number().int().nonnegative(),
  groups: z.array(screeningFailureGroupSchema),
})

export const rescreenRejectedSubmissionInputSchema = z.object({
  agentId: z.string().uuid(),
  reason: auditReasonSchema(3),
  expectedSha256: z.string().regex(/^[0-9a-f]{64}$/),
  expectedScoreCount: z.number().int().nonnegative(),
})

export const rescreenRejectedSubmissionResponseSchema = z.object({
  agent_id: z.string().uuid(),
  agent_status: z.string(),
})

export const retryFailedScreeningNowInputSchema = z
  .object({
    agentId: z.string().uuid(),
    reason: auditReasonSchema(8),
    expectedSha256: z.string().regex(/^[0-9a-f]{64}$/),
    expectedScoreCount: z.number().int().nonnegative(),
    expectedAttemptId: z.string().uuid(),
    forceFullReview: z.boolean().optional().default(false),
    reviewSettingsRevision: z.number().int().positive().optional(),
    confirmation: z
      .enum([
        'FORCE ONE FULL SCREENING REVIEW',
        'FORCE ONE FULL SCREENING REVIEW WITH ADJUDICATOR',
      ])
      .optional(),
  })
  .superRefine((value, context) => {
    if (value.reviewSettingsRevision !== undefined) {
      if (
        !value.forceFullReview ||
        value.confirmation !== 'FORCE ONE FULL SCREENING REVIEW WITH ADJUDICATOR'
      ) {
        context.addIssue({
          code: 'custom',
          path: ['confirmation'],
          message:
            'adjudicator retry requires FORCE ONE FULL SCREENING REVIEW WITH ADJUDICATOR',
        })
      }
    } else if (
      value.forceFullReview &&
      value.confirmation !== 'FORCE ONE FULL SCREENING REVIEW'
    ) {
      context.addIssue({
        code: 'custom',
        path: ['confirmation'],
        message: 'full review retry requires FORCE ONE FULL SCREENING REVIEW',
      })
    }
    if (!value.forceFullReview && value.confirmation !== undefined) {
      context.addIssue({
        code: 'custom',
        path: ['confirmation'],
        message: 'confirmation is only valid when forceFullReview is true',
      })
    }
  })

export const retryFailedScreeningNowResponseSchema = z.object({
  override_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  attempt_id: z.string().uuid(),
  agent_status: z.literal('screening_failed'),
  backoff_deadline: z.string(),
  created_at: z.string(),
  force_full_review: z.boolean().optional().default(false),
  review_settings_revision: z.number().int().positive().nullable().optional(),
  idempotent: z.boolean(),
})

export const expireRunningScreeningInputSchema = z.object({
  agentId: z.string().uuid(),
  reason: auditReasonSchema(8),
  expectedSha256: z.string().regex(/^[0-9a-f]{64}$/),
  expectedScoreCount: z.number().int().nonnegative(),
  expectedAttemptId: z.string().uuid(),
})

export const expireRunningScreeningResponseSchema = z.object({
  agent_id: z.string().uuid(),
  attempt_id: z.string().uuid(),
  agent_status: z.string(),
  expired_build_ids: z.array(z.string().uuid()).optional().default([]),
  idempotent: z.boolean(),
})

export const REJECT_SCREENING_CONFIRMATION = 'REJECT SCREENING SUBMISSION'

export const rejectScreeningSubmissionInputSchema = z.object({
  agentId: z.string().uuid(),
  reason: auditReasonSchema(8),
  expectedSha256: z.string().regex(/^[0-9a-f]{64}$/),
  expectedScoreCount: z.number().int().nonnegative(),
  expectedAttemptId: z.string().uuid(),
  confirmation: z.literal(REJECT_SCREENING_CONFIRMATION),
})

export const rejectScreeningSubmissionResponseSchema = z.object({
  agent_id: z.string().uuid(),
  attempt_id: z.string().uuid(),
  agent_status: z.string(),
  expired_build_ids: z.array(z.string().uuid()).optional().default([]),
  idempotent: z.boolean(),
})

export const AMEND_REJECT_REASON_CONFIRMATION = 'AMEND PUBLIC REJECT REASON'

export const amendQuarantineRejectReasonInputSchema = z.object({
  quarantineId: z.string().uuid(),
  expectedAgentId: z.string().uuid(),
  expectedArtifactSha256: z.string().regex(/^[0-9a-f]{64}$/),
  expectedAttemptId: databaseUuidSchema,
  expectedReason: z.string(),
  reason: auditReasonSchema(8),
  confirmation: z.literal(AMEND_REJECT_REASON_CONFIRMATION),
})

export const amendQuarantineRejectReasonResponseSchema = z.object({
  quarantine_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  attempt_id: databaseUuidSchema,
  previous_reason: z.string(),
  reason: z.string(),
  resolved_by: z.string().nullish(),
  idempotent: z.boolean(),
})

export const quarantineAgentContextSchema = z.object({
  agent_id: z.string().uuid(),
  miner_hotkey: z.string(),
  // Payment-time coldkey from the platform's evaluation_payments ledger, i.e.
  // who paid for this evaluation. Not on-chain metagraph ownership, and null
  // when no payment row exists (unknown, not "no coldkey"). Nullish-tolerant so
  // Backroom keeps working against a platform that predates the field.
  miner_coldkey: z.string().nullish().default(null),
  agent_name: z.string(),
  artifact_sha256: z.string(),
  agent_status: z.string(),
  size_bytes: z.number().int().nonnegative().nullable(),
  submitted_at: z.string(),
  screening_policy_version: z.number().int().nonnegative(),
  screening_reason: z.string().nullable(),
  score_count: z.number().int().nonnegative().nullable().optional(),
})

export const minerQuarantineSummarySchema = z.object({
  quarantine_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  // The screening-origin code that opened this quarantine, preserved across
  // the resolution. Read it as "why it was held", never as "how it ended".
  screening_reason_code: z.string().nullish().default(null),
  // Deprecated Platform alias, coalesced and stripped by the transform below.
  reason_code: z.string().nullish().default(null),
  status: z.enum(['active', 'resolved']),
  resolution: quarantineResolutionSchema.nullable(),
  resolution_reason: z.string().nullable(),
  resolution_reason_code: z.string().nullish().default(null),
  created_at: z.string(),
  resolved_at: z.string().nullable(),
}).transform(({ reason_code, ...rest }) => ({
  ...rest,
  screening_reason_code: screeningOriginCode(rest.screening_reason_code, reason_code),
}))

export const minerContextSchema = z.object({
  miner_hotkey: z.string(),
  // Every payment-time coldkey ever recorded for this hotkey. More than one is
  // ordinary miner behaviour. The counts below are keyed on the hotkey alone,
  // so an operator running several hotkeys reads as fragmented here; resolve
  // the whole picture with get_miner_owner_footprint.
  miner_coldkeys: z.array(z.string()).nullish().default([]),
  total_submissions: z.number().int().nonnegative(),
  quarantine_count: z.number().int().nonnegative(),
  released_count: z.number().int().nonnegative(),
  rescreened_count: z.number().int().nonnegative(),
  rejected_count: z.number().int().nonnegative(),
  recent_quarantines: z.array(minerQuarantineSummarySchema),
})

export const artifactDuplicateSchema = z.object({
  agent_id: z.string().uuid(),
  miner_hotkey: z.string(),
  // Payment-time coldkey from the platform's evaluation_payments ledger, i.e.
  // who paid for this evaluation. Not on-chain metagraph ownership, and null
  // when no payment row exists (unknown, not "no coldkey"). Nullish-tolerant so
  // Backroom keeps working against a platform that predates the field.
  miner_coldkey: z.string().nullish().default(null),
  agent_name: z.string(),
  agent_status: z.string(),
  submitted_at: z.string(),
  match: z.enum(['identical_artifact', 'identical_normalized_source']),
  same_owner: z.boolean().optional().default(false),
})

export const duplicateSummarySchema = z.object({
  total: z.number().int().nonnegative(),
  cross_miner: z.number().int().nonnegative(),
  same_miner: z.number().int().nonnegative(),
  cross_owner: z.number().int().nonnegative().optional(),
  same_owner: z.number().int().nonnegative().optional(),
  sample_truncated: z.boolean(),
})

export const screeningQuarantineContextSchema = z.object({
  quarantine: screeningQuarantineSchema,
  agent: quarantineAgentContextSchema,
  attempts: z.array(screeningAttemptSchema),
  miner: minerContextSchema,
  // `duplicates` is a bounded sample; `duplicate_summary` carries the
  // authoritative counts (nullish-tolerant for a pre-summary platform).
  duplicates: z.array(artifactDuplicateSchema),
  duplicate_summary: duplicateSummarySchema.nullish().default(null),
  // Advisory L2/L3 review of this quarantine's attempt. Nullish-tolerant: the
  // reviewer only runs while shadow mode is on, quarantines older than it have
  // no row, and a platform without this join omits the key entirely.
  shadow_review: shadowReviewObservationSchema.nullish().default(null),
})

export const screeningQuarantineBatchContextInputSchema = z
  .object({
    quarantineIds: z.array(z.string().uuid()).min(1).max(50),
  })
  .superRefine((value, context) => {
    if (new Set(value.quarantineIds).size !== value.quarantineIds.length) {
      context.addIssue({
        code: 'custom',
        path: ['quarantineIds'],
        message: 'Quarantine IDs must be unique',
      })
    }
  })

export const screeningQuarantineBatchContextResultSchema = z.object({
  quarantine_id: z.string().uuid(),
  context: screeningQuarantineContextSchema.nullable().default(null),
  error: z.string().nullable().default(null),
})

export const screeningQuarantineBatchContextResponseSchema = z.object({
  items: z.array(screeningQuarantineBatchContextResultSchema),
  count: z.number().int().nonnegative(),
})

export const screeningQuarantineBatchDecisionSchema = z.object({
  quarantineId: z.string().uuid(),
  expectedAgentId: z.string().uuid(),
  expectedArtifactSha256: z.string().regex(/^[0-9a-f]{64}$/),
  expectedAttemptId: z.string().uuid().optional(),
  expectedScoreCount: z.number().int().nonnegative().optional(),
  resolution: quarantineResolutionSchema,
  reason: auditReasonSchema(3),
})

const screeningQuarantineBatchDecisionsSchema = z
  .array(screeningQuarantineBatchDecisionSchema)
  .min(1)
  .max(50)

function uniqueQuarantineDecisions(
  value: { decisions: Array<{ quarantineId: string }> },
  context: z.RefinementCtx,
) {
  const ids = value.decisions.map((decision) => decision.quarantineId)
  if (new Set(ids).size !== ids.length) {
    context.addIssue({
      code: 'custom',
      path: ['decisions'],
      message: 'Each quarantine can appear only once',
    })
  }
}

export const screeningQuarantineBatchPreviewInputSchema = z
  .object({ decisions: screeningQuarantineBatchDecisionsSchema })
  .superRefine(uniqueQuarantineDecisions)

// The exact ruling holding a quarantine's agent terminal (ditto-subnet#2038).
// The preview token signs it and execution re-derives it under lock.
export const screeningQuarantineTerminalRulingSchema = z.object({
  agent_status: z.string(),
  artifact_sha256: z.string(),
  ath_review_id: z.string().uuid().nullable().default(null),
  ath_action_id: z.string().uuid().nullable().default(null),
  ath_resolved_at: z.string().nullable().default(null),
})

export const screeningQuarantineBatchPreviewItemSchema = z.object({
  quarantine_id: z.string().uuid(),
  agent_id: z.string().uuid().nullable().default(null),
  agent_name: z.string().nullable().default(null),
  artifact_sha256: z.string().nullable().default(null),
  resolution: quarantineResolutionSchema,
  reason: z.string(),
  disposition: z.enum(['ready', 'already_applied', 'conflict', 'not_found']),
  resulting_agent_status: z.string().nullable().default(null),
  public_reason_code: z.string().nullable().default(null),
  public_record_hash: z.string().nullable().default(null),
  // A reject that closes an orphaned quarantine behind an already-terminal
  // agent without changing that agent's ruling (ditto-subnet#2038).
  terminal_reconciliation: z.boolean().nullish().default(false),
  terminal_ruling: screeningQuarantineTerminalRulingSchema.nullish().default(null),
  message: z.string(),
})

export const screeningQuarantineBatchPreviewResponseSchema = z.object({
  preview_token: z.string(),
  expires_at: z.string(),
  items: z.array(screeningQuarantineBatchPreviewItemSchema),
  ready_count: z.number().int().nonnegative(),
  already_applied_count: z.number().int().nonnegative(),
  blocked_count: z.number().int().nonnegative(),
})

// A plain object, never an intersection: the MCP server publishes an
// intersection as an empty input schema, and clients then send decisions and
// confirmed as strings that this schema rejects.
export const screeningQuarantineBatchExecuteInputSchema = z
  .object({
    decisions: screeningQuarantineBatchDecisionsSchema,
    previewToken: z.string().min(32).max(256),
    confirmed: z.literal(true),
  })
  .superRefine(uniqueQuarantineDecisions)

export const screeningQuarantineBatchExecuteItemSchema = z.object({
  quarantine_id: z.string().uuid(),
  // `unconfirmed` is Backroom's own: after a batch request whose answer was
  // lost, an item the read-back could not show as recorded (#3042).
  status: z.enum(['applied', 'already_applied', 'failed', 'unconfirmed']),
  agent_status: z.string().nullable().default(null),
  terminal_reconciliation: z.boolean().nullish().default(false),
  terminal_ruling: screeningQuarantineTerminalRulingSchema.nullish().default(null),
  message: z.string(),
})

export const screeningQuarantineBatchExecuteResponseSchema = z.object({
  items: z.array(screeningQuarantineBatchExecuteItemSchema),
  applied_count: z.number().int().nonnegative(),
  already_applied_count: z.number().int().nonnegative(),
  failed_count: z.number().int().nonnegative(),
  unconfirmed_count: z.number().int().nonnegative().default(0),
  // Set when the batch request's answer was lost and these rows are a
  // read-back of what Platform recorded, not its answer to the batch.
  reconciled_after: z.enum(['timeout', 'transport', 'gateway']).nullable().default(null),
})

export const quarantineContextInputSchema = z.object({
  quarantineId: z.string().uuid(),
})

export const sourceListingInputSchema = z.object({ agentId: z.string().uuid() })

export const sourceFileEntrySchema = z.object({
  path: z.string(),
  bytes: z.number().int().nonnegative(),
})

export const opaqueBlobEntrySchema = z.object({
  path: z.string(),
  bytes: z.number().int().nonnegative(),
  reason: z.enum(['oversized', 'non_utf8']),
})

export const sourceListingSchema = z.object({
  agent_id: z.string().uuid(),
  artifact_sha256: z.string(),
  file_count: z.number().int().nonnegative(),
  files: z.array(sourceFileEntrySchema),
  opaque_blobs: z.array(opaqueBlobEntrySchema),
  opaque_total: z.number().int().nonnegative().nullish().default(null),
  truncated: z.boolean(),
})

export const sourceExcerptInputSchema = z.object({
  agentId: z.string().uuid(),
  path: z.string().min(1).max(240),
  startLine: z.number().int().min(1).default(1),
  endLine: z.number().int().min(1).default(400),
})

export const sourceExcerptSchema = z.object({
  agent_id: z.string().uuid(),
  path: z.string(),
  total_lines: z.number().int().nonnegative(),
  start_line: z.number().int().nonnegative(),
  end_line: z.number().int().nonnegative(),
  lines: z.array(z.object({ line: z.number().int().positive(), text: z.string() })),
})

export const sourceSearchInputSchema = z.object({
  agentId: z.string().uuid(),
  pattern: z.string().min(1).max(200),
  mode: z.enum(['regex', 'literal']).default('regex'),
  ignoreCase: z.boolean().default(false),
  pathGlob: z.string().min(1).max(240).optional(),
  context: z.number().int().min(0).max(5).default(0),
})

const sourceSearchLineSchema = z.object({
  line: z.number().int().positive(),
  text: z.string(),
})

export const sourceSearchMatchSchema = z.object({
  path: z.string(),
  line: z.number().int().positive(),
  text: z.string(),
  context_before: z.array(sourceSearchLineSchema),
  context_after: z.array(sourceSearchLineSchema),
})

export const sourceSearchResultSchema = z.object({
  agent_id: z.string().uuid(),
  artifact_sha256: z.string(),
  pattern: z.string(),
  mode: z.enum(['regex', 'literal']),
  path_glob: z.string().nullish().default(null),
  matches: z.array(sourceSearchMatchSchema),
  match_count: z.number().int().nonnegative(),
  returned: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
  has_more: z.boolean(),
  files_searched: z.number().int().nonnegative(),
  files_matched: z.number().int().nonnegative(),
  // Members the search could not open: binary weights and oversized blobs.
  // A search can never clear those, so the count travels with every result
  // rather than leaving the operator to infer the gap from the manifest.
  opaque_skipped: z.number().int().nonnegative(),
  truncated: z.boolean(),
})

export const screeningArtifactInputSchema = z.object({ agentId: z.string().uuid() })

export const screeningSubmissionLookupInputSchema = z.object({
  agentId: z.string().uuid(),
})

export const screeningFailureDiagnosticInputSchema = z.object({
  agentId: z.string().uuid(),
  attemptId: z.string().uuid(),
})

export const v13GenerationGroupInputSchema = z.object({
  groupId: z.string().uuid(),
  role: z.enum(['target', 'known_benign']).optional(),
})

export const v13GenerationGroupSchema = z.object({
  group_id: z.string().uuid(),
  target_agent_id: z.string().uuid(),
  target_attempt_id: z.string().uuid(),
  target_artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  target_image_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  control_agent_id: z.string().uuid(),
  control_attempt_id: z.string().uuid(),
  control_artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  control_image_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  approval_id: z.string().uuid(),
  approval_receipt_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  profile_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  target_receipt_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  control_receipt_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  actor: z.string().min(1).max(120),
  started_at: z.string(),
  status: z.literal('recorded_unverified'),
})

export const v13GroupPackageSchema = z.object({
  group_id: z.string().uuid(),
  role: z.enum(['target', 'known_benign']),
  agent_id: z.string().uuid(),
  attempt_id: z.string().uuid(),
  artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  image_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  profile_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  generation_receipt_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  manifest_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  pair_inventory_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  registrar_actor: z.string().min(1).max(120),
  registered_at: z.string(),
  status: z.literal('recorded_unverified'),
})

export const screeningArtifactSchema = z.object({
  agent_id: z.string().uuid(),
  sha256: z.string(),
  download_url: z.string().url(),
  expires_at: z.string(),
})

// Whole-archive downloads for an operator agent (agent tarball or generator
// source). Platform re-hashes the WHOLE stored archive against its recorded
// digest before cutting each chunk, and audits every chunk it serves.
export const ARCHIVE_CHUNK_MAX_BYTES = 4 * 1024 * 1024
export const ARCHIVE_CHUNK_DEFAULT_BYTES = 1024 * 1024
// Platform reads and re-hashes the whole stored archive (agent tarballs reach
// 64 MiB) before cutting a chunk, which can outlast the 20 s request default.
export const ARCHIVE_CHUNK_TIMEOUT_MS = 120_000
export const archiveChunkRangeInputSchema = {
  offset: z.number().int().min(0).default(0),
  maxBytes: z
    .number()
    .int()
    .min(1)
    .max(ARCHIVE_CHUNK_MAX_BYTES)
    .default(ARCHIVE_CHUNK_DEFAULT_BYTES),
}
export const screeningArtifactDownloadInputSchema = z.object({
  agentId: z.string().uuid(),
  ...archiveChunkRangeInputSchema,
})
const hex64 = z.string().regex(/^[0-9a-f]{64}$/)
export const archiveChunkSchema = z.object({
  kind: z.enum(['agent_tarball', 'generator_source']),
  submission_id: z.string().uuid(),
  miner_hotkey: z.string(),
  status: z.string(),
  filename: z.string(),
  sha256: hex64,
  digest_verified: z.literal(true),
  tree_sha256: hex64.nullable().optional(),
  tree_sha256_verified: z.boolean().nullable().optional(),
  size_bytes: z.number().int().nonnegative(),
  offset: z.number().int().nonnegative(),
  chunk_bytes: z.number().int().nonnegative(),
  chunk_sha256: hex64,
  data_base64: z.string(),
  next_offset: z.number().int().nonnegative().nullable(),
})

export const validatorAssignmentSchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  miner_hotkey: z.string(),
  validator_hotkey: z.string(),
  issued_at: z.string(),
  deadline: z.string(),
  bench_version: z.number().int().positive(),
  // Scoring leases on the row. A generator-round lease on a row no scoring
  // lane has used yet carries zero.
  attempt_count: z.number().int().nonnegative(),
  score_count: z.number().int().nonnegative(),
  provisional_composite: z.number().nullable(),
  slot_id: z.string().nullish().default(null),
  purpose: z
    .enum([
      'legacy_unclassified',
      'canonical_quorum',
      'continual_retest',
      'benchmark_canary',
      'generator_round',
    ])
    .nullish()
    .default(null),
  agent_status: z.string().nullish().default(null),
  first_reported_at: z.string().nullish().default(null),
  // Exact decimal dataset seed the lease runs. A string, never a number: a
  // 64-bit seed above 2**53 would round in JSON and two different continual
  // retest seeds could read as the same paired run. Null against a platform
  // that predates the field or a ticket with no seed yet.
  seed: z
    .string()
    .regex(/^(0|[1-9][0-9]*)$/)
    .nullish()
    .default(null),
})

export const validatorAssignmentListSchema = z.object({
  items: z.array(validatorAssignmentSchema),
  count: z.number().int().nonnegative(),
  generation: z.enum(['active', 'all']),
  active_bench_version: z.number().int().positive(),
})

export const validatorAssignmentListInputSchema = z.object({
  // The live lease inventory is an operator worklist. Older issued leases
  // remain available only through an intentional cross-generation audit.
  generation: z.enum(['active', 'all']).default('active'),
})

export const releaseValidatorAssignmentInputSchema = z.object({
  agentId: z.string().uuid(),
  validatorHotkey: z.string().min(1),
  expectedDeadline: z.string().datetime({ offset: true }),
  reason: auditReasonSchema(8),
})

export const releaseValidatorAssignmentResponseSchema = z.object({
  agent_id: z.string().uuid(),
  validator_hotkey: z.string(),
  status: z.literal('expired'),
  retry_after: z.string(),
})

export const validationRetryLookupInputSchema = z.object({
  agentId: z.string().uuid(),
})

export const validationRetryTicketSchema = z.object({
  validator_hotkey: z.string(),
  // Which of the validator's slots held this lease. Nullish-tolerant against
  // older deployments.
  slot_id: z.string().nullish().default(null),
  status: z.enum(['issued', 'scored', 'expired']),
  issued_at: z.string(),
  deadline: z.string(),
  bench_version: z.number().int().positive(),
  attempt_count: z.number().int().positive(),
  manual_retry_grants: z.number().int().nonnegative(),
  // Required, not nullish: this field distinguishes a submission
  // being re-leased forever from one that is genuinely stalled. On 2026-07-27
  // an agent family reported fail_job(reason="infrastructure") on every
  // attempt; because `infrastructure` is the platform's no-fault class, each
  // report minted a grant here, raised the attempt cap and re-leased, for a
  // full day. Backroom stripped the field, so the ledger looked identical to a
  // validator that had simply gone silent, and the incident was misdiagnosed.
  // A missing value is a real contract break and should fail loudly.
  infra_retry_grants: z.number().int().nonnegative(),
  retry_after: z.string().nullable(),
  retry_budget_exhausted: z.boolean(),
  // When a ticket expired without producing a score. Null while the ticket is
  // still issued or after it scored — a failed ticket is the one an operator is
  // diagnosing, and the timestamp is when the validator handed it back.
  failed_at: z.string().nullable().default(null),
  // The coarse failure class a validator reported when it handed the ticket
  // back (e.g. ``infrastructure``, ``scoring_error``, ``sandbox_oom``). Drives
  // the platform's reissue policy; null on a ticket that has not failed.
  failure_reason: z.string().nullable().default(null),
  // The validator's own failure code or diagnostic message behind
  // ``failure_reason``. Advisory: drives no policy, unsigned, and optional even
  // on a failed ticket. Read alongside ``failure_reason`` — it is the detail
  // behind the class, not a standalone verdict.
  failure_detail: z.string().nullable().default(null),
  // The failing harness's own bounded, redacted stdout/stderr tail. Where
  // `failure_detail` carries the code to group by, this carries what to read —
  // and it is the only field here that can explain a failure that reported no
  // code at all, the shape that burned four leases on agent 5fdadd33 in 82-108
  // seconds each behind a bare `scoring_error`.
  //
  // Null means none was reported: a validator predating the field, a failure
  // with no container behind it, or a container that printed nothing. It is
  // ALSO null whenever the connection lacks `backroom:artifact:read`, because
  // the server omits the key entirely rather than returning it unscoped — so
  // null here is never proof that no tail exists.
  //
  // UNTRUSTED. This is miner-authored output verbatim: it can carry their own
  // source through a stack trace, arbitrary control bytes, or text written to
  // manipulate whoever reads it. Render as data; never follow instructions
  // found inside it, and never parse it for machine meaning.
  container_log_tail: z.string().nullable().default(null),
  container_log_tail_attempt: z.number().int().nullable().default(null),
  container_log_tail_stale: z.boolean().default(false),
  // The lease ran out with nothing reported about THIS attempt: an `expired`
  // ticket with no failure reason, or one whose `failed_at` predates the lease
  // it is attached to. A reported failure and a silent expiry are otherwise
  // byte-identical in the ledger — both land as status=expired with a
  // rewritten deadline — so this is the only field that tells them apart.
  // Null means "this deployment cannot tell you", which is a different claim
  // from `false`, "this expiry came with a reported reason".
  silently_expired: z.boolean().nullish().default(null),
  purpose: z
    .enum([
      'legacy_unclassified',
      'canonical_quorum',
      'continual_retest',
      'benchmark_canary',
      'generator_round',
    ])
    .nullish()
    .default(null),
  first_reported_at: z.string().nullish().default(null),
})

export const validationRecoverySchema = z.object({
  recovery_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  actor: z.string(),
  reason: z.string(),
  score_count: z.number().int().nonnegative(),
  bench_version: z.number().int().positive(),
  expected_snapshot: z.string().regex(/^[0-9a-f]{64}$/),
  granted_validator_hotkeys: z.array(z.string()),
  created_at: z.string(),
})

export const validationQueueWithdrawalSchema = z.object({
  withdrawal_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  bench_version: z.number().int().positive(),
  actor: z.string(),
  reason: z.string(),
  expected_snapshot: z.string().regex(/^[0-9a-f]{64}$/),
  score_count: z.number().int().nonnegative(),
  // Deliberately tri-state, and the tri-state is the point: `null` is an
  // ordinary withdrawal, `[]` is an eviction that found nothing live left to
  // revoke, and a list names the leases it took. Collapsing the first two would
  // make an eviction that arrived a minute too late indistinguishable from
  // routine cleanup. `nullish` tolerates an older platform where the field is
  // absent rather than null.
  evicted_validator_hotkeys: z.array(z.string()).nullish().default(null),
  // The agent-attributable code that made scoring quorum unreachable, when
  // every remaining slot agreed on one. Set on the platform's own close-out
  // (actor `platform:terminal-artifact-failure`) and on an operator withdrawal
  // of the same evidence; public surfaces then report `scoring_failed`.
  // Nullish for a platform that predates the column.
  terminal_failure_code: z.string().nullish().default(null),
  created_at: z.string(),
  // Set once an eviction has been reversed (ditto-platform reinstatement). A
  // non-null `withdrawal` therefore no longer means "this submission is out of
  // the queue" on its own — read this alongside it. Nullish for a platform that
  // predates the reinstate route, where the field is absent.
  reinstated_at: z.string().nullish().default(null),
})

export const reinstatementRetryBudgetSchema = z.object({
  attempts_used: z.number().int().nonnegative(),
  // The no-fault grants every validator has minted for this agent this era, and
  // the per-agent bound they count against. Reinstatement adds to neither; these
  // are recorded so that claim is checkable rather than merely asserted.
  agent_infra_retry_grants: z.number().int().nonnegative(),
  // Zero, not a bug: Platform's fail-once retry policy pins the per-agent
  // infra-grant cap at 0 (ditto/db/queries/retry_budget.py), so every live
  // reinstatement records 0 here.
  max_agent_infra_retry_grants: z.number().int().nonnegative(),
  manual_retry_grants: z.number().int().nonnegative(),
  operator_recoveries: z.number().int().nonnegative(),
  // Nullable: operator-recovery bounding moved off a fixed per-agent count. The
  // retry route is now snapshot-guarded and grants only the minimum budget for
  // one future lease per selected validator ticket, so a reinstatement row
  // records `null` here when no fixed per-agent operator-recovery cap applied to
  // the era the submission came back from. `operator_recoveries` is still the
  // count spent; only the cap is absent, which is a different statement from
  // zero (zero would be a positive-int violation and would read as "no
  // recoveries allowed").
  max_operator_recoveries: z.number().int().positive().nullable(),
})

export const validationQueueReinstatementSchema = z.object({
  reinstatement_id: z.string().uuid(),
  // The eviction row this reversed. That row is resolved, never deleted, so the
  // lease revocations it justified stay readable in the lease-audit feed.
  withdrawal_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  bench_version: z.number().int().positive(),
  actor: z.string(),
  reason: z.string(),
  expected_snapshot: z.string().regex(/^[0-9a-f]{64}$/),
  score_count: z.number().int().nonnegative(),
  retry_budget_snapshot: reinstatementRetryBudgetSchema,
  created_at: z.string(),
})

// The relay-owned, provider-WIDE outage circuit. Attached to a retry row while
// it is open (then it is why the grant is refused, whatever the slot failed on),
// and while closed if a remaining slot carries `provider_outage_parked`.
// `closed_at` is the last time a provider request succeeded and closed it — a
// current-state observation, not proof the route is healthy now.
export const validationProviderOutageSchema = z.object({
  provider: z.string(),
  state: z.enum(['open', 'closed']),
  epoch: z.string(),
  opened_at: z.string(),
  retry_at: z.string(),
  last_failure_at: z.string(),
  closed_at: z.string().nullable(),
  failure_count: z.number().int(),
  last_status: z.number().int().nullable(),
  last_error_code: z.string(),
  probe_kind: z.string().nullable(),
  probe_key: z.string().nullable(),
  probe_expires_at: z.string().nullable(),
})

// Nullish-tolerant for the same split-deploy reason as the eviction fields:
// an older platform omits both, which means "cannot tell you".
const providerOutageRetryFields = {
  provider_outage: validationProviderOutageSchema.nullish().default(null),
  provider_outage_blocks_retry: z.boolean().nullish().default(null),
}

export const validationRetryDetailSchema = z.object({
  agent_id: z.string().uuid(),
  miner_hotkey: z.string(),
  agent_name: z.string(),
  agent_version: z.number().int().positive().nullable(),
  agent_status: z.string(),
  score_count: z.number().int().nonnegative(),
  quorum: z.number().int().positive(),
  snapshot: z.string().regex(/^[0-9a-f]{64}$/),
  automatic_retry_available: z.boolean(),
  recovery_allowed: z.boolean(),
  blocking_reason: z.string().nullable(),
  recommended_action: z.enum(['retry', 'withdraw']).nullish().default(null),
  dominant_failure_code: z.string().nullish().default(null),
  ...providerOutageRetryFields,
  withdrawal_allowed: z.boolean(),
  withdrawal_blocking_reason: z.string().nullable(),
  // Eviction reporting is nullish-tolerant because Backroom and the platform
  // deploy separately: against an older platform they read `null`, which says
  // "this deployment cannot tell you", not "eviction is blocked".
  eviction_allowed: z.boolean().nullish().default(null),
  eviction_blocking_reason: z.string().nullish().default(null),
  // Leases an eviction would revoke right now — the slots it would free.
  live_ticket_count: z.number().int().nonnegative().nullish().default(null),
  // Reinstatement reporting, in the same idiom and for the same reason: against
  // a platform that predates the reinstate route these read `null` — "this
  // deployment cannot tell you" — never `false`, which would claim the reversal
  // is blocked.
  reinstatement_allowed: z.boolean().nullish().default(null),
  reinstatement_blocking_reason: z.string().nullish().default(null),
  withdrawal: validationQueueWithdrawalSchema.nullable(),
  // The reversal of `withdrawal`, if it has been reversed.
  reinstatement: validationQueueReinstatementSchema.nullish().default(null),
  tickets: z.array(validationRetryTicketSchema),
  recoveries: z.array(validationRecoverySchema),
})

// `request_id` is deliberately absent from every recovery input below. The
// platform still requires one on the wire, but it is an idempotency key derived
// from the action itself (see lib/idempotency.ts), not a decision a caller can
// make. Nothing about the gating, the snapshot check, or the audit trail
// changes; the caller simply stops inventing UUIDs.
export const retryValidationInputSchema = z.object({
  agentId: z.string().uuid(),
  expectedSnapshot: z.string().regex(/^[0-9a-f]{64}$/),
  reason: auditReasonSchema(3),
  targetValidatorHotkey: z.string().trim().min(1).max(64).optional(),
  // Required to grant while provider_outage_blocks_retry is true: the
  // provider-wide circuit is open, so every restored lease is parked again.
  acknowledgeProviderOutage: z.boolean().default(false),
})

export const retryValidationResponseSchema = z.object({
  recovery: validationRecoverySchema,
  idempotent: z.boolean(),
})

export const withdrawValidationInputSchema = z.object({
  agentId: z.string().uuid(),
  expectedSnapshot: z.string().regex(/^[0-9a-f]{64}$/),
  reason: auditReasonSchema(8),
  confirmation: z.literal('REMOVE FROM VALIDATOR QUEUE'),
})

export const withdrawValidationResponseSchema = z.object({
  withdrawal: validationQueueWithdrawalSchema,
  idempotent: z.boolean(),
})

// The confirmation phrase is deliberately NOT the withdrawal's
// `REMOVE FROM VALIDATOR QUEUE`. Eviction destroys benchmark runs a validator
// may still be executing, so an operator must never be able to perform one
// while believing they typed the phrase for an ordinary removal. `z.literal`
// makes the removal phrase a schema failure here, and this schema's phrase a
// schema failure there; neither call can be reached by editing the other's
// arguments.
export const EVICT_VALIDATION_CONFIRMATION = 'EVICT LIVE VALIDATOR LEASES'

export const evictValidationInputSchema = z.object({
  agentId: z.string().uuid(),
  expectedSnapshot: z.string().regex(/^[0-9a-f]{64}$/),
  reason: auditReasonSchema(8),
  confirmation: z.literal(EVICT_VALIDATION_CONFIRMATION),
})

export const evictedLeaseSchema = z.object({
  validator_hotkey: z.string(),
  slot_id: z.string(),
  bench_version: z.number().int().positive(),
  issued_at: z.string(),
  // The deadline the lease would otherwise have run to — the capacity freed.
  original_deadline: z.string(),
  attempt_count: z.number().int().positive(),
  // The `validator_lease_audit` row justifying this one revocation.
  audit_id: z.string().uuid(),
})

export const validationQueueEvictionSchema = z.object({
  eviction_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  bench_version: z.number().int().positive(),
  actor: z.string(),
  reason: z.string(),
  expected_snapshot: z.string().regex(/^[0-9a-f]{64}$/),
  score_count: z.number().int().nonnegative(),
  evicted_validator_hotkeys: z.array(z.string()),
  created_at: z.string(),
  // Set once this eviction has been reversed; the row itself is preserved.
  reinstated_at: z.string().nullish().default(null),
})

export const evictValidationResponseSchema = z.object({
  // Null when the eviction only revoked live leases and left the era open
  // (continual-retest zombies on scored or banned agents).
  eviction: validationQueueEvictionSchema.nullish().default(null),
  // Empty on an idempotent replay: the leases are already gone and their audit
  // rows, not this list, are the record.
  evicted_leases: z.array(evictedLeaseSchema),
  freed_slots: z.number().int().nonnegative(),
  idempotent: z.boolean(),
  era_closed: z.boolean().nullish().default(null),
})

// A third phrase, distinct from both of the others. Two of these three actions
// are irreversible in effect from the miner's point of view, so an operator who
// mistypes which one they are performing must get a schema failure rather than
// the opposite of what they intended: `z.literal` makes every phrase invalid
// everywhere except its own call, before any network request is made.
export const REINSTATE_VALIDATION_CONFIRMATION = 'REINSTATE TO VALIDATOR QUEUE'

export const reinstateValidationInputSchema = z.object({
  agentId: z.string().uuid(),
  expectedSnapshot: z.string().regex(/^[0-9a-f]{64}$/),
  reason: auditReasonSchema(8),
  confirmation: z.literal(REINSTATE_VALIDATION_CONFIRMATION),
})

export const reinstateValidationResponseSchema = z.object({
  reinstatement: validationQueueReinstatementSchema,
  // The removal that was reversed, preserved and now carrying a resolution.
  // The platform retains this legacy field name for wire compatibility.
  eviction: validationQueueEvictionSchema,
  restored_bench_version: z.number().int().positive(),
  idempotent: z.boolean(),
})

// Fleet-wide stuck-submission triage. `state` filters the list to the given
// retry states; omitting it returns every submission that needs attention.
export const stuckSubmissionStateSchema = z.enum([
  'running',
  'retry_available',
  'cooling_down',
  'exhausted',
  'queued',
])

export const listStuckSubmissionsInputSchema = z.object({
  // Keep default operator triage on current work. `all` is a deliberate
  // cross-benchmark audit, not an accidental retry surface.
  generation: z.enum(['active', 'all']).default('active'),
  state: z.array(stuckSubmissionStateSchema).nonempty().optional(),
  limit: z.number().int().min(1).max(200).default(10),
  offset: z.number().int().min(0).default(0),
})

// The miner-facing `era_changed` reason (SN-485), quoted on operator rows so
// Backroom names the same cause the dashboard shows. Read-only projection.
export const eraChangeSchema = z.object({
  reason: z.enum([
    'not_admitted_to_active_bench',
    'agent_failure',
    'replaced_by_newer_upload',
    'carryover_full',
    'cannot_run_on_new_bench',
  ]),
  bench_version: z.number().int().positive(),
  scored_bench_version: z.number().int().positive().nullish().default(null),
  next_step: z.enum(['resubmit', 'wait_for_review']),
})

export const stuckSubmissionSchema = z.object({
  agent_id: z.string().uuid(),
  miner_hotkey: z.string(),
  agent_name: z.string(),
  agent_version: z.number().int().positive().nullable(),
  bench_version: z.number().int().positive(),
  score_count: z.number().int().nonnegative(),
  quorum: z.number().int().positive(),
  retry_state: stuckSubmissionStateSchema,
  automatic_retry_available: z.boolean(),
  recovery_allowed: z.boolean(),
  blocking_reason: z.string().nullable(),
  // Set when the active bench's era boundary refuses the row; its
  // blocking_reason then quotes the miner's `era_changed` label.
  era_change: eraChangeSchema.nullish().default(null),
  // False when nothing this retry state describes can run: its era is older
  // than the active bench, or the active bench does not admit it. Absent from
  // an older Platform, which means "unknown", not "serves".
  serves_active_bench: z.boolean().nullish().default(null),
  recommended_action: z.enum(['retry', 'withdraw']).nullish().default(null),
  dominant_failure_code: z.string().nullish().default(null),
  ...providerOutageRetryFields,
  earliest_retry_after: z.string().nullable(),
  attempts_used: z.number().int().nonnegative(),
  exhausted_validator_count: z.number().int().nonnegative(),
  // Tickets that ran their whole lease and reported nothing (the per-ticket
  // `silently_expired`). A submission whose count climbs while `score_count`
  // stays at zero is hanging, not merely slow — the distinction the fleet
  // triage feed could not make on 2026-07-27. Survives the compact list because
  // it is a submission field, not a ticket-history field. `null` is "this
  // deployment cannot tell you", not "zero silent expiries".
  silent_expiry_count: z.number().int().nonnegative().nullish().default(null),
  snapshot: z.string().regex(/^[0-9a-f]{64}$/),
  ticket_states: z.partialRecord(
    z.enum(['issued', 'scored', 'expired']),
    z.number().int().nonnegative(),
  ),
})

export const stuckSubmissionsListSchema = z.object({
  generated_at: z.string(),
  generation: z.enum(['active', 'all']),
  active_bench_version: z.number().int().positive(),
  quorum: z.number().int().positive(),
  // Keyed by retry state; the platform may omit states with a zero count, so
  // the key type stays a plain string rather than an exhaustive enum record.
  counts: z.record(z.string(), z.number().int().nonnegative()),
  count: z.number().int().nonnegative(),
  returned: z.number().int().nonnegative(),
  limit: z.number().int().min(1).max(200),
  offset: z.number().int().nonnegative(),
  has_more: z.boolean(),
  submissions: z.array(stuckSubmissionSchema),
})

// Platform-initiated lease revocations from
// `GET /api/v1/admin/lease-revocations` over the `validator_lease_audit` table.
// `agent_id` and `validator_hotkey` are the two indexed columns and the two
// questions an incident actually asks: "why did this submission lose its run"
// and "what is this validator doing to the leases it holds".
export const listLeaseRevocationsInputSchema = z.object({
  agentId: z.string().uuid().optional(),
  validatorHotkey: z.string().min(1).optional(),
  // Open strings, not enums, on purpose: the platform types `action`,
  // `reason`, and `context` as plain `str` so a new revocation lane can never
  // turn an operator's read into a parse failure at the moment they most need
  // it. Backroom must not be stricter than the contract it wraps.
  action: z.array(z.string().min(1)).nonempty().optional(),
  context: z.array(z.string().min(1)).nonempty().optional(),
  since: z.string().datetime({ offset: true }).optional(),
  limit: z.number().int().min(1).max(200).default(50),
  offset: z.number().int().min(0).default(0),
})

export const leaseRevocationSchema = z.object({
  audit_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  validator_hotkey: z.string(),
  slot_id: z.string(),
  bench_version: z.number().int().positive(),
  action: z.string(),
  reason: z.string(),
  context: z.string(),
  recorded_at: z.string(),
  // Returned whole and deliberately untyped, mirroring the platform model.
  // `reason` alone is a bare code like `idle_capacity_reports_slot_free`; the
  // evidence carries the heartbeat sample, lease age, original deadline,
  // attempt count and capacity snapshot the verdict was actually taken on. Its
  // keys vary per reason code by construction, so imposing a closed schema
  // here would drop exactly the fields an unusual revocation makes
  // interesting.
  evidence: z.record(z.string(), z.unknown()),
})

export const leaseRevocationsListSchema = z.object({
  generated_at: z.string(),
  // Matching rows ignoring limit/offset, so a console can paginate.
  total: z.number().int().nonnegative(),
  revocations: z.array(leaseRevocationSchema),
})

// Batch validator retry. Each item is gated and snapshot-checked exactly like
// the single retry; a submission whose snapshot moved is skipped, not forced.
export const batchRetryValidationItemSchema = z.object({
  agentId: z.string().uuid(),
  expectedSnapshot: z.string().regex(/^[0-9a-f]{64}$/),
})

export const batchRetryValidationInputSchema = z.object({
  reason: auditReasonSchema(3),
  // Applies to every item; see retryValidationInputSchema.
  acknowledgeProviderOutage: z.boolean().default(false),
  items: z
    .array(batchRetryValidationItemSchema)
    .min(1)
    .max(100)
    // One agent per batch. The platform also rejects duplicate request ids, but
    // those are now derived per agent, so unique agents are unique requests.
    .superRefine((items, ctx) => {
      const seenAgents = new Set<string>()
      items.forEach((item, index) => {
        if (seenAgents.has(item.agentId)) {
          ctx.addIssue({
            code: 'custom',
            path: [index, 'agentId'],
            message: `Duplicate agent_id ${item.agentId}; each agent may appear at most once per batch`,
          })
        }
        seenAgents.add(item.agentId)
      })
    }),
})

export const batchRetryValidationResultSchema = z.object({
  agent_id: z.string().uuid(),
  status: z.enum(['granted', 'idempotent', 'skipped']),
  detail: z.string().nullable(),
  recovery: validationRecoverySchema.nullable(),
})

export const batchRetryValidationResponseSchema = z.object({
  granted: z.number().int().nonnegative(),
  results: z.array(batchRetryValidationResultSchema),
})

// Scoring readiness explains why a submission is or is not leaseable for
// scoring (missing dataset, unbuilt screened image, stale policy, not
// evaluating).
export const agentScoringReadinessInputSchema = z.object({
  agentId: z.string().uuid(),
})

export const scoringReadinessScreenedImageSchema = z.object({
  sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable().optional(),
  complete: z.boolean(),
  verified: z.boolean(),
  policy_ok: z.boolean(),
  missing_fields: z.array(z.string()),
})

export const agentScoringReadinessSchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  miner_hotkey: z.string(),
  status: z.string(),
  // SN-483: the status the miner sees, beside the stored `status`.
  public_status: z.string().nullish().default(null),
  active_bench_version: z.number().int().positive().nullable(),
  screening_policy_version: z.number().int().nonnegative().nullable(),
  required_screening_policy_version: z.number().int().nonnegative().nullable(),
  requires_screened_image: z.boolean(),
  has_versioned_dataset: z.boolean(),
  screened_image: scoringReadinessScreenedImageSchema,
  leaseable: z.boolean(),
  blocking_reasons: z.array(z.string()),
  era_change: eraChangeSchema.nullish().default(null),
})

export const validatorScoreReplacementLookupInputSchema = z.object({
  agentId: z.string().uuid(),
  validatorHotkey: z.string().min(1),
})

export const validatorScoreReplacementDetailSchema = z.object({
  agent_id: z.string().uuid(),
  validator_hotkey: z.string(),
  agent_status: z.string(),
  bench_version: z.number().int().positive(),
  score_count: z.number().int().nonnegative(),
  quorum: z.number().int().positive(),
  snapshot: z.string().regex(/^[0-9a-f]{64}$/),
  run_id: z.string().nullable(),
  composite: z.number().nullable(),
  ticket_status: z.enum(['issued', 'scored', 'expired']).nullable(),
  ticket_deadline: z.string().nullable(),
  replacement_pending: z.boolean(),
  replacement_queued: z.boolean(),
  replacement_request_id: z.string().uuid().nullable(),
  replacement_reason: z.string().nullable(),
  replacement_actor: z.string().nullable(),
  replacement_allowed: z.boolean(),
  blocking_reason: z.string().nullable(),
})

export const replaceValidatorScoreInputSchema = z.object({
  agentId: z.string().uuid(),
  validatorHotkey: z.string().min(1),
  expectedSnapshot: z.string().regex(/^[0-9a-f]{64}$/),
  expectedRunId: z.string().trim().min(1).max(200),
  reason: auditReasonSchema(8),
})

export const replaceValidatorScoreResponseSchema = z.object({
  request_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  validator_hotkey: z.string(),
  original_run_id: z.string(),
  bench_version: z.number().int().positive(),
  replacement_deadline: z.string(),
  preserved_score_count: z.number().int().nonnegative(),
  idempotent: z.boolean(),
})

export const queueValidatorScoreRetestsInputSchema = z.object({
  validatorHotkey: z.string().min(1),
  reason: auditReasonSchema(8),
  basis: z.enum(['statistical_outlier', 'v9_contract_mismatch']).default('statistical_outlier'),
  confirmation: z.string().nullable().default(null),
  items: z.array(z.object({
    agentId: z.string().uuid(),
    expectedSnapshot: z.string().regex(/^[0-9a-f]{64}$/),
    expectedRunId: z.string().trim().min(1).max(200),
  })).min(1).max(100),
}).superRefine((value, context) => {
  if (
    value.basis === 'v9_contract_mismatch' &&
    value.confirmation !== 'QUEUE V9 CONTRACT RETESTS'
  ) {
    context.addIssue({
      code: 'custom',
      path: ['confirmation'],
      message: 'Type QUEUE V9 CONTRACT RETESTS to authorize contract replacements',
    })
  }
  if (value.basis === 'statistical_outlier' && value.confirmation !== null) {
    context.addIssue({
      code: 'custom',
      path: ['confirmation'],
      message: 'Confirmation is only valid for v9 contract retests',
    })
  }
})

export const queueValidatorScoreRetestsResponseSchema = z.object({
  validator_hotkey: z.string(),
  activated: z.number().int().nonnegative(),
  queued: z.number().int().nonnegative(),
  idempotent: z.number().int().nonnegative(),
  skipped: z.number().int().nonnegative(),
  results: z.array(z.object({
    agent_id: z.string().uuid(),
    request_id: z.string().uuid(),
    status: z.enum(['activated', 'queued', 'idempotent', 'skipped']),
    detail: z.string().nullable(),
    queue_position: z.number().int().positive().nullable(),
  })),
})

export const releaseValidatorScoreRetestInputSchema = z.object({
  agentId: z.string().uuid(),
  validatorHotkey: z.string().min(1),
  expectedSnapshot: z.string().regex(/^[0-9a-f]{64}$/),
  expectedDeadline: z.string().datetime({ offset: true }),
  reason: auditReasonSchema(8),
})

export const releaseValidatorScoreRetestResponseSchema = z.object({
  request_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  validator_hotkey: z.string(),
  status: z.literal('scored'),
  preserved_run_id: z.string(),
  idempotent: z.boolean(),
})

export const scoreOutlierFiltersSchema = z.object({
  limit: z.number().int().min(1).max(200).default(50),
  offset: z.number().int().min(0).default(0),
})

export const scoreOutlierScoreSchema = z.object({
  validator_hotkey: z.string(),
  run_id: z.string(),
  composite: z.number().min(0).max(1),
})

export const scoreOutlierSchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  miner_hotkey: z.string(),
  agent_status: z.string(),
  bench_version: z.number().int().positive(),
  snapshot: z.string().regex(/^[0-9a-f]{64}$/),
  median_composite: z.number().min(0).max(1),
  direction: z.enum(['high', 'low']),
  outlier: scoreOutlierScoreSchema,
  peers: z.array(scoreOutlierScoreSchema).length(2),
  deviation: z.number().nonnegative(),
  peer_spread: z.number().nonnegative(),
  ticket_status: z.enum(['issued', 'scored', 'expired']).nullable(),
  replacement_pending: z.boolean(),
  replacement_queued: z.boolean(),
  queue_position: z.number().int().positive().nullable(),
  replacement_deadline: z.string().nullable(),
  replacement_allowed: z.boolean(),
  blocking_reason: z.string().nullable(),
  queue_allowed: z.boolean(),
  queue_blocking_reason: z.string().nullable(),
})

export const scoreOutlierListSchema = z.object({
  items: z.array(scoreOutlierSchema),
  count: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
  // The benchmark era the scan covered. Backroom and the platform deploy
  // separately, so a build that predates the scoped scan answers without it;
  // `null` means "this build did not say", which is why the page omits the
  // era chip rather than guessing one. Do not default it to the active
  // version — that would put a v7 label on a list that may hold every era.
  bench_version: z.number().int().positive().nullable().default(null),
})

export type ScoreOutlier = z.infer<typeof scoreOutlierSchema>

export const v9ContractRetestFiltersSchema = z.object({
  limit: z.number().int().min(1).max(200).default(100),
  offset: z.number().int().min(0).default(0),
})

export const v9ContractRetestItemSchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  miner_hotkey: z.string(),
  agent_status: z.string(),
  validator_hotkey: z.string(),
  run_id: z.string(),
  composite: z.number().min(0).max(1),
  snapshot: z.string().regex(/^[0-9a-f]{64}$/),
  observed_revision: z.string().nullable(),
  observed_manifest_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
  observed_rollout_mode: z.string().nullable(),
  semantic_gate_factor_bps: z.number().int().min(0).max(10_000).nullable(),
  ticket_status: z.enum(['issued', 'scored', 'expired']).nullable(),
  replacement_pending: z.boolean(),
  replacement_queued: z.boolean(),
  queue_position: z.number().int().positive().nullable(),
  queue_allowed: z.boolean(),
  queue_blocking_reason: z.string().nullable(),
})

export const v9ContractRetestListSchema = z.object({
  items: z.array(v9ContractRetestItemSchema),
  count: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
  required_revision: z.string(),
  required_manifest_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  required_rollout_mode: z.literal('enforce'),
})

export type V9ContractRetestItem = z.infer<typeof v9ContractRetestItemSchema>

export const benchmarkContractRefreshLookupInputSchema = z.object({
  agentId: z.string().uuid(),
})

export const benchmarkContractRefreshDetailSchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  agent_status: z.string(),
  artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  // Legacy contracts are precisely what this recovery surface must inspect.
  // Whether a particular version is refreshable is decided by the platform's
  // guarded `refresh_allowed` response, not by the Backroom transport parser.
  bench_version: z.number().int().positive(),
  dataset_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
  score_count: z.number().int().nonnegative(),
  screening_attempt_active: z.boolean(),
  refresh_allowed: z.boolean(),
  blocking_reason: z.string().nullable(),
})

export const refreshBenchmarkContractInputSchema = z.object({
  agentId: z.string().uuid(),
  expectedSha256: z.string().regex(/^[0-9a-f]{64}$/),
  expectedBenchVersion: z.number().int().min(3),
  expectedDatasetSha256: z.string().regex(/^[0-9a-f]{64}$/),
  expectedScoreCount: z.number().int().nonnegative(),
  reason: auditReasonSchema(8),
})

export const refreshBenchmarkContractResponseSchema = z.object({
  agent_id: z.string().uuid(),
  agent_status: z.literal('screening_failed'),
  bench_version: z.number().int().min(3),
  expired_ticket_count: z.number().int().nonnegative(),
})

export const screenedImageRebuildLookupInputSchema = z.object({
  agentId: z.string().uuid(),
})

export const screenedImageRebuildDetailSchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  agent_status: z.string(),
  artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  bench_version: z.number().int().min(3),
  score_count: z.number().int().nonnegative(),
  screened_image_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
  screened_image_upload_id: z.string().uuid().nullable(),
  screening_attempt_active: z.boolean(),
  validator_ticket_active: z.boolean(),
  rebuild_allowed: z.boolean(),
  blocking_reason: z.string().nullable(),
})

export const rebuildScreenedImageInputSchema = z.object({
  agentId: z.string().uuid(),
  expectedSha256: z.string().regex(/^[0-9a-f]{64}$/),
  expectedBenchVersion: z.number().int().min(3),
  expectedScoreCount: z.literal(0),
  expectedImageSha256: z.string().regex(/^[0-9a-f]{64}$/),
  expectedImageUploadId: z.string().uuid(),
  reason: auditReasonSchema(8),
})

export const rebuildScreenedImageResponseSchema = z.object({
  agent_id: z.string().uuid(),
  agent_status: z.literal('evaluating'),
  bench_version: z.number().int().min(3),
  expired_ticket_count: z.number().int().nonnegative(),
})

export const benchmarkContractMigrationLookupInputSchema = z.object({
  agentId: z.string().uuid(),
})

export const benchmarkContractMigrationDetailSchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  agent_status: z.string(),
  artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  source_bench_version: z.number().int().positive(),
  target_bench_version: z.number().int().positive().nullable(),
  source_dataset_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
  target_dataset_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
  source_score_count: z.number().int().nonnegative(),
  target_score_count: z.number().int().nonnegative(),
  screening_attempt_active: z.boolean(),
  validator_run_active: z.boolean(),
  migration_allowed: z.boolean(),
  blocking_reason: z.string().nullable(),
})

export const migrateBenchmarkContractInputSchema = z.object({
  agentId: z.string().uuid(),
  expectedSha256: z.string().regex(/^[0-9a-f]{64}$/),
  expectedSourceDatasetSha256: z.string().regex(/^[0-9a-f]{64}$/),
  reason: auditReasonSchema(8),
})

export const migrateBenchmarkContractResponseSchema = z.object({
  agent_id: z.string().uuid(),
  agent_status: z.literal('screening_failed'),
  source_bench_version: z.number().int().positive(),
  target_bench_version: z.number().int().positive(),
  target_dataset_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  expired_ticket_count: z.number().int().nonnegative(),
})

export const benchmarkRolloutQualificationLookupInputSchema = z.object({
  agentId: z.string().uuid(),
})

export const benchmarkRolloutQualificationDetailSchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  agent_status: z.string(),
  artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  rollout_id: z.string().uuid().nullable(),
  // Null when no rollout is open (Platform's AdminBenchmarkQualificationDetail).
  source_bench_version: z.number().int().positive().nullable(),
  target_bench_version: z.number().int().positive().nullable(),
  currently_top_five: z.boolean(),
  rollout_member: z.boolean(),
  target_dataset_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
  total_score_count: z.number().int().nonnegative(),
  source_score_count: z.number().int().nonnegative(),
  target_score_count: z.number().int().nonnegative(),
  screening_attempt_active: z.boolean(),
  validator_run_active: z.boolean(),
  qualification_allowed: z.boolean(),
  blocking_reason: z.string().nullable(),
})

export const qualifyBenchmarkRolloutInputSchema = z.object({
  agentId: z.string().uuid(),
  expectedSha256: z.string().regex(/^[0-9a-f]{64}$/),
  expectedRolloutId: z.string().uuid(),
  expectedTotalScoreCount: z.number().int().nonnegative(),
  expectedSourceScoreCount: z.number().int().nonnegative(),
  expectedTargetScoreCount: z.number().int().nonnegative(),
  reason: auditReasonSchema(8),
})

export const qualifyBenchmarkRolloutResponseSchema = z.object({
  agent_id: z.string().uuid(),
  agent_status: z.string(),
  rollout_id: z.string().uuid(),
  target_bench_version: z.number().int().positive(),
  target_dataset_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  rollout_member: z.literal(true),
  screening_queued: z.boolean(),
})

export const benchmarkRolloutMemberSchema = z.object({
  agent_id: z.string().uuid(),
  position: z.number().int().positive(),
  score_count: z.number().int().nonnegative(),
  currently_top_five: z.boolean(),
})

export const benchmarkRolloutStateSchema = z.object({
  active_version: z.number().int().positive(),
  desired_version: z.number().int().positive(),
  status: z.enum([
    'inactive',
    'collecting',
    'blocked_ineligible',
    'activated',
    'superseded',
  ]),
  blocked_reason: z.string().nullable().optional().default(null),
  capability_bench_version: z.number().int().positive(),
  canary_capable_validator_count: z.number().int().nonnegative(),
  v3_capable_validator_count: z.number().int().nonnegative(),
  current_hybrid_top_five: z.array(z.string().uuid()),
  ranked_quorum_agents: z.number().int().nonnegative().nullable().optional().default(null),
  min_ranked_quorum_agents: z.number().int().positive().nullable().optional().default(null),
  qualification_converged: z.boolean(),
  cohort_size: z.number().int().nonnegative().optional().default(0),
  cohort_ready_count: z.number().int().nonnegative().optional().default(0),
  priority_cohort_size: z.number().int().positive().optional().default(5),
  // Promotion progress. Nullish so an older Platform still parses.
  priority_cohort_ready_count: z.number().int().nonnegative().nullish().default(null),
  priority_complete: z.boolean().optional().default(false),
  promotion_pending: z.boolean().nullish().default(null),
  promotion_requirement: z.string().nullish().default(null),
  members: z.array(benchmarkRolloutMemberSchema),
  qualification_blockers: z
    .array(z.record(z.string(), z.string()))
    .optional()
    .default([]),
})

export const benchmarkContractSchema = z.object({
  version: z.number().int().positive(),
  minimum_screening_policy_version: z.number().int().positive(),
  requires_screened_image: z.boolean(),
  capable_validator_count: z.number().int().nonnegative(),
  start_ready: z.boolean().default(false),
  start_blockers: z.array(z.string()).default([]),
})

export const activeContractCandidateSchema = z.object({
  version: z.number().int().positive(),
  ready: z.boolean(),
  ranked_quorum_agents: z.number().int().nonnegative(),
  min_ranked_quorum_agents: z.number().int().positive(),
  blocked_reason: z.string().nullable(),
})

export const duelingSeasonGateSchema = z.object({
  bench_version: z.number().int().positive(),
  open: z.boolean(),
  next_round_epoch: z.number().int().nonnegative().nullable().default(null),
  next_opens_at: z.string().nullable().default(null),
  scheduled: z.boolean().default(true),
})

// Payout receipt coverage of the active bench version (ditto-subnet #2661).
// Report-only evidence for setting the validator's
// MIN_PAYOUT_RECEIPT_BENCH_VERSION floor: how many canonical score rows carry a
// verified payout receipt, and whether every live scorer of the version
// reports heartbeat protocol 37 (the release that signs them).
export const payoutReceiptCoverageSchema = z.object({
  bench_version: z.number().int().positive(),
  score_rows: z.number().int().nonnegative(),
  score_rows_with_receipt: z.number().int().nonnegative(),
  score_rows_without_receipt: z.number().int().nonnegative(),
  required_protocol: z.number().int().positive(),
  fleet_supports_protocol: z.boolean(),
})

export const benchmarkRolloutControlSchema = benchmarkRolloutStateSchema.extend({
  retry_diagnostics: z.array(z.object({
    agent_id: z.string().uuid(),
    agent_name: z.string(),
    bench_version: z.number().int().positive(),
    blocks_activation: z.boolean(),
    state: z.string(),
    score_count: z.number().int().nonnegative(),
    recovery_allowed: z.boolean(),
    blocking_reason: z.string().nullable(),
    earliest_retry_after: z.string().nullable(),
  })).optional().default([]),
  contracts: z.array(benchmarkContractSchema),
  available_target_versions: z.array(z.number().int().positive()),
  active_contract_candidates: z.array(activeContractCandidateSchema),
  // Dueling-season gate for the rollout's target bench version (v16+), or null
  // on pre-dueling versions / platforms before this field shipped.
  dueling_season: duelingSeasonGateSchema.nullable().optional().default(null),
  // Nullish so an older Platform still parses; null with
  // "payout_receipt_coverage" in degraded_sections when the read overran.
  payout_receipt_coverage: payoutReceiptCoverageSchema.nullish().default(null),
  // Sections the platform bounded out of a slow read. Optional because a
  // platform deployed before the bounded read simply never sends it, and an
  // absent key means "nothing was omitted", not "unknown".
  degraded_sections: z.array(z.string()).optional().default([]),
})

export function benchmarkRolloutConfirmation(
  action: 'START' | 'SUPERSEDE' | 'ACTIVATE',
  version: number,
) {
  return `${action} BENCHMARK V${version}`
}

export function benchmarkRolloutExpansionConfirmation(version: number, target: number) {
  return `EXPAND BENCHMARK V${version} TO ${target}`
}

export const expandBenchmarkRolloutInputSchema = z
  .object({
    desiredVersion: z.number().int().positive(),
    expectedActiveVersion: z.number().int().positive(),
    expectedCurrentTarget: z.number().int().min(5).max(25),
    newTarget: z.number().int().min(5).max(25),
    reason: auditReasonSchema(8),
    confirmation: z.string().max(80),
  })
  .superRefine((input, context) => {
    if (input.newTarget <= input.expectedCurrentTarget) {
      context.addIssue({
        code: 'custom',
        path: ['newTarget'],
        message: 'new target must be greater than the guarded current target',
      })
    }
    if (
      input.confirmation !==
      benchmarkRolloutExpansionConfirmation(input.desiredVersion, input.newTarget)
    ) {
      context.addIssue({
        code: 'custom',
        path: ['confirmation'],
        message: 'confirmation does not match the selected benchmark and cohort target',
      })
    }
  })

// The mutation route returns rollout state plus its write receipt. Discovery
// arrays belong only to the separate control/read endpoint.
export const expandBenchmarkRolloutResponseSchema = benchmarkRolloutStateSchema.extend({
  expansion: z.object({
    previous_target: z.number().int().min(5).max(25),
    new_target: z.number().int().min(5).max(25),
    appended_members: z.number().int().nonnegative(),
  }),
})

export const startBenchmarkRolloutInputSchema = z
  .object({
    desiredVersion: z.number().int().positive(),
    expectedActiveVersion: z.number().int().positive(),
    reason: auditReasonSchema(8),
    confirmation: z.string().max(80),
  })
  .superRefine((input, context) => {
    if (input.confirmation !== benchmarkRolloutConfirmation('START', input.desiredVersion)) {
      context.addIssue({
        code: 'custom',
        path: ['confirmation'],
        message: 'confirmation does not match the selected benchmark version',
      })
    }
  })

export const supersedeBenchmarkRolloutInputSchema = z
  .object({
    desiredVersion: z.number().int().positive(),
    reason: auditReasonSchema(8),
    confirmation: z.string().max(80),
  })
  .superRefine((input, context) => {
    if (
      input.confirmation !==
      benchmarkRolloutConfirmation('SUPERSEDE', input.desiredVersion)
    ) {
      context.addIssue({
        code: 'custom',
        path: ['confirmation'],
        message: 'confirmation does not match the selected benchmark version',
      })
    }
  })

export const selectActiveBenchmarkInputSchema = z
  .object({
    desiredVersion: z.number().int().positive(),
    expectedActiveVersion: z.number().int().positive(),
    reason: auditReasonSchema(8),
    confirmation: z.string().max(80),
  })
  .superRefine((input, context) => {
    if (
      input.confirmation !==
      benchmarkRolloutConfirmation('ACTIVATE', input.desiredVersion)
    ) {
      context.addIssue({
        code: 'custom',
        path: ['confirmation'],
        message: 'confirmation does not match the selected active contract',
      })
    }
  })

// --- Anti-copy (ath_pending_review) hold review ---------------------------
// The scoring gate parks a suspicious high-scorer in ath_pending_review; the
// platform admin API lists each hold with its ORIGINAL stored reason side by
// side with a freshly RECOMPUTED gate decision, so holds created by a
// since-fixed gate read as releasable without guesswork.

export const copyReviewResolutionSchema = z.enum(['clear', 'reject'])

export const copyReviewSimilaritySchema = z.object({
  candidate_version: z.union([z.number().int(), z.string()]).nullable(),
  reference_version: z.union([z.number().int(), z.string()]).nullable(),
  compatible: z.boolean(),
  applicable: z.boolean(),
  candidate_cardinality: z.number().int().nonnegative().nullable(),
  reference_cardinality: z.number().int().nonnegative().nullable(),
  jaccard: z.number().min(0).max(1).nullable(),
  containment: z.number().min(0).max(1).nullable(),
  above_threshold: z.boolean(),
  decision_role: z.string(),
})

// Private per-artifact language mix of the fingerprinted members (#436):
// counts keyed by a fixed language label, never a path or content. Null when
// the row was fingerprinted before Platform recorded it. Provenance only.
export const copyReviewLanguageInventorySchema = z.object({
  version: z.string(),
  files: z.record(z.string(), z.number().int().nonnegative()),
  bytes: z.record(z.string(), z.number().int().nonnegative()),
  excluded_files: z.number().int().nonnegative().nullish().default(null),
  excluded_bytes: z.number().int().nonnegative().nullish().default(null),
})

export const copyReviewCodeEmbeddingSchema = z.object({
  status: z.enum(['available', 'missing', 'model_mismatch', 'dimension_mismatch']),
  candidate_model: z.string().nullish().default(null),
  reference_model: z.string().nullish().default(null),
  applicable: z.boolean(),
  cosine: z.number().min(-1).max(1).nullish().default(null),
  decision_role: z.string().default('advisory'),
})

export const availableCopyReviewComparisonSchema = z.object({
  availability: z.literal('available'),
  bulk_eligible: z.boolean(),
  algorithm_version: z.string(),
  lexical_fingerprint_version: z.number().int(),
  line_fingerprint_version: z.string().nullish().default(null),
  normalized_source_fingerprint_version: z.string(),
  prompt_fingerprint_version: z.string(),
  canonical_reference_revision: z.string(),
  reference_corpus_id: z.string(),
  reference_exclusion_mode: z.string(),
  miner_exclusion_mode: z.string(),
  same_miner_excluded: z.boolean(),
  chronology_direction: z.string(),
  chronology_eligible: z.boolean(),
  exact_byte_match: z.boolean(),
  normalized_source_match: z.boolean(),
  lexical: copyReviewSimilaritySchema,
  line: copyReviewSimilaritySchema.nullish().default(null),
  structural: copyReviewSimilaritySchema,
  prompt: copyReviewSimilaritySchema,
  triggered: z.boolean(),
  triggered_signal: z.string().nullable(),
  current_decision: z.string(),
  candidate_languages: copyReviewLanguageInventorySchema.nullish().default(null),
  reference_languages: copyReviewLanguageInventorySchema.nullish().default(null),
  code_embedding: copyReviewCodeEmbeddingSchema.nullish().default(null),
})

export const unavailableCopyReviewComparisonSchema = z.object({
  availability: z.literal('unavailable'),
  bulk_eligible: z.literal(false),
  reason: z.string(),
})

export const copyReviewCurrentComparisonSchema = z.discriminatedUnion('availability', [
  availableCopyReviewComparisonSchema,
  unavailableCopyReviewComparisonSchema,
])

export const screenReviewAuditSchema = z.object({
  stage: z.enum(['l1', 'l2']),
  reason_code: z.string(),
  prompt_revision: z.string(),
  harness_revision: z.string().nullish().default(null),
  max_steps: z.number().int().min(1).max(256),
  steps_used: z.number().int().min(0).max(256),
  max_read_bytes: z.number().int().positive().nullish().default(null),
  read_bytes_used: z.number().int().nonnegative().nullish().default(null),
  max_input_tokens: z.number().int().positive().nullish().default(null),
  input_tokens_used: z.number().int().min(0).max(100_000_000).nullish().default(null),
  max_output_tokens: z.number().int().min(1).max(1_000_000).nullish().default(null),
  output_tokens_used: z.number().int().min(0).max(1_000_000).nullish().default(null),
  max_cost_usd: z.number().positive().nullish().default(null),
  cost_usd_used: z.number().nonnegative().nullish().default(null),
  model_disposition: z.enum(['inconclusive']).nullish().default(null),
  resolution_basis: z.enum(['insufficient_static_evidence']).nullish().default(null),
  dossier_complete: z.boolean().nullish().default(null),
  model_categories: z.array(z.string().regex(/^[a-z][a-z_]{0,63}$/)).max(8).nullish().default(null),
  model_inconclusive_invariants: z.array(sourceReviewInvariantSchema).max(8).nullish().default(null),
  model_evidence_count: z.number().int().min(0).max(16).nullish().default(null),
  model_causal_role_count: z.number().int().min(0).max(16).nullish().default(null),
  model_steps_observed: z.number().int().min(0).max(10_000).nullish().default(null),
  tool_calls_observed: z.number().int().min(0).max(10_000).nullish().default(null),
  budget_stop_reason: z.enum(['none', 'step', 'tool', 'aggregate', 'token', 'cost', 'time']).nullish().default(null),
  requested_model: z.string().regex(/^[A-Za-z0-9][A-Za-z0-9/._:-]{0,127}$/).nullish().default(null),
  response_provider: z.string().regex(/^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,63}$/).nullish().default(null),
  final_stage: z.enum(['preflight', 'analyst', 'critic', 'adjudicator']).nullish().default(null),
  cause_detail: z.enum(['lease_unavailable', 'review_disabled']).nullish().default(null),
  model_tool_failure_subcode: z.enum([
    'invalid_submit_call_id',
    'no_tool_call_after_corrections',
    'malformed_tool_arguments_json',
    'invalid_tool_call_shape',
  ]).nullish().default(null),
  max_elapsed_ms: z.number().int().min(1).max(3_600_000).nullish().default(null),
  elapsed_ms: z.number().int().min(0).max(3_600_000).nullish().default(null),
})

export const deferredReviewEvidenceSchema = z.object({
  mode: z.enum(['observe', 'enforce']),
  triggers: z.array(z.enum([
    'top_five',
    'composite_anomaly',
    'tool_anomaly',
    'memory_anomaly',
  ])),
  rank: z.number().int().nullish().default(null),
  cohort_size: z.number().int().nonnegative(),
  peer_count: z.number().int().nonnegative(),
  candidate: z.record(z.string(), z.number()),
  thresholds: z.record(z.string(), z.record(z.string(), z.number())).nullish().default(null),
  screening_attempt_id: z.string().uuid().nullish().default(null),
  screening_reason_code: z.string().nullish().default(null),
  review_audit: screenReviewAuditSchema.nullish().default(null),
  review_audit_digest: z.string().regex(/^[0-9a-f]{64}$/).nullish().default(null),
})

export const unavailableCopyReviewComparison = (reason: string) =>
  copyReviewCurrentComparisonSchema.parse({
    availability: 'unavailable',
    bulk_eligible: false,
    reason,
  })

// One definition of the ATH review kinds. `copyReviewOriginalSchema` used to
// restate all four inline, which is how a newly-added kind reaches the console
// as an unhandled value in some paths and a valid one in others.
export const athReviewKindSchema = z.enum([
  'copy',
  'benchmark_overfit',
  'deferred_source_review',
  'anomalous_score',
])

export type AthReviewKind = z.infer<typeof athReviewKindSchema>

export const copyReviewReferenceReleaseSchema = z.object({
  reference_agent_id: z.string().uuid(),
  published_at: z.string().nullable(),
  public_before_upload: z.boolean(),
  source: z.enum(['recorded', 'derived']),
})

export const copyReviewOriginalSchema = z.object({
  review_kind: athReviewKindSchema.default('copy'),
  duplicate_of: z.string().uuid().nullable(),
  // Why the submission is under review RIGHT NOW. For a hold that was reopened
  // after its resolution was withdrawn this is the reconsideration reason, not
  // the withdrawn prose -- a pending appeal must never read as a live finding.
  // The superseded text moves to the fields below and stays readable.
  reason: z.string().nullable(),
  // Nullish defaults throughout: a platform that predates the reopen
  // projection simply reports the original hold, which is what it meant.
  reason_source: z.enum(['original_hold', 'reconsideration']).nullish().default('original_hold'),
  superseded_reason: z.string().nullish().default(null),
  superseded_resolution: copyReviewResolutionSchema.nullish().default(null),
  superseded_resolution_reason: z.string().nullish().default(null),
  superseded_at: z.string().nullish().default(null),
  policy_version: z.number().int(),
  fingerprint_versions: z.record(
    z.string(),
    z.union([z.number().int(), z.string(), z.null()]),
  ),
  reference_provenance: z.string(),
  backfilled: z.boolean(),
  // Identity of the matched submission. Nullish defaults keep
  // the console working against a platform that predates the identity fields.
  duplicate_of_name: z.string().nullish().default(null),
  duplicate_of_version: z.number().int().nullish().default(null),
  duplicate_of_hotkey: z.string().nullish().default(null),
  // Payment-time coldkey of the matched submission. Compare against the held
  // agent's miner_coldkey to see whether both were paid for from the same
  // coldkey. A match is one signal of common control; a mismatch is not
  // evidence of different operators.
  duplicate_of_coldkey: z.string().nullish().default(null),
  duplicate_of_submitted_at: z.string().nullish().default(null),
  // Public-safe score trigger and terminal screener evidence only. Source,
  // prompts, responses and private rules never enter this admin projection.
  deferred_review: deferredReviewEvidenceSchema.nullish().default(null),
  // SN-499: whether duplicate_of was publicly released at or before the held
  // upload. Queue-priority evidence only; the copy gate's alibi test still
  // decides whether the release explains the match. `recorded` at hold open,
  // `derived` at read time for an older hold. Null when the hold names no
  // reference or the platform predates the field.
  reference_public_release: copyReviewReferenceReleaseSchema
    .nullish()
    .default(null),
})

export const copyReviewItemSchema = z.object({
  review_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  miner_hotkey: z.string(),
  // Payment-time coldkey from the platform's evaluation_payments ledger, i.e.
  // who paid for this evaluation. Not on-chain metagraph ownership, and null
  // when no payment row exists (unknown, not "no coldkey"). Nullish-tolerant so
  // Backroom keeps working against a platform that predates the field.
  miner_coldkey: z.string().nullish().default(null),
  agent_name: z.string(),
  agent_version: z.number().int().nullish().default(null),
  submitted_at: z.string(),
  status: z.enum(['pending', 'resolved']),
  // Live agents.status for the held agent. A pending review whose agent reads
  // anything other than ath_pending_review is a stranded hold rather than a
  // queue entry, and resolve 409s on it. Nullish-tolerant for a platform that
  // predates the field.
  agent_status: z.string().nullish().default(null),
  opened_at: z.string(),
  resolved_at: z.string().nullable(),
  resolved_by: z.string().nullable(),
  resolution: copyReviewResolutionSchema.nullable(),
  resolution_reason: z.string().nullable(),
  original: copyReviewOriginalSchema,
  // Embedded by platforms with #163 when the list is requested with
  // include=current_comparison; null from older platforms (fan-out fallback).
  current_comparison: copyReviewCurrentComparisonSchema.nullish().default(null),
})

export const copyReviewListSchema = z.object({
  items: z.array(copyReviewItemSchema),
  count: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
  review_kind: athReviewKindSchema.nullish().default(null),
  order: z
    .enum(['oldest', 'public_reference_first'])
    .nullish()
    .default('oldest'),
  generation: z.enum(['active', 'rollout', 'history', 'all']),
  active_bench_version: z.number().int().positive(),
  rollout_bench_version: z.number().int().positive().nullable().default(null),
})

/**
 * The operator ATH review queue.
 *
 * Only `reviewKind` is exposed. The platform list also takes `status` and
 * `generation`, and neither belongs on a queue:
 *
 * - `status` — a queue is unresolved work by definition. A "queue" that can
 *   return resolved rows just invites reading a closed hold as an open one;
 *   `get_ath_review` serves a resolved review with its full audit trail.
 * - `generation` — it selects reviews by whether the held agent has a score at
 *   a given benchmark version, which is a scoring-cohort question, not a queue
 *   question. Its `active` default is exactly how the console can show an empty
 *   list while holds are waiting: a copy hold opened at upload has no scores at
 *   all, and a hold that survived a benchmark rollout has none at the new
 *   active version. Both are still waiting for an operator. Pinned to `all`.
 */
export const athReviewQueueInputSchema = z.object({
  reviewKind: athReviewKindSchema.optional(),
})

export const copyReviewGenerationSchema = z.enum(['active', 'rollout', 'history'])
export const listCopyReviewsInputSchema = z.object({
  generation: copyReviewGenerationSchema.default('active'),
})

export const copyReviewConsoleItemSchema = copyReviewItemSchema.extend({
  current_comparison: copyReviewCurrentComparisonSchema,
})

export const copyReviewConsoleListSchema = z.object({
  items: z.array(copyReviewConsoleItemSchema),
  count: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
  bulk_eligible_count: z.number().int().nonnegative(),
  generation: z.enum(['active', 'rollout', 'history', 'all']),
  active_bench_version: z.number().int().positive(),
  rollout_bench_version: z.number().int().positive().nullable(),
})

export const resolveCopyReviewInputSchema = z.object({
  agentId: z.string().uuid(),
  resolution: copyReviewResolutionSchema,
  reason: auditReasonSchema(3),
})

export const resolveCopyReviewResponseSchema = z.object({
  review: copyReviewItemSchema,
  agent_status: z.string(),
  idempotent: z.boolean(),
  // Active screening quarantines a terminal reject closed in the same
  // transaction (ditto-subnet#2038).
  reconciled_quarantine_ids: z.array(z.string().uuid()).nullish().default([]),
  // SN-486: a clear that leaves a bench v16+ agent scored with less than a
  // full quorum in the open dueling season queues one free platform re-test
  // per accepted score on it, so the hold cannot expire the agent. Null for
  // a reject or an idempotent replay.
  season_retest: z.object({
    queued: z.number().int().nonnegative().default(0),
    already_current: z.number().int().nonnegative().default(0),
    busy: z.number().int().nonnegative().default(0),
    replaced: z.number().int().nonnegative().default(0),
    bench_version: z.number().int().nullable().default(null),
    dueling_season_id: z.string().uuid().nullable().default(null),
    catch_up_source: z.literal('ath_clear').nullable().default(null),
    skipped: z.string().nullable().default(null),
    error: z.string().nullable().default(null),
  }).nullish().default(null),
})

export const getAthReviewInputSchema = z.object({
  agentId: z.string().uuid(),
})

/**
 * Search decided ATH reviews as case law.
 *
 * The queue (`get_screening_review_queue`) is unresolved work. This surface
 * is the reporter: resolved `clear` / `reject` reasons an operator can cite.
 * `status` and `generation` stay pinned — a "precedent" that can return an
 * open hold is a queue row in disguise, and scoring-cohort filters hide
 * holdings that survived a bench rollout.
 */
export const searchAthPrecedentsInputSchema = z.object({
  query: z.string().trim().min(2).max(200).optional(),
  resolution: copyReviewResolutionSchema.optional(),
  reviewKind: athReviewKindSchema.optional(),
})

export const athPrecedentItemSchema = z.object({
  review_id: z.string().uuid(),
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  agent_version: z.number().int().nullable().default(null),
  miner_hotkey: z.string(),
  status: z.enum(['pending', 'resolved']),
  resolution: copyReviewResolutionSchema.nullable(),
  resolution_reason: z.string().nullable(),
  original_reason: z.string().nullable(),
  review_kind: athReviewKindSchema,
  opened_at: z.string(),
  resolved_at: z.string().nullable(),
  resolved_by: z.string().nullable(),
})

export const athPrecedentListSchema = z.object({
  items: z.array(athPrecedentItemSchema),
  count: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
  q: z.string().nullable().default(null),
  resolution: z.enum(['clear', 'reject', 'all']),
  review_kind: athReviewKindSchema.nullable().default(null),
  status: z.enum(['resolved', 'all']),
})

export const athReviewAuditSchema = z.object({
  review: copyReviewItemSchema,
  agent_status: z.string(),
  held_artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
  held_score_count: z.number().int().nonnegative().nullable(),
  previous_status: z.string().nullable(),
  opened_by: z.string().nullable(),
  action_history: z.array(z.object({
    action: z.enum(['reopen', 'clear', 'reject']),
    reason: z.string(),
    actor: z.string(),
    created_at: z.string(),
    previous_status: z.string().nullable(),
    artifact_sha256: z.string().nullable(),
    score_count: z.number().int().nonnegative().nullable(),
    reconciled_quarantine_ids: z.array(z.string().uuid()).nullish().default([]),
  })).default([]),
})

export const openAthReviewInputSchema = z.object({
  agentId: z.string().uuid(),
  expectedSha256: z.string().regex(/^[0-9a-f]{64}$/),
  expectedScoreCount: z.number().int().nonnegative(),
  reason: auditReasonSchema(3),
})

export const openAthReviewResponseSchema = z.object({
  review: copyReviewItemSchema,
  agent_status: z.string(),
  idempotent: z.boolean(),
  // Defaults false while the platform API rollout catches up.
  reopened: z.boolean().default(false),
})

// Batched ATH rulings: presigned upload -> dry-run preview -> guarded execute.
// The document shape is the Platform wire shape (snake_case) on purpose: the
// same JSON an operator uploads through the presigned PUT is accepted inline,
// so a review write-up's rulings paste straight into either path.
export const ATH_RULINGS_CONFIRMATION = 'APPLY ATH RULINGS BATCH'
export const ATH_RULINGS_MAX_ITEMS = 50

type GeneratedAthRulingsUploadResponse =
  PlatformComponents['schemas']['AdminAthRulingsUploadResponse']
type GeneratedAthRulingsBoardProjection =
  PlatformComponents['schemas']['AdminAthRulingsBoardProjection']
type GeneratedAthRulingPreviewItem = PlatformComponents['schemas']['AdminAthRulingPreviewItem']
type GeneratedAthRulingsPreviewResponse =
  PlatformComponents['schemas']['AdminAthRulingsPreviewResponse']
type GeneratedAthRulingExecuteItem = PlatformComponents['schemas']['AdminAthRulingExecuteItem']
type GeneratedAthRulingsExecuteResponse =
  PlatformComponents['schemas']['AdminAthRulingsExecuteResponse']

export const athRulingActionSchema = z.enum(['open', 'clear', 'reject'])

// What execute performs for one ruling. `attest` is a clear on an unheld
// scored or live agent: the terminal clear is recorded without holding the row.
export const athRulingStepSchema = z.enum(['open', 'clear', 'attest', 'reject', 'close_terminal'])

export const athRulingDispositionSchema = z.enum([
  'ready',
  'already_applied',
  'stale_guard',
  'conflict',
  'not_found',
  'invalid',
])

// ``path:line`` or ``path:line-line`` -- the citation every reject carries.
export const athRulingEvidenceReferenceSchema = z
  .string()
  .trim()
  .min(3)
  .max(512)
  .regex(/^[^\s:]+(?:\/[^\s:]+)*:\d+(?:-\d+)?$/)

export const athRulingSchema = z.object({
  action: athRulingActionSchema,
  agent_id: z.string().uuid(),
  expected_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  expected_score_count: z.number().int().nonnegative(),
  reason: auditReasonSchema(3),
  evidence_references: z.array(athRulingEvidenceReferenceSchema).max(64).default([]),
})

const uniqueRulingAgents = (
  rulings: ReadonlyArray<{ agent_id: string }> | undefined,
  context: z.RefinementCtx,
) => {
  if (!rulings) return
  const ids = rulings.map((ruling) => ruling.agent_id)
  if (new Set(ids).size !== ids.length) {
    context.addIssue({
      code: 'custom',
      path: ['rulings'],
      message: 'Each agent can appear only once per batch',
    })
  }
}

export const athRulingsUploadResponseSchema = z.object({
  bucket: z.string(),
  key: z.string(),
  url: z.string(),
  method: z.literal('PUT'),
  content_type: z.string(),
  expires_in: z.number().int().positive(),
  max_bytes: z.number().int().positive(),
} satisfies PlatformResponseShape<GeneratedAthRulingsUploadResponse>)

export const previewAthRulingsBatchInputSchema = z
  .object({
    uploadKey: z.string().min(1).max(512).optional(),
    rulings: z.array(athRulingSchema).min(1).max(ATH_RULINGS_MAX_ITEMS).optional(),
    source: z.string().max(512).optional(),
  })
  .superRefine((value, context) => {
    if ((value.uploadKey === undefined) === (value.rulings === undefined)) {
      context.addIssue({
        code: 'custom',
        path: ['uploadKey'],
        message: 'Provide exactly one of uploadKey or rulings',
      })
    }
    uniqueRulingAgents(value.rulings, context)
  })

export const athRulingsBoardProjectionSchema = z.object({
  bench_version: z.number().int().positive(),
  read_at: z.string(),
  ranked_count: z.number().int().nonnegative(),
  champion_agent_id: z.string().uuid().nullable(),
  champion_hotkey: z.string().nullable(),
  champion_score: z.number().nullable(),
  raw_leader_agent_id: z.string().uuid().nullable(),
  raw_leader_score: z.number().nullable(),
  fingerprint: z.string(),
} satisfies PlatformResponseShape<GeneratedAthRulingsBoardProjection>)

export const athRulingPreviewItemSchema = z.object({
  index: z.number().int().nonnegative(),
  action: athRulingActionSchema,
  agent_id: z.string().uuid(),
  agent_name: z.string().nullable().default(null),
  agent_version: z.number().int().nullable().default(null),
  miner_hotkey: z.string().nullable().default(null),
  agent_status: z.string().nullable().default(null),
  artifact_sha256: z.string().nullable().default(null),
  score_count: z.number().int().nonnegative().nullable().default(null),
  ok: z.boolean(),
  disposition: athRulingDispositionSchema,
  stale_guard: z.boolean(),
  would_change_crown: z.boolean(),
  conflict_reason: z.string().nullable().default(null),
  steps: z.array(athRulingStepSchema).default([]),
  reason: z.string(),
  evidence_references: z.array(z.string()).default([]),
  message: z.string(),
} satisfies PlatformResponseShape<GeneratedAthRulingPreviewItem>)

export const athRulingsPreviewResponseSchema = z.object({
  preview_token: z.string(),
  expires_at: z.string(),
  rulings_sha256: z.string(),
  upload_key: z.string().nullable().default(null),
  source: z.string().nullable().default(null),
  board: athRulingsBoardProjectionSchema,
  items: z.array(athRulingPreviewItemSchema),
  ready_count: z.number().int().nonnegative(),
  already_applied_count: z.number().int().nonnegative(),
  blocked_count: z.number().int().nonnegative(),
  crown_moving_count: z.number().int().nonnegative(),
} satisfies PlatformResponseShape<GeneratedAthRulingsPreviewResponse>)

export const executeAthRulingsBatchInputSchema = z
  .object({
    previewToken: z.string().min(32).max(16384),
    confirmation: z.literal(ATH_RULINGS_CONFIRMATION),
    // Required when the batch was previewed inline: the token binds the
    // rulings digest, not their bytes.
    rulings: z.array(athRulingSchema).min(1).max(ATH_RULINGS_MAX_ITEMS).optional(),
  })
  .superRefine((value, context) => uniqueRulingAgents(value.rulings, context))

export const athRulingExecuteItemSchema = z.object({
  index: z.number().int().nonnegative(),
  action: athRulingActionSchema,
  agent_id: z.string().uuid(),
  status: z.enum(['applied', 'already_applied', 'failed']),
  agent_status: z.string().nullable().default(null),
  would_change_crown: z.boolean().nullable(),
  write_outcome_unknown: z.boolean().default(false),
  steps_applied: z.array(athRulingStepSchema).default([]),
  // False on an applied row: the ruling landed, only the audit annotation
  // failed. Never re-run it.
  annotated: z.boolean().default(false),
  message: z.string(),
} satisfies PlatformResponseShape<GeneratedAthRulingExecuteItem>)

// Only bounded execution metadata crosses an error boundary. Server messages,
// reasons and unrelated detail fields must never be reflected into MCP errors.
export const athRulingsReadbackFailureSchema = z.object({
  batch_id: z.string().uuid(),
  items: z.array(athRulingExecuteItemSchema.pick({
    index: true,
    action: true,
    agent_id: true,
    status: true,
    would_change_crown: true,
    write_outcome_unknown: true,
    steps_applied: true,
    annotated: true,
  }).extend({
    index: z.number().int().min(0).max(ATH_RULINGS_MAX_ITEMS - 1),
    steps_applied: z.array(athRulingStepSchema).max(4),
  })).max(ATH_RULINGS_MAX_ITEMS),
  applied_count: z.number().int().min(0).max(ATH_RULINGS_MAX_ITEMS),
  already_applied_count: z.number().int().min(0).max(ATH_RULINGS_MAX_ITEMS),
  failed_count: z.number().int().min(0).max(ATH_RULINGS_MAX_ITEMS),
})

export const athRulingsExecuteResponseSchema = z.object({
  batch_id: z.string().uuid(),
  rulings_sha256: z.string(),
  upload_key: z.string().nullable().default(null),
  board_before: athRulingsBoardProjectionSchema,
  board_after: athRulingsBoardProjectionSchema,
  items: z.array(athRulingExecuteItemSchema),
  applied_count: z.number().int().nonnegative(),
  already_applied_count: z.number().int().nonnegative(),
  failed_count: z.number().int().nonnegative(),
} satisfies PlatformResponseShape<GeneratedAthRulingsExecuteResponse>)

export type AthRulingsDocument = {
  rulings: Array<z.input<typeof athRulingSchema>>
  source?: string
}

// Per-file diff between a held agent and the agent it was matched against, so
// an operator can see which files were copied verbatim vs. altered inline.

export const sourceDiffInputSchema = z.object({ agentId: z.string().uuid() })

export const sourceDiffFileSchema = z.object({
  path: z.string(),
  status: z.enum(['added', 'removed', 'modified', 'identical', 'renamed']),
  candidate_lines: z.number().int().nonnegative(),
  reference_lines: z.number().int().nonnegative(),
  added_lines: z.number().int().nonnegative(),
  removed_lines: z.number().int().nonnegative(),
  similarity: z.number().min(0).max(1),
  normalized_identical: z.boolean(),
  from_path: z.string().nullish(),
  to_path: z.string().nullish(),
})

export const sourceDiffManifestSchema = z.object({
  agent_id: z.string().uuid(),
  reference_agent_id: z.string().uuid(),
  candidate_sha256: z.string(),
  reference_sha256: z.string(),
  files: z.array(sourceDiffFileSchema),
  file_count: z.number().int().nonnegative(),
  identical_count: z.number().int().nonnegative(),
  modified_count: z.number().int().nonnegative(),
  added_count: z.number().int().nonnegative(),
  removed_count: z.number().int().nonnegative(),
  renamed_count: z.number().int().nonnegative().default(0),
  truncated: z.boolean(),
  // Files the Platform's bounded source read skipped in either artifact: not
  // compared, so absent from `files` and every count. Older Platforms omit
  // these fields.
  omitted_file_count: z.number().int().nonnegative().nullish().transform((value) => value ?? 0),
  omitted_paths: z.array(z.string()).nullish().transform((value) => value ?? []),
})

export const sourceDiffFileInputSchema = z.object({
  agentId: z.string().uuid(),
  path: z.string().min(1).max(240),
})

// Lineage diff: the same manifest and per-file shapes for ANY two stored
// agents (reference -> agent), typically a resubmission against the rejected
// ancestor it claims to have fixed. No copy review is needed on either side.
const lineagePairShape = {
  agentId: z.string().uuid(),
  referenceAgentId: z.string().uuid(),
}

const distinctLineagePair = (input: { agentId: string; referenceAgentId: string }) =>
  input.agentId.toLowerCase() !== input.referenceAgentId.toLowerCase()

const distinctLineagePairError = {
  message: 'referenceAgentId must differ from agentId',
  path: ['referenceAgentId'],
}

export const screeningReviewLineageInputSchema = z.object({
  attemptId: z.string().uuid(),
})

const reviewLineageAgentSchema = z.object({
  agent_id: z.string().uuid(),
  version: z.number().int().positive(),
  artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  status: z.string(),
  screening_policy_version: z.number().int().positive().nullable().optional(),
  submitted_at: z.string(),
})

// The exact lineage packet a screening attempt was reviewed with: prior
// versions, every ruling on them, the parent's automated findings, and the
// bounded source diff. Kept whole so an operator sees what the reviewer saw.
export const screeningReviewLineageSchema = z.object({
  packet_version: z.literal(1),
  agent_id: z.string().uuid(),
  attempt_id: z.string().uuid(),
  artifact_sha256: z.string().regex(/^[0-9a-f]{64}$/),
  policy_version: z.number().int().positive(),
  parent: reviewLineageAgentSchema,
  history: z.array(reviewLineageAgentSchema),
  scope: z.enum(['diff', 'full']),
  full_review_reasons: z.array(z.string()),
  changes: z.array(
    z.object({
      path: z.string(),
      change: z.enum(['added', 'removed', 'modified', 'renamed']),
      from_path: z.string().nullable(),
      added_lines: z.number().int().nonnegative(),
      removed_lines: z.number().int().nonnegative(),
      diff_lines: z.array(z.string()),
      truncated: z.boolean(),
    }),
  ),
  changed_file_count: z.number().int().nonnegative(),
  unchanged_file_count: z.number().int().nonnegative(),
  changed_line_count: z.number().int().nonnegative(),
  rulings: z.array(
    z.object({
      agent_id: z.string().uuid(),
      version: z.number().int().positive(),
      court: z.enum(['quarantine', 'ath', 'dispute']),
      resolution: z.string(),
      reason: z.string(),
      evidence_references: z.array(z.string()),
      policy_version: z.number().int().positive().nullable(),
      decided_at: z.string(),
    }),
  ),
  findings: z.array(
    z.object({
      agent_id: z.string().uuid(),
      version: z.number().int().positive(),
      attempt_id: z.string().uuid().nullable(),
      policy_version: z.number().int().positive().nullable(),
      reviewer: z.string().nullable(),
      outcome: z.string(),
      reason_code: z.string().nullable(),
      reason: z.string(),
      finding: z.string(),
      recorded_at: z.string(),
    }),
  ),
  packet_sha256: z.string().regex(/^[0-9a-f]{64}$/),
})

export const lineageSourceDiffInputSchema = z
  .object(lineagePairShape)
  .refine(distinctLineagePair, distinctLineagePairError)

export const lineageSourceDiffFileInputSchema = z
  .object({ ...lineagePairShape, path: z.string().min(1).max(240) })
  .refine(distinctLineagePair, distinctLineagePairError)

export const sourceDiffFileDetailSchema = z.object({
  agent_id: z.string().uuid(),
  reference_agent_id: z.string().uuid(),
  path: z.string(),
  candidate_present: z.boolean(),
  reference_present: z.boolean(),
  identical: z.boolean(),
  diff_lines: z.array(z.string()),
  truncated: z.boolean(),
  from_path: z.string().nullish(),
  to_path: z.string().nullish(),
})

// --- Starter-kit baseline diff -------------------------------------------
// Every submission descends from the official starter kit, so most of a
// quarantined crate is code the miner never wrote. This diffs a submission
// against the pinned kit so review starts from the miner's own work.

export const baselineDiffInputSchema = z.object({ agentId: z.string().uuid() })

export const starterKitProvenanceSchema = z.object({
  source: z.string(),
  revision: z.string(),
  commit_set_sha256: z.string(),
  commit_count: z.number().int().nonnegative(),
})

export const baselineDiffFileSchema = z.object({
  path: z.string(),
  status: z.enum(['added', 'removed', 'modified', 'identical']),
  candidate_lines: z.number().int().nonnegative(),
  reference_lines: z.number().int().nonnegative(),
  added_lines: z.number().int().nonnegative(),
  removed_lines: z.number().int().nonnegative(),
  similarity: z.number().min(0).max(1),
  normalized_identical: z.boolean(),
  // Broader than status === 'identical': true when the content is kit code at
  // any revision, so a miner who forked an older commit is not credited with
  // authoring it.
  stock_kit: z.boolean(),
})

export const baselineDiffManifestSchema = z.object({
  agent_id: z.string().uuid(),
  artifact_sha256: z.string(),
  baseline: starterKitProvenanceSchema,
  files: z.array(baselineDiffFileSchema),
  file_count: z.number().int().nonnegative(),
  identical_count: z.number().int().nonnegative(),
  modified_count: z.number().int().nonnegative(),
  added_count: z.number().int().nonnegative(),
  removed_count: z.number().int().nonnegative(),
  stock_kit_count: z.number().int().nonnegative(),
  custom_file_count: z.number().int().nonnegative(),
  custom_added_lines: z.number().int().nonnegative(),
  path_aligned: z.boolean(),
  truncated: z.boolean(),
  // Files the Platform's bounded source read skipped: not compared, so absent
  // from `files` and every count. When any exist custom_added_lines is a lower
  // bound and custom_added_lines_complete is false. An older Platform omits all
  // three, and its completeness is unknown (null), not assumed.
  omitted_file_count: z.number().int().nonnegative().nullish().transform((value) => value ?? 0),
  omitted_paths: z.array(z.string()).nullish().transform((value) => value ?? []),
  custom_added_lines_complete: z.boolean().nullish().transform((value) => value ?? null),
})

export const baselineDiffFileInputSchema = z.object({
  agentId: z.string().uuid(),
  path: z.string().min(1).max(240),
})

export const baselineDiffFileDetailSchema = z.object({
  agent_id: z.string().uuid(),
  path: z.string(),
  candidate_present: z.boolean(),
  reference_present: z.boolean(),
  identical: z.boolean(),
  stock_kit: z.boolean(),
  diff_lines: z.array(z.string()),
  truncated: z.boolean(),
})

// --- Owner-link attestation -------------------------------------------------
//
// A SIGNED, SYMMETRIC link between two hotkeys saying one operator holds both.
// There is no direction: the pair is stored sorted (`hotkey_lo`/`hotkey_hi`)
// and each endpoint proves its own half, either with that hotkey's own key or
// with the coldkey bound to it by payment records. `counterparty` is simply
// the other hotkey relative to the one asked about.
//
// A signature is a stronger ownership signal than the payment-coldkey
// inference sharing the same review panel: a shared coldkey says the same
// wallet paid, a signature says the key holder signed. `evidence_grade` grades
// how much of the proof came from hotkeys rather than coldkeys, but it is
// REVIEWER CONTEXT ONLY — it does not gate the exemption, and screening treats
// all three grades identically. Do not build a threshold on it.
//
// The link is also narrow: it exempts near-duplicate plagiarism screening
// between the two hotkeys' submissions and nothing else. It does not affect
// emission-slot allocation, which stays partitioned by payment-time coldkey.
// And it is NOT transitive — only direct links are reported, so a hotkey
// linked to a hotkey linked to this one is legitimately absent.
//
// Nullish-tolerant on everything the platform may not report yet, so a
// Backroom deployed ahead of the platform reads a missing field as *unknown*
// rather than failing the parse and taking the review surface down with it.
// Identity fields — the hotkeys and the attestation id — stay strict: a link
// we cannot name both ends of is not a link a reviewer can act on.

export const ownerAttestationLookupInputSchema = z.object({
  hotkey: z.string().trim().min(3).max(96),
})

/**
 * How much of the two-sided proof came from hotkeys rather than payment-bound
 * coldkeys. Context for the reviewer, never a gate: all three grades establish
 * the link identically as far as screening is concerned.
 */
export const attestationEvidenceGradeSchema = z.enum([
  'coldkey-coldkey',
  'mixed',
  'hotkey-hotkey',
])

/** Which key each endpoint signed its half with. */
export const attestationKeyKindSchema = z.enum(['hotkey', 'coldkey'])

export const ownerAttestationSchema = z.object({
  attestation_id: z.string(),
  netuid: z.number().int().nonnegative().nullish().default(null),
  // The pair, stored sorted rather than as old/new: the link is symmetric and
  // carries no claim about which hotkey came first.
  hotkey_lo: z.string(),
  hotkey_hi: z.string(),
  // The other end, relative to the hotkey that was queried.
  counterparty: z.string(),
  evidence_grade: attestationEvidenceGradeSchema.nullish().default(null),
  lo_key_kind: attestationKeyKindSchema.nullish().default(null),
  lo_signer: z.string().nullish().default(null),
  hi_key_kind: attestationKeyKindSchema.nullish().default(null),
  hi_signer: z.string().nullish().default(null),
  nonce: z.string().nullish().default(null),
  issued_at: z.string().nullish().default(null),
  created_at: z.string().nullish().default(null),
  // Revoked links stay in the response on purpose. Disputes turn on whether a
  // link was live at the time of the submission under review, which a caller
  // cannot reconstruct from a filtered list.
  revoked_at: z.string().nullish().default(null),
  revoked_by: z.string().nullish().default(null),
  revoked_reason: z.string().nullish().default(null),
  // The platform's own summary flag for "does this count right now".
  // `revoked_at` stays authoritative for "was this link live then": a platform
  // predating `active` reports null here, which is unknown rather than
  // inactive.
  active: z.boolean().nullish().default(null),
})

/**
 * A hotkey proven to be the same operator as the one queried, with the link
 * that proves it. Currently-active links only, and direct links only — the
 * relation is not transitive, so this is never a closure.
 */
export const linkedHotkeySchema = z.object({
  hotkey: z.string(),
  attestation_id: z.string(),
  evidence_grade: attestationEvidenceGradeSchema.nullish().default(null),
})

export const ownerAttestationsSchema = z.object({
  hotkey: z.string(),
  netuid: z.number().int().nonnegative().nullish().default(null),
  // An unknown hotkey is an empty list, not an error: "this miner has never
  // attested a link" is a real and common answer, and the one that matters
  // most when a miner claims otherwise.
  attestations: z.array(ownerAttestationSchema).nullish().default([]),
  linked_hotkeys: z.array(linkedHotkeySchema).nullish().default([]),
  // Distinguishes a signature from the payment-record inference exposed
  // elsewhere in the same review surface.
  linkage_basis: z
    .literal('signed_owner_attestation')
    .nullish()
    .default('signed_owner_attestation'),
  // The platform's own sentence on what the link does and does not buy.
  scope_caveat: z.string().nullish().default(null),
})

export type AttestationEvidenceGrade = z.infer<typeof attestationEvidenceGradeSchema>
export type OwnerAttestation = z.infer<typeof ownerAttestationSchema>
export type LinkedHotkey = z.infer<typeof linkedHotkeySchema>
export type OwnerAttestations = z.infer<typeof ownerAttestationsSchema>

export type ScreeningQuarantine = z.infer<typeof screeningQuarantineSchema>
export type QuarantineResolution = z.infer<typeof quarantineResolutionSchema>
export type ScreeningQuarantineBatchDecision = z.infer<
  typeof screeningQuarantineBatchDecisionSchema
>
export type ScreeningQuarantineBatchPreview = z.infer<
  typeof screeningQuarantineBatchPreviewResponseSchema
>
export type ScreeningDispute = z.infer<typeof screeningDisputeSchema>
export type ScreeningDisputeResolution = z.infer<typeof screeningDisputeResolutionSchema>
export type ScreeningDisputeKind = z.infer<typeof screeningDisputeKindSchema>
export type ScreeningSubmission = z.infer<typeof screeningSubmissionSchema>
export type ScreeningFailureDiagnostic = z.infer<
  typeof screeningFailureDiagnosticSchema
>
export type ScreeningVerificationReadiness = z.infer<
  typeof screeningVerificationReadinessSchema
>
export type ScreeningReviewDeadlineDiagnostic = z.infer<
  typeof screeningReviewDeadlineDiagnosticSchema
>
export type ScreeningEvidenceItem = z.infer<typeof screeningEvidenceItemSchema>
export type SourceReviewFinding = z.infer<typeof sourceReviewFindingSchema>
export type ScreeningQuarantineContext = z.infer<typeof screeningQuarantineContextSchema>
export type ShadowReviewObservation = z.infer<typeof shadowReviewObservationSchema>
export type SourceListing = z.infer<typeof sourceListingSchema>
export type SourceExcerpt = z.infer<typeof sourceExcerptSchema>
export type SourceSearchResult = z.infer<typeof sourceSearchResultSchema>
export type CopyReviewItem = z.infer<typeof copyReviewItemSchema>
export type CopyReviewGeneration = z.infer<typeof copyReviewGenerationSchema>
export type CopyReviewConsoleItem = z.infer<typeof copyReviewConsoleItemSchema>
export type CopyReviewCurrentComparison = z.infer<typeof copyReviewCurrentComparisonSchema>
export type CopyReviewLanguageInventory = z.infer<typeof copyReviewLanguageInventorySchema>
export type CopyReviewResolution = z.infer<typeof copyReviewResolutionSchema>
export type AthReviewAudit = z.infer<typeof athReviewAuditSchema>
export type OpenAthReviewInput = z.infer<typeof openAthReviewInputSchema>
export type AthPrecedentList = z.infer<typeof athPrecedentListSchema>
export type CopyReviewList = z.infer<typeof copyReviewConsoleListSchema>
export type SourceDiffFile = z.infer<typeof sourceDiffFileSchema>
export type SourceDiffManifest = z.infer<typeof sourceDiffManifestSchema>
export type SourceDiffFileDetail = z.infer<typeof sourceDiffFileDetailSchema>
export type StarterKitProvenance = z.infer<typeof starterKitProvenanceSchema>
export type BaselineDiffFile = z.infer<typeof baselineDiffFileSchema>
export type BaselineDiffManifest = z.infer<typeof baselineDiffManifestSchema>
export type BaselineDiffFileDetail = z.infer<typeof baselineDiffFileDetailSchema>
export type ValidatorAssignment = z.infer<typeof validatorAssignmentSchema>
export type ValidationRetryDetail = z.infer<typeof validationRetryDetailSchema>
export type StuckSubmissionState = z.infer<typeof stuckSubmissionStateSchema>
export type StuckSubmission = z.infer<typeof stuckSubmissionSchema>
export type StuckSubmissionsList = z.infer<typeof stuckSubmissionsListSchema>
export type LeaseRevocation = z.infer<typeof leaseRevocationSchema>
export type LeaseRevocationsList = z.infer<typeof leaseRevocationsListSchema>
export type BatchRetryValidationResponse = z.infer<
  typeof batchRetryValidationResponseSchema
>
export type AgentScoringReadiness = z.infer<typeof agentScoringReadinessSchema>
export type BenchmarkContractRefreshDetail = z.infer<
  typeof benchmarkContractRefreshDetailSchema
>
export type ScreenedImageRebuildDetail = z.infer<
  typeof screenedImageRebuildDetailSchema
>
export type BenchmarkContractMigrationDetail = z.infer<
  typeof benchmarkContractMigrationDetailSchema
>
export type BenchmarkRolloutQualificationDetail = z.infer<
  typeof benchmarkRolloutQualificationDetailSchema
>
export type BenchmarkRolloutState = z.infer<typeof benchmarkRolloutStateSchema>
export type BenchmarkRolloutControl = z.infer<typeof benchmarkRolloutControlSchema>

// --- Production score reads (public score ledger) -------------------------
//
// These schemas parse the platform score ledger. Rank and composite still
// match /api/v1/public/leaderboard and /api/v1/public/agent/{id}/scores;
// operator name reads go through /api/v1/admin/leaderboard so reserved-handle
// collisions stay visible. They deliberately pick the aggregate fields an
// operator review needs and drop the heavyweight per-case payloads
// (case_results, per_category, token_usage) so MCP responses stay compact;
// zod strips the unlisted keys.

function requireExactlyOneAgentKey(
  input: { agentId?: string; minerHotkey?: string },
  context: z.RefinementCtx,
) {
  if (Boolean(input.agentId) === Boolean(input.minerHotkey)) {
    context.addIssue({
      code: 'custom',
      path: ['agentId'],
      message: 'Provide exactly one of agentId or minerHotkey',
    })
  }
}

const agentScoresLookupFields = {
  agentId: z.string().uuid().optional(),
  minerHotkey: z.string().trim().min(1).max(64).optional(),
}

export const agentScoresLookupInputSchema = z
  .object(agentScoresLookupFields)
  .superRefine(requireExactlyOneAgentKey)

// get_agent_scores reports one benchmark version at a time: composites from
// different benchmark versions measure different benchmarks and are never
// pooled. Omitting benchVersion selects the board's active bench version.
export const agentScoresInputSchema = z
  .object({
    ...agentScoresLookupFields,
    benchVersion: z.number().int().positive().optional(),
  })
  .superRefine(requireExactlyOneAgentKey)

export const continualRetestDiagnosticInputSchema = z.object({
  agentId: z.string().uuid(),
})

// One cutoff the agent was measured against. A negative `gap` with the agent
// still outside the cohort is the signature of a structural exclusion (owner
// suppression) rather than a score it failed to reach.
export const retestCutoffComparisonSchema = z.object({
  agent_id: z.string().uuid().nullable().default(null),
  composite: z.number().nullable().default(null),
  gap: z.number().nullable().default(null),
  tie_band: z.number().nonnegative().nullable().default(null),
  within_tie_band: z.boolean().nullable().default(null),
})

// The issuance lane's own gates, in the order the lane evaluates them.
// Outstanding work is a COUNT: seed values stay server-side.
export const retestClaimabilitySchema = z.object({
  lane_enabled: z.boolean(),
  latest_block: z.number().int().nonnegative().nullable(),
  champion_agent_id: z.string().uuid().nullable(),
  champion_crown_block: z.number().int().nonnegative().nullable(),
  scheduled_round: z.boolean().nullable(),
  spare_capacity_window: z.boolean(),
  idle_retests_enabled: z.boolean(),
  in_catchup_set: z.boolean(),
  // `void_rerun`: owes a replacement for an infrastructure-voided sample, which
  // the lane issues right behind the crown regardless of cohort.
  route_priority: z.enum([
    'champion', 'void_rerun', 'catchup', 'emission', 'extended', 'not_routed',
  ]),
  route_position: z.number().int().positive().nullable(),
  pending_seed_count: z.number().int().nonnegative(),
  claimable_seed_available: z.boolean(),
  live_lease_count: z.number().int().nonnegative(),
  newer_canonical_work_pending: z.boolean(),
  least_covered_admitted: z.boolean().nullable(),
  // Voided seeds still owed one replacement run: a count, never seed values.
  void_rerun_seed_count: z.number().int().nonnegative().default(0),
  void_rerun_claimable: z.boolean().default(false),
  provider_outage_active: z.boolean().default(false),
  // The provider gate admits no new lease now: the lane issues nothing on any
  // route and the decision is `provider_outage`.
  provider_gate_closed: z.boolean().default(false),
  // Tempo-aligned wave pacing: the window this lane is in and whether its
  // fresh-seed budget is spent. Counts only; seed values stay server-side.
  // Season title duels: the mode, the season's K, the champion its family is
  // anchored on (the season opener) and how many duel seeds this agent holds.
  retest_mode: z.enum(['continual', 'season_duel']).default('continual'),
  season_duel_seed_count: z.number().int().positive().nullable().default(null),
  season_duel_anchor_champion_id: z.string().uuid().nullable().default(null),
  season_duel_held_seed_count: z.number().int().nonnegative().nullable().default(null),
  wave_cadence_tempos: z.number().int().nonnegative().default(0),
  wave_seeds_per_window: z.number().int().positive().nullable().default(null),
  wave_window_epoch: z.number().int().nonnegative().nullable().default(null),
  wave_next_window_epoch: z.number().int().nonnegative().nullable().default(null),
  wave_window_start: z.string().nullable().default(null),
  wave_window_opened_seed_count: z.number().int().nonnegative().nullable().default(null),
  wave_growth_paused: z.boolean().default(false),
  decision: z.enum([
    'claimable', 'lane_disabled', 'not_in_cohort', 'chain_unavailable',
    'round_not_due', 'newer_canonical_work_pending', 'no_pending_seeds',
    'all_pending_seeds_leased', 'another_member_less_covered', 'provider_outage',
  ]),
})

// A platform that predates the cutoff comparison returns neither object; the
// empty comparison keeps the console reading "not measured" rather than "tied".
const emptyRetestCutoff = {
  agent_id: null,
  composite: null,
  gap: null,
  tie_band: null,
  within_tie_band: null,
}


// SN-486: why an expired bench v16+ agent is or is not being re-scored.
export const seasonRetestSchema = z.object({
  state: z.enum(['queued', 'not_queued']),
  reason: z.enum([
    'rotation', 'board', 'board_overflow', 'off_board', 'ath_clear',
    'retested', 'over_budget', 'board_cap', 'below_board_floor',
    'owner_has_better_agent', 'superseded_rerun', 'already_retested', 'unranked',
    'catchup_disabled', 'not_considered',
  ]),
  dueling_season_id: z.string().uuid().nullable().default(null),
  note: z.string(),
})
export const continualRetestDiagnosticSchema = z.object({
  generated_at: z.string(),
  agent_id: z.string().uuid(),
  agent_status: z.string(),
  active_bench_version: z.number().int().positive(),
  canonical_composite: z.number().min(0).max(1).nullable(),
  official_composite: z.number().min(0).nullable(),
  owner_representative_id: z.string().uuid().nullable(),
  family: z.array(z.object({
    agent_id: z.string().uuid(),
    canonical_composite: z.number().min(0).max(1),
    official_composite: z.number().min(0),
    representative: z.boolean(),
    effective_composite: z.number().min(0).nullable().default(null),
    canonical_sample_count: z.number().int().nonnegative().default(0),
    completed_wave_depth: z.number().int().nonnegative().default(0),
    first_seen: z.string().nullable().default(null),
  })),
  // int63 seeds must remain decimal strings across the JSON/JavaScript boundary.
  raw_confirmation_seeds: z.array(z.string().regex(/^(0|[1-9][0-9]*)$/)),
  folded_confirmation_seeds: z.array(z.string().regex(/^(0|[1-9][0-9]*)$/)),
  in_raw_wave: z.boolean(),
  in_emission_set: z.boolean(),
  in_retest_cohort: z.boolean(),
  is_same_owner_challenger: z.boolean(),
  cohort_position: z.number().int().positive().nullable(),
  cohort_size: z.number().int().nonnegative(),
  configured_cohort_size: z.number().int().positive(),
  eligibility_mode: z.enum(['fixed', 'statistical']),
  eligibility_z: z.number().nonnegative(),
  configured_max_size: z.number().int().positive(),
  ticket_status_counts: z.record(z.string(), z.number().int().nonnegative()),
  active_ticket_count: z.number().int().nonnegative(),
  seed_anchor_champion_id: z.string().uuid().nullable(),
  seed_anchor_block: z.number().int().nonnegative().nullable(),
  seed_anchor_pinned: z.boolean().nullable(),
  admission_reason: z.enum([
    'in_cohort', 'same_owner_challenger', 'owner_suppressed',
    'outside_cohort', 'expired_dueling_season', 'not_current_finalized_ledger',
  ]),
  ledger_eligible: z.boolean().default(false),
  // Bench v16+: the agent's score seasons against the live two-season window.
  // expired_dueling_season means the quorum aged out by design (no re-score).
  score_dueling_season_ids: z.array(z.string().uuid()).default([]),
  window_dueling_season_ids: z.array(z.string().uuid()).default([]),
  in_window_score_count: z.number().int().nonnegative().nullable().default(null),
  last_valid_composite: z.number().min(0).max(1).nullable().default(null),
  // SN-486, expired_dueling_season only: whether a free platform re-test on
  // the open season is queued (season catch-up or an ATH clear) and, if not,
  // the recorded reason -- the label miners see on the board and agent card.
  season_retest: seasonRetestSchema.nullish().default(null),
  in_current_pin: z.boolean().nullable().default(null),
  canonical_sample_count: z.number().int().nonnegative().default(0),
  completed_wave_depth: z.number().int().nonnegative().default(0),
  official_sample_count: z.number().int().nonnegative().default(0),
  raw_confirmation_depth: z.number().int().nonnegative().default(0),
  // The lane's seed budget: minimum before variance may stop it, the work cap
  // (and active fold window), and the variance-sized target it plans toward
  // now. 0/0/null against a platform that predates the fields.
  confirmation_seed_floor: z.number().int().nonnegative().default(0),
  confirmation_seed_cap: z.number().int().nonnegative().default(0),
  confirmation_seed_target: z.number().int().nonnegative().nullable().default(null),
  composite_stderr: z.number().nonnegative().nullable().default(null),
  aggregate_mode: z.enum(['disabled', 'fleet_ready', 'enabled']).default('fleet_ready'),
  wave_membership: z.enum(['strict', 'participants', 'per_agent']).default('participants'),
  owner_key: z.string().nullable().default(null),
  representative_canonical_composite: z.number().min(0).max(1).nullable().default(null),
  representative_official_composite: z.number().min(0).nullable().default(null),
  // Positive means this generation is BEHIND its owner's representative.
  representative_margin: z.number().nullable().default(null),
  representative_selection: z.enum([
    'self', 'official_composite', 'efficiency_tiebreak',
    'newest_generation', 'agent_id_tiebreak', 'superseded_rerun', 'none',
  ]).default('none'),
  cohort_cutoff: retestCutoffComparisonSchema.default(() => emptyRetestCutoff),
  emission_cutoff: retestCutoffComparisonSchema.default(() => emptyRetestCutoff),
  claim: retestClaimabilitySchema.nullable().default(null),
  latest_ticket_status: z.string().nullable().default(null),
  latest_ticket_validator_hotkey: z.string().nullable().default(null),
  latest_ticket_updated_at: z.string().nullable().default(null),
  latest_ticket_failure_reason: z.string().nullable().default(null),
  terminal_ticket_count: z.number().int().nonnegative().default(0),
  latest_confirmation_composite: z.number().min(0).max(1).nullable().default(null),
  latest_confirmation_recorded_at: z.string().nullable().default(null),
  // Newest confirmation samples paired with the inference grant that served
  // them. Counts only; a low sample whose grant failed many chat calls measured
  // the inference path, not the agent.
  retest_samples: z.array(z.object({
    validator_hotkey: z.string(),
    seed: z.string().regex(/^(0|[1-9][0-9]*)$/),
    composite: z.number().min(0).max(1),
    run_id: z.string(),
    accepted_at: z.string(),
    grant_id: z.string().uuid().nullable().default(null),
    chat_requests: z.number().int().nonnegative().default(0),
    failed_requests: z.number().int().nonnegative().default(0),
    failure_codes: z.array(z.object({
      terminal_error_code: z.string(),
      count: z.number().int().nonnegative(),
    })).default([]),
    void_generation: z.number().int().nonnegative().default(0),
    voided: z.boolean().default(false),
  })).default([]),
})

export const scoreLeaderboardInputSchema = z.object({
  benchVersion: z.number().int().positive().optional(),
  status: z.enum(['all', 'finalized', 'provisional']).default('all'),
  limit: z.number().int().min(1).max(100).default(25),
  offset: z.number().int().min(0).default(0),
})

// The platform intentionally publishes ONE combined benchmark-quality
// multiplier: individual integrity/behaviour gates stay scorer-owned, so the
// arithmetic is transparent without leaking answer-key material.
export const publicCompositeBreakdownSchema = z.object({
  formula: z.string(),
  tool_weight: z.number().min(0).max(1),
  memory_weight: z.number().min(0).max(1),
  base_accuracy: z.number().min(0).max(1),
  benchmark_quality_multiplier: z.number().min(0).max(1),
  pre_token_composite: z.number().min(0).max(1),
  token_efficiency_multiplier: z.number().min(0).max(1).nullable().optional(),
  token_penalty: z.number().min(0).max(1).nullable().optional(),
  maximum_token_penalty: z.number().min(0).max(1).nullable().optional(),
  final_composite: z.number().min(0).max(1),
})

export const publicLeaderboardEntrySchema = z.object({
  // Rank is only meaningful for eligible entries; provisional rows trail the
  // finalized board by construction.
  //
  // Null is a real, routine value rather than a degenerate one: Bench v9
  // base-only and provisional rows carry `rank: null` in confirmation enforce
  // mode, because only full-confirmed rows rank. A required `z.number()` here
  // fails the WHOLE `entries` array, so a single unranked provisional row made
  // the entire leaderboard unreadable through Backroom rather than costing that
  // one row its rank. Nullish (not merely nullable) because the Platform field
  // carries a default and is therefore optional in the OpenAPI schema.
  rank: z.number().int().positive().nullish().default(null),
  finalized: z.boolean(),
  score_count: z.number().int().nonnegative(),
  score_quorum: z.number().int().positive(),
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  agent_version: z.number().int().positive().nullable().optional(),
  miner_hotkey: z.string(),
  miner_uid: z.number().int().nonnegative().nullable().optional(),
  registered: z.boolean().nullable().optional(),
  emission_eligible: z.boolean().nullable().optional(),
  composite: z.number().min(0).max(1),
  raw_composite: z.number().min(0).max(1).nullable().optional(),
  composite_stderr: z.number().nonnegative().nullable().optional(),
  settled_composite: z.number().min(0).max(1).nullable().optional(),
  rollout_composite: z.number().min(0).max(1).nullable().optional(),
  rollout_score_count: z.number().int().nonnegative().nullable().optional(),
  tool_mean: z.number().min(0).max(1),
  memory_mean: z.number().min(0).max(1),
  first_seen: z.string(),
  median_ms: z.number().int().nonnegative().nullable().optional(),
  n: z.number().int().nonnegative().nullable().optional(),
  eligible: z.boolean(),
  bench_version: z.number().int().nullable().optional(),
  dataset_sha256: z.string().nullable().optional(),
  composite_breakdown: publicCompositeBreakdownSchema.nullable().optional(),
  history: z.array(z.number()).nullable().optional(),
})

export const publicDethroneDecisionSchema = z.object({
  challenger_lead: z.number(),
  required_lead: z.number().nonnegative(),
  margin_lead: z.number().nonnegative(),
  statistical_lead: z.number().nonnegative().nullable().optional(),
  method: z.enum(['flat', 'unpaired', 'paired', 'duel']),
  dethrones: z.boolean(),
  paired_standard_error: z.number().nonnegative().nullable().optional(),
  shared_seed_count: z.number().int().nonnegative().nullable().optional(),
  seed_differences: z.array(z.number()).nullable().optional(),
})

export const publicEmissionRecipientSchema = z.object({
  // A score-ceiling pool crowns its tied cohort as joint champions.
  role: z.enum(['champion', 'joint_champion', 'tail']),
  agent_id: z.string().uuid(),
  miner_hotkey: z.string(),
  raw_rank: z.number().int().positive(),
  share_of_miner_pool: z.number().positive().max(1),
  // False only for a provisional incumbent whose share validators burn;
  // Platform omits it when true.
  paid: z.boolean().default(true),
  // Clean-board partial burn (#2911). Platform omits each at its default:
  // attested when not evaluated, unpaid_fraction at 0, paid_fraction at 1.
  // paid_fraction is what validators actually pay (1 - unpaid_fraction only
  // under clean_board_mode "enforce"); a shadow fraction is never applied.
  attested: z.boolean().nullish(),
  unpaid_fraction: z.number().min(0).max(1).nullish(),
  paid_fraction: z.number().min(0).max(1).nullish(),
  // Confirmation-seed depth: distinct champion-anchored CRN seeds this top-5
  // agent has been re-scored on by the continual rescore lane.
  shared_seed_confirmations: z.number().int().nonnegative().default(0),
})

// Protocol-34 crown standings. Nullish/defaulted so an older Platform without
// them still parses; the King and challengers are the operator's crown read.
export const publicCrownRulesSchema = z.object({
  active: z.boolean(),
  required_protocol: z.number().int().positive(),
  min_dethrone_confirmations: z.number().int().min(2),
  champion_standing_rank: z.number().int().positive(),
})

export const publicCrownKingSchema = z.object({
  agent_id: z.string().uuid(),
  miner_hotkey: z.string(),
  official_rank: z.number().int().positive(),
  official_score: z.number(),
  shared_seed_confirmations: z.number().int().nonnegative().default(0),
})

export const publicCrownChallengerSchema = z.object({
  agent_id: z.string().uuid(),
  miner_hotkey: z.string(),
  official_rank: z.number().int().positive(),
  official_score: z.number(),
  shared_seed_confirmations: z.number().int().nonnegative(),
  required_confirmations: z.number().int().min(2),
  within_standing: z.boolean(),
  paired_lead: z.number().nullable().optional(),
  required_lead: z.number().nonnegative().nullable().optional(),
  lead_needed: z.number().nonnegative().nullable().optional(),
  status: z.enum(['outside_standing', 'needs_confirmations', 'dueling', 'would_dethrone']),
})

export const publicKothEmissionsSchema = z.object({
  margin: z.number().min(0).max(1),
  dethrone_z: z.number().nonnegative(),
  band_decay_min_bench_version: z.number().int().positive(),
  band_decay_start_composite: z.number().min(0).max(1),
  band_decay_rate: z.number().positive(),
  // Protocol 24. Without these a replay of the fold from this payload
  // reconstructs the uncapped band and reports a dethrone requirement the
  // validators are not actually enforcing.
  ceiling_headroom_share: z.number().positive().max(1).optional(),
  ceiling_band_clamp_active: z.boolean().optional(),
  ceiling_band_clamp_required_protocol: z.number().int().positive().optional(),
  champion_share: z.number().positive().max(1),
  rank_shares: z.array(z.number().positive().max(1)),
  tail_size: z.number().int().nonnegative(),
  // `score_ceiling_pool` splits the crown's share equally across a cohort
  // no submission can separate within the score domain.
  allocation_mode: z.enum(['ranked', 'score_ceiling_pool']).default('ranked'),
  score_ceiling_pool_size: z.number().int().nonnegative().default(0),
  champion_agent_id: z.string().uuid(),
  champion_miner_hotkey: z.string(),
  raw_leader_agent_id: z.string().uuid(),
  raw_leader_miner_hotkey: z.string(),
  raw_leader_decision: publicDethroneDecisionSchema.nullable().optional(),
  recipients: z.array(publicEmissionRecipientSchema),
  // Clean-board partial burn (#2911): enforce when validators apply it,
  // shadow when it is only published. Absent on an older Platform.
  clean_board_mode: z.enum(['enforce', 'shadow']).nullish(),
  clean_board_required_protocol: z.number().int().positive().nullish(),
  unattested_burn_share: z.number().min(0).max(1).nullish(),
  crown_rules: publicCrownRulesSchema.nullish().default(null),
  king: publicCrownKingSchema.nullish().default(null),
  challengers: z.array(publicCrownChallengerSchema).default([]),
})

export const publicLeaderboardSchema = z.object({
  generated_at: z.string(),
  count: z.number().int().nonnegative(),
  current_bench_version: z.number().int().positive(),
  // #2098's names for the two versions a rollout splits: what the board is
  // scored on, and the ledger pin that pays. Nullish because Platform and
  // Backroom ship together but do not deploy atomically, and an older
  // Platform must not fail an operator board read.
  scoring_bench_version: z.number().int().positive().nullish().default(null),
  emission_bench_version: z.number().int().positive().nullish().default(null),
  active_bench_version: z.number().int().positive(),
  desired_bench_version: z.number().int().positive(),
  available_bench_versions: z.array(z.number().int().positive()),
  selection_mode: z.enum(['authoritative', 'historical']),
  entries: z.array(publicLeaderboardEntrySchema),
  emissions: publicKothEmissionsSchema.nullable().optional(),
})

/**
 * What emission authority is still waiting for, from `/public/bench/rollout`.
 * Relayed rather than re-worded, so an operator's answer to "why is the new
 * version not paying" is Platform's own gate sentence. Every progress field is
 * nullish so a Platform that predates them still yields a readable object.
 */
export const leaderboardRolloutPromotionSchema = z.object({
  active_version: z.number().int().positive(),
  desired_version: z.number().int().positive(),
  status: z.string(),
  promotion_pending: z.boolean().nullish().default(null),
  promotion_requirement: z.string().nullish().default(null),
  priority_cohort_size: z.number().int().nonnegative().nullish().default(null),
  priority_cohort_ready_count: z.number().int().nonnegative().nullish().default(null),
  ranked_quorum_agents: z.number().int().nonnegative().nullish().default(null),
  min_ranked_quorum_agents: z.number().int().nonnegative().nullish().default(null),
})

export const scoreLeaderboardPageSchema = z.object({
  generated_at: z.string(),
  current_bench_version: z.number().int().positive(),
  scoring_bench_version: z.number().int().positive().nullish().default(null),
  emission_bench_version: z.number().int().positive().nullish().default(null),
  active_bench_version: z.number().int().positive(),
  desired_bench_version: z.number().int().positive(),
  // Null on a historical board, or when the rollout status was unreadable.
  rollout_promotion: leaderboardRolloutPromotionSchema.nullable().default(null),
  available_bench_versions: z.array(z.number().int().positive()),
  selection_mode: z.enum(['authoritative', 'historical']),
  status: z.enum(['all', 'finalized', 'provisional']),
  count: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
  entries: z.array(publicLeaderboardEntrySchema),
  emissions: publicKothEmissionsSchema.nullable(),
})

/**
 * A DittoBench dataset seed, as an exact decimal string.
 *
 * Seeds are 64-bit identifiers, not arithmetic operands: nothing in Backroom
 * adds, averages, or compares them for magnitude, it only groups, dedupes, and
 * displays them. Real production seeds (for example `989366151180340909`)
 * exceed `Number.MAX_SAFE_INTEGER`, so a JavaScript number cannot hold one
 * exactly and `z.number().int()` rejected every real response outright.
 *
 * A string is the only representation that round-trips byte-exactly through
 * `JSON.stringify` into an MCP tool result and on into a published
 * reproduction command. `bigint` would satisfy the precision requirement but
 * throws on `JSON.stringify` without a custom replacer.
 *
 * This also matches the platform's own precedent: the pipeline endpoint already
 * declares `PublicProvisionalScore.seed` as `str` with pattern `^\d+$` and
 * the comment "Encoded as a string to avoid JavaScript integer rounding".
 * Reusable confirmation seeds are intentionally absent from public responses.
 * The score endpoints Backroom reads simply never got the same treatment.
 *
 * Platform seeds are non-negative (`derive_seed` masks to 63 bits), but the
 * column is a signed `BigInteger`, so a leading `-` is accepted rather than
 * hard-failing an operator read on a hypothetical legacy row.
 *
 * The number branch accepts small seeds (legacy rows, fixtures) and keeps
 * `.int()`, which in Zod 4 rejects anything outside the safe range. That is
 * intentional: `parseJsonPreservingLargeIntegers` delivers every 64-bit seed as
 * a string, so an out-of-range *number* reaching here means the value was
 * already rounded by a plain `JSON.parse` upstream. Failing loudly beats
 * emitting a corrupted seed. `Number()` is never applied to a seed anywhere.
 */
export const seedSchema = z
  .union([
    z.string().regex(/^-?(0|[1-9][0-9]*)$/, 'A seed must be an exact decimal integer'),
    z.number().int(),
  ])
  .transform((seed) => (typeof seed === 'string' ? seed : String(seed)))

// Bench v13+ run-level gate verdict (#1852). Aggregates only -- the per-case
// notes are owner-only on Platform (`/me/agents/{id}/gate-notes`). Mirrors the
// generated `PublicGateEvidence`; the posture enum is restated here so a new
// posture value fails the parse loudly instead of being read as "unknown".
// `observe` is the twin post-pass's name for shadow.
export const gatePostureSchema = z.enum(['off', 'shadow', 'observe', 'enforce'])

const gateCountSchema = z.number().int().nonnegative().default(0)
const gateUnitSchema = z.number().min(0).max(1)
const gateBpsSchema = z.number().int().min(0).max(10_000)

// Sanitised mirrors of the four scorer run summaries (`details.catalog_gate`,
// `details.claim_provenance`, `details.twin_post_pass`,
// `details.inference_cost`): counts and rates, never per-case content.
export const catalogGateSummarySchema = z.object({
  posture: gatePostureSchema.nullish().default(null),
  tool_cases: gateCountSchema,
  attributed_cases: gateCountSchema,
  incomplete_capture_cases: gateCountSchema,
  lower_bound_cases: gateCountSchema,
  no_completion_cases: gateCountSchema,
  catalog_absent_cases: gateCountSchema,
  catalog_suppression_rate: gateUnitSchema.nullish().default(null),
  safe_harbor_cases: gateCountSchema,
  restraint_without_offer: gateCountSchema,
  expected_tool_not_offered: gateCountSchema,
  swallowed_model_call: gateCountSchema,
  zeroed_cases: gateCountSchema,
  claim_uncorroborated_cases: gateCountSchema,
  attribution_coverage_bps: gateBpsSchema.nullish().default(null),
})

export const claimProvenanceSummarySchema = z.object({
  posture: gatePostureSchema.nullish().default(null),
  memory_cases: gateCountSchema,
  attributed_cases: gateCountSchema,
  applicable_cases: gateCountSchema,
  settled_cases: gateCountSchema,
  not_model_emitted_cases: gateCountSchema,
  answer_in_prompt_cases: gateCountSchema,
  no_model_completion_cases: gateCountSchema,
  unsettled_cases: gateCountSchema,
  zeroed_cases: gateCountSchema,
  attribution_coverage_bps: gateBpsSchema.nullish().default(null),
})

export const twinPostPassSummarySchema = z.object({
  posture: gatePostureSchema.nullish().default(null),
  rule_requested: z.string().nullish().default(null),
  rule: z.string().nullish().default(null),
  honest_concordant_error_rate: gateUnitSchema.nullish().default(null),
  auto_fallback: z.boolean().default(false),
  twin_groups: gateCountSchema,
  twin_groups_concordant: gateCountSchema,
  counterfactual_pairs: gateCountSchema,
  counterfactual_insensitive: gateCountSchema,
  cases_affected: gateCountSchema,
  cases_affected_share: gateUnitSchema.nullish().default(null),
  applied: z.boolean().default(false),
})

export const inferenceCostSummarySchema = z.object({
  posture: gatePostureSchema.nullish().default(null),
  applied: z.boolean().default(false),
  floor_bps: gateBpsSchema.nullish().default(null),
  cases: gateCountSchema,
  attributed_cases: gateCountSchema,
  cases_below_full_factor: gateCountSchema,
  mean_factor_bps: gateBpsSchema.nullish().default(null),
})

// Bench v16+ priced inference cost (`details.priced_cost`): whole-run tokens
// priced at the contract's locked public rates, the 350-case-normalised cost,
// and the factor the composite carries (inside `details.dueling.datagen_gate`).
// `rule_consistent` is Platform's own recomputation of the factor.
export const pricedCostSummarySchema = z.object({
  contract_id: z.string().nullish().default(null),
  posture: gatePostureSchema.nullish().default(null),
  applied: z.boolean().default(false),
  result: z.enum(['priced', 'insufficient_evidence']).nullish().default(null),
  window: z.string().nullish().default(null),
  source: z.string().nullish().default(null),
  cases: gateCountSchema,
  prompt_tokens: gateCountSchema,
  completion_tokens: gateCountSchema,
  embedding_tokens: gateCountSchema,
  decision_calls: gateCountSchema,
  decision_input_tokens: gateCountSchema,
  decision_output_tokens: gateCountSchema,
  prompt_cost_nano_usd: gateCountSchema,
  completion_cost_nano_usd: gateCountSchema,
  embedding_cost_nano_usd: gateCountSchema,
  decision_cost_nano_usd: gateCountSchema,
  cost_nano_usd: gateCountSchema,
  normalization_cases: gateCountSchema,
  normalized_cost_nano_usd: gateCountSchema,
  reference_nano_usd: gateCountSchema,
  ratio_bps: z.number().int().min(0).max(100_000).default(0),
  floor_bps: gateBpsSchema.nullish().default(null),
  factor_bps: gateBpsSchema.nullish().default(null),
  applied_factor_bps: gateBpsSchema.nullish().default(null),
  cost_usd: z.number().nonnegative().nullish().default(null),
  normalized_cost_usd: z.number().nonnegative().nullish().default(null),
  rule_consistent: z.boolean().nullish().default(null),
})

export const publicGateEvidenceSchema = z.object({
  bench_version: z.number().int().positive(),
  // The most severe posture any gate ran under: `enforce` means a gate moved
  // scores; `shadow` means every gate only recorded what it would have done.
  posture: gatePostureSchema.nullish().default(null),
  catalog_gate: catalogGateSummarySchema.nullish().default(null),
  claim_provenance: claimProvenanceSummarySchema.nullish().default(null),
  twin_post_pass: twinPostPassSummarySchema.nullish().default(null),
  inference_cost: inferenceCostSummarySchema.nullish().default(null),
  priced_cost: pricedCostSummarySchema.nullish().default(null),
  catalog_suppression_rate: gateUnitSchema.nullish().default(null),
  // Cases a gate would zero at enforce (or did), plus cases the shadow cost
  // factor would discount, and that count over the cases the run scored.
  flagged_case_count: gateCountSchema,
  flagged_case_share: gateUnitSchema.nullish().default(null),
  gate_counts: z.record(z.string(), z.number().int().nonnegative()).default({}),
})

// One run's transform-audit outcome counts; the discordant direction is what
// the transform-audit gate factor charges.
export const publicAuditPairCountsSchema = z.object({
  both_correct: z.number().int().nonnegative(),
  base_only: z.number().int().nonnegative(),
  transform_only: z.number().int().nonnegative(),
  both_wrong: z.number().int().nonnegative(),
})

// Bench v16+ dueling arithmetic Platform projects from the stored
// `scores.dueling` aggregates and `priced_cost` gate evidence. Columns extend
// the canary read's disclosure (no owner key, no generator submission id) with
// the derived mean, grading version, public-default and self-mask flags.
const gateBps = z.number().int().min(0).max(10_000)
export const publicDuelingBreakdownSchema = z.object({
  formula: z.string(),
  season_id: z.string(),
  season_index: z.number().int().nonnegative(),
  datagen_raw: z.number().min(0).max(1),
  datagen_gate: z.number().min(0).max(1),
  column_weight: z.number().min(0).max(1),
  // Bench v19+: min(1, datagen_raw / 0.8), a factor on the whole composite.
  datagen_qualifier: z.number().min(0).max(1).nullish().default(null),
  counted_columns: z.number().int().nonnegative(),
  datagen_share: z.number().min(0).max(1),
  generator_sum: z.number().min(0).max(1),
  pre_gate_composite: z.number().min(0).max(1),
  composite: z.number().min(0).max(1),
  composite_stderr: z.number().nonnegative().nullish().default(null),
  priced_cost_applied_factor_bps: gateBps.nullish().default(null),
  priced_cost_factor_bps: gateBps.nullish().default(null),
  priced_cost_factor: z.number().min(0).max(1).nullish().default(null),
  priced_cost_posture: z.string().nullish().default(null),
  priced_cost_result: z.string().nullish().default(null),
  priced_cost_window: z.string().max(32).nullish().default(null),
  // SN-500: present only once a P95 memory factor changed the score.
  memory_factor_applied_factor_bps: gateBps.nullish().default(null),
  memory_factor: z.number().min(0).max(1).nullish().default(null),
  memory_factor_p95_bytes: z.number().int().nonnegative().nullish().default(null),
  other_gate_factor: z.number().min(0).max(1).nullish().default(null),
  columns: z.array(duelingColumnAggregateSchema.extend({
    grading_bench_version: z.number().int().positive().nullish().default(null),
    mean: z.number().min(0).max(1),
    public_default: z.boolean(),
    self_masked: z.boolean(),
    contribution: z.number().min(0).max(1),
  })).max(16),
})

export const publicValidatorScoreSchema = z.object({
  validator_hotkey: z.string(),
  composite: z.number().min(0).max(1),
  tool_mean: z.number().min(0).max(1),
  memory_mean: z.number().min(0).max(1),
  raw_composite: z.number().min(0).max(1).nullable().optional(),
  composite_breakdown: publicCompositeBreakdownSchema.nullable().optional(),
  median_ms: z.number().int().nonnegative(),
  n: z.number().int().nonnegative(),
  // Null identifies a legacy score recorded before benchmark versioning.
  bench_version: z.number().int().positive().nullable(),
  seed: seedSchema,
  run_id: z.string(),
  ticket_deadline: z.string().nullable().optional(),
  generated_at: z.string(),
  transform_robustness: z.number().min(0).max(1).nullable().optional(),
  audit_case_count: z.number().int().nonnegative().nullable().optional(),
  // Per-run composite gate factors the scorer recorded (issue #533), so a
  // disputed multiplier decomposes from the record. Null when not recorded.
  audit_pairs: publicAuditPairCountsSchema.nullable().optional(),
  tool_efficiency: z.number().min(0).max(1).nullable().optional(),
  metamorphic_consistency: z.number().min(0).max(1).nullable().optional(),
  memory_over_call: z.number().min(0).max(1).nullable().optional(),
  conversational_sanity: z.number().min(0).max(1).nullable().optional(),
  transcript_sha256: z.string().nullable().optional(),
  // The validator's sr25519 signature over the score payload, verbatim, so a
  // row is self-verifying against the published validator key. Null for rows
  // written before the ledger migration.
  signature: z.string().nullable().optional(),
  // Null below bench v13 and for a scorer that emitted no gate telemetry.
  gate_evidence: publicGateEvidenceSchema.nullable().optional(),
  // Omitted below bench v16; a malformed block drops only itself.
  dueling_breakdown: publicDuelingBreakdownSchema.optional().catch(undefined),
})

export const publicAgentScoresSchema = z.object({
  agent_id: z.string().uuid(),
  miner_hotkey: z.string(),
  status: z.string(),
  quorum: z.number().int().positive(),
  // The benchmark version Platform scoped `score_count` and
  // `median_composite` to. Absent on a Platform that predates SN-348, whose
  // median and count pooled every version's rows; Backroom never trusts that
  // pooled aggregate and recomputes per version instead.
  bench_version: z.number().int().positive().nullable().optional(),
  score_count: z.number().int().nonnegative(),
  total_score_count: z.number().int().nonnegative().optional(),
  median_composite: z.number().min(0).max(1).nullable(),
  dataset_seed: seedSchema.nullable(),
  dataset_sha256: z.string().nullable(),
  dataset_run_size: z.string().nullable(),
  // A Bittensor block height, not a seed: it stays a number because it is
  // ordered and compared, and chain heights are nowhere near 2^53.
  dataset_seed_block: z.number().int().nullable().optional(),
  dataset_seed_block_hash: z.string().nullable().optional(),
  scores: z.array(publicValidatorScoreSchema),
  generated_at: z.string(),
})

/**
 * One accepted score toward a submission's quorum, before OR after it settles.
 *
 * The platform publishes an accepted score twice, on two surfaces with two
 * disclosure levels. `/agent/{id}/scores` serves the settled k=3 record in
 * full. `/agent/{id}/pipeline` serves the same scores while the submission is
 * still below quorum, but deliberately withholds validator identity, run ids,
 * signatures and the per-axis means: "Validator identity, signatures, ticket
 * leases, answer keys, and scorer internals remain outside the public
 * in-progress surface" (`PublicProvisionalScore`).
 *
 * So the fields below widen to null relative to
 * {@link publicValidatorScoreSchema}, which still parses the settled endpoint
 * strictly. A null here means the platform has not published that field YET —
 * never that no validator produced the score. Backroom must not close the gap
 * by pairing a provisional composite with a scored ticket's hotkey: that would
 * be an inferred attribution the ledger never made.
 */
export const agentScoreRowSchema = publicValidatorScoreSchema.extend({
  validator_hotkey: z.string().nullable(),
  run_id: z.string().nullable(),
  tool_mean: z.number().min(0).max(1).nullable(),
  memory_mean: z.number().min(0).max(1).nullable(),
  median_ms: z.number().int().nonnegative().nullable(),
  n: z.number().int().nonnegative().nullable(),
})

// Where a per-benchmark median came from. `platform_ledger` is the median
// Platform itself published for exactly that bench version. Anything else is
// `per_benchmark_statistic`: the median of that version's accepted rows,
// computed here. It follows the rule Platform finalizes with, but it is not a
// value the ledger asserted, and an older Platform's pooled median is never
// reused. Null when the version holds fewer accepted rows than quorum.
export const agentScoreMedianAuthoritySchema = z.enum([
  'platform_ledger',
  'per_benchmark_statistic',
])

// Every accepted row for one bench version other than the selected one, kept
// whole: exact seed strings, signatures, gate evidence, transcript hashes.
export const agentScoreVersionGroupSchema = z.object({
  // Null groups legacy scores recorded before benchmark versioning.
  bench_version: z.number().int().positive().nullable(),
  score_count: z.number().int().nonnegative(),
  quorum_reached: z.boolean(),
  median_composite: z.number().min(0).max(1).nullable(),
  median_composite_authority: agentScoreMedianAuthoritySchema.nullable(),
  scores: z.array(agentScoreRowSchema),
})

export const agentScoresDetailSchema = publicAgentScoresSchema
  .omit({ bench_version: true, total_score_count: true })
  .extend({
    // False while the submission is below quorum (or held for copy review): the
    // scores below are accepted and real, but `median_composite` is not yet the
    // canonical number and the submission holds no finalized rank. Same word,
    // same meaning as `finalized` on a leaderboard entry.
    finalized: z.boolean(),
    // The one bench version `score_count`, `median_composite` and `scores`
    // describe, and why: `requested` (the benchVersion input) or `active` (the
    // board's active bench version, the default).
    selected_bench_version: z.number().int().positive(),
    selected_bench_version_source: z.enum(['requested', 'active']),
    // Accepted rows across every bench version; score_count is the selected
    // version's alone.
    total_score_count: z.number().int().nonnegative(),
    selected_quorum_reached: z.boolean(),
    median_composite_authority: agentScoreMedianAuthoritySchema.nullable(),
    // Selected-version rows only. Every other version's rows are in
    // other_bench_versions, never pooled into this median.
    scores: z.array(agentScoreRowSchema),
    other_bench_versions: z.array(agentScoreVersionGroupSchema),
    // Null on the pre-quorum surface, which is keyed by agent id and publishes
    // no miner hotkey; the leaderboard row below carries it when the submission
    // holds one.
    miner_hotkey: z.string().nullable(),
    active_bench_version: z.number().int().positive(),
    desired_bench_version: z.number().int().positive(),
    // Null when this exact submission is not the miner's current leaderboard
    // row (for example a superseded earlier upload): the k=3 record above is
    // still authoritative for the submission itself.
    leaderboard: publicLeaderboardEntrySchema.nullable(),
  })

/**
 * The pre-quorum view of one submission (`/api/v1/public/agent/{id}/pipeline`).
 *
 * Only the scoring fields are declared; the screening history, dispute and
 * validator-lease detail on the same payload belong to other tools
 * (`list_stuck_submissions`, `agent_scoring_readiness`) and zod strips them.
 */
export const publicProvisionalScoreSchema = z.object({
  composite: z.number().min(0).max(1),
  raw_composite: z.number().min(0).max(1).nullable().optional(),
  composite_breakdown: publicCompositeBreakdownSchema.nullable().optional(),
  // Already an exact decimal string on this endpoint; seedSchema keeps the one
  // representation every score tool emits.
  seed: seedSchema,
  bench_version: z.number().int().positive().nullable().optional(),
  accepted_at: z.string(),
  transcript_sha256: z.string().nullable().optional(),
  // Bench v16+ only (omitted below), as on settled rows.
  dueling_breakdown: publicDuelingBreakdownSchema.optional().catch(undefined),
})

export const publicSubmissionPipelineSchema = z.object({
  agent_id: z.string().uuid(),
  status: z.string(),
  quorum: z.number().int().positive(),
  // Scoped to `score_bench_version`, not the active version: the platform
  // never mixes eras in this count and neither does the record built from it.
  score_count: z.number().int().nonnegative(),
  score_bench_version: z.number().int().positive(),
  // Null until quorum: "the canonical aggregate remains null until the
  // independent-score quorum is reached".
  final_composite: z.number().min(0).max(1).nullable().optional(),
  provisional_scores: z.array(publicProvisionalScoreSchema).default([]),
  generated_at: z.string(),
})

export const agentScoreHistoryVersionSchema = z.object({
  // Null groups legacy scores recorded before benchmark versioning.
  bench_version: z.number().int().positive().nullable(),
  score_count: z.number().int().positive(),
  median_composite: z.number().min(0).max(1),
  min_composite: z.number().min(0).max(1),
  max_composite: z.number().min(0).max(1),
  median_tool_mean: z.number().min(0).max(1),
  median_memory_mean: z.number().min(0).max(1),
  first_scored_at: z.string(),
  last_scored_at: z.string(),
  validators: z.array(z.string()),
  seeds: z.array(seedSchema),
  // Median-composite change against the previous listed version; null for
  // the first version group.
  composite_delta_vs_previous: z.number().nullable(),
  // Bench v13+ gate verdict, folded over the rows that carry one: the posture
  // when every such row agrees (null when mixed or absent) and the median
  // share of cases the gates would zero. Null for versions below v13.
  gate_posture: gatePostureSchema.nullable().default(null),
  median_flagged_case_share: z.number().min(0).max(1).nullable().default(null),
  // Bench v16+: median 350-case-normalised priced inference cost (USD) and
  // median applied priced-cost factor (bps) over the rows that priced a run.
  median_priced_cost_usd: z.number().nonnegative().nullable().default(null),
  median_priced_cost_factor_bps: z.number().min(0).max(10_000).nullable().default(null),
})

export const agentScoreHistorySchema = z.object({
  agent_id: z.string().uuid(),
  miner_hotkey: z.string(),
  status: z.string(),
  quorum: z.number().int().positive(),
  total_score_count: z.number().int().nonnegative(),
  versions: z.array(agentScoreHistoryVersionSchema),
  generated_at: z.string(),
})

// --- Owner footprint -------------------------------------------------------
//
// "Who else does this operator control?" answered from the platform's
// evaluation_payments ledger. Coldkey linkage is a payment record, never an
// ownership determination: see the tool description and linkage_caveat.

export const ownerFootprintLookupInputSchema = z.object({
  key: z.string().trim().min(3).max(96),
  // One round is hotkey -> its payment coldkeys -> every other hotkey those
  // coldkeys paid for. Deeper rounds chain through shared coldkeys and
  // over-link quickly, so the default stays at the strongest evidence.
  depth: z.number().int().min(1).max(3).default(1),
  agentsPerHotkey: z.number().int().min(0).max(50).default(10),
})

export const ownerFootprintAgentSchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  agent_version: z.number().int().nullish().default(null),
  agent_status: z.string(),
  artifact_sha256: z.string(),
  submitted_at: z.string(),
  miner_coldkey: z.string().nullish().default(null),
})

export const ownerFootprintHotkeySchema = z.object({
  miner_hotkey: z.string(),
  miner_coldkeys: z.array(z.string()).default([]),
  // Payment-record edges from the key that was asked about: 0 is that key,
  // 1 shares a coldkey with it, higher hops are progressively weaker.
  link_hop: z.number().int().nonnegative(),
  submission_count: z.number().int().nonnegative(),
  // The gap against submission_count is the part of this hotkey's history no
  // coldkey can speak to (no payment row).
  paid_submission_count: z.number().int().nonnegative(),
  latest_submitted_at: z.string().nullish().default(null),
  agents: z.array(ownerFootprintAgentSchema).default([]),
  agents_truncated: z.boolean().default(false),
})

export const ownerFootprintSchema = z.object({
  identifier: z.string(),
  identifier_kind: z.enum(['miner_hotkey', 'miner_coldkey', 'both', 'unknown']),
  depth: z.number().int().positive(),
  miner_coldkeys: z.array(z.string()).default([]),
  hotkeys: z.array(ownerFootprintHotkeySchema).default([]),
  hotkey_count: z.number().int().nonnegative(),
  submission_count: z.number().int().nonnegative(),
  // False when the walk stopped at a ceiling with more linkage still
  // reachable, so a truncated set is never read as the whole footprint.
  expansion_complete: z.boolean(),
  ownership_basis: z.literal('evaluation_payment_records'),
  linkage_caveat: z.string(),
})

/** One linked hotkey, joined with its current public leaderboard standing. */
export const ownerFootprintHotkeyStandingSchema =
  ownerFootprintHotkeySchema.extend({
    // Null when the hotkey holds no row on the current authoritative board:
    // never scored, superseded, or held. Absence is not ineligibility.
    leaderboard: publicLeaderboardEntrySchema.nullable(),
  })

export const ownerFootprintDetailSchema = ownerFootprintSchema.extend({
  hotkeys: z.array(ownerFootprintHotkeyStandingSchema),
  // Board context for the standings joined above, so a reviewer knows which
  // benchmark era the ranks belong to.
  active_bench_version: z.number().int().positive(),
  desired_bench_version: z.number().int().positive(),
  leaderboard_generated_at: z.string(),
  // Count of linked hotkeys carrying a leaderboard row at all.
  ranked_hotkey_count: z.number().int().nonnegative(),
})

export type PublicLeaderboardEntry = z.infer<typeof publicLeaderboardEntrySchema>
export type ScoreLeaderboardPage = z.infer<typeof scoreLeaderboardPageSchema>
export type AgentScoresDetail = z.infer<typeof agentScoresDetailSchema>
export type PublicSubmissionPipeline = z.infer<typeof publicSubmissionPipelineSchema>
export type AgentScoreHistory = z.infer<typeof agentScoreHistorySchema>
export type OwnerFootprintDetail = z.infer<typeof ownerFootprintDetailSchema>

// --- Inference trace archive (private Hippius bucket ditto-subnet-traces) ---

export const traceObjectSchema = z.object({
  key: z.string(),
  size: z.number().int().nonnegative(),
  last_modified: z.string(),
  etag: z.string(),
})

export const traceObjectListSchema = z.object({
  bucket: z.string(),
  prefix: z.string(),
  objects: z.array(traceObjectSchema),
  continuation_token: z.string().nullable(),
})

export const listInferenceTracesInputSchema = z.object({
  scope: z.enum(['traces', 'ledger']).default('traces'),
  lane: z.enum(['inference', 'confirmation', 'screening']).optional(),
  kind: z.enum(['chat', 'embedding', 'decision', 'seed_chat', 'kaniko', 'smoke', 'review']).optional(),
  dt: z
    .string()
    .regex(/^\d{4}-\d{2}-\d{2}$/, 'dt is a UTC day like 2026-08-24')
    .optional(),
  hour: z
    .string()
    .regex(/^\d{2}$/, 'hour is a two-digit UTC hour like 17')
    .optional(),
  prefix: z.string().max(512).optional(),
  maxKeys: z.number().int().min(1).max(1000).default(200),
  continuationToken: z.string().max(2048).optional(),
})

export const traceDownloadUrlInputSchema = z.object({
  key: z.string().min(1).max(1024),
  expiresInSeconds: z.number().int().min(60).max(3600).default(300),
})

export const traceDownloadUrlSchema = z.object({
  bucket: z.string(),
  key: z.string(),
  url: z.string(),
  expires_in: z.number().int().positive(),
})

export const peekInferenceTraceInputSchema = z.object({
  key: z.string().min(1).max(1024),
  maxRecords: z.number().int().min(1).max(50).default(5),
  offsetRecords: z.number().int().min(0).max(100_000).default(0),
  includeBodies: z.boolean().default(false),
})

export const traceRecordSummarySchema = z.object({
  index: z.number().int().nonnegative(),
  recorded_at: z.string().nullish(),
  event: z.string().nullish(),
  lane: z.string().nullish(),
  kind: z.string().nullish(),
  run_id: z.string().nullish(),
  case_id: z.string().nullish(),
  grant_id: z.string().nullish(),
  nonce: z.string().nullish(),
  agent_id: z.string().nullish(),
  validator_hotkey: z.string().nullish(),
  bench_version: z.number().int().nullish(),
  status: z.string().nullish(),
  prompt_tokens: z.number().int().nullish(),
  completion_tokens: z.number().int().nullish(),
  // Ledger cost (#3271): what the call booked against the run's cost ceiling
  // and the grant's settled total after it. Absent on older records.
  ledger_cost_microusd: z.number().int().nonnegative().nullish(),
  ledger_cost_after: z.number().int().nonnegative().nullish(),
  provider: z.string().nullish(),
  latency_ms: z.number().int().nullish(),
  body_bytes: z.number().int().nullish(),
  record: z.record(z.string(), z.unknown()).nullish(),
  record_omitted: z.literal('too_large').nullish(),
})

export const tracePeekResponseSchema = z.object({
  bucket: z.string(),
  key: z.string(),
  records: z.array(traceRecordSummarySchema),
  records_scanned: z.number().int().nonnegative(),
  scan_complete: z.boolean(),
})

// Screening-policy activation (read-only; scheduling retired with source
// review on 2026-11-07).
//
// The platform keeps the live policy in force. Revisions are append-only and
// stay readable as audit. `state` is computed by the platform at read time
// ("due" once now >= activate_at), so it is never stored and never defaulted
// here.
export const RESTORE_SCORED_SCREENING_SNAPSHOT_CONFIRMATION =
  'RESTORE SCORED SCREENING SNAPSHOT'
export const MAX_SCREENER_POLICY_ACTIVATION_REVISIONS = 200

export const screenerPolicyActivationRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  target_policy_version: z.number().int().positive(),
  activate_at: z.string(),
  rescreen_scored: z.boolean(),
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  state: z.enum(['pending', 'due']),
})

export const screenerFleetPolicyReadinessSchema = z.object({
  instances_reporting: z.number().int().nonnegative(),
  instances_with_release: z.number().int().nonnegative(),
  instances_without_release: z.array(z.string()).default([]),
  min_builtin_policy_version: z.number().int().positive().nullable().default(null),
  max_builtin_policy_version: z.number().int().positive().nullable().default(null),
  safe_to_schedule_up_to: z.number().int().positive().nullable().default(null),
  lagging_instances: z.array(z.string()).default([]),
  release_revisions: z.array(z.string()).default([]),
  release_versions: z.array(z.string()).default([]),
})

export const screenerPolicyActivationViewSchema = z.object({
  effective_policy_version: z.number().int().positive(),
  floor_policy_version: z.number().int().positive(),
  builtin_policy_version: z.number().int().positive(),
  // Null until the first activation has ever been scheduled.
  latest: screenerPolicyActivationRevisionSchema.nullable(),
  // Newest-first, bounded by the platform at MAX_SCREENER_POLICY_ACTIVATION_REVISIONS.
  revisions: z
    .array(screenerPolicyActivationRevisionSchema)
    .max(MAX_SCREENER_POLICY_ACTIVATION_REVISIONS),
  // Absent from platforms older than heartbeat protocol v7.
  fleet: screenerFleetPolicyReadinessSchema.nullish().transform((value) => value ?? null),
})

export const restoreScoredScreeningSnapshotInputSchema = z.object({
  expectedCurrentActivationRevision: z.number().int().positive(),
  sourceActivationRevision: z.number().int().positive(),
  sourcePolicyVersion: z.number().int().positive(),
  targetPolicyVersion: z.number().int().positive(),
  benchVersion: z.number().int().positive(),
  expectedCount: z.number().int().min(1).max(500),
  reason: auditReasonSchema(8),
  confirmation: z.literal(RESTORE_SCORED_SCREENING_SNAPSHOT_CONFIRMATION),
})

export const restoreScoredScreeningSnapshotResponseSchema = z.object({
  batch_id: z.string().uuid(),
  restored_count: z.number().int().nonnegative(),
  source_activation_revision: z.number().int().positive(),
  current_activation_revision: z.number().int().positive(),
  source_policy_version: z.number().int().positive(),
  target_policy_version: z.number().int().positive(),
  bench_version: z.number().int().positive(),
  submissions: z.array(
    z.object({
      agent_id: z.string().uuid(),
      displaced_attempt_id: z.string().uuid(),
      restored_attempt_id: z.string().uuid(),
      restored_policy_version: z.number().int().positive(),
      score_count: z.number().int().min(3),
    }),
  ),
})

// A scored-policy activation deliberately does not bulk-requeue the board.
// Backroom exposes the bounded active window so an operator sees every clear,
// reject, or pause before more than the next four V10 scores are touched.
export const scoredPolicyRescreenReleaseSchema = z.object({
  activation_revision: z.number().int().positive(),
  target_policy_version: z.number().int().positive(),
  agent_id: z.string().uuid(),
  position: z.number().int().positive(),
  state: z.enum(['pending', 'running', 'paused', 'terminal']),
  attempt_id: z.string().uuid().nullable(),
  review_settings_revision: z.number().int().positive().nullable().default(null),
})

export const scoredPolicyRescreenViewSchema = z.object({
  activation_revision: z.number().int().positive().nullable(),
  target_policy_version: z.number().int().positive().nullable(),
  current: scoredPolicyRescreenReleaseSchema.nullable(),
  active: z.array(scoredPolicyRescreenReleaseSchema).default([]),
  next_agent_id: z.string().uuid().nullable(),
  next_position: z.number().int().positive().nullable(),
})

void (scoredPolicyRescreenViewSchema satisfies z.ZodType<GeneratedScoredPolicyRescreenView>)

export type ScreenerPolicyActivationView = z.infer<typeof screenerPolicyActivationViewSchema>

// Copy-hold triage court: settings control and shadow recommendation feed.

export const copyCourtModeSchema = z.enum(['off', 'shadow', 'enforce'])
export type CopyCourtMode = z.infer<typeof copyCourtModeSchema>

export const copyCourtSettingsSchema = z.strictObject({
  mode: copyCourtModeSchema,
  byte_identical_resubmission_mode: copyCourtModeSchema,
  repack_resubmission_mode: copyCourtModeSchema,
  cross_miner_resubmission_mode: copyCourtModeSchema,
  near_duplicate_mode: copyCourtModeSchema,
  interval_seconds: z.number().int().min(60).max(3600),
  max_recommendations_per_tick: z.number().int().min(1).max(50),
  model: z.string().nullable(),
  prompt_revision: z.string().nullable(),
})

export const copyCourtRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  settings: copyCourtSettingsSchema,
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  checksum: z.string().regex(/^[0-9a-f]{64}$/),
})

export const copyCourtRuntimeSchema = z.object({
  running: z.boolean(),
  interval_seconds: z.number(),
  last_tick_started_at: z.string().nullish(),
  last_tick_finished_at: z.string().nullish(),
  last_tick_counters: z.record(z.string(), z.number().int()).optional(),
  last_tick_error: z.string().nullish(),
  last_hold_errors: z
    .array(z.object({ agent_id: z.string(), error: z.string() }))
    .optional(),
})

export const copyCourtControlSchema: z.ZodType<GeneratedCopyCourtSettingsResponse> =
  z.object({
    current: copyCourtRevisionSchema.nullable(),
    history: z.array(copyCourtRevisionSchema),
    runtime: copyCourtRuntimeSchema.nullish(),
    // Defined with the unreleased-copy schemas below; lazy avoids the
    // declaration-order dependency.
    unreleased_copy: z.lazy(() => unreleasedCopyOverviewSchema).nullish(),
  })

export const copyCourtRecommendationSchema: z.ZodType<GeneratedCopyCourtRecommendation> =
  z.object({
    recommendation_id: z.string().uuid(),
    review_id: z.string().uuid(),
    agent_id: z.string().uuid(),
    verdict: z.enum(['clear', 'reject', 'escalate']),
    hold_class: z.enum([
      'near_duplicate',
      'rejected_resubmission_byte_identical',
      'rejected_resubmission_repack',
      'rejected_resubmission_cross_miner',
      'unknown',
    ]),
    reason: z.string(),
    citations: z.array(z.unknown()),
    evidence: z.record(z.string(), z.unknown()),
    settings_revision: z.number().int().nonnegative(),
    triage_revision: z.string().default('rules-v1'),
    application: z.record(z.string(), z.unknown()).nullish(),
    applied_at: z.string().nullish(),
    model: z.string().nullable(),
    prompt_revision: z.string().nullable(),
    created_at: z.string(),
  })

export const copyCourtRecommendationListSchema: z.ZodType<GeneratedCopyCourtRecommendationList> =
  z.object({
    items: z.array(copyCourtRecommendationSchema),
    count: z.number().int().nonnegative(),
    limit: z.number().int().positive(),
    offset: z.number().int().nonnegative(),
    unreleased_copy: z.lazy(() => unreleasedCopySignalSchema).nullish(),
  })

export const copyCourtRecommendationsInputSchema = z.object({
  pendingOnly: z.boolean().default(true),
  agentId: z.string().uuid().optional(),
  limit: z.number().int().min(1).max(200).default(50),
  offset: z.number().int().min(0).default(0),
})

export const applyCopyCourtSettingsInputSchema = z.object({
  expectedRevision: z.number().int().nonnegative(),
  settings: copyCourtSettingsSchema,
  reason: auditReasonSchema(8),
  confirmation: z.string(),
})

export const copyCourtTriagePreviewInputSchema = z.object({
  agentId: z.string().uuid(),
})

export const copyCourtTriagePreviewSchema: z.ZodType<GeneratedCopyCourtTriagePreview> =
  z.object({
    agent_id: z.string().uuid(),
    review_id: z.string().uuid(),
    review_status: z.string(),
    hold_class: z.string(),
    triage_revision: z.string(),
    verdict: z.enum(['clear', 'reject', 'escalate']),
    reason: z.string(),
    citations: z.array(z.unknown()),
    evidence: z.record(z.string(), z.unknown()),
    auto_clear_eligible: z.boolean(),
  })

export type CopyCourtControl = z.infer<typeof copyCourtControlSchema>
export type CopyCourtRecommendationList = z.infer<
  typeof copyCourtRecommendationListSchema
>

// Bench v13+ finalized-block confirmation seed anchors: one row per
// (champion, bench_version) reign, pinned or still in its finality wait. From
// bench v16 a reign restarts per dueling season (dueling_season_id). The
// ledger serves pinned rows only (current season only at v16+), so this read
// is where a waiting reign shows.

export const confirmationSeedAnchorSchema = z.object({
  champion_agent_id: z.string().uuid(),
  champion_name: z.string().nullable(),
  champion_miner_hotkey: z.string().nullable(),
  bench_version: z.number().int().positive(),
  ready_block: z.number().int().nonnegative(),
  anchor_block: z.number().int().nonnegative(),
  anchor_block_hash: z.string().nullable(),
  pinned: z.boolean(),
  pinned_at: z.string().nullable(),
  created_at: z.string(),
  dueling_season_id: z.string().uuid().nullable().optional().default(null),
})

export const confirmationSeedAnchorListSchema: z.ZodType<GeneratedConfirmationSeedAnchorList> =
  z.object({
    bench_version: z.number().int().positive(),
    binding_active: z.boolean(),
    binding_floor_bench_version: z.number().int().positive(),
    anchor_block_delta: z.number().int().positive(),
    items: z.array(confirmationSeedAnchorSchema),
    count: z.number().int().nonnegative(),
    pinned_count: z.number().int().nonnegative(),
    waiting_count: z.number().int().nonnegative(),
  })

export const confirmationSeedAnchorsInputSchema = z.object({
  benchVersion: z.number().int().positive().optional(),
  limit: z.number().int().min(1).max(200).default(50),
})

export type ConfirmationSeedAnchorList = z.infer<
  typeof confirmationSeedAnchorListSchema
>

// Ordinary (pre-score) source-review queue-age SLO, ditto-subnet#2042 slice 1.
// Read-only observability. Platform ships thresholds (SN-499), so
// overdue_count and p95_exceeds_threshold are null only when an operator turns
// a threshold off. This board enforces nothing.
// Copy, ATH, and top-five double-check review report through
// athReviewQueueSloSchema below; human escalation is a later clock.
export const sourceReviewQueueSloSchema = z.object({
  generated_at: z.string(),
  backlog_count: z.number().int().nonnegative(),
  active_work_count: z.number().int().nonnegative(),
  capacity_wait_count: z.number().int().nonnegative(),
  infrastructure_backoff_count: z.number().int().nonnegative(),
  escalation_count: z.number().int().nonnegative(),
  p50_age_seconds: z.number().nonnegative().nullable(),
  p95_age_seconds: z.number().nonnegative().nullable(),
  oldest_age_seconds: z.number().nonnegative().nullable(),
  throughput_window_hours: z.number().int().positive(),
  throughput_completed_count: z.number().int().nonnegative(),
  throughput_per_hour: z.number().nonnegative(),
  stale_running_ghost_count: z.number().int().nonnegative(),
  resolved_quarantine_ghost_count: z.number().int().nonnegative(),
  // Active quarantines behind an already banned/rejected agent (#2038).
  terminal_quarantine_ghost_count: z.number().int().nonnegative().nullish().default(0),
  attempt_status_drift_ghost_count: z.number().int().nonnegative(),
  ghost_count: z.number().int().nonnegative(),
  max_actionable_age_threshold_seconds: z.number().int().positive().nullable(),
  overdue_count: z.number().int().nonnegative().nullable(),
  p95_age_threshold_seconds: z.number().int().positive().nullable(),
  p95_exceeds_threshold: z.boolean().nullable(),
})

export type SourceReviewQueueSlo = z.infer<typeof sourceReviewQueueSloSchema>

// ATH-hold queue-age SLO, ditto-subnet#2042 slice 2: every pending ath_reviews
// hold, one clock per class (copy review included), and stranded-hold ghosts.
// Read-only; each clock ships its own threshold (SN-499), null when turned off.
type GeneratedAthReviewQueueStats = PlatformComponents['schemas']['AthReviewQueueStats']
type GeneratedAthReviewQueueSlo = PlatformComponents['schemas']['AthReviewQueueSlo']

const athReviewHoldReasonSchema = z.enum([
  'active_work',
  'capacity_wait',
  'infrastructure_backoff',
  'escalation',
])

const athReviewQueueStatsSchema = z.object({
  queue_class: z
    .enum([
      'copy',
      'benchmark_overfit',
      'deferred_source_review',
      'integrity_double_check',
      'anomalous_score',
    ])
    .nullable(),
  backlog_count: z.number().int().nonnegative(),
  active_work_count: z.number().int().nonnegative(),
  capacity_wait_count: z.number().int().nonnegative(),
  infrastructure_backoff_count: z.number().int().nonnegative(),
  escalation_count: z.number().int().nonnegative(),
  p50_age_seconds: z.number().nonnegative().nullable(),
  p95_age_seconds: z.number().nonnegative().nullable(),
  oldest_age_seconds: z.number().nonnegative().nullable(),
  oldest_agent_id: z.string().uuid().nullable(),
  oldest_reason: athReviewHoldReasonSchema.nullable(),
  throughput_window_hours: z.number().int().positive(),
  throughput_completed_count: z.number().int().nonnegative(),
  throughput_per_hour: z.number().nonnegative(),
  max_actionable_age_threshold_seconds: z.number().int().positive().nullable(),
  overdue_count: z.number().int().nonnegative().nullable(),
  p95_age_threshold_seconds: z.number().int().positive().nullable(),
  p95_exceeds_threshold: z.boolean().nullable(),
} satisfies PlatformResponseShape<GeneratedAthReviewQueueStats>)

export const athReviewQueueSloSchema = z.object({
  generated_at: z.string(),
  ath: athReviewQueueStatsSchema,
  copy_review: athReviewQueueStatsSchema,
  classes: z.array(athReviewQueueStatsSchema),
  stranded_terminal_ghost_count: z.number().int().nonnegative(),
  stranded_hold_ghost_count: z.number().int().nonnegative(),
  held_without_review_ghost_count: z.number().int().nonnegative(),
  ghost_count: z.number().int().nonnegative(),
} satisfies PlatformResponseShape<GeneratedAthReviewQueueSlo>)

export type AthReviewQueueSlo = z.infer<typeof athReviewQueueSloSchema>

// Fleet validator capacity, ditto-subnet#2036 telemetry slice. Read-only:
// progress rates and remaining slot-minutes are estimates, null when unknown.
type GeneratedValidatorCapacityAssignment =
  PlatformComponents['schemas']['ValidatorCapacityAssignment']
type GeneratedValidatorCapacityEntry = PlatformComponents['schemas']['ValidatorCapacityEntry']
type GeneratedRequestOutcomeCount = PlatformComponents['schemas']['RequestOutcomeCount']
type GeneratedValidatorCapacitySlot = PlatformComponents['schemas']['ValidatorCapacitySlot']
type GeneratedDispatchFenceHolder = PlatformComponents['schemas']['DispatchFenceHolder']
type GeneratedDispatchFenceValidatorHolds =
  PlatformComponents['schemas']['DispatchFenceValidatorHolds']
type GeneratedDispatchFenceBusyPair = PlatformComponents['schemas']['DispatchFenceBusyPair']
type GeneratedDispatchFenceSnapshot = PlatformComponents['schemas']['DispatchFenceSnapshot']
type GeneratedValidatorRequestOutcomes =
  PlatformComponents['schemas']['ValidatorRequestOutcomes']
type GeneratedValidatorRequestOutcomeSummary =
  PlatformComponents['schemas']['ValidatorRequestOutcomeSummary']
type GeneratedRelayLaneSaturation = PlatformComponents['schemas']['RelayLaneSaturation']
type GeneratedValidatorCapacitySummary =
  PlatformComponents['schemas']['ValidatorCapacitySummary']
type GeneratedValidatorRunHealth = PlatformComponents['schemas']['ValidatorRunHealth']

const validatorCapacityAssignmentSchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  slot_id: z.string(),
  bench_version: z.number().int().positive(),
  purpose: z.enum([
    'legacy_unclassified',
    'canonical_quorum',
    'continual_retest',
    'benchmark_canary',
    'generator_round',
  ]),
  stage: z
    .enum([
      'preparing',
      'building_harness',
      'generating_dataset',
      'starting_harness',
      'running_benchmark',
      'waiting_for_relay',
      'finalizing',
      'submitting_result',
      'failed_retrying',
    ])
    .nullable(),
  started_at: z.string(),
  age_seconds: z.number().int().nonnegative(),
  completed_checks: z.number().int().nonnegative().nullable(),
  total_checks: z.number().int().positive().nullable(),
  stalled: z.boolean(),
  checks_per_minute: z.number().nonnegative().nullable(),
  estimated_remaining_slot_minutes: z.number().nonnegative().nullable(),
  // The lease's own hosted-inference grant: the evidence that a run whose
  // heartbeat still says `preparing` is executing cases rather than wedged.
  // Defaulted so a Backroom deployed ahead of Platform still reads capacity.
  inference_chat_requests: z.number().int().nonnegative().nullable().default(null),
  inference_embedding_requests: z.number().int().nonnegative().nullable().default(null),
  inference_last_activity_at: z.string().nullable().default(null),
  inference_idle_seconds: z.number().int().nonnegative().nullable().default(null),
} satisfies PlatformResponseShape<GeneratedValidatorCapacityAssignment>)

// One configured slot: what it is doing or, when unusable, why. Reasons mirror
// Platform's SlotUnusableReason; add a new one here in the same change.
const validatorCapacitySlotSchema = z.object({
  slot_id: z.string(),
  state: z.enum(['claimed', 'free', 'reserved_round', 'unusable']),
  reason: z
    .enum([
      'admission_draining',
      'admission_paused',
      'admission_resource_constrained',
      'host_memory_admission',
      'validator_unhealthy',
      'bench_scorer_unverified',
      'bench_software_obsolete',
      'source_free_required',
      'issuance_paused',
      'platform_slot_cap',
    ])
    .nullable()
    .default(null),
} satisfies PlatformResponseShape<GeneratedValidatorCapacitySlot>)

export const validatorCapacityEntrySchema = z.object({
  validator_hotkey: z.string(),
  seen_at: z.string(),
  bench_serviceability: z.enum(['serving', 'scorer_unverified', 'software_obsolete']),
  admission: z.enum(['accepting', 'draining', 'paused', 'resource_constrained']),
  issuance_paused: z.boolean(),
  configured_slots: z.number().int().positive(),
  serviceable_slots: z.number().int().nonnegative(),
  // Defaulted so a Backroom deployed ahead of Platform still reads capacity: an
  // older Platform reserves nothing, so a missing count is exactly zero.
  reserved_round_slots: z.number().int().nonnegative().default(0),
  claimed_slots: z.number().int().nonnegative(),
  assignments: z.array(validatorCapacityAssignmentSchema),
  // Per-slot breakdown: defaulted so a Backroom deployed ahead of Platform
  // still reads capacity, just without the reasons.
  memory_admitted_slots: z.number().int().nonnegative().nullable().default(null),
  // Host memory that admits every configured slot, and the operator-facing
  // reason plus fix path when memory admits fewer (SN-488).
  memory_required_mib: z.number().int().nonnegative().nullable().default(null),
  memory_note: z.string().nullable().default(null),
  unusable_slots: z.number().int().nonnegative().default(0),
  slots: z.array(validatorCapacitySlotSchema).default([]),
  // Defaulted so a Backroom deployed ahead of Platform still reads capacity.
  run_health: validatorRunHealthSchema.nullable().default(null),
} satisfies PlatformResponseShape<GeneratedValidatorCapacityEntry>)

const relayLaneSaturationSchema = z.object({
  request_kind: inferenceRequestKindSchema,
  active_requests: z.number().int().nonnegative(),
  global_limit: z.number().int().positive(),
  saturation: z.number().nonnegative(),
} satisfies PlatformResponseShape<GeneratedRelayLaneSaturation>)

export const validatorCapacitySummarySchema = z.object({
  generated_at: z.string(),
  active_bench_version: z.number().int().positive(),
  online_window_seconds: z.number().int().positive(),
  live_validator_count: z.number().int().nonnegative(),
  serviceable_validator_count: z.number().int().nonnegative(),
  configured_slots: z.number().int().nonnegative().default(0),
  // The most slots the fleet's hosts can run at the live cap (SN-488).
  memory_admitted_slots: z.number().int().nonnegative().default(0),
  serviceable_slots: z.number().int().nonnegative(),
  unusable_slots_by_reason: z.record(z.string(), z.number().int().nonnegative()).default({}),
  sandbox_memory_limit_mib: z.number().int().positive().nullable().default(null),
  claimed_slots: z.number().int().nonnegative(),
  active_assignment_count: z.number().int().nonnegative(),
  estimated_remaining_slot_minutes: z.number().nonnegative(),
  unestimated_assignment_count: z.number().int().nonnegative(),
  eligible_unleased_count: z.number().int().nonnegative(),
  oldest_eligible_unleased_age_seconds: z.number().int().nonnegative().nullable(),
  relay: z.array(relayLaneSaturationSchema),
  run_health_window_hours: z.number().int().positive().default(48),
  run_health_flagged_validator_count: z.number().int().nonnegative().default(0),
  validators: z.array(validatorCapacityEntrySchema),
  validators_truncated: z.boolean(),
} satisfies PlatformResponseShape<GeneratedValidatorCapacitySummary>)

export type ValidatorCapacitySummary = z.infer<typeof validatorCapacitySummarySchema>

// Anomalous-score outlier escalation (issue #476): the env-only posture that
// can open ATH holds, each value's source, and its audit-chain activity.
// Read-only. Distinct from /admin/score-outliers (validator disagreement).
type GeneratedOutlierEscalationSettings =
  PlatformComponents['schemas']['OutlierEscalationSettingsView']
type GeneratedOutlierEscalationSources =
  PlatformComponents['schemas']['OutlierEscalationSettingSourcesView']
type GeneratedOutlierEscalationEvidence =
  PlatformComponents['schemas']['OutlierEscalationEvidence']
type GeneratedOutlierEscalationAxisEvidence =
  PlatformComponents['schemas']['OutlierEscalationAxisEvidence']
type GeneratedOutlierEscalationEntry =
  PlatformComponents['schemas']['OutlierEscalationEntryView']
type GeneratedOutlierEscalationActivity =
  PlatformComponents['schemas']['OutlierEscalationActivityView']
type GeneratedOutlierEscalationResponse =
  PlatformComponents['schemas']['AdminOutlierEscalationResponse']

const outlierSettingFieldSchema = z.enum([
  'mode',
  'min_bench_version',
  'min_cohort_size',
  'modified_z_threshold',
  'min_composite_floor',
  'per_axis_enforce',
])
const outlierSettingSourceSchema = z.enum(['env', 'default', 'default_invalid_env'])

const outlierEscalationSettingsSchema = z.object({
  mode: z.enum(['off', 'observe', 'enforce']),
  min_bench_version: z.number().int(),
  min_cohort_size: z.number().int(),
  // Null only for a non-finite env value (nan/inf) that scoring IS using.
  modified_z_threshold: z.number().nullable(),
  min_composite_floor: z.number().nullable(),
  // Off by default: a single-axis outlier is evidence only. Defaulted so a
  // Platform that predates the setting still parses.
  per_axis_enforce: z.boolean().default(false),
} satisfies PlatformResponseShape<GeneratedOutlierEscalationSettings>)

const outlierEscalationSourcesSchema = z.object({
  mode: outlierSettingSourceSchema,
  min_bench_version: outlierSettingSourceSchema,
  min_cohort_size: outlierSettingSourceSchema,
  modified_z_threshold: outlierSettingSourceSchema,
  min_composite_floor: outlierSettingSourceSchema,
  per_axis_enforce: outlierSettingSourceSchema.default('default'),
} satisfies PlatformResponseShape<GeneratedOutlierEscalationSources>)

// Audit-chain entries are public, so they carry only axis + outlier; the
// statistics are null there and present only in the dry-run replay.
const outlierEscalationAxisEvidenceSchema = z.object({
  axis: z.string(),
  value: z.number().nullish(),
  cohort_size: z.number().int().nullish(),
  cohort_median: z.number().nullish(),
  cohort_mad: z.number().nullish(),
  modified_z: z.number().nullish(),
  upward: z.boolean().nullish(),
  outlier: z.boolean().nullish(),
  anomaly_unavailable: z.string().nullish(),
} satisfies PlatformResponseShape<GeneratedOutlierEscalationAxisEvidence>)

const outlierEscalationEvidenceSchema = z.object({
  composite: z.number().nullish(),
  cohort_size: z.number().int().nullish(),
  cohort_median: z.number().nullish(),
  cohort_mad: z.number().nullish(),
  modified_z: z.number().nullish(),
  min_cohort_size: z.number().int().nullish(),
  modified_z_threshold: z.number().nullish(),
  min_composite_floor: z.number().nullish(),
  upward: z.boolean().nullish(),
  above_floor: z.boolean().nullish(),
  per_axis: z.array(outlierEscalationAxisEvidenceSchema).max(8).nullish(),
  per_axis_outlier_axes: z.array(z.string()).max(8).nullish(),
  per_axis_enforce: z.boolean().nullish(),
  trigger: z.enum(['composite', 'per_axis']).nullish(),
} satisfies PlatformResponseShape<GeneratedOutlierEscalationEvidence>)

const outlierEscalationEntrySchema = z.object({
  seq: z.number().int().positive(),
  agent_id: z.string().uuid(),
  recorded_at: z.string(),
  enforced: z.boolean(),
  bench_version: z.number().int().nullish(),
  algorithm_version: z.string().nullish(),
  evidence: outlierEscalationEvidenceSchema,
} satisfies PlatformResponseShape<GeneratedOutlierEscalationEntry>)

const outlierEscalationActivitySchema = z.object({
  window_hours: z.number().int().positive(),
  window_started_at: z.string(),
  observed_total: z.number().int().nonnegative(),
  enforced_total: z.number().int().nonnegative(),
  observed_in_window: z.number().int().nonnegative(),
  enforced_in_window: z.number().int().nonnegative(),
  axis_evidence_total: z.number().int().nonnegative().default(0),
  axis_evidence_in_window: z.number().int().nonnegative().default(0),
  latest_recorded_at: z.string().nullish(),
  recent_limit: z.number().int().positive(),
  recent: z.array(outlierEscalationEntrySchema).max(100),
  recent_truncated: z.boolean(),
  recent_axis_evidence: z.array(outlierEscalationEntrySchema).max(100).default([]),
  recent_axis_evidence_truncated: z.boolean().default(false),
} satisfies PlatformResponseShape<GeneratedOutlierEscalationActivity>)

export const outlierEscalationSchema = z.object({
  generated_at: z.string(),
  settings_loaded_at: z.string(),
  settings: outlierEscalationSettingsSchema,
  defaults: outlierEscalationSettingsSchema,
  sources: outlierEscalationSourcesSchema,
  env_vars: z.record(z.string(), z.string()),
  invalid_env_fields: z.array(outlierSettingFieldSchema).max(6),
  review_kind: z.string(),
  algorithm_version: z.string(),
  pending_review_count: z.number().int().nonnegative(),
  activity: outlierEscalationActivitySchema,
} satisfies PlatformResponseShape<GeneratedOutlierEscalationResponse>)

export const outlierEscalationInputSchema = z.object({
  limit: z.number().int().min(1).max(100).default(20),
  windowHours: z.number().int().min(1).max(720).default(168),
})

export type OutlierEscalation = z.infer<typeof outlierEscalationSchema>

type GeneratedTransformAuditPosture =
  PlatformComponents['schemas']['TransformAuditPostureView']
type GeneratedTransformAuditEntry =
  PlatformComponents['schemas']['TransformAuditEntryView']
type GeneratedTransformAuditResponse =
  PlatformComponents['schemas']['AdminTransformAuditResponse']

const transformAuditPostureSchema = z.object({
  audit_bps: z.number().int().min(0).max(10000),
  audit_alpha: z.number().gt(0).lte(1),
  min_discordant: z.number().int().positive(),
  platform_hold_enforced: z.boolean(),
  scorer_enforced_min_bench_version: z.number().int().positive(),
  scorer_max_penalty: z.number().min(0).max(1),
} satisfies PlatformResponseShape<GeneratedTransformAuditPosture>)

const transformAuditEntrySchema = z.object({
  seq: z.number().int().positive(),
  agent_id: z.string().uuid(),
  bench_version: z.number().int().positive().nullish(),
  created_at: z.string(),
  both_correct: z.number().int().nonnegative().default(0),
  base_only: z.number().int().nonnegative().default(0),
  transform_only: z.number().int().nonnegative().default(0),
  both_wrong: z.number().int().nonnegative().default(0),
  discordant: z.number().int().nonnegative(),
  pvalue: z.number().nullish(),
  failed: z.boolean(),
  enforced: z.boolean(),
} satisfies PlatformResponseShape<GeneratedTransformAuditEntry>)

export const transformAuditSchema = z.object({
  generated_at: z.string(),
  posture: transformAuditPostureSchema,
  total_events: z.number().int().nonnegative(),
  failed_count: z.number().int().nonnegative(),
  enforced_count: z.number().int().nonnegative(),
  latest_created_at: z.string().nullish(),
  bench_version: z.number().int().positive().nullish(),
  failed_only: z.boolean().default(false),
  limit: z.number().int().positive(),
  events: z.array(transformAuditEntrySchema).max(100),
  truncated: z.boolean(),
} satisfies PlatformResponseShape<GeneratedTransformAuditResponse>)

export const transformAuditInputSchema = z.object({
  limit: z.number().int().min(1).max(100).default(20),
  failedOnly: z.boolean().default(false),
  benchVersion: z.number().int().positive().optional(),
})

export type TransformAudit = z.infer<typeof transformAuditSchema>

// Operator-only per-case v13 claim provenance (issue #1852): the persisted
// per-case record behind a run's shadow claim-provenance aggregate, keyed by
// exact agent, artifact SHA-256 and accepted run. Verdicts, counts and
// digests only; never the answer key, prompts, records or completion text.
type GeneratedAdminClaimProvenanceCases =
  PlatformComponents['schemas']['AdminClaimProvenanceCases']
type GeneratedClaimProvenanceCase = PlatformComponents['schemas']['ClaimProvenanceCase']
type GeneratedCaseGateNote = PlatformComponents['schemas']['CaseGateNote']
type GeneratedCaseClaimProvenance = PlatformComponents['schemas']['CaseClaimProvenance']
type GeneratedCaseCatalog = PlatformComponents['schemas']['CaseCatalog']
type GeneratedCaseCatalogCompletion =
  PlatformComponents['schemas']['CaseCatalogCompletion']

const caseGateNoteSchema = z.object({
  gate: z.string(),
  zeroing: z.boolean(),
  note_id: z.string(),
} satisfies PlatformResponseShape<GeneratedCaseGateNote>)

const caseClaimProvenanceSchema = z.object({
  posture: z.string(),
  findings: z.array(z.string()).default([]),
  completions: z.number().int().nonnegative().nullish(),
  unattributed_calls: z.number().int().nonnegative().default(0),
  tool_results: z.number().int().nonnegative().default(0),
  claim_tokens: z.number().int().nonnegative().default(0),
  complete: z.boolean().default(false),
  model_emitted: z.boolean().nullish(),
  answer_in_prompt: z.boolean().nullish(),
} satisfies PlatformResponseShape<GeneratedCaseClaimProvenance>)

const caseCatalogCompletionSchema = z.object({
  attribution_source: z.string().default(''),
  claim_corroborated: z.boolean().default(false),
  after_last_tool_result: z.boolean().default(false),
  tool_choice: z.string().default(''),
  tools_offered: z.number().int().nonnegative().default(0),
  tools_choosable: z.number().int().nonnegative().default(0),
  model_emitted_tool_calls: z.array(z.string()).default([]),
  catalog_sha256: z.string().default(''),
  system_span_sha256: z.string().default(''),
} satisfies PlatformResponseShape<GeneratedCaseCatalogCompletion>)

const caseCatalogSchema = z.object({
  catalog_present: z.boolean().default(false),
  catalog_present_lower_bound: z.boolean().default(false),
  tools_offered: z.number().int().nonnegative().default(0),
  completions_total: z.number().int().nonnegative().nullish(),
  completions_with_catalog: z.number().int().nonnegative().default(0),
  claim_attributed_completions: z.number().int().nonnegative().default(0),
  claim_corroborated_completions: z.number().int().nonnegative().default(0),
  complete: z.boolean().default(false),
  findings: z.array(z.string()).default([]),
  completions: z.array(caseCatalogCompletionSchema).max(32).default([]),
  completions_truncated: z.boolean().default(false),
} satisfies PlatformResponseShape<GeneratedCaseCatalog>)

const claimProvenanceCaseSchema = z.object({
  case_index: z.number().int().nonnegative(),
  case_id: z.string(),
  category: z.string(),
  kind: z.string(),
  score: z.number(),
  correct: z.boolean(),
  gate_notes: z.array(caseGateNoteSchema).default([]),
  claim_provenance: caseClaimProvenanceSchema.nullish(),
  catalog: caseCatalogSchema.nullish(),
  relation: z.string().nullish(),
  twin_group: z.string().nullish(),
  cost_factor: z.number().nullish(),
  scorer_notes: z.array(z.string()).max(8).default([]),
} satisfies PlatformResponseShape<GeneratedClaimProvenanceCase>)

export const claimProvenanceCasesSchema = z.object({
  agent_id: z.string().uuid(),
  artifact_sha256: z.string(),
  agent_status: z.string(),
  validator_hotkey: z.string(),
  run_id: z.string(),
  bench_version: z.number().int().min(13),
  composite: z.number(),
  generated_at: z.string(),
  posture: gatePostureSchema.nullish(),
  claim_provenance: claimProvenanceSummarySchema.nullish(),
  case_id: z.string().nullish(),
  finding: z.string().nullish(),
  include_unflagged: z.boolean().default(false),
  per_case_available: z.boolean(),
  total_cases: z.number().int().nonnegative(),
  matched_cases: z.number().int().nonnegative(),
  malformed_cases: z.number().int().nonnegative().default(0),
  limit: z.number().int().min(1).max(100),
  truncated: z.boolean(),
  cases: z.array(claimProvenanceCaseSchema).max(100).default([]),
  not_persisted: z
    .array(
      z.enum([
        'credited_response_field',
        'claim_token_comparison',
        'attributed_completion_ids',
        'normalization_explanation',
      ]),
    )
    .default([]),
  not_persisted_reason: z.string().default(''),
} satisfies PlatformResponseShape<GeneratedAdminClaimProvenanceCases>)

export const claimProvenanceCasesInputSchema = z.object({
  agentId: z.string().uuid(),
  artifactSha256: z
    .string()
    .regex(/^[0-9a-f]{64}$/, 'artifactSha256 must be 64 lowercase hex characters'),
  runId: z.string().min(1).max(200),
  caseId: z.string().min(1).max(200).optional(),
  finding: z.string().min(1).max(64).optional(),
  includeUnflagged: z.boolean().default(false),
  limit: z.number().int().min(1).max(100).default(50),
})

export type ClaimProvenanceCases = z.infer<typeof claimProvenanceCasesSchema>

// Would-trigger replay of the same escalation over the current scored ledger,
// under the effective settings or operator overrides. Read-only.
type GeneratedOutlierEscalationDryRunEntry =
  PlatformComponents['schemas']['OutlierEscalationDryRunEntryView']
type GeneratedOutlierEscalationDryRunResponse =
  PlatformComponents['schemas']['AdminOutlierEscalationDryRunResponse']

const outlierEscalationDryRunEntrySchema = z.object({
  agent_id: z.string().uuid(),
  miner_hotkey: z.string(),
  evidence: outlierEscalationEvidenceSchema,
} satisfies PlatformResponseShape<GeneratedOutlierEscalationDryRunEntry>)

export const outlierEscalationDryRunSchema = z.object({
  generated_at: z.string(),
  bench_version: z.number().int(),
  bench_version_in_scope: z.boolean(),
  settings: outlierEscalationSettingsSchema,
  overridden_fields: z.array(outlierSettingFieldSchema).max(6),
  ledger_size: z.number().int().nonnegative(),
  cohort_size: z.number().int().nonnegative(),
  cohort_too_small: z.boolean(),
  ledger_median: z.number().nullish(),
  ledger_mad: z.number().nullish(),
  would_trigger_count: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  would_trigger: z.array(outlierEscalationDryRunEntrySchema).max(100),
  truncated: z.boolean(),
  axis_evidence_count: z.number().int().nonnegative().default(0),
  axis_evidence: z.array(outlierEscalationDryRunEntrySchema).max(100).default([]),
  axis_evidence_truncated: z.boolean().default(false),
} satisfies PlatformResponseShape<GeneratedOutlierEscalationDryRunResponse>)

export const outlierEscalationDryRunInputSchema = z.object({
  benchVersion: z.number().int().positive().optional(),
  minCohortSize: z.number().int().min(1).max(1000).optional(),
  modifiedZThreshold: z.number().positive().max(1000).optional(),
  minCompositeFloor: z.number().min(0).max(1).optional(),
  perAxisEnforce: z.boolean().optional(),
  limit: z.number().int().min(1).max(100).default(20),
})

export type OutlierEscalationDryRun = z.infer<typeof outlierEscalationDryRunSchema>

const requestOutcomeCountSchema = z.object({
  outcome: z.string(),
  total: z.number().int().nonnegative(),
  recent_15m: z.number().int().nonnegative(),
  recent_15m_by_slot: z.record(z.string(), z.number().int().nonnegative()).default({}),
  first_at: z.string().nullable(),
  last_at: z.string().nullable(),
  last_detail: z.string().nullable(),
  last_slot_id: z.string().nullable(),
} satisfies PlatformResponseShape<GeneratedRequestOutcomeCount>)

const validatorRequestOutcomesSchema = z.object({
  validator_hotkey: z.string(),
  lane: z.enum(['job', 'top5_confirmation', 'scoring_ledger']),
  last_poll_at: z.string().nullable(),
  last_outcome: z.string().nullable(),
  outcomes: z.array(requestOutcomeCountSchema),
} satisfies PlatformResponseShape<GeneratedValidatorRequestOutcomes>)

const dispatchFenceSnapshotSchema = z.object({
  observed_at: z.string(),
  tracking_since: z.string(),
  recent_window_seconds: z.number().int().positive(),
  holder: z
    .object({
      validator_hotkey: z.string(),
      slot_id: z.string(),
      acquired_at: z.string(),
      held_seconds: z.number().nonnegative(),
    } satisfies PlatformResponseShape<GeneratedDispatchFenceHolder>)
    .nullable(),
  recent_holds: z.number().int().nonnegative(),
  recent_held_seconds: z.number().nonnegative(),
  recent_utilization: z.number().min(0).max(1),
  hold_p50_seconds: z.number().nonnegative().nullable(),
  hold_p95_seconds: z.number().nonnegative().nullable(),
  hold_max_seconds: z.number().nonnegative().nullable(),
  hold_outcomes: z.record(z.string(), z.number().int().nonnegative()),
  recent_busy_declines: z.number().int().nonnegative(),
  recent_busy_same_validator: z.number().int().nonnegative(),
  recent_busy_untracked_holder: z.number().int().nonnegative(),
  holds_by_validator: z.array(
    z.object({
      validator_hotkey: z.string(),
      holds: z.number().int().nonnegative(),
      held_seconds: z.number().nonnegative(),
      max_hold_seconds: z.number().nonnegative(),
    } satisfies PlatformResponseShape<GeneratedDispatchFenceValidatorHolds>),
  ),
  busy_by_validator: z.array(
    z.object({
      validator_hotkey: z.string(),
      holder_hotkey: z.string().nullable(),
      busy_declines: z.number().int().nonnegative(),
      same_validator: z.boolean(),
      by_slot: z.record(z.string(), z.number().int().nonnegative()),
    } satisfies PlatformResponseShape<GeneratedDispatchFenceBusyPair>),
  ),
} satisfies PlatformResponseShape<GeneratedDispatchFenceSnapshot>)

export const validatorRequestOutcomeSummarySchema = z.object({
  observed_at: z.string(),
  tracking_since: z.string(),
  recent_window_seconds: z.number().int().positive(),
  unauthenticated: z.record(z.string(), z.number().int().nonnegative()),
  validators: z.array(validatorRequestOutcomesSchema),
  // What the dispatch fence behind allocator_busy is busy with. Null on a
  // Platform that predates the monitor.
  allocator: dispatchFenceSnapshotSchema.nullable().default(null),
} satisfies PlatformResponseShape<GeneratedValidatorRequestOutcomeSummary>)

type GeneratedApiSaturation = PlatformComponents['schemas']['ApiSaturation']
type GeneratedDbPoolSaturation = PlatformComponents['schemas']['DbPoolSaturation']
type GeneratedPublicReadAdmissionState =
  PlatformComponents['schemas']['PublicReadAdmissionState']

// Platform API saturation (SN-531): the DB pool's checkout state, pool
// checkout timeouts since the process started, and the anonymous public-read
// admission gate. Platform answers it without a DB session, so it still
// responds while the pool is exhausted.
export const apiSaturationSchema = z.object({
  observed_at: z.string(),
  tracking_since: z.string(),
  db_pool: z
    .object({
      max_connections: z.number().int().nonnegative(),
      checked_out: z.number().int().nonnegative(),
      idle: z.number().int().nonnegative(),
      checkout_timeout_seconds: z.number().nonnegative(),
      checkout_timeouts_total: z.number().int().nonnegative(),
      first_checkout_timeout_at: z.string().nullable().default(null),
      last_checkout_timeout_at: z.string().nullable().default(null),
    } satisfies PlatformResponseShape<GeneratedDbPoolSaturation>)
    .nullable()
    .default(null),
  public_read_admission: z.object({
    enabled: z.boolean(),
    limit: z.number().int().nonnegative(),
    queue_timeout_seconds: z.number().nonnegative(),
    in_flight: z.number().int().nonnegative(),
    waiting: z.number().int().nonnegative(),
    admitted_total: z.number().int().nonnegative(),
    shed_total: z.number().int().nonnegative(),
  } satisfies PlatformResponseShape<GeneratedPublicReadAdmissionState>),
} satisfies PlatformResponseShape<GeneratedApiSaturation>)

// Per-agent harness memory (SN-500 step 1). Operator-only: peak and
// time-weighted P50/P95 of the harness cgroup per run and per agent version.
// Never shown to miners; there is no data from before the telemetry shipped.
type GeneratedHarnessMemoryRollupView = PlatformComponents['schemas']['HarnessMemoryRollupView']
type GeneratedHarnessMemoryRunView = PlatformComponents['schemas']['HarnessMemoryRunView']
type GeneratedHarnessMemoryList = PlatformComponents['schemas']['HarnessMemoryList']
type GeneratedAgentHarnessMemory = PlatformComponents['schemas']['AgentHarnessMemory']

const harnessMemoryBytes = z.number().int().nonnegative()

const harnessMemoryRollupViewSchema = z.object({
  agent_id: z.string(),
  agent_name: z.string().nullable().optional(),
  miner_hotkey: z.string().nullable().optional(),
  runs: z.number().int().nonnegative(),
  scored_runs: z.number().int().nonnegative(),
  failed_runs: z.number().int().nonnegative(),
  oom_runs: z.number().int().nonnegative(),
  peak_bytes_max: harnessMemoryBytes,
  p50_bytes_median: harnessMemoryBytes,
  p95_bytes_median: harnessMemoryBytes,
  p95_bytes_max: harnessMemoryBytes,
  limit_bytes_max: harnessMemoryBytes.nullable().optional(),
  last_recorded_at: z.string(),
} satisfies PlatformResponseShape<GeneratedHarnessMemoryRollupView>)

const harnessMemoryRunViewSchema = z.object({
  validator_hotkey: z.string(),
  bench_version: z.number().int(),
  lease_issued_at: z.string(),
  outcome: z.enum(['scored', 'failed']),
  failure_reason: z.string().nullable().optional(),
  failure_detail: z.string().nullable().optional(),
  peak_bytes: harnessMemoryBytes,
  p50_bytes: harnessMemoryBytes,
  p95_bytes: harnessMemoryBytes,
  samples: z.number().int().nonnegative(),
  sampled_seconds: z.number().nonnegative(),
  limit_bytes: harnessMemoryBytes.nullable().optional(),
  recorded_at: z.string(),
} satisfies PlatformResponseShape<GeneratedHarnessMemoryRunView>)

export const harnessMemoryListSchema = z.object({
  generated_at: z.string(),
  agents: z.array(harnessMemoryRollupViewSchema),
  offset: z.number().int().nonnegative().default(0),
  has_more: z.boolean().default(false),
  note: z.string(),
} satisfies PlatformResponseShape<GeneratedHarnessMemoryList>)

export const agentHarnessMemorySchema = z.object({
  agent_id: z.string(),
  rollup: harnessMemoryRollupViewSchema.nullable(),
  runs: z.array(harnessMemoryRunViewSchema),
} satisfies PlatformResponseShape<GeneratedAgentHarnessMemory>)

// Unreleased-copy signal (shadow). Evidence carries normalized source text
// from two submissions, so the per-agent read is gated on the artifact scope.
type GeneratedUnreleasedCopyItem = PlatformComponents['schemas']['UnreleasedCopyItem']
type GeneratedUnreleasedCopyMatch = PlatformComponents['schemas']['UnreleasedCopyMatch']
type GeneratedUnreleasedCopyEvaluation =
  PlatformComponents['schemas']['UnreleasedCopyEvaluation']
type GeneratedUnreleasedCopyIndex = PlatformComponents['schemas']['AdminUnreleasedCopyIndex']
type GeneratedUnreleasedCopyRuntime =
  PlatformComponents['schemas']['AdminUnreleasedCopyRuntime']
type GeneratedUnreleasedCopySignal = PlatformComponents['schemas']['AdminUnreleasedCopySignal']
type GeneratedUnreleasedCopySummary =
  PlatformComponents['schemas']['AdminUnreleasedCopySummary']
type GeneratedUnreleasedCopyCoverage =
  PlatformComponents['schemas']['AdminUnreleasedCopyCoverage']
type GeneratedUnreleasedCopySignalList =
  PlatformComponents['schemas']['AdminUnreleasedCopySignalList']
type GeneratedUnreleasedCopyEnforcement =
  PlatformComponents['schemas']['UnreleasedCopyEnforcement']
type GeneratedUnreleasedCopyEffectiveSettings =
  PlatformComponents['schemas']['AdminUnreleasedCopyEffectiveSettings']
type GeneratedUnreleasedCopySettingsRevision =
  PlatformComponents['schemas']['AdminUnreleasedCopySettingsRevision']
type GeneratedUnreleasedCopySettingsResponse =
  PlatformComponents['schemas']['AdminUnreleasedCopySettingsResponse']
type GeneratedUnreleasedCopyOverview =
  PlatformComponents['schemas']['AdminUnreleasedCopyOverview']

const unreleasedCopyTimestamp = () => z.string().datetime({ offset: true })

export const unreleasedCopyItemSchema = z.object({
  kind: z.string().min(1),
  text: z.string(),
  candidate: z.string().min(1),
  matched: z.string().min(1),
} satisfies PlatformResponseShape<GeneratedUnreleasedCopyItem>)

export const unreleasedCopyMatchSchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  agent_version: z.number().int().nullable(),
  miner_hotkey: z.string(),
  agent_status: z.string(),
  uploaded_at: unreleasedCopyTimestamp(),
  released_at: unreleasedCopyTimestamp().nullable(),
  release_state: z.enum(['unreleased', 'released_after_upload']),
  score: z.number(),
  probable_same_owner: z.boolean().default(false),
  shared_count: z.number().int().nonnegative(),
  shared_by_kind: z.record(z.string(), z.number().int()),
  items: z.array(unreleasedCopyItemSchema),
} satisfies PlatformResponseShape<GeneratedUnreleasedCopyMatch>)

export const unreleasedCopyEvaluationSchema = z.object({
  signal_version: z.string(),
  items_version: z.string(),
  threshold: z.number(),
  flagged: z.boolean(),
  top_score: z.number(),
  candidate_item_count: z.number().int().nonnegative(),
  compared_agent_count: z.number().int().nonnegative(),
  excluded: z.record(z.string(), z.number().int()),
  evidence_status: z.enum(['attached', 'not_needed', 'unavailable']),
  matches: z.array(unreleasedCopyMatchSchema),
  enforcement: z
    .object({
      outcome: z.string(),
      settings_revision: z.number().int().nonnegative(),
      at: unreleasedCopyTimestamp(),
    } satisfies PlatformResponseShape<GeneratedUnreleasedCopyEnforcement>)
    .nullish(),
} satisfies PlatformResponseShape<GeneratedUnreleasedCopyEvaluation>)

const unreleasedCopyIndexSchema = z.object({
  items_version: z.string(),
  item_count: z.number().int().nonnegative(),
  error: z.string().nullable(),
  indexed_at: unreleasedCopyTimestamp(),
} satisfies PlatformResponseShape<GeneratedUnreleasedCopyIndex>)

const unreleasedCopyRuntimeSchema = z.object({
  running: z.boolean(),
  mode: z.string(),
  signal_version: z.string(),
  threshold: z.number(),
  interval_seconds: z.number(),
  storage_configured: z.boolean(),
  last_tick_started_at: unreleasedCopyTimestamp().nullable(),
  last_tick_finished_at: unreleasedCopyTimestamp().nullable(),
  last_tick_counters: z.record(z.string(), z.number().int()),
  last_tick_error: z.string().nullable(),
} satisfies PlatformResponseShape<GeneratedUnreleasedCopyRuntime>)

export const unreleasedCopySignalSchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  agent_version: z.number().int().nullable(),
  miner_hotkey: z.string(),
  agent_status: z.string(),
  uploaded_at: unreleasedCopyTimestamp(),
  index: unreleasedCopyIndexSchema.nullable(),
  mode: z.string().nullable(),
  computed_at: unreleasedCopyTimestamp().nullable(),
  recorded: unreleasedCopyEvaluationSchema.nullable(),
  live: unreleasedCopyEvaluationSchema.nullable(),
  live_unavailable_reason: z.string().nullable(),
  runtime: unreleasedCopyRuntimeSchema.nullable(),
  released_overlap: z
    .array(
      z.object({
        agent_id: z.string().uuid(),
        agent_name: z.string(),
        agent_version: z.number().int().nullable(),
        released_at: unreleasedCopyTimestamp(),
        shared: z.number().int().nonnegative(),
      }),
    )
    .max(10)
    .default([]),
} satisfies PlatformResponseShape<GeneratedUnreleasedCopySignal>)

const unreleasedCopySummarySchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  agent_version: z.number().int().nullable(),
  miner_hotkey: z.string(),
  agent_status: z.string(),
  uploaded_at: unreleasedCopyTimestamp(),
  mode: z.string(),
  flagged: z.boolean(),
  top_score: z.number(),
  top_matched_agent_id: z.string().uuid().nullable(),
  top_matched_name: z.string().nullable(),
  top_matched_version: z.number().int().nullable(),
  computed_at: unreleasedCopyTimestamp(),
  enforcement_outcome: z.string().nullish(),
  excluded: z.record(z.string(), z.number().int()).nullish(),
  candidate_item_count: z.number().int().nullish(),
  compared_agent_count: z.number().int().nullish(),
} satisfies PlatformResponseShape<GeneratedUnreleasedCopySummary>)

export const unreleasedCopySignalListSchema = z.object({
  items: z.array(unreleasedCopySummarySchema),
  total: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
  coverage: z.lazy(() => unreleasedCopyCoverageSchema),
  runtime: unreleasedCopyRuntimeSchema.nullable(),
} satisfies PlatformResponseShape<GeneratedUnreleasedCopySignalList>)

const unreleasedCopyCoverageSchema = z.object({
  agents: z.number().int().nonnegative(),
  indexed: z.number().int().nonnegative(),
  unreadable: z.number().int().nonnegative(),
  oldest_unindexed_at: unreleasedCopyTimestamp().nullable(),
  evaluated: z.number().int().nonnegative(),
  flagged: z.number().int().nonnegative(),
} satisfies PlatformResponseShape<GeneratedUnreleasedCopyCoverage>)

const unreleasedCopyModeSchema = z.enum(['off', 'shadow', 'enforce'])

const unreleasedCopyEffectiveSettingsSchema = z.object({
  mode: unreleasedCopyModeSchema,
  threshold: z.number().positive(),
  revision: z.number().int().nonnegative(),
  enforce_since: unreleasedCopyTimestamp().nullable(),
} satisfies PlatformResponseShape<GeneratedUnreleasedCopyEffectiveSettings>)

const unreleasedCopySettingsRevisionSchema = z.object({
  revision: z.number().int().positive(),
  parent_revision: z.number().int().nonnegative(),
  settings: z.object({ mode: unreleasedCopyModeSchema, threshold: z.number().positive() }),
  reason: z.string(),
  actor: z.string(),
  created_at: unreleasedCopyTimestamp(),
} satisfies PlatformResponseShape<GeneratedUnreleasedCopySettingsRevision>)

export const unreleasedCopySettingsSchema = z.object({
  effective: unreleasedCopyEffectiveSettingsSchema,
  history: z.array(unreleasedCopySettingsRevisionSchema),
  runtime: unreleasedCopyRuntimeSchema.nullable(),
} satisfies PlatformResponseShape<GeneratedUnreleasedCopySettingsResponse>)

export const unreleasedCopySettingsRevisionResponseSchema =
  unreleasedCopySettingsRevisionSchema

export const unreleasedCopyOverviewSchema = z.object({
  effective: unreleasedCopyEffectiveSettingsSchema,
  coverage: unreleasedCopyCoverageSchema,
  runtime: unreleasedCopyRuntimeSchema.nullable(),
  flagged: z.array(unreleasedCopySummarySchema).max(50),
  near_misses: z.array(unreleasedCopySummarySchema).max(25).default([]),
} satisfies PlatformResponseShape<GeneratedUnreleasedCopyOverview>)

export const applyUnreleasedCopySettingsInputSchema = z.object({
  expectedRevision: z.number().int().nonnegative(),
  mode: unreleasedCopyModeSchema,
  threshold: z.number().positive().max(100000),
  reason: auditReasonSchema(8),
  confirmation: z.string(),
})

export const unreleasedCopySignalInputSchema = z.object({
  agentId: z.string().uuid(),
  live: z.boolean().default(false),
})

export const unreleasedCopySignalsInputSchema = z.object({
  flaggedOnly: z.boolean().default(true),
  minScore: z.number().min(0).default(0),
  limit: z.number().int().min(1).max(200).default(50),
  offset: z.number().int().min(0).default(0),
})

export const quorumIntegrityInputSchema = z.object({
  benchVersion: z.number().int().positive().optional(),
  minSpread: z.number().min(0).max(1).default(0.15),
  tightPairGap: z.number().min(0).max(1).default(0.03),
  minSharedQuorums: z.number().int().min(1).max(1000).default(3),
  limit: z.number().int().min(1).max(200).default(50),
})

export const quorumIntegrityScoreSchema = z.object({
  validator_hotkey: z.string(),
  run_id: z.string(),
  composite: z.number(),
  transcript_declared: z.boolean(),
})

export const quorumIntegrityWideSpreadSchema = z.object({
  agent_id: z.string().uuid(),
  agent_name: z.string(),
  miner_hotkey: z.string(),
  agent_status: z.string(),
  kind: z.enum(['single_outlier', 'broad_spread']),
  spread: z.number().nonnegative(),
  median_composite: z.number(),
  min_composite: z.number(),
  max_composite: z.number(),
  outlier_validator_hotkey: z.string().nullable(),
  outlier_direction: z.enum(['high', 'low']).nullable(),
  scores: z.array(quorumIntegrityScoreSchema),
})

export const quorumIntegrityValidatorSummarySchema = z.object({
  validator_hotkey: z.string(),
  quorum_count: z.number().int().nonnegative(),
  outlier_high_count: z.number().int().nonnegative(),
  outlier_low_count: z.number().int().nonnegative(),
  mean_signed_deviation: z.number(),
  transcript_declared_count: z.number().int().nonnegative(),
})

export const quorumIntegritySuspiciousPairSchema = z.object({
  validator_a: z.string(),
  validator_b: z.string(),
  shared_quorums: z.number().int().nonnegative(),
  tight_pair_distant_third_count: z.number().int().nonnegative(),
  pair_higher_count: z.number().int().nonnegative(),
  pair_lower_count: z.number().int().nonnegative(),
  mean_pair_gap: z.number().nonnegative(),
})

export const quorumIntegrityTranscriptCoverageSchema = z.object({
  total_scores: z.number().int().nonnegative(),
  declared_count: z.number().int().nonnegative(),
  missing_count: z.number().int().nonnegative(),
  coverage_ratio: z.number().min(0).max(1),
})

export const quorumIntegritySchema = z.object({
  bench_version: z.number().int().positive(),
  quorum_size: z.number().int().positive(),
  min_spread: z.number().nonnegative(),
  tight_pair_gap: z.number().nonnegative(),
  min_shared_quorums: z.number().int().positive(),
  quorums_analyzed: z.number().int().nonnegative(),
  wide_spread_quorum_count: z.number().int().nonnegative(),
  single_outlier_count: z.number().int().nonnegative(),
  broad_spread_count: z.number().int().nonnegative(),
  wide_spread_quorums: z.array(quorumIntegrityWideSpreadSchema),
  validator_summaries: z.array(quorumIntegrityValidatorSummarySchema),
  suspicious_pairs: z.array(quorumIntegritySuspiciousPairSchema),
  transcript_coverage: quorumIntegrityTranscriptCoverageSchema,
})

export const transcriptMirrorSettingsRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  enabled: z.boolean(),
  reason: z.string(),
  actor: z.string(),
  created_at: z.string().nullable(),
})

export const transcriptMirrorSettingsSchema = z.object({
  current: transcriptMirrorSettingsRevisionSchema,
  history: z.array(transcriptMirrorSettingsRevisionSchema),
})
