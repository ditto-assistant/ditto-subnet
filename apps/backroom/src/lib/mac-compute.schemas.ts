import { z } from 'zod'

// SN118 Shadow-Mode Mac Compute Sub-IM (v2). Mirrors
// apps/platform/ditto/api_models/mac_compute.py. Platform stays authoritative on
// attestation verification, CAS version checks, and exact confirmation phrases.

const macComputeMode = z.enum(['off', 'shadow', 'hybrid', 'enforce'])
const macComputeTier = z.enum(['tier1', 'tier2', 'tier2-mdm'])
const macComputeSource = z.enum(['ditto_desktop_sidecar', 'standalone_miner'])
const macComputeStatus = z.enum(['active', 'offline', 'paused', 'drained', 'revoked'])
const sha256 = z.string().regex(/^[0-9a-f]{64}$/)

export const macComputeScoringParamsSchema = z.object({
  capacity_gflops_weight: z.number().finite().min(0).max(1),
  capacity_ram_weight: z.number().finite().min(0).max(1),
  capacity_slot_weight: z.number().finite().min(0).max(1),
  capacity_max_gflops_norm: z.number().finite().min(1).max(20),
  capacity_max_ram_norm: z.number().finite().min(1).max(32),
  capacity_max_slot_norm: z.number().finite().min(1).max(8),
  capacity_slot_avail_floor: z.number().finite().min(0.1).max(1),
  tier2_mdm_bonus: z.number().finite().min(1).max(1.5),

  uptime_24h_weight: z.number().finite().min(0).max(1),
  uptime_7d_weight: z.number().finite().min(0).max(1),
  uptime_streak_ramp_hours: z.number().finite().min(1).max(720),
  uptime_streak_floor: z.number().finite().min(0.05).max(1),
  uptime_restart_penalty_rate: z.number().finite().min(0).max(0.9),
  uptime_restart_floor: z.number().finite().min(0.05).max(1),
  uptime_floor: z.number().finite().min(0.01).max(1),

  network_latency_weight: z.number().finite().min(0).max(1),
  network_jitter_weight: z.number().finite().min(0).max(1),
  network_upload_weight: z.number().finite().min(0).max(1),
  network_download_weight: z.number().finite().min(0).max(1),
  network_latency_good_ms: z.number().finite().min(1).max(500),
  network_latency_bad_ms: z.number().finite().min(10).max(5000),
  network_jitter_good_ms: z.number().finite().min(0.5).max(200),
  network_jitter_bad_ms: z.number().finite().min(2).max(1000),
  network_upload_target_mbps: z.number().finite().min(10).max(100000),
  network_download_target_mbps: z.number().finite().min(10).max(100000),
  network_unprobed_factor: z.number().finite().min(0.1).max(1),
  network_floor: z.number().finite().min(0.05).max(1),
  network_ewma_alpha: z.number().finite().min(0.05).max(0.95),

  reliability_node_lost_slash: z.number().finite().min(0).max(0.95),
  reliability_node_lost_halflife_hours: z.number().finite().min(1).max(720),
  reliability_failed_start_penalty: z.number().finite().min(0).max(0.5),
  reliability_failed_start_halflife_hours: z.number().finite().min(1).max(720),
  reliability_completion_bonus_cap: z.number().finite().min(0).max(0.5),
  reliability_completion_bonus_step: z.number().finite().min(0).max(0.1),
  reliability_floor: z.number().finite().min(0.01).max(1),

  probe_floor: z.number().finite().min(0.05).max(1),
  probe_unprobed_base: z.number().finite().min(0.1).max(1),

  hotkey_diminishing_returns_start: z.number().int().min(1).max(256),
  hotkey_diminishing_returns_exponent: z.number().finite().min(0.2).max(1),
})

export const macComputeScoringParamsPatchSchema = macComputeScoringParamsSchema.partial()

export const macComputeSettingsValuesSchema = z.object({
  mode: macComputeMode,
  shadow_emission_share_bps: z.number().int().min(0).max(10000),
  expected_team_id: z.string().min(1).max(64),
  allowed_binary_sha256s: z.array(sha256).min(1),
  require_strict_mdm: z.boolean(),
  min_tier: macComputeTier,
  scoring_params: macComputeScoringParamsSchema.optional(),
})

export const macComputeSettingsPatchSchema = z.object({
  mode: macComputeMode.optional(),
  shadow_emission_share_bps: z.number().int().min(0).max(10000).optional(),
  expected_team_id: z.string().min(1).max(64).optional(),
  allowed_binary_sha256s: z.array(sha256).min(1).optional(),
  require_strict_mdm: z.boolean().optional(),
  min_tier: macComputeTier.optional(),
  scoring_params: macComputeScoringParamsPatchSchema.optional(),
})

export const macComputeSettingsRevisionSchema = z.object({
  version: z.number().int(),
  settings: macComputeSettingsValuesSchema,
  reason: z.string(),
  actor: z.string(),
  created_at: z.string(),
})

export const macComputeSettingsViewSchema = z.object({
  version: z.number().int(),
  settings: macComputeSettingsValuesSchema,
  live_emissions_active: z.boolean(),
  updated_by: z.string().nullable().optional(),
  updated_at: z.string().nullable().optional(),
  confirmation_hint: z.string(),
  history: z.array(macComputeSettingsRevisionSchema).optional().default([]),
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
  scoring_params: macComputeScoringParamsSchema.optional(),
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
  total_lease_outcomes: z.number().int().optional().default(0),
  total_lease_node_lost: z.number().int().optional().default(0),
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

export const getMacComputeSettingsInputSchema = z
  .object({
    historyLimit: z.number().int().min(0).max(100).default(20),
  })
  .strict()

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
