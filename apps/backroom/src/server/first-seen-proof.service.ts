import '@tanstack/react-start/server-only'
import {
  firstSeenProofInputSchema,
  firstSeenProofResponseSchema,
} from '../lib/first-seen-proof.schemas'
import { platformAdminRequest } from './ditto.server'

export async function fetchFirstSeenProof(raw: unknown) {
  const input = firstSeenProofInputSchema.parse(raw)
  const params = new URLSearchParams()
  if (input.artifactId) params.set('artifact_id', input.artifactId)
  if (input.sourceSha256) params.set('source_sha256', input.sourceSha256)
  if (input.treeSha256) params.set('tree_sha256', input.treeSha256)
  if (input.lane) params.set('lane', input.lane)
  if (input.checkpointId !== undefined) {
    params.set('checkpoint_id', String(input.checkpointId))
  }
  if (input.limit !== undefined) {
    params.set('limit', String(input.limit))
  }
  return firstSeenProofResponseSchema.parse(
    await platformAdminRequest(`/api/v1/admin/first-seen/proof?${params.toString()}`),
  )
}
