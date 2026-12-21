import {
  listMacComputeNodesInputSchema,
  macComputeNodePageSchema,
  macComputeSettingsValuesSchema,
  macComputeSettingsViewSchema,
  macComputeStatusResponseSchema,
  setMacComputeSettingsInputSchema,
} from '../lib/mac-compute.schemas'
import { platformAdminRequest } from './ditto.server'

const BASE = '/api/v1/admin/mac-compute'

export async function fetchMacComputeStatus() {
  return macComputeStatusResponseSchema.parse(await platformAdminRequest(`${BASE}/status`))
}

export async function listMacComputeNodes(rawInput: unknown = {}) {
  const input = listMacComputeNodesInputSchema.parse(rawInput)
  const params = new URLSearchParams({
    limit: String(input.limit),
    offset: String(input.offset),
    tier2_only: String(input.tier2Only),
  })
  if (input.ownerHotkey) params.set('owner_hotkey', input.ownerHotkey)
  if (input.source) params.set('source', input.source)
  if (input.status) params.set('status', input.status)
  return macComputeNodePageSchema.parse(await platformAdminRequest(`${BASE}/nodes?${params}`))
}

export async function setMacComputeSettings(rawInput: unknown, actor: string) {
  const input = setMacComputeSettingsInputSchema.parse(rawInput)
  const patch = macComputeSettingsValuesSchema.partial().parse(input.settings)
  const current = macComputeSettingsViewSchema.parse(await platformAdminRequest(`${BASE}/settings`))
  const payload = await platformAdminRequest(`${BASE}/settings`, {
    method: 'POST',
    actor,
    body: {
      expected_version: input.expectedVersion,
      settings: { ...current.settings, ...patch },
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  return macComputeSettingsViewSchema.parse(payload)
}
