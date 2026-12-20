import { z } from 'zod'

export const BUYBACK_MODES = ['off', 'shadow', 'enforce'] as const
export const BURN_ACTIONS = ['burn_alpha', 'recycle_alpha'] as const

const HEX_HASH_PATTERN = /^0x[0-9a-fA-F]{64}$/
const SS58_PATTERN = /^[1-9A-HJ-NP-Za-km-z]{32,64}$/

export const submissionFeeBuybackPolicySchema = z
  .object({
    mode: z.enum(BUYBACK_MODES).default('off'),
    buyback_burn_bps: z.number().int().min(0).max(10_000).default(0),
    buyback_burn_pct: z.number().min(0).max(100).optional(),
    burn_action: z.enum(BURN_ACTIONS).default('burn_alpha'),
    include_readmissions: z.boolean().default(true),
    min_sweep_rao: z.number().int().min(1).max(1_000_000_000_000).default(100_000_000),
    max_sweep_rao: z.number().int().min(1).max(10_000_000_000_000).default(10_000_000_000),
    max_slippage_bps: z.number().int().min(10).max(1500).default(200),
    sweep_cadence_hours: z.number().int().min(1).max(720).default(24),
    target_netuid: z.number().int().min(1).max(65535).default(118),
  })
  .superRefine((policy, ctx) => {
    if (policy.max_sweep_rao < policy.min_sweep_rao) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['max_sweep_rao'],
        message: 'max_sweep_rao must be >= min_sweep_rao',
      })
    }
    if (policy.mode === 'enforce' && policy.buyback_burn_bps === 0) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['buyback_burn_bps'],
        message: "mode='enforce' requires buyback_burn_bps > 0",
      })
    }
  })

export const submissionFeeBuybackRevisionSchema = z.object({
  revision: z.number().int().nonnegative(),
  parent_revision: z.number().int().nonnegative(),
  policy: submissionFeeBuybackPolicySchema,
  reason: z.string(),
  actor: z.string(),
  created_at: z.string().nullable(),
})

export const submissionFeeBuybackReceiptSchema = z.object({
  execution_id: z.string().uuid(),
  policy_revision: z.number().int().nonnegative(),
  burn_action: z.enum(BURN_ACTIONS),
  target_netuid: z.number().int().min(1),
  tao_spent_rao: z.number().int().positive(),
  alpha_burned_rao: z.number().int().positive(),
  block_number: z.number().int().positive(),
  block_hash: z.string(),
  extrinsic_index: z.number().int().nonnegative(),
  extrinsic_hash: z.string(),
  executor_coldkey: z.string(),
  note: z.string(),
  actor: z.string(),
  created_at: z.string(),
})

export const submissionFeeBuybackAccountingSchema = z.object({
  generated_at: z.string(),
  deposit_address: z.string(),
  accrual_start_at: z.string().nullable().optional(),
  historical_excluded_fees_rao: z.number().int().nonnegative().optional(),
  upload_fees_rao: z.number().int().nonnegative(),
  readmission_fees_rao: z.number().int().nonnegative(),
  gross_eligible_fees_rao: z.number().int().nonnegative(),
  buyback_burn_bps: z.number().int().min(0).max(10_000),
  buyback_burn_pct: z.number().min(0).max(100),
  target_buyback_rao: z.number().int().nonnegative(),
  executed_tao_rao: z.number().int().nonnegative(),
  pending_obligation_rao: z.number().int().nonnegative(),
  total_alpha_burned_rao: z.number().int().nonnegative(),
  receipt_count: z.number().int().nonnegative(),
  last_execution_at: z.string().nullable().optional(),
})

export const submissionFeeBuybackControlSchema = z.object({
  current: submissionFeeBuybackRevisionSchema,
  history: z.array(submissionFeeBuybackRevisionSchema),
  accounting: submissionFeeBuybackAccountingSchema,
  recent_receipts: z.array(submissionFeeBuybackReceiptSchema),
})

export const submissionFeeBuybackSweepPreviewSchema = z.object({
  generated_at: z.string(),
  policy_revision: z.number().int().nonnegative(),
  mode: z.enum(BUYBACK_MODES),
  buyback_burn_bps: z.number().int().min(0).max(10_000),
  buyback_burn_pct: z.number().min(0).max(100),
  burn_action: z.enum(BURN_ACTIONS),
  target_netuid: z.number().int().min(1),
  deposit_address: z.string(),
  max_slippage_bps: z.number().int().min(10).max(1500),
  pending_obligation_rao: z.number().int().nonnegative(),
  sweep_amount_rao: z.number().int().nonnegative(),
  remaining_obligation_rao: z.number().int().nonnegative(),
  capped_by_max_sweep: z.boolean(),
  eligible_to_execute: z.boolean(),
  blocked_reason: z.string().nullable().optional(),
})

export const getSubmissionFeeBuybackInputSchema = z.object({
  historyLimit: z.number().int().min(0).max(100).default(0),
  receiptLimit: z.number().int().min(0).max(100).default(25),
})

export const setSubmissionFeeBuybackInputSchema = z.object({
  expectedRevision: z.number().int().nonnegative(),
  policy: submissionFeeBuybackPolicySchema,
  reason: z.string().trim().min(8),
  confirmation: z.string().trim().min(1).max(200),
})

export const recordSubmissionFeeBuybackReceiptInputSchema = z.object({
  burnAction: z.enum(BURN_ACTIONS).default('burn_alpha'),
  targetNetuid: z.number().int().min(1).max(65535).default(118),
  taoSpentRao: z.number().int().positive(),
  alphaBurnedRao: z.number().int().positive(),
  blockNumber: z.number().int().positive(),
  blockHash: z.string().trim().regex(HEX_HASH_PATTERN),
  extrinsicIndex: z.number().int().min(0).max(100_000),
  extrinsicHash: z.string().trim().regex(HEX_HASH_PATTERN),
  executorColdkey: z.string().trim().regex(SS58_PATTERN),
  note: z.string().trim().min(4),
  confirmation: z.string().trim().min(1).max(200),
})

export function submissionFeeBuybackConfirmation(
  mode: (typeof BUYBACK_MODES)[number],
  buybackBurnBps: number,
  burnAction: (typeof BURN_ACTIONS)[number],
  includeReadmissions = true,
) {
  const readmissions = includeReadmissions ? 'ON' : 'OFF'
  return `SET SUBMISSION FEE BUYBACK ${mode.toUpperCase()} ${buybackBurnBps}BPS ${burnAction.toUpperCase()} READMISSIONS:${readmissions}`
}

export function recordBuybackReceiptConfirmation(
  taoSpentRao: number,
  alphaBurnedRao: number,
  blockNumber: number,
) {
  return `RECORD SUBMISSION FEE BUYBACK RECEIPT ${taoSpentRao} ${alphaBurnedRao} ${blockNumber}`
}

export type SubmissionFeeBuybackControl = z.infer<
  typeof submissionFeeBuybackControlSchema
>
export type SubmissionFeeBuybackSweepPreview = z.infer<
  typeof submissionFeeBuybackSweepPreviewSchema
>
