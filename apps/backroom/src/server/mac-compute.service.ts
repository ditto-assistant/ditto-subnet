import {
  getMacComputeSettingsInputSchema,
  listMacComputeNodesInputSchema,
  macComputeNodePageSchema,
  macComputeSettingsPatchSchema,
  macComputeSettingsViewSchema,
  macComputeStatusResponseSchema,
  setMacComputeSettingsInputSchema,
} from '../lib/mac-compute.schemas'
import { platformAdminRequest } from './ditto.server'

const BASE = '/api/v1/admin/mac-compute'

export async function fetchMacComputeStatus() {
  return macComputeStatusResponseSchema.parse(await platformAdminRequest(`${BASE}/status`))
}

export async function fetchMacComputeSettings(rawInput: unknown = {}) {
  const input = getMacComputeSettingsInputSchema.parse(rawInput)
  const params = new URLSearchParams({ history_limit: String(input.historyLimit) })
  return macComputeSettingsViewSchema.parse(
    await platformAdminRequest(`${BASE}/settings?${params}`),
  )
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
  const patch = macComputeSettingsPatchSchema.parse(input.settings)
  const current = macComputeSettingsViewSchema.parse(await platformAdminRequest(`${BASE}/settings`))
  const { scoring_params: scoringPatch, ...restPatch } = patch
  const mergedScoringParams =
    current.settings.scoring_params || scoringPatch
      ? {
          ...(current.settings.scoring_params ?? {}),
          ...(scoringPatch ?? {}),
        }
      : undefined
  const mergedSettings = {
    ...current.settings,
    ...restPatch,
    ...(mergedScoringParams !== undefined ? { scoring_params: mergedScoringParams } : {}),
  }
  const payload = await platformAdminRequest(`${BASE}/settings`, {
    method: 'POST',
    actor,
    body: {
      expected_version: input.expectedVersion,
      settings: mergedSettings,
      reason: input.reason,
      actor,
      confirmation: input.confirmation,
    },
  })
  return macComputeSettingsViewSchema.parse(payload)
}
