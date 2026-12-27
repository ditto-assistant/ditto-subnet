import '@tanstack/react-start/server-only'
import type { components as PlatformComponents } from '../generated/platform-api'
import {
  getUploadCreditsInputSchema,
  grantUploadCreditInputSchema,
  uploadCreditGrantListSchema,
  uploadCreditGrantSchema,
  uploadCreditPreviewSchema,
} from '../lib/upload-credit.schemas'
import { operatorProofConfigured, platformAdminRequest } from './ditto.server'

const BASE = '/api/v1/admin/upload-credits'

/** One upload: whether it can get a credit. No upload: every credit granted. */
export async function fetchUploadCredits(raw: unknown) {
  const input = getUploadCreditsInputSchema.parse(raw)
  if (input.agentId) {
    return uploadCreditPreviewSchema.parse(
      await platformAdminRequest(`${BASE}/${input.agentId.toLowerCase()}`),
    )
  }
  return uploadCreditGrantListSchema.parse(
    await platformAdminRequest(`${BASE}?limit=${input.limit}&offset=${input.offset}`),
  )
}

export async function grantUploadCredit(actor: string, raw: unknown) {
  const input = grantUploadCreditInputSchema.parse(raw)
  return uploadCreditGrantSchema.parse(
    await platformAdminRequest(`${BASE}/${input.agentId.toLowerCase()}`, {
      method: 'POST',
      actor,
      // Platform records whether the signed-in operator was proved.
      operatorProof: operatorProofConfigured(),
      body: {
        actor,
        reason: input.reason,
        expected_sha256: input.expectedSha256.toLowerCase(),
        confirmation: input.confirmation,
      } satisfies PlatformComponents['schemas']['UploadCreditGrantRequest'],
    }),
  )
}
