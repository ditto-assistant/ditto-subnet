import { For, Show, createMemo, createSignal } from "solid-js";
import type { JSX } from "solid-js";

import { useEndpoint } from "../data/useEndpoint";
import { num, relTime } from "../lib/format";
import type {
  MacComputeJobIsolation,
  MacComputeLeaderboardResponse,
  MacComputeMode,
  MacComputeNodeSource,
  MacComputeStatusResponse,
} from "../types/mac-compute";

function fmtBpsPct(bps: number): string {
  return (bps / 100).toFixed(bps % 100 === 0 ? 0 : 2) + "%";
}

function fmtRamGb(bytes: number): string {
  if (!bytes || bytes <= 0) return "–";
  const gb = bytes / 1024 ** 3;
  return `${gb >= 10 ? Math.round(gb) : gb.toFixed(1)} GB`;
}

function isolationLabel(isolation: MacComputeJobIsolation | undefined): string {
  switch (isolation) {
    case "virtual-machine":
      return "Jobs run in a virtual machine";
    case "os-sandbox":
      return "Sandbox only: jobs are not isolated from the operator";
    case "none":
      return "Does not run jobs";
    default:
      return "Job isolation not verified";
  }
}

function fmtUptimeHours(seconds: number | undefined): string {
  if (!seconds || seconds <= 0) return "0.0h";
  return `${(seconds / 3600).toFixed(1)}h`;
}

function fmtNetworkSummary(
  rttMs: number | null | undefined,
  uploadMbps: number | null | undefined,
): string {
  if (rttMs == null && uploadMbps == null) return "Unprobed";
  const rtt = rttMs != null ? `${Math.round(rttMs)}ms` : "–";
  const up = uploadMbps != null ? `${Math.round(uploadMbps)} Mbps↑` : "–";
  return `${rtt} · ${up}`;
}

function shortId(value: string | null | undefined, head = 10, tail = 6): string {
  if (!value) return "–";
  if (value.length <= head + tail + 1) return value;
  return `${value.slice(0, head)}…${value.slice(-tail)}`;
}

function modeBadgeText(mode: MacComputeMode, liveActive: boolean): string {
  const upper = mode.toUpperCase();
  if (!liveActive) {
    return `${upper} — 0% Live Emissions`;
  }
  return `${upper} — Live Emissions Active`;
}

function sourceLabel(source: MacComputeNodeSource): string {
  return source === "ditto_desktop_sidecar" ? "Ditto Desktop" : "Standalone Miner";
}

export function MacComputePage(): JSX.Element {
  const leaderboard = useEndpoint<MacComputeLeaderboardResponse>(
    "/mac-compute/leaderboard?limit=100",
  );
  const status = useEndpoint<MacComputeStatusResponse>("/mac-compute/status");

  const [sourceFilter, setSourceFilter] = createSignal<"all" | MacComputeNodeSource>("all");
  const [tier2Only, setTier2Only] = createSignal(false);

  const boardData = () => (leaderboard.error() ? undefined : leaderboard.data());
  const statusData = () => (status.error() ? undefined : status.data());

  const filteredNodes = createMemo(() => {
    const items = boardData()?.nodes ?? [];
    const src = sourceFilter();
    const onlyT2 = tier2Only();
    return items.filter((n) => {
      if (src !== "all" && n.source !== src) return false;
      if (onlyT2 && !n.tier2_eligible) return false;
      return true;
    });
  });

  return (
    <section
      class="page active mac-compute-page"
      data-page="mac-compute"
      aria-label="Mac Compute (Shadow)"
    >
      <header class="popi-intro">
        <Show when={leaderboard.loading() && !boardData()}>
          <p role="status">Loading Mac Compute Sub-IM state…</p>
        </Show>
        <Show when={leaderboard.error()}>
          <div role="alert">
            Mac Compute leaderboard could not be loaded.{" "}
            <button class="btn" type="button" onClick={() => leaderboard.refresh()}>
              Try again
            </button>
          </div>
        </Show>
        <Show when={boardData()}>
          {(board) => (
            <>
              <div class="popi-mode-row">
                <span
                  class={"popi-mode-pill mode-" + board().mode}
                  data-testid="mac-compute-mode-badge"
                >
                  {modeBadgeText(board().mode, board().live_emissions_active)}
                </span>
                <span class="popi-mode-meta">
                  Min tier: {board().min_tier}
                  {board().require_strict_mdm
                    ? " (Strict MDM required)"
                    : " (MDM optional in shadow)"}
                  {" · "}Updated {relTime(board().as_of)}
                </span>
              </div>
              <Show when={!board().live_emissions_active}>
                <div
                  class="mac-compute-banner"
                  role="status"
                  data-testid="mac-compute-shadow-banner"
                >
                  <strong>Shadow Mode Active — 0% Live Emissions</strong>
                  <p>
                    Apple Silicon nodes (MacBook / Mac Mini via Ditto Desktop sidecar or standalone
                    miners) register with Secure Enclave P-256 attestation, heartbeat VM capacity,
                    and earn simulated shadow weights (
                    {fmtBpsPct(board().shadow_emission_share_bps)} simulated pool) with zero impact
                    on live SN118 validator weights.
                  </p>
                </div>
              </Show>
            </>
          )}
        </Show>
      </header>

      {/* 1. Fleet Summary */}
      <Show when={boardData()}>
        {(board) => (
          <section class="popi-section" aria-label="Mac Compute fleet summary">
            <div class="popi-section-title">
              <h3>Apple Silicon Fleet Snapshot</h3>
              <span>
                Team ID {statusData()?.expected_team_id ?? "HS4W876DT9"} · Secure Enclave ECDSA-P256
                verified
              </span>
            </div>
            <dl class="popi-stats">
              <div>
                <dt>Active Tier 2 nodes</dt>
                <dd data-testid="mac-compute-tier2-count">
                  {board().active_tier2_nodes}
                  <small>of {board().total_nodes} registered</small>
                </dd>
              </div>
              <div>
                <dt>VM slots (avail / total)</dt>
                <dd>
                  {board().available_vm_slots} / {board().total_vm_slots}
                </dd>
              </div>
              <div>
                <dt>Total Metal compute</dt>
                <dd>
                  {num(board().total_metal_gflops)}
                  <small>GFLOPS</small>
                </dd>
              </div>
              <div>
                <dt>Simulated shadow share</dt>
                <dd>
                  {fmtBpsPct(board().shadow_emission_share_bps)}
                  <small>Live: {fmtBpsPct(board().live_emission_share_bps)}</small>
                </dd>
              </div>
              <Show when={statusData()}>
                {(st) => (
                  <div>
                    <dt>Verified probes</dt>
                    <dd>
                      {st().passed_probe_receipts} / {st().total_probe_receipts}
                    </dd>
                  </div>
                )}
              </Show>
            </dl>
          </section>
        )}
      </Show>

      {/* 2. Registered Apple Silicon Nodes */}
      <section class="popi-section" aria-label="Registered Apple Silicon nodes">
        <div class="popi-section-title">
          <h3>Registered Apple Silicon Nodes</h3>
          <span>Verified Secure Enclave posture, Metal GFLOPS, VM slots, and shadow weights</span>
        </div>

        <div class="popi-controls">
          <div class="popi-filter-group" role="group" aria-label="Filter by node source">
            <button
              type="button"
              class="popi-filter-btn"
              classList={{ active: sourceFilter() === "all" }}
              onClick={() => setSourceFilter("all")}
            >
              All Sources
            </button>
            <button
              type="button"
              class="popi-filter-btn"
              classList={{ active: sourceFilter() === "ditto_desktop_sidecar" }}
              onClick={() => setSourceFilter("ditto_desktop_sidecar")}
            >
              Ditto Desktop
            </button>
            <button
              type="button"
              class="popi-filter-btn"
              classList={{ active: sourceFilter() === "standalone_miner" }}
              onClick={() => setSourceFilter("standalone_miner")}
            >
              Standalone Miner
            </button>
          </div>
          <button
            type="button"
            class="popi-filter-btn"
            classList={{ active: tier2Only() }}
            onClick={() => setTier2Only((v) => !v)}
          >
            {tier2Only() ? "Tier 2 Ready only ✓" : "Tier 2 Ready only"}
          </button>
        </div>

        <Show
          when={filteredNodes().length > 0}
          fallback={
            <p class="popi-note">
              {leaderboard.loading()
                ? "Loading attested Mac Compute nodes…"
                : "No Apple Silicon nodes match the current filter yet."}
            </p>
          }
        >
          <div class="popi-table-scroll">
            <table class="popi-table">
              <thead>
                <tr>
                  <th>Node / Hotkey</th>
                  <th>Hardware</th>
                  <th>Source</th>
                  <th>Attestation</th>
                  <th class="num">VM Slots</th>
                  <th class="num">Metal GFLOPS</th>
                  <th class="num">Uptime / Net</th>
                  <th class="num">Shadow Weight</th>
                </tr>
              </thead>
              <tbody>
                <For each={filteredNodes()}>
                  {(node) => (
                    <tr>
                      <td>
                        <span class="popi-mono" title={node.node_id}>
                          {shortId(node.node_id, 12, 6)}
                        </span>
                        <span class="popi-subtext popi-mono" title={node.owner_hotkey}>
                          {shortId(node.owner_hotkey, 8, 6)}
                        </span>
                      </td>
                      <td>
                        <strong>{node.chip_model}</strong>
                        <span class="popi-subtext">
                          {node.hardware_model} · {fmtRamGb(node.unified_memory_bytes)} ·{" "}
                          {node.total_physical_cores} cores
                        </span>
                      </td>
                      <td>
                        <span
                          class={
                            "mac-compute-source-badge " +
                            (node.source === "ditto_desktop_sidecar"
                              ? "source-desktop"
                              : "source-miner")
                          }
                        >
                          {sourceLabel(node.source)}
                        </span>
                      </td>
                      <td>
                        <Show
                          when={node.tier2_eligible}
                          fallback={<span class="popi-badge status-danger">Not Tier 2</span>}
                        >
                          <span class="popi-badge status-good">
                            {node.tier2_strict_mdm_eligible ? "Tier 2 Strict MDM" : "Tier 2 Ready"}
                          </span>
                        </Show>
                        <span class="popi-subtext">{isolationLabel(node.job_isolation)}</span>
                        <Show when={node.status !== "active"}>
                          {" "}
                          <span class="popi-badge status-warn">{node.status}</span>
                        </Show>
                        <Show when={node.blocking_reasons.length > 0}>
                          <div class="mac-compute-blockers">
                            <For each={node.blocking_reasons.slice(0, 3)}>
                              {(reason) => <span class="popi-badge status-danger">{reason}</span>}
                            </For>
                          </div>
                        </Show>
                      </td>
                      <td class="num">
                        {node.available_vm_slots} / {node.max_vm_slots}
                      </td>
                      <td class="num">{num(node.metal_gflops)}</td>
                      <td class="num">
                        {fmtUptimeHours(node.uptime_seconds_24h)} /{" "}
                        {fmtUptimeHours(node.uptime_seconds_7d ?? node.uptime_seconds_24h)}
                        <span class="popi-subtext">
                          {fmtNetworkSummary(
                            node.network_latency_ewma_ms,
                            node.network_upload_mbps,
                          )}{" "}
                          · {node.verified_probe_passes} probes
                        </span>
                      </td>
                      <td class="num">
                        <strong>{fmtBpsPct(node.shadow_weight_bps)}</strong>
                        <span class="popi-subtext">
                          {node.shadow_weight_bps} bps · score {num(node.shadow_score)} · live{" "}
                          {node.live_weight_bps} bps
                        </span>
                        <Show when={node.score_breakdown}>
                          {(bd) => (
                            <span class="popi-subtext">
                              cap {bd().capacity_factor.toFixed(2)} · up{" "}
                              {bd().uptime_factor.toFixed(2)} · net {bd().network_factor.toFixed(2)}{" "}
                              · rel {bd().reliability_factor.toFixed(2)}
                            </span>
                          )}
                        </Show>
                      </td>
                    </tr>
                  )}
                </For>
              </tbody>
            </table>
          </div>
        </Show>
      </section>

      {/* 3. Simulated Per-Hotkey Shadow Weights */}
      <Show when={(boardData()?.hotkeys.length ?? 0) > 0}>
        <section class="popi-section" aria-label="Simulated per-hotkey shadow weights">
          <div class="popi-section-title">
            <h3>Simulated Shadow Weights by Hotkey</h3>
            <span>Aggregated across each miner&apos;s attested Apple Silicon fleet</span>
          </div>
          <div class="popi-table-scroll">
            <table class="popi-table">
              <thead>
                <tr>
                  <th>Rank</th>
                  <th>Owner Hotkey</th>
                  <th class="num">Tier 2 Nodes</th>
                  <th class="num">VM Slots</th>
                  <th class="num">Metal GFLOPS</th>
                  <th class="num">Shadow Score</th>
                  <th class="num">Shadow Weight</th>
                  <th class="num">Live Weight</th>
                </tr>
              </thead>
              <tbody>
                <For each={boardData()?.hotkeys ?? []}>
                  {(hk, index) => (
                    <tr>
                      <td>#{index() + 1}</td>
                      <td>
                        <span class="popi-mono" title={hk.owner_hotkey}>
                          {shortId(hk.owner_hotkey, 10, 6)}
                        </span>
                      </td>
                      <td class="num">
                        {hk.tier2_node_count} / {hk.node_count}
                      </td>
                      <td class="num">
                        {hk.available_vm_slots} / {hk.total_vm_slots}
                      </td>
                      <td class="num">{num(hk.total_metal_gflops)}</td>
                      <td class="num">{num(hk.shadow_score)}</td>
                      <td class="num">
                        <strong>{fmtBpsPct(hk.shadow_weight_bps)}</strong> ({hk.shadow_weight_bps}{" "}
                        bps)
                      </td>
                      <td class="num">{hk.live_weight_bps} bps</td>
                    </tr>
                  )}
                </For>
              </tbody>
            </table>
          </div>
        </section>
      </Show>
    </section>
  );
}
