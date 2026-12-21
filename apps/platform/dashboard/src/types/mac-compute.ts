// Wire shapes for SN118 Shadow-Mode Mac Compute Sub-IM public APIs.
// Mirrors `apps/platform/ditto/api_models/mac_compute.py`.

export type MacComputeMode = "off" | "shadow" | "hybrid" | "enforce";
export type MacComputeTier = "tier1" | "tier2" | "tier2-mdm";
export type MacComputeNodeSource = "ditto_desktop_sidecar" | "standalone_miner";
export type MacComputeKeyBacking = "secure-enclave" | "software-fallback";
export type MacComputeNodeStatus = "active" | "paused" | "drained" | "revoked";

export interface MacComputeNodeRow {
  node_id: string;
  node_fingerprint: string;
  owner_hotkey: string;
  source: MacComputeNodeSource;
  key_backing: MacComputeKeyBacking;
  chip_model: string;
  hardware_model: string;
  unified_memory_bytes: number;
  total_physical_cores: number;
  metal_gflops: number;
  max_vm_slots: number;
  available_vm_slots: number;
  security_tier: MacComputeTier;
  tier2_eligible: boolean;
  tier2_strict_mdm_eligible: boolean;
  runner_binary_sha256: string | null;
  team_identifier: string | null;
  blocking_reasons: string[];
  status: MacComputeNodeStatus;
  last_attestation_at: string | null;
  last_heartbeat_at: string | null;
  uptime_seconds_24h: number;
  verified_probe_passes: number;
  shadow_score: number;
  shadow_weight_bps: number;
  live_weight_bps: number;
}

export interface MacComputeHotkeyWeightRow {
  owner_hotkey: string;
  node_count: number;
  tier2_node_count: number;
  total_vm_slots: number;
  available_vm_slots: number;
  total_metal_gflops: number;
  shadow_score: number;
  shadow_weight_bps: number;
  live_weight_bps: number;
}

export interface MacComputeLeaderboardResponse {
  mode: MacComputeMode;
  live_emissions_active: boolean;
  shadow_emission_share_bps: number;
  live_emission_share_bps: number;
  require_strict_mdm: boolean;
  min_tier: MacComputeTier;
  as_of: string;
  total_nodes: number;
  active_tier2_nodes: number;
  total_vm_slots: number;
  available_vm_slots: number;
  total_metal_gflops: number;
  nodes: MacComputeNodeRow[];
  hotkeys: MacComputeHotkeyWeightRow[];
}

export interface MacComputeStatusResponse {
  mode: MacComputeMode;
  live_emissions_active: boolean;
  shadow_emission_share_bps: number;
  live_emission_share_bps: number;
  expected_team_id: string;
  allowed_binary_sha256s: string[];
  require_strict_mdm: boolean;
  min_tier: MacComputeTier;
  settings_version: number;
  as_of: string;
  total_nodes: number;
  active_nodes: number;
  active_tier2_nodes: number;
  active_strict_mdm_nodes: number;
  ditto_desktop_nodes: number;
  standalone_miner_nodes: number;
  total_vm_slots: number;
  available_vm_slots: number;
  total_metal_gflops: number;
  total_probe_receipts: number;
  passed_probe_receipts: number;
  total_shadow_weight_bps: number;
  total_live_weight_bps: number;
}
