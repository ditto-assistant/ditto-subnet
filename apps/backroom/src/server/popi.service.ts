import {
  decidePopiRewardInputSchema,
  getPopiEconomicsInputSchema,
  listPopiCapabilitiesInputSchema,
  listPopiEvaluationsInputSchema,
  listPopiImpactInputSchema,
  listPopiPendingCandidatesInputSchema,
  listPopiReadyToRewardInputSchema,
  listPopiReceiptAuditInputSchema,
  listPopiReceiptsInputSchema,
  mintPopiReceiptInputSchema,
  popiCapabilityPageSchema,
  popiCapabilityRowSchema,
  popiEconomicsSnapshotSchema,
  popiEvaluationPageSchema,
  popiEvaluationRowSchema,
  popiImpactPageSchema,
  popiImpactRowSchema,
  popiPendingCandidatePageSchema,
  popiReadyToRewardPageSchema,
  popiReceiptAuditPageSchema,
  popiReceiptPageSchema,
  popiReceiptRowSchema,
  popiSettingsViewSchema,
  popiStatusResponseSchema,
  popiTracksResponseSchema,
  recordPopiEvaluationInputSchema,
  recordPopiImpactInputSchema,
  retryPopiEvaluationInputSchema,
  revokePopiReceiptInputSchema,
  setPopiSettingsInputSchema,
  setSn118InfraCostsInputSchema,
  sn118InfraCostScheduleViewSchema,
  updatePopiReceiptInputSchema,
  updatePopiTrackInstructionsInputSchema,
  upsertPopiCapabilityInputSchema,
  type MergeProof,
} from '../lib/popi.schemas'
import { operatorProofConfigured, platformAdminRequest } from './ditto.server'

const BASE = '/api/v1/admin/popi'

/**
 * Every PoPI write goes through here, whether it came from an MCP tool or a page,
 * so Platform can record the signed-in operator instead of a name in the body.
 */
function write(method: 'POST' | 'PUT', path: string, actor: string, body: object) {
  return platformAdminRequest(`${BASE}${path}`, {
    method,
    actor,
    operatorProof: operatorProofConfigured(),
    body: { ...body, actor },
  })
}

/** Signed like a write, so `operator_proof` shows whether writes would be verified. */
export async function fetchPopiStatus(actor: string) {
  return popiStatusResponseSchema.parse(
    await platformAdminRequest(`${BASE}/status`, {
      actor,
      operatorProof: operatorProofConfigured(),
    }),
  )
}

export async function fetchPopiEconomics(rawInput: unknown = {}) {
  const input = getPopiEconomicsInputSchema.parse(rawInput)
  const params = new URLSearchParams({ window: input.window })
  if (input.since) params.set('since', input.since)
  if (input.until) params.set('until', input.until)
  if (input.tao_usd !== undefined) params.set('tao_usd', String(input.tao_usd))
  return popiEconomicsSnapshotSchema.parse(
    await platformAdminRequest(`${BASE}/economics?${params}`),
  )
}

export async function fetchSn118InfraCosts() {
  return sn118InfraCostScheduleViewSchema.parse(
    await platformAdminRequest(`${BASE}/infra-costs`),
  )
}

export async function setSn118InfraCosts(rawInput: unknown, actor: string) {
  const input = setSn118InfraCostsInputSchema.parse(rawInput)
  const payload = await write('PUT', '/infra-costs', actor, {
    expected_revision: input.expectedRevision,
    items: input.items,
    configured: input.configured,
    reason: input.reason,
    confirmation: input.confirmation,
  })
  return sn118InfraCostScheduleViewSchema.parse(payload)
}

export async function listPopiPendingCandidates(rawInput: unknown = {}) {
  const input = listPopiPendingCandidatesInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    limit: String(input.limit),
  })
  if (input.track) params.set('track', input.track)
  if (input.cursor) params.set('cursor', input.cursor)
  return popiPendingCandidatePageSchema.parse(
    await platformAdminRequest(`${BASE}/pending-candidates?${params}`),
  )
}

export async function fetchPopiTracks() {
  return popiTracksResponseSchema.parse(await platformAdminRequest(`${BASE}/tracks`))
}

export async function listPopiReceipts(rawInput: unknown = {}) {
  const input = listPopiReceiptsInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
    include_revoked: String(input.includeRevoked),
  })
  if (input.track) params.set('track', input.track)
  if (input.minerColdkey) params.set('miner_coldkey', input.minerColdkey)
  return popiReceiptPageSchema.parse(await platformAdminRequest(`${BASE}/receipts?${params}`))
}

export async function revokePopiReceipt(rawInput: unknown, actor: string) {
  const input = revokePopiReceiptInputSchema.parse(rawInput)
  return popiReceiptRowSchema.parse(
    await write('POST', `/receipts/${input.receiptId}/revoke`, actor, {
      reason: input.reason,
      confirmation: input.confirmation,
    }),
  )
}

export async function listPopiCapabilities(rawInput: unknown = {}) {
  const input = listPopiCapabilitiesInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
  })
  if (input.track) params.set('track', input.track)
  return popiCapabilityPageSchema.parse(
    await platformAdminRequest(`${BASE}/capabilities?${params}`),
  )
}

export async function listPopiEvaluations(rawInput: unknown = {}) {
  const input = listPopiEvaluationsInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
    include_superseded: String(input.includeSuperseded),
  })
  if (input.track) params.set('track', input.track)
  if (input.councilStatus) params.set('council_status', input.councilStatus)
  if (input.submissionId) params.set('submission_id', input.submissionId)
  if (input.minerColdkey) params.set('miner_coldkey', input.minerColdkey)
  return popiEvaluationPageSchema.parse(
    await platformAdminRequest(`${BASE}/evaluations?${params}`),
  )
}

export async function retryPopiEvaluation(rawInput: unknown, actor: string) {
  const input = retryPopiEvaluationInputSchema.parse(rawInput)
  const payload = await write('POST', `/evaluations/${input.evaluationId}/retry`, actor, {
    reason: input.reason,
    confirmation: input.confirmation,
  })
  return popiEvaluationRowSchema.parse(payload)
}

/** Decline the reward for accepted work, or undo that. */
export async function decidePopiReward(rawInput: unknown, actor: string) {
  const { evaluationId, featureSlug, publicReason, ...input } =
    decidePopiRewardInputSchema.parse(rawInput)
  const payload = await write('POST', `/evaluations/${evaluationId}/reward-decision`, actor, {
    ...input,
    ...(featureSlug ? { feature_slug: featureSlug } : {}),
    ...(publicReason ? { public_reason: publicReason } : {}),
  })
  return popiEvaluationRowSchema.parse(payload)
}

export async function upsertPopiCapability(rawInput: unknown, actor: string) {
  const input = upsertPopiCapabilityInputSchema.parse(rawInput)
  const payload = await write('POST', '/capabilities', actor, input)
  return popiCapabilityRowSchema.parse(payload)
}

export async function setPopiSettings(rawInput: unknown, actor: string) {
  const input = setPopiSettingsInputSchema.parse(rawInput)
  const current = popiSettingsViewSchema.parse(await platformAdminRequest(`${BASE}/settings`))
  let mergedTrackInstructions = current.settings.track_instructions
  if (input.settings.track_instructions) {
    const existing = current.settings.track_instructions ?? {}
    mergedTrackInstructions = { ...existing }
    for (const track of ['agent', 'generator', 'mac_runner_security'] as const) {
      const patch = input.settings.track_instructions[track]
      if (patch) {
        mergedTrackInstructions[track] = {
          ...(existing[track] ?? {}),
          ...patch,
        } as typeof existing.agent
      }
    }
  }
  const nextSettings = {
    ...current.settings,
    ...input.settings,
    ...(input.settings.impact_thresholds
      ? {
          impact_thresholds: {
            ...current.settings.impact_thresholds,
            // An earlier approval covered the earlier numbers, so it never
            // carries over to a patch that does not state its own approval.
            owner_confirmed: false,
            ...input.settings.impact_thresholds,
          },
        }
      : {}),
    ...(input.settings.contribution_policy
      ? {
          contribution_policy: {
            ...current.settings.contribution_policy,
            // As above: a changed number needs the owner's approval again.
            owner_confirmed: false,
            ...input.settings.contribution_policy,
          },
        }
      : {}),
    ...(mergedTrackInstructions !== undefined
      ? { track_instructions: mergedTrackInstructions }
      : {}),
  }
  const payload = await write('PUT', '/settings', actor, {
    expected_version: input.expectedVersion,
    settings: nextSettings,
    reason: input.reason,
    confirmation: input.confirmation,
    ...(input.contributionShareConfirmation !== undefined
      ? { contribution_share_confirmation: input.contributionShareConfirmation }
      : {}),
  })
  return popiSettingsViewSchema.parse(payload)
}

export async function updatePopiTrackInstructions(rawInput: unknown, actor: string) {
  const input = updatePopiTrackInstructionsInputSchema.parse(rawInput)
  const current = popiSettingsViewSchema.parse(await platformAdminRequest(`${BASE}/settings`))
  const existingTracks = current.settings.track_instructions ?? {}
  const existingTrack = existingTracks[input.track]
  const nextTrackInstruction = {
    ...(existingTrack ?? {}),
    ...input.instruction,
  }
  const nextSettings = {
    ...current.settings,
    ...(input.security_target_repos !== undefined
      ? { security_target_repos: input.security_target_repos }
      : {}),
    track_instructions: {
      ...existingTracks,
      [input.track]: nextTrackInstruction,
    },
  }
  const payload = await write('PUT', '/settings', actor, {
    expected_version: input.expectedVersion,
    settings: nextSettings,
    reason: input.reason,
    confirmation: input.confirmation,
  })
  return popiSettingsViewSchema.parse(payload)
}

export async function recordPopiEvaluation(rawInput: unknown, actor: string) {
  const input = recordPopiEvaluationInputSchema.parse(rawInput)
  const payload = await write('POST', '/evaluations', actor, input)
  return popiEvaluationRowSchema.parse(payload)
}

export async function listPopiImpact(rawInput: unknown = {}) {
  const input = listPopiImpactInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
    include_superseded: String(input.includeSuperseded),
  })
  if (input.submissionId) params.set('submission_id', input.submissionId)
  if (input.featureSlug) params.set('feature_slug', input.featureSlug)
  return popiImpactPageSchema.parse(await platformAdminRequest(`${BASE}/impact?${params}`))
}

export async function recordPopiImpact(rawInput: unknown, actor: string) {
  const input = recordPopiImpactInputSchema.parse(rawInput)
  const payload = await write('POST', '/impact', actor, input)
  return popiImpactRowSchema.parse(payload)
}

export async function updatePopiReceipt(rawInput: unknown, actor: string) {
  const { receiptId, expectedVersion, merge, ...fields } =
    updatePopiReceiptInputSchema.parse(rawInput)
  // Left out keeps the stored proof; null clears it.
  const proof =
    merge === undefined
      ? {}
      : { private_merge_attestation_sha: merge && (await mergeProofDigest(merge)) }
  const payload = await write('POST', `/receipts/${receiptId}/update`, actor, {
    ...fields,
    ...proof,
    expected_version: expectedVersion,
  })
  return popiReceiptRowSchema.parse(payload)
}

export async function listPopiReadyToReward(rawInput: unknown = {}) {
  const input = listPopiReadyToRewardInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
  })
  return popiReadyToRewardPageSchema.parse(
    await platformAdminRequest(`${BASE}/ready-to-reward?${params}`),
  )
}

export async function listPopiReceiptAudit(rawInput: unknown = {}) {
  const input = listPopiReceiptAuditInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
  })
  if (input.receiptId) params.set('receipt_id', input.receiptId)
  return popiReceiptAuditPageSchema.parse(
    await platformAdminRequest(`${BASE}/receipt-audit?${params}`),
  )
}

/**
 * The one merge proof format: SHA-256 of "<owner>/<repo>:<full merge commit>",
 * all lowercase, with no trailing newline.
 */
export async function mergeProofDigest({ repo, commit }: MergeProof) {
  const text = `${repo}:${commit}`.toLowerCase()
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('')
}

export async function mintPopiReceipt(rawInput: unknown, actor: string) {
  const { merge, ...input } = mintPopiReceiptInputSchema.parse(rawInput)
  const payload = await write('POST', '/receipts', actor, {
    ...input,
    ...(merge ? { private_merge_attestation_sha: await mergeProofDigest(merge) } : {}),
  })
  return popiReceiptRowSchema.parse(payload)
}
