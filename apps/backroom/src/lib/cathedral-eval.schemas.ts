import { z } from 'zod'

// Cathedral eval offload (docs/design/cathedral-eval-offload.md): SN118 scored
// evals in Cathedral (SN94) AMD SEV-SNP rooms, verified by Platform on ingest
// and by validators offline. Mirrors apps/platform/ditto/api_models/
// cathedral_eval.py. Platform stays the authority on every value and refusal;
// these schemas only shape what Backroom passes through.

const timestamp = z.string()
const sha256 = z.string().regex(/^[0-9a-f]{64}$/)
const mode = z.enum(['off', 'shadow', 'canary', 'cutover'])
const verdict = z.enum(['verified', 'rejected'])
const leaseStatus = z.enum([
  'issued',
  'running',
  'submitted',
  'verified',
  'rejected',
  'infra_failed',
  'expired',
  'requeued',
])
const purpose = z.enum(['shadow', 'canary', 'cutover'])

export const cathedralEvalSettingsValuesSchema = z.object({
  mode,
  canary_agent_ids: z.array(z.string().uuid()).max(64),
  max_concurrent_rooms: z.number().int().min(0).max(64),
  dedicated_hotel_id: z.string().min(1).max(128).nullable(),
  validator_fallback: z.boolean(),
  fallback_after_minutes: z.number().int().min(1).max(10080),
  score_diff_z: z.number().gt(0).max(10),
  runner_policy: z.record(z.string(), z.unknown()).nullable(),
  shadow_sample_per_hour: z.number().int().min(0).max(120),
  replicates_per_agent: z.number().int().min(1).max(3),
})

export const cathedralEvalSettingsViewSchema = z.object({
  settings: cathedralEvalSettingsValuesSchema,
  defaults: cathedralEvalSettingsValuesSchema,
  version: z.number().int(),
  updated_by: z.string().nullable().optional(),
  updated_at: timestamp.nullable().optional(),
  runner_policy_digest: z.string().nullable().optional(),
  room_command_sha256: z.string().nullable().optional(),
  confirmation_hint: z.string(),
})

const auditRowSchema = z.object({
  id: z.number().int(),
  version: z.number().int(),
  actor: z.string(),
  reason: z.string(),
  before: z.record(z.string(), z.unknown()),
  after: z.record(z.string(), z.unknown()),
  created_at: timestamp,
})

export const cathedralEvalSettingsAuditSchema = z.object({
  items: z.array(auditRowSchema),
  count: z.number().int(),
  limit: z.number().int(),
  offset: z.number().int(),
})

const attestationRowSchema = z.object({
  id: z.number().int(),
  lease_id: z.string(),
  agent_id: z.string(),
  bench_version: z.number().int(),
  purpose,
  bundle_sha256: z.string(),
  platform_verdict: verdict,
  rejection_code: z.string().nullable().optional(),
  detail: z.string().nullable().optional(),
  verifier_package_version: z.string(),
  composite: z.number().nullable().optional(),
  composite_stderr: z.number().nullable().optional(),
  cost_usd: z.number().nullable().optional(),
  wall_ms: z.number().int().nullable().optional(),
  hotel: z.string().nullable().optional(),
  measurement: z.string().nullable().optional(),
  tenancy: z.string().nullable().optional(),
  validator_verified: z.number().int(),
  validator_rejected: z.number().int(),
  created_at: timestamp,
})

export const cathedralAttestationPageSchema = z.object({
  items: z.array(attestationRowSchema),
  count: z.number().int(),
  limit: z.number().int(),
  offset: z.number().int(),
})

export const cathedralAttestationDetailSchema = z.object({
  attestation: attestationRowSchema,
  lease: z.record(z.string(), z.unknown()),
  runner_policy: z.record(z.string(), z.unknown()),
  statement: z.record(z.string(), z.unknown()).nullable().optional(),
  validator_verdicts: z.array(
    z.object({
      validator_hotkey: z.string(),
      verdict,
      code: z.string().nullable().optional(),
      protocol: z.number().int().nullable().optional(),
      reported_at: timestamp,
    }),
  ),
  bundle_bytes: z.number().int(),
})

export const cathedralShadowDiffsSchema = z.object({
  summary: z.object({
    n_agents: z.number().int(),
    n_within: z.number().int(),
    pct_within: z.number().nullable().optional(),
    mean_diff: z.number().nullable().optional(),
    mean_diff_ci95: z.tuple([z.number(), z.number()]).nullable().optional(),
    verifier_disagreements: z.number().int(),
    score_diff_z: z.number(),
  }),
  rows: z.array(
    z.object({
      agent_id: z.string(),
      bench_version: z.number().int(),
      cathedral_composite: z.number(),
      cathedral_stderr: z.number(),
      validator_median_composite: z.number(),
      validator_stderr: z.number(),
      validator_scores: z.number().int(),
      diff: z.number(),
      z: z.number().nullable().optional(),
      within: z.boolean(),
    }),
  ),
  count: z.number().int(),
  limit: z.number().int(),
  offset: z.number().int(),
})

export const cathedralVerifierFleetSchema = z.object({
  required_protocol: z.number().int(),
  required_mode: z.literal('enforce'),
  live_validators: z.number().int(),
  live_supporting: z.number().int(),
  live_enforcing: z.number().int(),
  fleet_ready: z.boolean(),
  rows: z.array(
    z.object({
      validator_hotkey: z.string(),
      verified: z.number().int(),
      rejected: z.number().int(),
      disagreements: z.number().int(),
      last_reported_at: timestamp.nullable().optional(),
      last_report_protocol: z.number().int().nullable().optional(),
      heartbeat_protocol: z.number().int().nullable().optional(),
      heartbeat_seen_at: timestamp.nullable().optional(),
      verifier_mode: z.string().nullable().optional(),
      supports_verifier: z.boolean(),
      cutover_ready: z.boolean(),
    }),
  ),
})

export const cathedralLeasePageSchema = z.object({
  items: z.array(
    z.object({
      lease_id: z.string(),
      agent_id: z.string(),
      miner_hotkey: z.string(),
      bench_version: z.number().int(),
      seed: z.number().int(),
      replicate: z.number().int(),
      purpose,
      status: leaseStatus,
      weight_eligible: z.boolean(),
      worker_id: z.string(),
      dueling_season_id: z.string().nullable().optional(),
      issued_at: z.number().int(),
      deadline: z.number().int(),
      failure_code: z.string().nullable().optional(),
      failure_detail: z.string().nullable().optional(),
      created_at: timestamp,
      finished_at: timestamp.nullable().optional(),
    }),
  ),
  count: z.number().int(),
  limit: z.number().int(),
  offset: z.number().int(),
})

// ─── MCP inputs ──────────────────────────────────────────────────────────────

const page = {
  limit: z.number().int().min(1).max(200).default(50),
  offset: z.number().int().min(0).default(0),
}

export const cathedralSettingsInputSchema = z.object({
  auditLimit: z.number().int().min(0).max(50).default(0),
  auditOffset: z.number().int().min(0).default(0),
})

export const cathedralAttestationsInputSchema = z.object({
  status: verdict.optional(),
  code: z.string().regex(/^[a-z][a-z0-9_]{0,63}$/).optional(),
  agentId: z.string().uuid().optional(),
  ...page,
})

export const cathedralAttestationInputSchema = z.object({
  bundleSha256: sha256,
})

export const cathedralShadowDiffsInputSchema = z.object({ ...page })

export const cathedralLeasesInputSchema = z.object({
  status: leaseStatus.optional(),
  agentId: z.string().uuid().optional(),
  ...page,
})

export const setCathedralEvalSettingsInputSchema = z.object({
  expectedVersion: z.number().int().min(0),
  settings: cathedralEvalSettingsValuesSchema.partial(),
  // Operator reasons are bounded below only (Platform rule).
  reason: z.string().trim().min(8),
  confirmation: z.string().min(1).max(128),
})

export type CathedralEvalSettingsView = z.infer<typeof cathedralEvalSettingsViewSchema>
