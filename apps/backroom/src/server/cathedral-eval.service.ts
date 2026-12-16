import {
  cathedralAttestationDetailSchema,
  cathedralAttestationInputSchema,
  cathedralAttestationPageSchema,
  cathedralAttestationsInputSchema,
  cathedralEvalSettingsAuditSchema,
  cathedralEvalSettingsViewSchema,
  cathedralLeasePageSchema,
  cathedralLeasesInputSchema,
  cathedralSettingsInputSchema,
  cathedralShadowDiffsInputSchema,
  cathedralShadowDiffsSchema,
  cathedralVerifierFleetSchema,
  setCathedralEvalSettingsInputSchema,
} from '../lib/cathedral-eval.schemas'
import { platformAdminRequest } from './ditto.server'

// Cathedral eval offload (docs/design/cathedral-eval-offload.md). Reads plus
// the one audited settings write; Platform validates every value.
const BASE = '/api/v1/admin/cathedral-eval'

export async function fetchCathedralEvalSettings(rawInput: unknown = {}) {
  const { auditLimit, auditOffset } = cathedralSettingsInputSchema.parse(rawInput)
  const view = cathedralEvalSettingsViewSchema.parse(
    await platformAdminRequest(`${BASE}/settings`),
  )
  if (auditLimit === 0) {
    return { ...view, audit: [], audit_count: null, audit_limit: 0, audit_offset: auditOffset }
  }
  const params = new URLSearchParams({ limit: String(auditLimit), offset: String(auditOffset) })
  const audit = cathedralEvalSettingsAuditSchema.parse(
    await platformAdminRequest(`${BASE}/settings/audit?${params}`),
  )
  return {
    ...view,
    audit: audit.items,
    audit_count: audit.count,
    audit_limit: auditLimit,
    audit_offset: auditOffset,
  }
}

// Partial input: unspecified fields keep their current values, so an
// operator changing the mode never has to resend the runner policy.
export async function setCathedralEvalSettings(rawInput: unknown, actor: string) {
  const input = setCathedralEvalSettingsInputSchema.parse(rawInput)
  const current = cathedralEvalSettingsViewSchema.parse(
    await platformAdminRequest(`${BASE}/settings`),
  )
  const payload = await platformAdminRequest(`${BASE}/settings`, {
    method: 'PUT',
    actor,
    body: {
      expected_version: input.expectedVersion,
      settings: { ...current.settings, ...input.settings },
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  return cathedralEvalSettingsViewSchema.parse(payload)
}

export async function listCathedralEvalAttestations(rawInput: unknown) {
  const input = cathedralAttestationsInputSchema.parse(rawInput)
  const params = new URLSearchParams({ limit: String(input.limit), offset: String(input.offset) })
  if (input.status) params.set('status', input.status)
  if (input.code) params.set('code', input.code)
  if (input.agentId) params.set('agent_id', input.agentId)
  return cathedralAttestationPageSchema.parse(
    await platformAdminRequest(`${BASE}/attestations?${params}`),
  )
}

export async function fetchCathedralEvalAttestation(rawInput: unknown) {
  const { bundleSha256 } = cathedralAttestationInputSchema.parse(rawInput)
  return cathedralAttestationDetailSchema.parse(
    await platformAdminRequest(`${BASE}/attestations/${bundleSha256}`),
  )
}

export async function fetchCathedralShadowDiffs(rawInput: unknown) {
  const input = cathedralShadowDiffsInputSchema.parse(rawInput)
  const params = new URLSearchParams({ limit: String(input.limit), offset: String(input.offset) })
  return cathedralShadowDiffsSchema.parse(
    await platformAdminRequest(`${BASE}/shadow-diffs?${params}`),
  )
}

export async function fetchCathedralVerifierFleet() {
  return cathedralVerifierFleetSchema.parse(await platformAdminRequest(`${BASE}/verifier-fleet`))
}

export async function listCathedralEvalLeases(rawInput: unknown) {
  const input = cathedralLeasesInputSchema.parse(rawInput)
  const params = new URLSearchParams({ limit: String(input.limit), offset: String(input.offset) })
  if (input.status) params.set('status', input.status)
  if (input.agentId) params.set('agent_id', input.agentId)
  return cathedralLeasePageSchema.parse(await platformAdminRequest(`${BASE}/leases?${params}`))
}
