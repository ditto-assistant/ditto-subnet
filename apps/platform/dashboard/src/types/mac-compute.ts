// Wire shapes for SN118 Shadow-Mode Mac Compute Sub-IM (v2) public APIs.
// Mirrors `apps/platform/ditto/api_models/mac_compute.py`.

export type MacComputeMode = "off" | "shadow" | "hybrid" | "enforce";
export type MacComputeTier = "tier1" | "tier2" | "tier2-mdm";
export type MacComputeNodeSource = "ditto_desktop_sidecar" | "standalone_miner";
export type MacComputeKeyBacking = "secure-enclave" | "software-fallback";
export type MacComputeJobIsolation = "virtual-machine" | "os-sandbox" | "none" | "unattested";
export type MacComputeNodeStatus = "active" | "offline" | "paused" | "drained" | "revoked";

export interface MacComputeScoreBreakdown {
  formula_version: "v2";
  policy_eligible: boolean;
  capacity_factor: number;
  uptime_factor: number;
  network_factor: number;
  reliability_factor: number;
  probe_factor: number;
  sybil_factor: number;
  composite_score: number;
  uptime_24h_ratio: number;
  uptime_7d_ratio: number;
  uptime_streak_multiplier: number;
  uptime_restart_multiplier: number;
  network_probed: boolean;
  decayed_node_lost_faults: number;
  decayed_failed_start_faults: number;
}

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
  job_isolation?: MacComputeJobIsolation;
  status: MacComputeNodeStatus;
  last_attestation_at: string | null;
  last_heartbeat_at: string | null;
  uptime_seconds_24h: number;
  uptime_seconds_7d?: number;
  consecutive_uptime_seconds?: number;
  unscheduled_restarts_7d?: number;
  network_latency_ewma_ms?: number | null;
  network_latency_p95_ms?: number | null;
  network_jitter_ms?: number | null;
  network_upload_mbps?: number | null;
  network_download_mbps?: number | null;
  last_network_probe_at?: string | null;
  lease_completed_count?: number;
  lease_failed_start_count?: number;
  lease_node_lost_count?: number;
  lease_graceful_drain_count?: number;
  last_node_lost_at?: string | null;
  verified_probe_passes: number;
  score_breakdown?: MacComputeScoreBreakdown;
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
  total_lease_outcomes?: number;
  total_lease_node_lost?: number;
  total_shadow_weight_bps: number;
  total_live_weight_bps: number;
}
