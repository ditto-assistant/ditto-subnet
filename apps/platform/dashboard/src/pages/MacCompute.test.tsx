import { cleanup, fireEvent, render, screen } from "@solidjs/testing-library";
import { afterEach, describe, expect, it, vi } from "vitest";

import { getJSON } from "../lib/api";
import type { MacComputeLeaderboardResponse, MacComputeStatusResponse } from "../types/mac-compute";
import { MacComputePage } from "./MacComputePage";

vi.mock("../lib/api", () => ({ getJSON: vi.fn() }));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const SAMPLE_LEADERBOARD: MacComputeLeaderboardResponse = {
  mode: "shadow",
  live_emissions_active: false,
  shadow_emission_share_bps: 1000,
  live_emission_share_bps: 0,
  require_strict_mdm: false,
  min_tier: "tier2",
  as_of: "2026-12-21T15:00:00Z",
  total_nodes: 2,
  active_tier2_nodes: 2,
  total_vm_slots: 4,
  available_vm_slots: 3,
  total_metal_gflops: 27300,
  nodes: [
    {
      node_id: "node-11112222333344445555666677778888",
      node_fingerprint: "fp-macbook-m4-max",
      owner_hotkey: "5PeytonMacBook000000000000000000000000000000001",
      source: "ditto_desktop_sidecar",
      key_backing: "secure-enclave",
      chip_model: "Apple M4 Max",
      hardware_model: "Mac16,5",
      unified_memory_bytes: 128 * 1024 ** 3,
      total_physical_cores: 16,
      metal_gflops: 18200,
      max_vm_slots: 2,
      available_vm_slots: 1,
      security_tier: "tier2",
      tier2_eligible: true,
      tier2_strict_mdm_eligible: false,
      runner_binary_sha256: "04509447560686e51966dac12f2f5f6f5ba6177ae4a2852a2c871aea20937201",
      team_identifier: "HS4W876DT9",
      blocking_reasons: [],
      status: "active",
      last_attestation_at: "2026-12-21T14:55:00Z",
      last_heartbeat_at: "2026-12-21T14:59:00Z",
      uptime_seconds_24h: 43200,
      uptime_seconds_7d: 518400,
      consecutive_uptime_seconds: 259200,
      unscheduled_restarts_7d: 0,
      network_latency_ewma_ms: 14.2,
      network_upload_mbps: 850,
      verified_probe_passes: 5,
      score_breakdown: {
        formula_version: "v2",
        policy_eligible: true,
        capacity_factor: 1.92,
        uptime_factor: 0.94,
        network_factor: 1.0,
        reliability_factor: 1.05,
        probe_factor: 1.0,
        sybil_factor: 1.0,
        composite_score: 1.89,
        uptime_24h_ratio: 0.5,
        uptime_7d_ratio: 0.857,
        uptime_streak_multiplier: 1.0,
        uptime_restart_multiplier: 1.0,
        network_probed: true,
        decayed_node_lost_faults: 0,
        decayed_failed_start_faults: 0,
      },
      shadow_score: 1.85,
      shadow_weight_bps: 650,
      live_weight_bps: 0,
    },
    {
      node_id: "node-aaaabbbbccccddddeeeeffff00001111",
      node_fingerprint: "fp-mac-mini-m4-pro",
      owner_hotkey: "5StandaloneMiner0000000000000000000000000000002",
      source: "standalone_miner",
      key_backing: "secure-enclave",
      chip_model: "Apple M4 Pro",
      hardware_model: "Mac16,11",
      unified_memory_bytes: 64 * 1024 ** 3,
      total_physical_cores: 14,
      metal_gflops: 9100,
      max_vm_slots: 2,
      available_vm_slots: 2,
      security_tier: "tier2",
      tier2_eligible: true,
      tier2_strict_mdm_eligible: false,
      runner_binary_sha256: "04509447560686e51966dac12f2f5f6f5ba6177ae4a2852a2c871aea20937201",
      team_identifier: "HS4W876DT9",
      blocking_reasons: [],
      status: "active",
      last_attestation_at: "2026-12-21T14:50:00Z",
      last_heartbeat_at: "2026-12-21T14:58:00Z",
      uptime_seconds_24h: 21600,
      verified_probe_passes: 2,
      shadow_score: 1.0,
      shadow_weight_bps: 350,
      live_weight_bps: 0,
    },
  ],
  hotkeys: [
    {
      owner_hotkey: "5PeytonMacBook000000000000000000000000000000001",
      node_count: 1,
      tier2_node_count: 1,
      total_vm_slots: 2,
      available_vm_slots: 1,
      total_metal_gflops: 18200,
      shadow_score: 1.85,
      shadow_weight_bps: 650,
      live_weight_bps: 0,
    },
  ],
};

const SAMPLE_STATUS: MacComputeStatusResponse = {
  mode: "shadow",
  live_emissions_active: false,
  shadow_emission_share_bps: 1000,
  live_emission_share_bps: 0,
  expected_team_id: "HS4W876DT9",
  allowed_binary_sha256s: ["04509447560686e51966dac12f2f5f6f5ba6177ae4a2852a2c871aea20937201"],
  require_strict_mdm: false,
  min_tier: "tier2",
  settings_version: 0,
  as_of: "2026-12-21T15:00:00Z",
  total_nodes: 2,
  active_nodes: 2,
  active_tier2_nodes: 2,
  active_strict_mdm_nodes: 0,
  ditto_desktop_nodes: 1,
  standalone_miner_nodes: 1,
  total_vm_slots: 4,
  available_vm_slots: 3,
  total_metal_gflops: 27300,
  total_probe_receipts: 7,
  passed_probe_receipts: 7,
  total_shadow_weight_bps: 1000,
  total_live_weight_bps: 0,
};

describe("MacComputePage", () => {
  it("renders SHADOW — 0% Live Emissions badge, attested nodes, and filters by source", async () => {
    vi.mocked(getJSON).mockImplementation(async (path: string) => {
      if (path.startsWith("/mac-compute/leaderboard")) return SAMPLE_LEADERBOARD;
      if (path.startsWith("/mac-compute/status")) return SAMPLE_STATUS;
      throw new Error(`Unexpected path: ${path}`);
    });

    render(() => <MacComputePage />);

    const badge = await screen.findByTestId("mac-compute-mode-badge");
    expect(badge).toHaveTextContent("SHADOW — 0% Live Emissions");
    expect(screen.getByTestId("mac-compute-shadow-banner")).toHaveTextContent(
      "Shadow Mode Active — 0% Live Emissions",
    );
    expect(screen.getByText("Apple M4 Max")).toBeInTheDocument();
    expect(screen.getByText("Apple M4 Pro")).toBeInTheDocument();
    expect(screen.getAllByText("Tier 2 Ready")).toHaveLength(2);
    expect(screen.getAllByText(/650 bps/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/14ms · 850 Mbps↑/)).toBeInTheDocument();
    expect(screen.getByText(/cap 1\.92 · up 0\.94 · net 1\.00 · rel 1\.05/)).toBeInTheDocument();

    // Filter to Ditto Desktop only
    fireEvent.click(screen.getByRole("button", { name: "Ditto Desktop" }));
    expect(screen.getByText("Apple M4 Max")).toBeInTheDocument();
    expect(screen.queryByText("Apple M4 Pro")).not.toBeInTheDocument();
  });
});
