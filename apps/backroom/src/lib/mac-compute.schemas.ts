import { z } from 'zod'

// SN118 Shadow-Mode Mac Compute Sub-IM. Mirrors
// apps/platform/ditto/api_models/mac_compute.py. Platform stays authoritative on
// attestation verification, CAS version checks, and exact confirmation phrases.

const macComputeMode = z.enum(['off', 'shadow', 'hybrid', 'enforce'])
const macComputeTier = z.enum(['tier1', 'tier2', 'tier2-mdm'])
const macComputeSource = z.enum(['ditto_desktop_sidecar', 'standalone_miner'])
const macComputeStatus = z.enum(['active', 'paused', 'drained', 'revoked'])
const sha256 = z.string().regex(/^[0-9a-f]{64}$/)

export const macComputeSettingsValuesSchema = z.object({
  mode: macComputeMode,
  shadow_emission_share_bps: z.number().int().min(0).max(10000),
  expected_team_id: z.string().min(1).max(64),
  allowed_binary_sha256s: z.array(sha256),
  require_strict_mdm: z.boolean(),
  min_tier: macComputeTier,
})

export const macComputeSettingsViewSchema = z.object({
  version: z.number().int(),
  settings: macComputeSettingsValuesSchema,
  live_emissions_active: z.boolean(),
  updated_by: z.string().nullable().optional(),
  updated_at: z.string().nullable().optional(),
  confirmation_hint: z.string(),
})

export const macComputeStatusResponseSchema = z.object({
  mode: macComputeMode,
  live_emissions_active: z.boolean(),
  shadow_emission_share_bps: z.number().int(),
  live_emission_share_bps: z.number().int(),
  expected_team_id: z.string(),
  allowed_binary_sha256s: z.array(z.string()),
  require_strict_mdm: z.boolean(),
  min_tier: macComputeTier,
  settings_version: z.number().int(),
  as_of: z.string(),
  total_nodes: z.number().int(),
  active_nodes: z.number().int(),
  active_tier2_nodes: z.number().int(),
  active_strict_mdm_nodes: z.number().int(),
  ditto_desktop_nodes: z.number().int(),
  standalone_miner_nodes: z.number().int(),
  total_vm_slots: z.number().int(),
  available_vm_slots: z.number().int(),
  total_metal_gflops: z.number(),
  total_probe_receipts: z.number().int(),
  passed_probe_receipts: z.number().int(),
  total_shadow_weight_bps: z.number().int(),
  total_live_weight_bps: z.number().int(),
})

export const macComputeNodePageSchema = z.object({
  items: z.array(z.record(z.string(), z.unknown())),
  count: z.number().int(),
  limit: z.number().int(),
  offset: z.number().int(),
})

// --- Compact MCP tool input schemas (keep catalog JSON tight) ---

export const macComputeStatusInputSchema = z.object({}).strict()

export const listMacComputeNodesInputSchema = z
  .object({
    ownerHotkey: z.string().min(1).max(128).optional(),
    source: macComputeSource.optional(),
    status: macComputeStatus.optional(),
    tier2Only: z.boolean().default(false),
    limit: z.number().int().min(1).max(200).default(50),
    offset: z.number().int().min(0).max(100000).default(0),
  })
  .strict()

export const setMacComputeSettingsInputSchema = z
  .object({
    expectedVersion: z.number().int().min(0),
    settings: z.record(z.string(), z.unknown()),
    reason: z.string().min(8),
    confirmation: z.string().min(1).max(128),
  })
  .strict()
