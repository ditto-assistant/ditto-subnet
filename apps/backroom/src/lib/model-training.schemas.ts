import { z } from 'zod'
import { auditReasonSchema } from './admin.schemas'

// SN118 model_training (Data + Methodology + Verified Weights) competition.
// Mirrors apps/platform/ditto/api_models/model_training.py.

const uuid = z.string().uuid()
const ss58 = z.string().regex(/^[1-9A-HJ-NP-Za-km-z]{47,48}$/)
const revision = z.string().regex(/^[0-9a-f]{40}$/)
const baseId = z.string().regex(/^[a-z0-9][a-z0-9._-]{0,63}$/)
const hfRepo = z
  .string()
  .regex(/^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$/)
const MIB = 1024 ** 2
const GIB = 1024 ** 3

export const MODEL_TRAINING_MODES = ['off', 'shadow', 'enforce'] as const
export const MODEL_TRAINING_ROLES = ['executor', 'cpm', 'docpointer', 'tools_head'] as const
export const MODEL_TRAINING_SUBMISSION_STATUSES = [
  'screening', 'queued', 'scored', 'rejected', 'superseded',
] as const
export const MODEL_TRAINING_ADMISSION_FEE_MODES = ['off', 'ditto_credits'] as const
// DITTO-3938 verification lanes (Lane 1 optimistic eval-first, Lane 2 attested).
export const MODEL_TRAINING_VERIFICATION_MODES = [
  'spot_check_then_full_crown', 'spot_check_only', 'full_retrain',
] as const
export const MODEL_TRAINING_VERIFICATION_LANES = ['retrain', 'optimistic', 'attested'] as const
export const MODEL_TRAINING_VERIFICATION_STATUSES = [
  'not_required', 'pending', 'verified', 'skipped', 'failed',
] as const
export const MODEL_TRAINING_WORK_KINDS = [
  'train_and_eval', 'eval_only', 'verify_spot_check', 'verify_full_retrain',
] as const

export const ROTATE_MODEL_TRAINING_SEASON_CONFIRMATION = 'ROTATE MODEL TRAINING SEASON'
export const RESCORE_MODEL_TRAINING_CONFIRMATION = 'RESCORE MODEL TRAINING SUBMISSION'
export const REJECT_MODEL_TRAINING_CONFIRMATION = 'REJECT MODEL TRAINING SUBMISSION'

export function modelTrainingSettingsConfirmation(mode: string) {
  return `APPLY MODEL TRAINING COMPETITION ${mode.toUpperCase()}`
}

const modelTrainingBaseSchema = z.object({
  base_id: baseId,
  target_role: z.enum(MODEL_TRAINING_ROLES),
  hf_repo: hfRepo,
  revision,
  parameters: z.number().int().min(1),
  architectures: z.array(z.string()).min(1).max(4),
  lora_target_modules: z.array(z.string()).min(1).max(32),
})

const attestationKeySchema = z.object({
  kid: z.string().regex(/^[A-Za-z0-9._-]{1,64}$/),
  issuer: z.string().regex(/^[A-Za-z0-9._:/-]{1,128}$/),
  public_key: z.string().regex(/^[0-9a-f]{64}$/),
  not_after: z.number().int().nonnegative().nullable().optional(),
})

export const modelTrainingSettingsSchema = z
  .object({
    mode: z.enum(MODEL_TRAINING_MODES),
    base_allowlist: z.array(modelTrainingBaseSchema).min(1).max(8),
    max_lora_rank: z.number().int().min(4).max(256),
    max_total_steps: z.number().int().min(10).max(20_000),
    max_stages: z.number().int().min(1).max(8),
    max_seq_len: z.number().int().min(512).max(131_072),
    max_dataset_bytes: z.number().int().min(MIB).max(4 * GIB),
    max_examples: z.number().int().min(10).max(500_000),
    max_total_bytes: z.number().int().min(MIB).max(16 * GIB),
    max_dataset_overlap: z.number().min(0).max(1),
    upload_cooldown_seconds: z.number().int().min(60).max(7 * 86_400),
    require_ditto_account_link: z.boolean(),
    admission_fee_mode: z.enum(MODEL_TRAINING_ADMISSION_FEE_MODES),
    admission_fee_microusd: z.number().int().min(0).max(100_000_000),
    season_days: z.number().int().min(1).max(60),
    crown_margin: z.number().min(0).max(1),
    min_crown_z: z.number().min(0).max(10),
    min_kl_tok: z.number().min(0).max(10),
    max_kl_tok: z.number().min(0.001).max(20),
    max_recitation_share: z.number().min(0).max(1),
    embargo_hours: z.number().int().min(0).max(8_760),
    rank_shares: z.array(z.number().min(0).max(1)).min(1).max(16),
    bench_version: z.number().int().min(1).max(999),
    lease_ttl_seconds: z.number().int().min(600).max(86_400),
    max_attempts: z.number().int().min(1).max(20),
    optimistic_eval_enabled: z.boolean(),
    verification_mode: z.enum(MODEL_TRAINING_VERIFICATION_MODES),
    audit_sample_rate: z.number().min(0).max(1),
    repro_score_tolerance: z.number().min(0).max(1),
    repro_max_kl_tok: z.number().min(0).max(20),
    pol_segments: z.number().int().min(1).max(8),
    pol_max_segment_steps: z.number().int().min(10).max(1_000),
    pol_min_cosine: z.number().min(0).max(1),
    pol_max_rel_l2: z.number().min(0).max(10),
    pol_max_loss_delta: z.number().min(0).max(10),
    fraud_cooldown_seconds: z.number().int().min(0).max(365 * 86_400),
    attested_sandbox_enabled: z.boolean(),
    attestation_public_keys: z.array(attestationKeySchema).max(8),
    attestation_image_allowlist: z.array(z.string().regex(/^sha256:[0-9a-f]{64}$/)).max(16),
  })
  .superRefine((s, ctx) => {
    const baseIds = s.base_allowlist.map((b) => b.base_id)
    if (new Set(baseIds).size !== baseIds.length) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['base_allowlist'],
        message: 'base_allowlist must not contain duplicate base_id values',
      })
    }
    if (s.min_kl_tok > s.max_kl_tok) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['min_kl_tok'],
        message: 'min_kl_tok must be <= max_kl_tok',
      })
    }
    if (s.max_dataset_bytes > s.max_total_bytes) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['max_dataset_bytes'],
        message: 'max_dataset_bytes must be <= max_total_bytes',
      })
    }
    const shareSum = s.rank_shares.reduce((acc, v) => acc + v, 0)
    if (shareSum <= 0.0 || shareSum > 1.0 + 1e-9) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['rank_shares'],
        message: `rank_shares must sum to a value in (0, 1] (got ${shareSum})`,
      })
    }
    const kids = s.attestation_public_keys.map((k) => k.kid)
    if (new Set(kids).size !== kids.length) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['attestation_public_keys'],
        message: 'attestation_public_keys must not repeat a kid',
      })
    }
    if (
      s.attested_sandbox_enabled &&
      (s.attestation_public_keys.length === 0 || s.attestation_image_allowlist.length === 0)
    ) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['attested_sandbox_enabled'],
        message:
          'attested_sandbox_enabled requires at least one attestation_public_keys entry and one attestation_image_allowlist digest',
      })
    }
    if (s.admission_fee_mode === 'ditto_credits') {
      if (!s.require_ditto_account_link) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          path: ['require_ditto_account_link'],
          message: "admission_fee_mode='ditto_credits' requires require_ditto_account_link=true",
        })
      }
      if (s.admission_fee_microusd <= 0) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          path: ['admission_fee_microusd'],
          message: "admission_fee_mode='ditto_credits' requires admission_fee_microusd > 0",
        })
      }
    }
  })

export const modelTrainingSettingsRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  scope: z.string(),
  settings: modelTrainingSettingsSchema,
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
  checksum: z.string(),
  settings_valid: z.boolean().optional(),
})

export const modelTrainingSettingsControlSchema = z.object({
  current: z.array(modelTrainingSettingsRevisionSchema),
  history: z.array(modelTrainingSettingsRevisionSchema),
  default: modelTrainingSettingsSchema,
  effective: z.object({
    revision: z.number().int().nonnegative(),
    settings: modelTrainingSettingsSchema,
    checksum: z.string(),
    source: z.enum(['revision', 'default']),
    settings_valid: z.boolean().optional(),
  }),
})

export const setModelTrainingSettingsInputSchema = z
  .object({
    expectedRevision: z.number().int().nonnegative(),
    settings: modelTrainingSettingsSchema,
    reason: auditReasonSchema(8),
    confirmation: z.string(),
  })
  .superRefine((input, context) => {
    const expected = modelTrainingSettingsConfirmation(input.settings.mode)
    if (input.confirmation !== expected) {
      context.addIssue({
        code: 'custom',
        message: `confirmation must be exactly ${expected}`,
        path: ['confirmation'],
      })
    }
  })

export const listModelTrainingSubmissionsInputSchema = z.object({
  hotkey: ss58.optional(),
  status: z.enum(MODEL_TRAINING_SUBMISSION_STATUSES).optional(),
  limit: z.number().int().min(1).max(200).default(50),
  offset: z.number().int().min(0).default(0),
})

export const modelTrainingSubmissionIdInputSchema = z.object({
  submissionId: uuid,
})

export const modelTrainingRunIdInputSchema = z.object({
  runId: uuid,
})

export const rescoreModelTrainingInputSchema = z.object({
  submissionId: uuid,
  expectedStatus: z.enum(MODEL_TRAINING_SUBMISSION_STATUSES),
  reason: auditReasonSchema(8),
  confirmation: z.literal(RESCORE_MODEL_TRAINING_CONFIRMATION),
})

export const rejectModelTrainingInputSchema = z.object({
  submissionId: uuid,
  expectedStatus: z.enum(MODEL_TRAINING_SUBMISSION_STATUSES),
  reason: auditReasonSchema(8),
  confirmation: z.literal(REJECT_MODEL_TRAINING_CONFIRMATION),
})

export const rotateModelTrainingSeasonInputSchema = z.object({
  reason: auditReasonSchema(8),
  confirmation: z.literal(ROTATE_MODEL_TRAINING_SEASON_CONFIRMATION),
  promoteLeaderToKing: z.boolean().default(true),
})

// Loose response schemas (forward-compatible reads; Platform owns bounds).
export const modelTrainingSeasonSchema = z.record(z.string(), z.unknown())
export const modelTrainingSubmissionListSchema = z.object({
  submissions: z.array(z.record(z.string(), z.unknown())),
  counts_by_status: z.record(z.string(), z.number()),
  total: z.number().int().nonnegative().optional(),
})
export const modelTrainingSubmissionDetailSchema = z.record(z.string(), z.unknown())
export const modelTrainingRunDetailSchema = z.record(z.string(), z.unknown())
export const modelTrainingBoardSchema = z.record(z.string(), z.unknown())
export const modelTrainingScorerStatusSchema = z.record(z.string(), z.unknown())
