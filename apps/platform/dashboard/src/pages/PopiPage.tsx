import { For, Show, createMemo, createResource, createSignal } from "solid-js";
import type { JSX } from "solid-js";

import { ReceiptLog } from "../components/popi/ReceiptLog";
import { DocsLink } from "../components/DocsLink";
import { PopiContributions } from "../components/popi/PopiContributions";
import { registerRefresh, useEndpoint } from "../data/useEndpoint";
import { getJSON } from "../lib/api";
import { clamp01, fmtBpsPct, num, pct, relTime } from "../lib/format";
import type {
  PopiBucketUtilization,
  PopiCapabilityPage,
  PopiCapabilityRow,
  PopiCouncilStatus,
  PopiEvaluationPage,
  PopiMode,
  PopiPublicLeaderboardResponse,
  PopiReceiptPage,
  PopiReceiptRow,
  PopiReceiptTrack,
  PopiRejectionCode,
  PopiTrack,
  PopiTrackInstruction,
} from "../types/popi";

const PUBLIC_SKILL_ORIGIN = "https://platform-api.heyditto.ai";

const BUCKET_ORDER = ["agent_popi", "generator_pobi", "security_popi", "gate_slice"] as const;

const BUCKET_META: Record<
  (typeof BUCKET_ORDER)[number],
  { label: string; unit: string; desc: string }
> = {
  agent_popi: {
    label: "Agent PoPI",
    unit: "credits",
    desc: "Shipped HeyDitto agent product improvements",
  },
  generator_pobi: {
    label: "Generator PoBI",
    unit: "credits",
    desc: "Shipped DittoBench benchmark improvements",
  },
  security_popi: {
    label: "Mac Runner Security",
    unit: "credits",
    desc: "Verified ditto-assistant/mac-runner security & pentest hardening",
  },
  gate_slice: {
    label: "Researchability Gate",
    unit: "owners",
    desc: "Owners with a recent novel submission clearing Stage-1 (one slot each)",
  },
};

const COMPETITION_TRACKS: ReadonlyArray<{
  track: PopiTrack;
  bucketKey: (typeof BUCKET_ORDER)[number];
  title: string;
  summary: string;
  disclosureNote: string;
}> = [
  {
    track: "agent",
    bucketKey: "agent_popi",
    title: "Agent PoPI",
    summary:
      "Generalizable HeyDitto agent product improvements (memory, retrieval, tool routing, reasoning) that clear Stage-1 quality and measurably help.",
    disclosureNote: "Public submission · evaluated on DittoBench + Multi-Model Council",
  },
  {
    track: "generator",
    bucketKey: "generator_pobi",
    title: "Generator PoBI",
    summary:
      "DittoBench benchmark and task-generator improvements that measurably raise discrimination and resist overfitting.",
    disclosureNote: "Public submission · evaluated on discrimination floor + Council",
  },
  {
    track: "mac_runner_security",
    bucketKey: "security_popi",
    title: "Mac Runner Security",
    summary:
      "Responsible-disclosure vulnerabilities and hardening PRs for ditto-assistant/mac-runner.",
    disclosureNote: "Disclosure handling and PoC requirements follow the security policy below",
  },
];

const TRACK_LABELS: Record<PopiReceiptTrack, string> = {
  merged_contribution: "Merged contribution",
  agent: "Agent PoPI",
  generator: "Generator PoBI",
  mac_runner_security: "Mac Runner Security",
};

const DEFAULT_TRACK_INSTRUCTIONS: Record<PopiTrack, PopiTrackInstruction> = {
  agent: {
    title: "Agent PoPI",
    summary:
      "Generalizable HeyDitto agent product improvements (memory, retrieval, tool routing, reasoning) that clear Stage-1 DittoBench quality and measurably help.",
    submission_channel: "dittobench_agent_upload",
    submission_url: "https://dittobench.ai/reviews",
    skill_repo_url:
      "https://github.com/ditto-assistant/ditto-subnet/blob/main/.agents/skills/mine/SKILL.md",
    how_to_submit: [
      "Check shipped and already rewarded features via GET /api/v1/public/popi/capabilities?track=agent&include_unshipped=true.",
      "Implement a generalizable improvement on the SN118 starter kit and rehearse locally on DittoBench.",
      "Include DECLARATION.md and upload via the SN118 miner CLI (`ditto upload`).",
    ],
    focus_areas: [
      "Long-horizon episodic memory indexing, temporal reasoning, and contradiction resolution",
      "Multi-tool planning, grounded parameter extraction, and error recovery",
    ],
    instructions_markdown: "",
  },
  generator: {
    title: "Generator PoBI",
    summary:
      "DittoBench benchmark and task-generator improvements that measurably raise discrimination and resist overfitting.",
    submission_channel: "dittobench_generator_upload",
    submission_url: "https://dittobench.ai/generators",
    skill_repo_url:
      "https://github.com/ditto-assistant/ditto-subnet/blob/main/.agents/skills/mine/SKILL.md",
    how_to_submit: [
      "Check already-shipped generator capabilities via GET /api/v1/public/popi/capabilities?track=generator.",
      "Build a deterministic, leakage-free benchmark task generator pack with DECLARATION.md.",
      "Upload via `ditto generator upload` to clear Stage-1 discrimination and enter Council review.",
    ],
    focus_areas: [
      "Un-regexable real-world multi-step reasoning and cross-tool state consistency tasks",
      "Deterministic, leakage-free verifiers that increase frontier discrimination",
    ],
    instructions_markdown: "",
  },
  mac_runner_security: {
    title: "Mac Runner Security",
    summary:
      "Responsible-disclosure vulnerabilities, reproducible PoCs, and hardening PRs for allowlisted Ditto security target repos.",
    submission_channel: "github_private_vulnerability_reporting",
    submission_url: "https://github.com/ditto-assistant/mac-runner/security/advisories/new",
    skill_repo_url:
      "https://github.com/ditto-assistant/mac-runner/blob/main/.agents/skills/sn118-security-popi/SKILL.md",
    how_to_submit: [
      "Link your GitHub account to your SN118 hotkey on https://dittobench.ai (Miner sign-in).",
      "Check GET /api/v1/public/popi/capabilities?track=mac_runner_security before filing.",
      "Submit ALL findings privately via GitHub Private Vulnerability Reporting with miner_hotkey, miner_coldkey, claimed tier, reproducible PoC, and optional private-fork fix + CLA v1.",
    ],
    focus_areas: [
      "Tier 2 Apple Silicon VM isolation and renter-to-host / operator-reads-memory escapes",
      "Sidecar auth/CSRF validation, pf network isolation, and host-integrity attestation",
    ],
    instructions_markdown: "",
  },
};

function trackSkillCurlCommand(track: PopiTrack): string {
  return `curl -fsSL ${PUBLIC_SKILL_ORIGIN}/api/v1/public/popi/tracks/${track}/SKILL.md`;
}

function submitActionLabel(track: PopiTrack): string {
  if (track === "mac_runner_security") return "Report Privately on GitHub ↗";
  if (track === "generator") return "Open Generator Portal ↗";
  return "Open Miner Sign-In ↗";
}

const DEFAULT_SECURITY_RUBRIC = [
  {
    tier: "T1" as const,
    credits: 1,
    severity: "Low / Medium",
    summary:
      "Verified Low/Medium hardening PR or defense-in-depth fix in ditto-assistant/mac-runner (with regression test).",
  },
  {
    tier: "T2" as const,
    credits: 3,
    severity: "High",
    summary:
      "Verified High-severity vulnerability + PoC/fix (e.g., sidecar auth/CSRF bypass, pf network leak, host-integrity spoofing, race bypassing 2-VM cap).",
  },
  {
    tier: "T3" as const,
    credits: 8,
    severity: "Critical",
    summary:
      "Verified Critical Tier 2 bypass / VM isolation escape / operator-reads-renter-memory or renter-escapes-to-host vulnerability + reproducible PoC + fix.",
  },
];

const MODE_COPY: Record<PopiMode, string> = {
  off: "PoPI is in preview / migration prep. Emissions are not yet routed through PoPI; receipts, shipped capabilities, and evaluation verdicts remain inspectable here.",
  shadow:
    "PoPI is running in shadow mode. Weights and dynamic burn are computed live alongside the current leaderboard for verification before activation.",
  hybrid:
    "PoPI is running in hybrid mode. Emissions blend PoPI receipts and researchability gates with the existing competition vector.",
  enforce:
    "PoPI is enforcing live. Emissions follow time-tapered receipts, the researchability gate slice, and dynamic innovation-scaled burn.",
};

const REJECTION_DESCRIPTIONS: Record<PopiRejectionCode, string> = {
  BELOW_RESEARCHABILITY_GATE: "Submission did not clear the Stage-1 researchability floor.",
  ALREADY_SHIPPED_IN_PRODUCT: "Capability is already shipped in HeyDitto or DittoBench.",
  OVERFIT_OR_BENCH_SPECIFIC: "Gain does not generalize beyond benchmark-specific artifacts.",
  NO_MATERIAL_NOVELTY: "No material algorithmic or product novelty over prior art.",
  HARNESS_ONLY_OPTIMIZATION:
    "Optimization is restricted to harness plumbing without product value.",
};

function safeExternalUrl(raw: string | null | undefined): string | null {
  if (!raw) return null;
  try {
    const parsed = new URL(raw);
    if (parsed.protocol === "https:" || parsed.protocol === "http:") return parsed.toString();
  } catch {
    return null;
  }
  return null;
}

function shortHash(value: string | null | undefined, head = 10, tail = 6): string {
  if (!value) return "–";
  if (value.length <= head + tail + 1) return value;
  return `${value.slice(0, head)}…${value.slice(-tail)}`;
}

function councilStatusTone(status: PopiCouncilStatus): string {
  if (status === "accepted") return "status-good";
  if (status === "rejected") return "status-danger";
  if (status === "needs_tiebreaker" || status === "needs_human_review") return "status-warn";
  return "status-neutral";
}

function formatCouncilStatus(status: PopiCouncilStatus): string {
  return status.replace(/_/g, " ");
}

function formatTaperSummary(board: PopiPublicLeaderboardResponse): string {
  if (board.taper_curve === "exponential") {
    return `Exponential taper · half-life ${num(board.taper_half_life_days)}d`;
  }
  return `Power-law taper · τ=${num(board.taper_tau_days)}d, p=${num(board.taper_power_p)}`;
}

const RECEIPT_PAGE_SIZE = 200;
const MAX_RECEIPT_PAGES = 20;

interface AllReceiptsResult {
  items: PopiReceiptRow[];
  totalCount: number;
  truncated: boolean;
}

async function fetchAllActiveReceipts(): Promise<AllReceiptsResult> {
  const items: PopiReceiptRow[] = [];
  let offset = 0;
  let totalCount = 0;
  for (let page = 0; page < MAX_RECEIPT_PAGES; page += 1) {
    const res = await getJSON<PopiReceiptPage>(
      `/public/popi/receipts?limit=${RECEIPT_PAGE_SIZE}&offset=${offset}`,
    );
    totalCount = res.count;
    items.push(...res.items);
    if (res.items.length < RECEIPT_PAGE_SIZE || items.length >= totalCount) {
      return { items, totalCount, truncated: false };
    }
    offset += res.items.length;
  }
  return { items, totalCount, truncated: items.length < totalCount };
}

function ReceiptHistory(props: { receiptId: string }): JSX.Element {
  const [open, setOpen] = createSignal(false);
  return (
    <details class="popi-history" onToggle={(ev) => setOpen(ev.currentTarget.open)}>
      <summary>History</summary>
      <Show when={open()}>
        <ReceiptLog receiptId={props.receiptId} />
      </Show>
    </details>
  );
}

export function PopiPage(): JSX.Element {
  const leaderboard = useEndpoint<PopiPublicLeaderboardResponse>(
    "/public/popi/leaderboard?limit=100",
  );
  const [receiptsData, { refetch: refetchReceipts }] =
    createResource<AllReceiptsResult>(fetchAllActiveReceipts);
  registerRefresh(() => {
    void Promise.resolve(refetchReceipts()).catch(() => undefined);
  });
  const capabilities = useEndpoint<PopiCapabilityPage>(
    "/public/popi/capabilities?limit=200&include_unshipped=true",
  );

  const [expandedMiner, setExpandedMiner] = createSignal<string | null>(null);
  const [copiedSkillTrack, setCopiedSkillTrack] = createSignal<PopiTrack | null>(null);
  const [capQuery, setCapQuery] = createSignal("");
  const [capTrack, setCapTrack] = createSignal<"all" | PopiTrack>("all");

  const [lookupInput, setLookupInput] = createSignal("");
  const [lookupSubmittedId, setLookupSubmittedId] = createSignal<string | null>(null);
  const [lookupLoading, setLookupLoading] = createSignal(false);
  const [lookupError, setLookupError] = createSignal<string | null>(null);
  const [lookupResult, setLookupResult] = createSignal<PopiEvaluationPage | null>(null);

  const boardData = () => (leaderboard.error() ? undefined : leaderboard.data());
  const receiptItems = createMemo<PopiReceiptRow[]>(() =>
    receiptsData.error ? [] : (receiptsData()?.items ?? []),
  );
  const receiptsTruncated = () => Boolean(!receiptsData.error && receiptsData()?.truncated);

  const receiptsByHotkey = createMemo<Map<string, PopiReceiptRow[]>>(() => {
    const map = new Map<string, PopiReceiptRow[]>();
    for (const r of receiptItems()) {
      const list = map.get(r.miner_hotkey) ?? [];
      list.push(r);
      map.set(r.miner_hotkey, list);
    }
    return map;
  });

  const activeCreditsForMiner = (hotkey: string, expectedReceipts: number): number | null => {
    const list = receiptsByHotkey().get(hotkey);
    if (!list || list.length === 0) return null;
    if (receiptsTruncated() && list.length < expectedReceipts) return null;
    return list.reduce((acc, r) => acc + r.current_effective_credit, 0);
  };

  // Reading data() after a failed request throws, so check the error first.
  const catalog = () => (capabilities.error() ? undefined : capabilities.data());
  const filteredCapabilities = createMemo(() => {
    const items = catalog()?.items ?? [];
    const q = capQuery().trim().toLowerCase();
    const track = capTrack();
    return items.filter((item) => {
      if (track !== "all" && item.track !== track) return false;
      if (!q) return true;
      return (
        item.title.toLowerCase().includes(q) ||
        item.slug.toLowerCase().includes(q) ||
        item.summary.toLowerCase().includes(q)
      );
    });
  });

  const isLive = (cap: PopiCapabilityRow) => cap.shipped_at !== null;
  const capabilityGroups = createMemo(() =>
    [
      { title: "Shipped", items: filteredCapabilities().filter(isLive) },
      {
        title: "Rewarded, not live yet",
        items: filteredCapabilities().filter((cap) => !isLive(cap)),
      },
    ].filter((group) => group.items.length > 0),
  );

  async function onLookupSubmit(ev: SubmitEvent): Promise<void> {
    ev.preventDefault();
    const id = lookupInput().trim();
    if (!id) {
      setLookupSubmittedId(null);
      setLookupResult(null);
      setLookupError(null);
      return;
    }
    setLookupSubmittedId(id);
    setLookupLoading(true);
    setLookupError(null);
    try {
      const page = await getJSON<PopiEvaluationPage>(
        "/public/popi/evaluations/" + encodeURIComponent(id),
      );
      setLookupResult(page);
    } catch (err) {
      setLookupResult(null);
      setLookupError(err instanceof Error ? err.message : "Evaluation lookup failed.");
    } finally {
      setLookupLoading(false);
    }
  }

  function clearLookup(): void {
    setLookupInput("");
    setLookupSubmittedId(null);
    setLookupResult(null);
    setLookupError(null);
  }

  function toggleMiner(hotkey: string): void {
    setExpandedMiner((prev) => (prev === hotkey ? null : hotkey));
  }

  async function copySkillCommand(track: PopiTrack): Promise<void> {
    const cmd = trackSkillCurlCommand(track);
    try {
      await navigator.clipboard?.writeText(cmd);
      setCopiedSkillTrack(track);
      window.setTimeout(() => {
        setCopiedSkillTrack((prev) => (prev === track ? null : prev));
      }, 2000);
    } catch {
      // Clipboard API may be unavailable in non-secure contexts; URL remains selectable.
    }
  }

  const securityTargetRepos = createMemo<string[]>(() => {
    const policy = boardData()?.security_track_policy;
    if (policy?.target_repos && policy.target_repos.length > 0) return policy.target_repos;
    return [policy?.target_repo ?? "ditto-assistant/mac-runner"];
  });

  return (
    <section
      class="page active popi-page"
      data-page="popi"
      aria-label="Proof of Product Improvement"
    >
      <header class="popi-intro">
        <Show when={leaderboard.loading() && !boardData()}>
          <p role="status">Loading PoPI state…</p>
        </Show>
        <Show when={leaderboard.error()}>
          <div role="alert">
            PoPI leaderboard could not be loaded.{" "}
            <button class="btn" type="button" onClick={() => leaderboard.refresh()}>
              Try again
            </button>
          </div>
        </Show>
        <Show when={boardData()}>
          {(board) => (
            <>
              <div class="popi-mode-row">
                <span class={"popi-mode-pill mode-" + board().mode} data-testid="popi-mode">
                  Mode: {board().mode}
                </span>
                <span class="popi-mode-meta">
                  {formatTaperSummary(board())} · Updated {relTime(board().as_of)}
                </span>
              </div>
              <Show
                when={board().mode === "off"}
                fallback={<p class="popi-note">{MODE_COPY[board().mode]}</p>}
              >
                <div class="popi-preview-banner" role="status" data-testid="popi-off-banner">
                  <strong>PoPI is in preview / migration prep</strong>
                  <p>{MODE_COPY.off}</p>
                </div>
              </Show>
            </>
          )}
        </Show>
        <p class="popi-note">
          New to PoPI? Read <DocsLink section="overview">how payouts work</DocsLink>, or go straight
          to the <DocsLink section="agent-popi">agent</DocsLink>,{" "}
          <DocsLink section="generator-pobi">generator</DocsLink>, or{" "}
          <DocsLink section="security-popi">security</DocsLink> guide.
        </p>
      </header>

      {/* 1. Dynamic Capital Utilization & Burn Summary */}
      <Show when={boardData()}>
        {(board) => (
          <section class="popi-section" aria-label="Dynamic capital utilization and burn">
            <div class="popi-section-title">
              <h3>Dynamic Capital Utilization &amp; Burn</h3>
              <span>Unused bucket capacity automatically burns instead of overpaying</span>
            </div>
            <dl class="popi-stats">
              <div>
                <dt>Effective burn</dt>
                <dd class="popi-burn-value" data-testid="popi-effective-burn">
                  {fmtBpsPct(board().effective_burn_bps)}
                  <small>{board().effective_burn_bps} bps saved</small>
                </dd>
              </div>
              <div>
                <dt>Active emission routed</dt>
                <dd>{pct(clamp01(1 - board().burn_fraction))}</dd>
              </div>
              <div>
                <dt>Active receipts</dt>
                <dd>{board().total_active_receipts}</dd>
              </div>
              <div>
                <dt>Shipped capabilities</dt>
                <dd>{board().total_capabilities}</dd>
              </div>
            </dl>

            <div class="popi-buckets">
              <For each={BUCKET_ORDER}>
                {(key) => {
                  const meta = BUCKET_META[key];
                  const shareBps = () => board().bucket_shares_bps[key] ?? 0;
                  const util = (): PopiBucketUtilization | undefined =>
                    board().bucket_utilization[key];
                  const pctFill = () => clamp01(util()?.utilization ?? 0) * 100;
                  return (
                    <div class="popi-bucket-card" data-bucket={key}>
                      <div class="popi-bucket-head">
                        <strong>{meta.label}</strong>
                        <span class="popi-bucket-share">Pool share {fmtBpsPct(shareBps())}</span>
                      </div>
                      <div
                        class="popi-bar-track"
                        role="progressbar"
                        aria-label={meta.label + " utilization"}
                        aria-valuenow={Math.round(pctFill())}
                        aria-valuemin={0}
                        aria-valuemax={100}
                      >
                        <div
                          class={"popi-bar-fill bucket-" + key}
                          style={{ width: pctFill().toFixed(1) + "%" }}
                        />
                      </div>
                      <div class="popi-bucket-meta">
                        <span>
                          {util()
                            ? `${num(util()!.active_load)} / ${num(util()!.target)} ${meta.unit} (${pct(util()!.utilization)})`
                            : "No utilization telemetry"}
                        </span>
                        <Show when={util()}>
                          {(u) => (
                            <span>
                              Paid {fmtBpsPct(u().paid_bps)} · Burned {fmtBpsPct(u().burned_bps)}
                            </span>
                          )}
                        </Show>
                      </div>
                    </div>
                  );
                }}
              </For>
            </div>
          </section>
        )}
      </Show>

      {/* 2. Lifetime PoPI Leaderboard */}
      <section class="popi-section" aria-label="Lifetime PoPI leaderboard">
        <div class="popi-section-title">
          <h3>Lifetime PoPI Leaderboard</h3>
          <span>Ranked by time-tapered receipts &amp; gate eligibility</span>
        </div>
        <Show
          when={(boardData()?.entries.length ?? 0) > 0}
          fallback={
            <p class="popi-note">
              {leaderboard.loading()
                ? "Loading ranked miners…"
                : "No miners hold active PoPI weights yet."}
            </p>
          }
        >
          <div class="popi-table-scroll">
            <table class="popi-table">
              <thead>
                <tr>
                  <th>Rank</th>
                  <th>Miner</th>
                  <th class="num">Active Credits</th>
                  <th class="num">Emission Share</th>
                  <th class="num">Receipts</th>
                  <th>Receipts</th>
                </tr>
              </thead>
              <tbody>
                <For each={boardData()?.entries ?? []}>
                  {(row, index) => {
                    const minerReceipts = () => receiptsByHotkey().get(row.miner_hotkey) ?? [];
                    const totalReceipts = () =>
                      row.active_agent_receipts +
                      row.active_generator_receipts +
                      (row.active_security_receipts ?? 0);
                    const credits = () => activeCreditsForMiner(row.miner_hotkey, totalReceipts());
                    const isOpen = () => expandedMiner() === row.miner_hotkey;
                    return (
                      <>
                        <tr>
                          <td>#{index() + 1}</td>
                          <td>
                            <span class="popi-mono" title={row.miner_hotkey}>
                              {shortHash(row.miner_hotkey, 8, 6)}
                            </span>
                            <Show when={row.miner_coldkey}>
                              <span class="popi-subtext popi-mono" title={row.miner_coldkey ?? ""}>
                                cold {shortHash(row.miner_coldkey, 8, 6)}
                              </span>
                            </Show>
                          </td>
                          <td class="num">
                            {credits() !== null
                              ? num(credits()!)
                              : receiptsData.error && totalReceipts() > 0
                                ? "Unavailable"
                                : receiptsTruncated() && totalReceipts() > 0
                                  ? "Incomplete"
                                  : "–"}
                          </td>
                          <td class="num">
                            <strong>{pct(row.total_weight)}</strong>
                            <span class="popi-subtext">
                              A {pct(row.agent_popi_weight)} · G {pct(row.generator_pobi_weight)} ·
                              S {pct(row.security_popi_weight ?? 0)} · Gate{" "}
                              {pct(row.gate_slice_weight)}
                            </span>
                          </td>
                          <td class="num">
                            {totalReceipts()}
                            <span class="popi-subtext">
                              {row.active_agent_receipts} agent · {row.active_generator_receipts}{" "}
                              gen
                              <Show when={(row.active_security_receipts ?? 0) > 0}>
                                {` · ${row.active_security_receipts} security`}
                              </Show>
                              <Show when={row.gate_slice_submissions > 0}>
                                {` · ${row.gate_slice_submissions} gate`}
                              </Show>
                            </span>
                          </td>
                          <td>
                            <button
                              type="button"
                              class="btn ghost"
                              aria-expanded={isOpen()}
                              onClick={() => toggleMiner(row.miner_hotkey)}
                            >
                              {isOpen() ? "Hide receipts" : `Receipts (${minerReceipts().length})`}
                            </button>
                          </td>
                        </tr>
                        <Show when={isOpen()}>
                          <tr>
                            <td colspan={6} class="popi-receipts-cell">
                              <Show
                                when={minerReceipts().length > 0}
                                fallback={
                                  <span class="popi-note">
                                    {receiptsData.error
                                      ? "Receipt ledger could not be loaded; credit sums for this hotkey are unavailable."
                                      : receiptsData.loading
                                        ? "Loading receipts…"
                                        : receiptsTruncated()
                                          ? "Receipt ledger exceeded the 20-page fetch cap; older receipts for this hotkey may not be loaded."
                                          : "No active receipts linked to this hotkey yet (weight may come from the researchability gate slice)."}
                                  </span>
                                }
                              >
                                <Show
                                  when={
                                    receiptsTruncated() && minerReceipts().length < totalReceipts()
                                  }
                                >
                                  <p class="popi-note" role="status">
                                    Showing {minerReceipts().length} of {totalReceipts()} active
                                    receipts (ledger exceeded the 20-page fetch cap).
                                  </p>
                                </Show>
                                <div class="popi-receipt-list">
                                  <For each={minerReceipts()}>
                                    {(receipt) => {
                                      const blogHref = safeExternalUrl(receipt.blog_post_url);
                                      return (
                                        <div class="popi-receipt-item">
                                          <div class="popi-receipt-top">
                                            <span class={"popi-badge tier-" + receipt.impact_tier}>
                                              {receipt.impact_tier}
                                            </span>
                                            <span class="popi-badge status-neutral">
                                              {TRACK_LABELS[receipt.track] ?? receipt.track}
                                            </span>
                                            <Show when={receipt.state_label}>
                                              {(label) => (
                                                <span
                                                  class="popi-badge"
                                                  classList={{
                                                    "status-good": receipt.state === "live",
                                                    "status-neutral": receipt.state !== "live",
                                                  }}
                                                  data-testid="popi-receipt-state"
                                                >
                                                  {label()}
                                                </span>
                                              )}
                                            </Show>
                                            <Show when={receipt.generator_semver}>
                                              {(semver) => (
                                                <span
                                                  class="popi-badge semver"
                                                  data-testid="popi-generator-semver"
                                                >
                                                  v{semver()}
                                                </span>
                                              )}
                                            </Show>
                                            <Show when={receipt.impact}>
                                              {(impact) => (
                                                <span
                                                  class="popi-badge status-neutral"
                                                  data-testid="popi-impact-label"
                                                >
                                                  {impact().label}
                                                </span>
                                              )}
                                            </Show>
                                            <Show when={receipt.impact_override}>
                                              <span class="popi-badge status-warn">
                                                Impact override
                                              </span>
                                            </Show>
                                            <strong>{receipt.feature_title}</strong>
                                            <code class="popi-mono">{receipt.feature_slug}</code>
                                          </div>
                                          <p class="popi-cap-summary">{receipt.feature_summary}</p>
                                          <Show when={receipt.impact_override_reason}>
                                            {(reason) => (
                                              <p class="popi-note">
                                                Minted without a qualifying test result. Reason:{" "}
                                                {reason()}
                                              </p>
                                            )}
                                          </Show>
                                          <div class="popi-receipt-meta">
                                            <span>
                                              Credit {num(receipt.current_effective_credit)} /{" "}
                                              {num(receipt.tier_credit)} (taper{" "}
                                              {pct(receipt.current_taper)})
                                            </span>
                                            <span class="popi-mono" title={receipt.source_sha256}>
                                              sha256 {shortHash(receipt.source_sha256, 12, 8)}
                                            </span>
                                            <span title={receipt.created_at}>
                                              Rewarded {relTime(receipt.created_at)}
                                            </span>
                                            <Show when={receipt.shipped_at}>
                                              {(shippedAt) => (
                                                <span title={shippedAt()}>
                                                  Live {relTime(shippedAt())}
                                                </span>
                                              )}
                                            </Show>
                                            <Show when={blogHref}>
                                              {(href) => (
                                                <a
                                                  href={href()}
                                                  target="_blank"
                                                  rel="noopener noreferrer"
                                                >
                                                  Public writeup ↗
                                                </a>
                                              )}
                                            </Show>
                                          </div>
                                          <ReceiptHistory receiptId={receipt.receipt_id} />
                                        </div>
                                      );
                                    }}
                                  </For>
                                </div>
                              </Show>
                            </td>
                          </tr>
                        </Show>
                      </>
                    );
                  }}
                </For>
              </tbody>
            </table>
          </div>
        </Show>
      </section>

      {/* 2b. Competition Tracks Overview (all 3 tracks as equal peers) */}
      <section
        class="popi-section"
        aria-label="Competition tracks"
        data-testid="popi-tracks-overview"
      >
        <div class="popi-section-title">
          <h3>Competition Tracks</h3>
          <span>
            Three innovation tracks backed by 1-to-1 emission buckets · T1 (
            {num(boardData()?.tier_credits?.T1 ?? 1)} cr) / T2 (
            {num(boardData()?.tier_credits?.T2 ?? 3)} cr) / T3 (
            {num(boardData()?.tier_credits?.T3 ?? 8)} cr)
          </span>
        </div>
        <p class="popi-note" data-testid="popi-impact-rule">
          You are paid once an improvement is confirmed. Merging, shipping and the write-up follow,
          and each receipt shows how far it is. New Agent PoPI receipts need a test of the feature
          on and off. "Impact not measured" means there is no result yet, or too little data to
          tell. It says nothing about whether the feature helps, and existing receipts stay active.
        </p>
        <div class="popi-tracks-grid">
          <For each={COMPETITION_TRACKS}>
            {(item) => {
              const shareBps = () => boardData()?.bucket_shares_bps[item.bucketKey];
              const tiers = () => boardData()?.tier_credits ?? { T1: 1, T2: 3, T3: 8 };
              const instruction = (): PopiTrackInstruction =>
                boardData()?.track_instructions?.[item.track] ??
                DEFAULT_TRACK_INSTRUCTIONS[item.track];
              const submitHref = () => safeExternalUrl(instruction().submission_url);
              const repoSkillHref = () => safeExternalUrl(instruction().skill_repo_url);
              const skillCmd = trackSkillCurlCommand(item.track);
              return (
                <article class="popi-track-card" data-track={item.track}>
                  <div class="popi-cap-head">
                    <div>
                      <strong>{instruction().title || item.title}</strong>
                      <code class="popi-subtext popi-mono">{item.track}</code>
                    </div>
                    <Show when={shareBps() !== undefined}>
                      <span class="popi-badge status-neutral">{fmtBpsPct(shareBps()!)} pool</span>
                    </Show>
                  </div>
                  <p class="popi-cap-summary">{instruction().summary || item.summary}</p>
                  <Show when={item.track === "mac_runner_security"}>
                    <div
                      class="popi-target-repos"
                      data-testid="popi-security-target-repos"
                      aria-label="Allowed security target repositories"
                    >
                      <For each={securityTargetRepos()}>
                        {(repo) => <span class="popi-badge repo-badge">{repo}</span>}
                      </For>
                    </div>
                  </Show>
                  <div class="popi-track-tiers">
                    <span class="popi-badge tier-T1">T1 ({num(tiers().T1 ?? 1)} cr)</span>
                    <span class="popi-badge tier-T2">T2 ({num(tiers().T2 ?? 3)} cr)</span>
                    <span class="popi-badge tier-T3">T3 ({num(tiers().T3 ?? 8)} cr)</span>
                  </div>
                  <span class="popi-subtext">{item.disclosureNote}</span>

                  <details class="popi-track-guide" data-testid={"popi-track-guide-" + item.track}>
                    <summary>How to Submit &amp; Agent Skill</summary>
                    <div class="popi-track-guide-body">
                      <Show when={instruction().focus_areas.length > 0}>
                        <div class="popi-track-guide-section">
                          <strong>Active focus areas</strong>
                          <ul class="popi-track-list">
                            <For each={instruction().focus_areas}>{(area) => <li>{area}</li>}</For>
                          </ul>
                        </div>
                      </Show>
                      <Show when={instruction().how_to_submit.length > 0}>
                        <div class="popi-track-guide-section">
                          <strong>How to submit</strong>
                          <ol class="popi-track-checklist">
                            <For each={instruction().how_to_submit}>
                              {(step) => <li>{step}</li>}
                            </For>
                          </ol>
                        </div>
                      </Show>
                      <div class="popi-track-guide-section">
                        <strong>Agent SKILL.md</strong>
                        <div class="popi-skill-cmd-row">
                          <code
                            class="popi-mono popi-skill-cmd"
                            data-testid={"popi-skill-cmd-" + item.track}
                          >
                            {skillCmd}
                          </code>
                          <button
                            type="button"
                            class="btn ghost popi-copy-btn"
                            aria-label={"Copy " + item.title + " SKILL.md command"}
                            onClick={() => void copySkillCommand(item.track)}
                          >
                            {copiedSkillTrack() === item.track ? "Copied" : "Copy"}
                          </button>
                        </div>
                      </div>
                      <div class="popi-track-actions">
                        <Show when={submitHref()}>
                          {(href) => (
                            <a
                              class="btn popi-track-submit-link"
                              href={href()}
                              target="_blank"
                              rel="noopener noreferrer"
                            >
                              {submitActionLabel(item.track)}
                            </a>
                          )}
                        </Show>
                        <Show when={repoSkillHref()}>
                          {(href) => (
                            <a
                              class="popi-track-secondary-link"
                              href={href()}
                              target="_blank"
                              rel="noopener noreferrer"
                            >
                              Repo SKILL.md ↗
                            </a>
                          )}
                        </Show>
                      </div>
                    </div>
                  </details>
                </article>
              );
            }}
          </For>
        </div>

        <details class="popi-security-disclosure" data-testid="popi-security-track">
          <summary>
            <span>
              <strong>Mac Runner Security disclosure &amp; severity rubric</strong> · targets{" "}
              <code class="popi-mono">{securityTargetRepos().join(", ")}</code> · channel{" "}
              <code class="popi-mono">
                {boardData()?.security_track_policy?.disclosure_channel ??
                  "private_advisory_or_encrypted_submission"}
              </code>
            </span>
          </summary>
          <p class="popi-note">
            {boardData()?.security_track_policy?.disclosure_channel === "public"
              ? "Reproducible PoC required. Security submissions follow the public disclosure channel configured above and are evaluated by the Multi-Model Council."
              : "Reproducible PoC required. Security submissions are evaluated privately by the Multi-Model Council and technical details stay withheld from public endpoints until a fix merges."}
          </p>
          <p class="popi-note">
            <DocsLink section="security-popi">
              How to report a vulnerability privately and link your hotkey
            </DocsLink>
          </p>
          <ul class="popi-security-rubric-list">
            <For each={boardData()?.security_track_policy?.tier_rubric ?? DEFAULT_SECURITY_RUBRIC}>
              {(item) => (
                <li>
                  <span class={"popi-badge tier-" + item.tier}>
                    {item.tier} ({item.credits} {item.credits === 1 ? "credit" : "credits"})
                  </span>{" "}
                  <strong>{item.severity}:</strong> {item.summary}
                </li>
              )}
            </For>
          </ul>
        </details>
      </section>

      <PopiContributions />

      {/* 3a. Append-only receipt log */}
      <section class="popi-section" aria-label="Receipt log">
        <div class="popi-section-title">
          <h3>Receipt Log</h3>
          <span>Every mint, update and revocation, newest first. Entries cannot be edited.</span>
        </div>
        <ReceiptLog />
      </section>

      {/* 3b. Prior-art catalog: shipped and already rewarded features */}
      <section class="popi-section" aria-label="Shipped capabilities catalog">
        <div class="popi-section-title">
          <h3>Prior-Art Catalog</h3>
          <span>
            Shipped features and rewarded ones that are not live yet. The council rejects copies of
            both.
          </span>
        </div>
        <div class="popi-controls">
          <input
            type="search"
            class="popi-input"
            aria-label="Filter shipped capabilities"
            placeholder="Search by slug, title, or summary…"
            value={capQuery()}
            onInput={(ev) => setCapQuery(ev.currentTarget.value)}
          />
          <div class="popi-filter-group" role="group" aria-label="Filter by track">
            <button
              type="button"
              class="popi-filter-btn"
              classList={{ active: capTrack() === "all" }}
              onClick={() => setCapTrack("all")}
            >
              All
            </button>
            <button
              type="button"
              class="popi-filter-btn"
              classList={{ active: capTrack() === "agent" }}
              onClick={() => setCapTrack("agent")}
            >
              Agent
            </button>
            <button
              type="button"
              class="popi-filter-btn"
              classList={{ active: capTrack() === "generator" }}
              onClick={() => setCapTrack("generator")}
            >
              Generator
            </button>
            <button
              type="button"
              class="popi-filter-btn"
              classList={{ active: capTrack() === "mac_runner_security" }}
              onClick={() => setCapTrack("mac_runner_security")}
            >
              Mac Runner Security
            </button>
          </div>
        </div>
        <Show when={(catalog()?.count ?? 0) > (catalog()?.items.length ?? 0)}>
          <p class="popi-note" role="status">
            Showing {catalog()?.items.length} of {catalog()?.count} entries. The API returns the
            rest with <code>offset</code>.
          </p>
        </Show>
        <Show when={capabilities.error()}>
          <p role="alert">Shipped capabilities catalog could not be loaded.</p>
        </Show>
        <Show
          when={filteredCapabilities().length > 0}
          fallback={
            <p class="popi-note">
              {capabilities.loading()
                ? "Loading the catalog…"
                : "No capabilities match the current filter."}
            </p>
          }
        >
          <For each={capabilityGroups()}>
            {(group) => (
              <>
                <h4 class="popi-catalog-group">{group.title}</h4>
                <div class="popi-catalog-grid">
                  <For each={group.items}>
                    {(cap) => {
                      const blogHref = safeExternalUrl(cap.blog_post_url);
                      return (
                        <article class="popi-cap-card">
                          <div class="popi-cap-head">
                            <div>
                              <strong>{cap.title}</strong>
                              <span class="popi-subtext popi-mono">{cap.slug}</span>
                            </div>
                            <div class="popi-cap-badges">
                              <Show when={cap.generator_semver}>
                                {(semver) => (
                                  <span
                                    class="popi-badge semver"
                                    data-testid="popi-capability-semver"
                                  >
                                    v{semver()}
                                  </span>
                                )}
                              </Show>
                              <Show when={!isLive(cap)}>
                                <span class="popi-badge status-warn">{cap.state_label}</span>
                              </Show>
                              <span class="popi-badge status-neutral">
                                {TRACK_LABELS[cap.track] ?? cap.track}
                              </span>
                            </div>
                          </div>
                          <p class="popi-cap-summary">{cap.summary}</p>
                          <div class="popi-cap-foot">
                            <Show when={cap.shipped_at}>
                              {(shippedAt) => (
                                <span title={shippedAt()}>Shipped {relTime(shippedAt())}</span>
                              )}
                            </Show>
                            <Show when={blogHref}>
                              {(href) => (
                                <a href={href()} target="_blank" rel="noopener noreferrer">
                                  Read blog post ↗
                                </a>
                              )}
                            </Show>
                          </div>
                        </article>
                      );
                    }}
                  </For>
                </div>
              </>
            )}
          </For>
        </Show>
      </section>

      {/* 4. Submission Evaluation & Rejection Lookup */}
      <section class="popi-section" aria-label="Submission evaluation lookup">
        <div class="popi-section-title">
          <h3>Submission Evaluation &amp; Rejection Lookup</h3>
          <span>Inspect Stage-1 gate status, Multi-Model Council verdict, and rejection code</span>
        </div>
        <p class="popi-note">
          Disagree with a verdict, or think a receipt should credit your work?{" "}
          <DocsLink section="attribution-and-appeals">Ask for a review</DocsLink>.
        </p>
        <form class="popi-lookup-form" onSubmit={(ev) => void onLookupSubmit(ev)}>
          <input
            type="text"
            class="popi-input"
            aria-label="Submission ID"
            placeholder="Enter submission_id (e.g. sub-1234 or UUID)…"
            value={lookupInput()}
            onInput={(ev) => setLookupInput(ev.currentTarget.value)}
          />
          <button type="submit" class="btn" disabled={lookupLoading()}>
            {lookupLoading() ? "Looking up…" : "Look up"}
          </button>
          <Show when={lookupSubmittedId()}>
            <button type="button" class="btn ghost" onClick={clearLookup}>
              Clear
            </button>
          </Show>
        </form>

        <Show when={lookupError()}>
          {(err) => (
            <p role="alert" class="popi-note">
              Could not load evaluation: {err()}
            </p>
          )}
        </Show>

        <Show when={lookupResult()}>
          {(page) => (
            <Show
              when={page().items.length > 0}
              fallback={
                <p class="popi-note" role="status">
                  No PoPI evaluations recorded for submission{" "}
                  <code class="popi-mono">{lookupSubmittedId()}</code>.
                </p>
              }
            >
              <For each={page().items}>
                {(ev) => {
                  const citedHref = safeExternalUrl(ev.cited_blog_url);
                  return (
                    <article class="popi-eval-card" data-testid="popi-eval-card">
                      <div class="popi-eval-head">
                        <span
                          class={
                            "popi-badge " +
                            (ev.stage1_gate_passed ? "status-good" : "status-danger")
                          }
                        >
                          Stage-1 Gate: {ev.stage1_gate_passed ? "PASSED" : "FAILED"}
                        </span>
                        <Show when={ev.stage1_score !== null}>
                          <span class="popi-badge status-neutral">
                            Score {num(ev.stage1_score!)}
                          </span>
                        </Show>
                        <span class={"popi-badge " + councilStatusTone(ev.council_status)}>
                          Council: {formatCouncilStatus(ev.council_status)}
                        </span>
                        <Show when={ev.recommended_tier}>
                          {(tier) => <span class={"popi-badge tier-" + tier()}>Tier {tier()}</span>}
                        </Show>
                        <Show when={ev.gate_slice_eligible}>
                          <span class="popi-badge status-good">Gate slice eligible</span>
                        </Show>
                        <span class="popi-badge status-neutral">
                          {TRACK_LABELS[ev.track] ?? ev.track}
                        </span>
                        <Show when={ev.redacted_for_responsible_disclosure}>
                          <span class="popi-badge status-warn">
                            Private disclosure · withheld until patched
                          </span>
                        </Show>
                        <span class="popi-mode-meta" title={ev.evaluated_at}>
                          Evaluated {relTime(ev.evaluated_at)}
                        </span>
                      </div>

                      <Show when={ev.rejection_code}>
                        {(code) => (
                          <div class="popi-eval-rationale rejected">
                            <div>
                              <span class="popi-badge status-danger">{code()}</span>{" "}
                              <span>{REJECTION_DESCRIPTIONS[code()]}</span>
                            </div>
                            <Show when={ev.public_rationale}>
                              <p style={{ "margin-top": "8px", "margin-bottom": "0" }}>
                                {ev.public_rationale}
                              </p>
                            </Show>
                          </div>
                        )}
                      </Show>

                      <Show when={!ev.rejection_code && ev.public_rationale}>
                        <div class="popi-eval-rationale">
                          <p style={{ margin: "0" }}>{ev.public_rationale}</p>
                        </div>
                      </Show>

                      <For each={ev.not_rewarded ?? []}>
                        {(decline) => (
                          <div class="popi-eval-rationale" data-testid="popi-not-rewarded">
                            <span class="popi-badge status-warn">{decline.label}</span>{" "}
                            <span title={decline.decided_at}>
                              Decided {relTime(decline.decided_at)}
                            </span>
                            <p style={{ "margin-top": "8px", "margin-bottom": "0" }}>
                              {decline.public_reason}
                            </p>
                            <p class="popi-note">
                              The council's verdict stands, and this does not count against a later
                              version.
                            </p>
                          </div>
                        )}
                      </For>

                      <div class="popi-eval-links">
                        <span class="popi-mono" title={ev.source_sha256}>
                          source_sha256 {shortHash(ev.source_sha256, 12, 8)}
                        </span>
                        <Show when={citedHref}>
                          {(href) => (
                            <a href={href()} target="_blank" rel="noopener noreferrer">
                              Cited blog post ↗
                            </a>
                          )}
                        </Show>
                        <Show when={ev.cited_submission_id}>
                          {(cid) => <span class="popi-mono">Cited submission: {cid()}</span>}
                        </Show>
                      </div>

                      <Show when={ev.council_votes.length > 0}>
                        <div class="popi-votes-list" aria-label="Council votes">
                          <For each={ev.council_votes}>
                            {(vote) => (
                              <div class="popi-vote-item">
                                <div class="popi-vote-head">
                                  <strong>{vote.model_family}</strong>
                                  <span
                                    class={
                                      "popi-badge " +
                                      (vote.verdict === "accept" ? "status-good" : "status-danger")
                                    }
                                  >
                                    {vote.verdict}
                                    {vote.impact_tier ? ` · ${vote.impact_tier}` : ""}
                                  </span>
                                </div>
                                <div class="popi-vote-scores">
                                  {vote.model_id} · Nov {vote.novelty}/5 · Gen{" "}
                                  {vote.generalizability}/5 · Fit {vote.product_fit}/5
                                </div>
                                <p class="popi-vote-rationale">{vote.rationale}</p>
                              </div>
                            )}
                          </For>
                        </div>
                      </Show>
                    </article>
                  );
                }}
              </For>
            </Show>
          )}
        </Show>
      </section>
    </section>
  );
}
