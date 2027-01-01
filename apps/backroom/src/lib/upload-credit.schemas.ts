import { z } from 'zod'
import type { components as PlatformComponents } from '../generated/platform-api'

type PlatformResponseShape<Response extends object> = {
  [Field in keyof Response]-?: z.ZodType<Response[Field]>
}

type Schemas = PlatformComponents['schemas']

export const uploadCreditConfirmation = (agentId: string) => `CREDIT ${agentId.toLowerCase()}`

export const uploadCreditGrantSchema = z.object({
  original_agent_id: z.string().uuid(),
  original_agent_name: z.string(),
  miner_hotkey: z.string(),
  miner_coldkey: z.string(),
  original_amount_rao: z.number().int().nonnegative(),
  reason: z.string(),
  granted_by: z.string(),
  // Anything but verified / automated_sla_policy: granted_by is only the name the request gave.
  operator_proof: z.enum([
    'verified',
    'missing',
    'invalid',
    'unavailable',
    'automated_sla_policy',
  ]),
  granted_at: z.string(),
  state: z.enum(['unspent', 'spent', 'expired']),
  expires_at: z.string(),
  spent_agent_id: z.string().uuid().nullable().default(null),
  upload_flags: z.string(),
} satisfies PlatformResponseShape<Schemas['UploadCreditGrantView']>)

export const uploadCreditGrantListSchema = z.object({
  grants: z.array(uploadCreditGrantSchema),
  generated_at: z.string(),
} satisfies PlatformResponseShape<Schemas['UploadCreditGrantList']>)

export const uploadCreditPreviewSchema = z.object({
  original_agent_id: z.string().uuid(),
  original_agent_name: z.string(),
  agent_status: z.string(),
  score_count: z.number().int().nonnegative(),
  submitted_at: z.string(),
  artifact_sha256: z.string(),
  miner_hotkey: z.string(),
  miner_coldkey: z.string().nullable(),
  original_amount_rao: z.number().int().nullable(),
  can_grant: z.boolean(),
  refusal: z.enum(['no_recorded_payment', 'already_granted', 'hotkey_banned']).nullable(),
  confirmation: z.string(),
  expires_after_days: z.number().int().positive(),
  grant: uploadCreditGrantSchema.nullable().default(null),
  generated_at: z.string(),
} satisfies PlatformResponseShape<Schemas['UploadCreditPreview']>)

export const getUploadCreditsInputSchema = z.object({
  agentId: z.string().uuid().optional(),
  limit: z.number().int().min(1).max(200).default(50),
  offset: z.number().int().min(0).max(100_000).default(0),
})

export const grantUploadCreditInputSchema = z
  .object({
    agentId: z.string().uuid(),
    expectedSha256: z.string().regex(/^[0-9a-fA-F]{64}$/),
    reason: z.string().trim().min(8),
    confirmation: z.string().max(80),
  })
  .superRefine((input, context) => {
    if (input.confirmation !== uploadCreditConfirmation(input.agentId)) {
      context.addIssue({
        code: 'custom',
        path: ['confirmation'],
        message: 'confirmation does not match the selected upload',
      })
    }
  })
