import { cleanup, fireEvent, render, screen, within } from "@solidjs/testing-library";
import { afterEach, describe, expect, it, vi } from "vitest";

import { refreshAllEndpoints } from "../data/useEndpoint";
import { getJSON } from "../lib/api";
import type {
  PopiCapabilityPage,
  PopiEvaluationPage,
  PopiPublicLeaderboardResponse,
  PopiReceiptAuditPage,
  PopiReceiptPage,
} from "../types/popi";
import { PopiPage } from "./PopiPage";

vi.mock("../lib/api", () => ({ getJSON: vi.fn() }));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const SAMPLE_BOARD: PopiPublicLeaderboardResponse = {
  mode: "hybrid",
  as_of: "2026-12-20T15:00:00Z",
  taper_curve: "power_law",
  taper_tau_days: 30,
  taper_power_p: 1.5,
  taper_half_life_days: 45,
  bucket_shares_bps: {
    agent_popi: 6400,
    generator_pobi: 1600,
    security_popi: 800,
    gate_slice: 1200,
  },
  burn_fraction: 0.42,
  effective_burn_bps: 4200,
  bucket_utilization: {
    agent_popi: {
      active_load: 6.0,
      target: 10.0,
      utilization: 0.6,
      paid_bps: 3840,
      burned_bps: 2560,
    },
    generator_pobi: {
      active_load: 2.0,
      target: 4.0,
      utilization: 0.5,
      paid_bps: 800,
      burned_bps: 800,
    },
    security_popi: {
      active_load: 2.0,
      target: 4.0,
      utilization: 0.5,
      paid_bps: 400,
      burned_bps: 400,
    },
    gate_slice: {
      active_load: 3.0,
      target: 5.0,
      utilization: 0.6,
      paid_bps: 720,
      burned_bps: 480,
    },
  },
  tier_credits: { T1: 1, T2: 3, T3: 8 },
  entries: [
    {
      miner_hotkey: "5HotkeyTest0000000000000000000000000000000000001",
      miner_coldkey: "5ColdkeyTest000000000000000000000000000000000001",
      agent_popi_weight: 0.384,
      generator_pobi_weight: 0.08,
      security_popi_weight: 0.04,
      gate_slice_weight: 0.072,
      total_weight: 0.576,
      active_agent_receipts: 1,
      active_generator_receipts: 0,
      active_security_receipts: 0,
      gate_slice_submissions: 1,
    },
  ],
  total_active_receipts: 1,
  total_capabilities: 2,
};

const SAMPLE_RECEIPTS: PopiReceiptPage = {
  items: [
    {
      receipt_id: "11111111-1111-1111-1111-111111111111",
      track: "agent",
      miner_coldkey: "5ColdkeyTest000000000000000000000000000000000001",
      miner_hotkey: "5HotkeyTest0000000000000000000000000000000000001",
      submission_id: "sub-alpha",
      source_sha256: "a".repeat(64),
      feature_slug: "episodic-memory-rerank",
      feature_title: "Episodic Memory Reranker",
      feature_summary: "Hybrid temporal-semantic reranking for long-horizon recall.",
      impact_tier: "T3",
      tier_credit: 8.0,
      current_taper: 0.75,
      current_effective_credit: 6.0,
      blog_post_url: "https://heyditto.ai/blog/episodic-memory-rerank",
      private_merge_attestation_sha: "b".repeat(64),
      council_verdict_json: { consensus: "unanimous_accept" },
      shipped_at: "2026-12-10T12:00:00Z",
      revoked_at: null,
      revocation_reason: null,
      minted_by: "backroom",
      created_at: "2026-12-10T12:05:00Z",
    },
  ],
  count: 1,
  limit: 200,
  offset: 0,
};

const SAMPLE_CAPABILITIES: PopiCapabilityPage = {
  items: [
    {
      slug: "episodic-memory-rerank",
      title: "Episodic Memory Reranker",
      summary: "Hybrid temporal-semantic reranking for long-horizon recall.",
      blog_post_url: "https://heyditto.ai/blog/episodic-memory-rerank",
      track: "agent",
      shipped_at: "2026-12-10T12:00:00Z",
      created_by: "backroom",
      created_at: "2026-12-10T12:05:00Z",
    },
    {
      slug: "multi-hop-calendar-pack",
      title: "Multi-Hop Calendar Challenge Pack",
      summary: "Deterministic timezone conflict generator pack.",
      blog_post_url: "https://heyditto.ai/blog/multi-hop-calendar-pack",
      track: "generator",
      shipped_at: "2026-12-12T12:00:00Z",
      created_by: "backroom",
      created_at: "2026-12-12T12:05:00Z",
    },
  ],
  count: 2,
  limit: 200,
  offset: 0,
};

const SAMPLE_EVALUATION: PopiEvaluationPage = {
  items: [
    {
      evaluation_id: "22222222-2222-2222-2222-222222222222",
      track: "agent",
      submission_id: "sub-rejected-1",
      miner_coldkey: "5ColdkeyTest000000000000000000000000000000000001",
      miner_hotkey: "5HotkeyTest0000000000000000000000000000000000001",
      source_sha256: "c".repeat(64),
      stage1_gate_passed: true,
      stage1_score: 0.78,
      council_status: "rejected",
      recommended_tier: null,
      council_votes: [
        {
          model_family: "anthropic",
          model_id: "claude-opus-4-6",
          verdict: "reject",
          novelty: 2,
          generalizability: 4,
          product_fit: 3,
          impact_tier: null,
          rationale: "Already shipped in HeyDitto episodic reranker.",
        },
      ],
      rejection_code: "ALREADY_SHIPPED_IN_PRODUCT",
      public_rationale: "Duplicate of shipped episodic-memory-rerank capability.",
      cited_blog_url: "https://heyditto.ai/blog/episodic-memory-rerank",
      cited_submission_id: "sub-alpha",
      gate_slice_eligible: true,
      recorded_by: "council",
      evaluated_at: "2026-12-19T10:00:00Z",
    },
  ],
  count: 1,
  limit: 50,
  offset: 0,
};

const SAMPLE_LOG: PopiReceiptAuditPage = {
  items: [
    {
      id: 2,
      receipt_id: "11111111-1111-1111-1111-111111111111",
      receipt_version: 2,
      action: "update",
      changes: [{ field: "shipped_at", old: null, new: "2026-12-10T12:00:00+00:00" }],
      reason: "The feature is on for everyone",
      operator_role: "operator",
      backfilled: false,
      created_at: "2026-12-10T12:05:00Z",
    },
  ],
  count: 1,
  limit: 25,
  offset: 0,
};

function mockStandardEndpoints(boardOverrides: Partial<PopiPublicLeaderboardResponse> = {}): void {
  vi.mocked(getJSON).mockImplementation(async (path: string) => {
    if (path.startsWith("/public/popi/leaderboard")) {
      return { ...SAMPLE_BOARD, ...boardOverrides };
    }
    if (path.startsWith("/public/popi/receipts")) {
      return SAMPLE_RECEIPTS;
    }
    if (path.startsWith("/public/popi/receipt-audit")) {
      return SAMPLE_LOG;
    }
    if (path.startsWith("/public/popi/capabilities")) {
      return SAMPLE_CAPABILITIES;
    }
    if (path.startsWith("/public/popi/evaluations/sub-rejected-1")) {
      return SAMPLE_EVALUATION;
    }
    if (path.startsWith("/public/popi/evaluations/sub-missing")) {
      return { items: [], count: 0, limit: 50, offset: 0 };
    }
    throw new Error(`Unexpected path: ${path}`);
  });
}

describe("PopiPage", () => {
  it("renders dynamic burn, 4-bucket utilization bars, balanced 3-track overview, and expandable shipped receipts", async () => {
    mockStandardEndpoints();
    render(() => <PopiPage />);

    expect(await screen.findByTestId("popi-mode")).toHaveTextContent("Mode: hybrid");
    expect(screen.getByTestId("popi-effective-burn")).toHaveTextContent("42%");
    expect(screen.getByRole("progressbar", { name: "Agent PoPI utilization" })).toHaveAttribute(
      "aria-valuenow",
      "60",
    );
    expect(screen.getByRole("progressbar", { name: "Generator PoBI utilization" })).toHaveAttribute(
      "aria-valuenow",
      "50",
    );
    expect(
      screen.getByRole("progressbar", { name: "Mac Runner Security utilization" }),
    ).toHaveAttribute("aria-valuenow", "50");
    expect(
      screen.getByRole("progressbar", { name: "Researchability Gate utilization" }),
    ).toHaveAttribute("aria-valuenow", "60");

    // 3-column Competition Tracks overview presents all three tracks as equal peers
    const tracksOverview = screen.getByTestId("popi-tracks-overview");
    expect(tracksOverview).toHaveTextContent("Agent PoPI");
    expect(tracksOverview).toHaveTextContent("64% pool");
    expect(tracksOverview).toHaveTextContent("Generator PoBI");
    expect(tracksOverview).toHaveTextContent("16% pool");
    expect(tracksOverview).toHaveTextContent("Mac Runner Security");
    expect(tracksOverview).toHaveTextContent("8% pool");

    // Expand miner receipts
    const toggle = screen.getByRole("button", { name: "Receipts (1)" });
    fireEvent.click(toggle);

    expect(await screen.findByText("T3")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Public writeup/ })).toHaveAttribute(
      "href",
      "https://heyditto.ai/blog/episodic-memory-rerank",
    );
  });

  it("labels agent receipts with their impact and shows overrides with the reason", async () => {
    mockStandardEndpoints();
    const base = vi.mocked(getJSON).getMockImplementation()!;
    vi.mocked(getJSON).mockImplementation(async (path: string) => {
      if (path.startsWith("/public/popi/receipts")) {
        return {
          ...SAMPLE_RECEIPTS,
          items: [
            {
              ...SAMPLE_RECEIPTS.items[0]!,
              impact: {
                outcome: "not_measured",
                label: "Impact not measured",
                feature_slug: null,
              },
              impact_override: true,
              impact_override_reason: "Owner approved early",
            },
          ],
        };
      }
      return base(path);
    });
    render(() => <PopiPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Receipts (1)" }));
    expect(await screen.findByTestId("popi-impact-label")).toHaveTextContent("Impact not measured");
    expect(screen.getByText("Impact override")).toBeInTheDocument();
    expect(screen.getByText(/Reason: Owner approved early/)).toBeInTheDocument();
  });

  it("shows a clear preview/migration prep banner when mode is off", async () => {
    mockStandardEndpoints({ mode: "off", effective_burn_bps: 10000, burn_fraction: 1.0 });
    render(() => <PopiPage />);

    expect(await screen.findByTestId("popi-off-banner")).toHaveTextContent(
      "PoPI is in preview / migration prep",
    );
  });

  it("filters shipped capabilities by search query and track", async () => {
    mockStandardEndpoints();
    render(() => <PopiPage />);

    expect(await screen.findByText("Episodic Memory Reranker")).toBeInTheDocument();
    expect(screen.getByText("Multi-Hop Calendar Challenge Pack")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Generator" }));
    expect(screen.queryByText("Episodic Memory Reranker")).not.toBeInTheDocument();
    expect(screen.getByText("Multi-Hop Calendar Challenge Pack")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "All" }));
    const search = screen.getByLabelText("Filter shipped capabilities");
    fireEvent.input(search, { target: { value: "episodic" } });
    expect(screen.getByText("Episodic Memory Reranker")).toBeInTheDocument();
    expect(screen.queryByText("Multi-Hop Calendar Challenge Pack")).not.toBeInTheDocument();
  });

  it("looks up submission evaluations with rejection codes, council votes, and cited blog links", async () => {
    mockStandardEndpoints();
    render(() => <PopiPage />);

    const input = await screen.findByLabelText("Submission ID");
    fireEvent.input(input, { target: { value: "sub-rejected-1" } });
    fireEvent.click(screen.getByRole("button", { name: "Look up" }));

    const card = await screen.findByTestId("popi-eval-card");
    expect(card).toHaveTextContent("Stage-1 Gate: PASSED");
    expect(card).toHaveTextContent("Council: rejected");
    expect(card).toHaveTextContent("ALREADY_SHIPPED_IN_PRODUCT");
    expect(card).toHaveTextContent("Duplicate of shipped episodic-memory-rerank capability.");
    expect(card).toHaveTextContent("anthropic");
    expect(screen.getByRole("link", { name: /Cited blog post/ })).toHaveAttribute(
      "href",
      "https://heyditto.ai/blog/episodic-memory-rerank",
    );
  });

  it("reports when no evaluations exist for a submission ID", async () => {
    mockStandardEndpoints();
    render(() => <PopiPage />);

    const input = await screen.findByLabelText("Submission ID");
    fireEvent.input(input, { target: { value: "sub-missing" } });
    fireEvent.click(screen.getByRole("button", { name: "Look up" }));

    expect(
      await screen.findByText(/No PoPI evaluations recorded for submission/),
    ).toBeInTheDocument();
  });

  it("paginates active receipts beyond 200 so per-miner credit totals and expansions stay complete", async () => {
    const firstReceipt = SAMPLE_RECEIPTS.items[0]!;
    const fillerReceipts = Array.from({ length: 199 }, (_, i) => ({
      ...firstReceipt,
      receipt_id: `filler-${i}`,
      miner_hotkey: `5OtherMiner000000000000000000000000000000000${String(i).padStart(4, "0")}`,
      feature_slug: `filler-feature-${i}`,
      feature_title: `Filler Feature ${i}`,
      current_effective_credit: 1.0,
    }));
    const olderReceipt = {
      ...firstReceipt,
      receipt_id: "33333333-3333-3333-3333-333333333333",
      feature_slug: "older-memory-compaction",
      feature_title: "Older Memory Compaction",
      impact_tier: "T2" as const,
      tier_credit: 3.0,
      current_taper: 0.5,
      current_effective_credit: 1.5,
      shipped_at: "2026-11-01T12:00:00Z",
    };

    vi.mocked(getJSON).mockImplementation(async (path: string) => {
      if (path.startsWith("/public/popi/leaderboard")) {
        return {
          ...SAMPLE_BOARD,
          total_active_receipts: 201,
          entries: [
            {
              ...SAMPLE_BOARD.entries[0]!,
              active_agent_receipts: 2,
            },
          ],
        };
      }
      if (path === "/public/popi/receipts?limit=200&offset=0") {
        return {
          items: [firstReceipt, ...fillerReceipts],
          count: 201,
          limit: 200,
          offset: 0,
        };
      }
      if (path === "/public/popi/receipts?limit=200&offset=200") {
        return {
          items: [olderReceipt],
          count: 201,
          limit: 200,
          offset: 200,
        };
      }
      if (path.startsWith("/public/popi/capabilities")) {
        return SAMPLE_CAPABILITIES;
      }
      throw new Error(`Unexpected path: ${path}`);
    });

    render(() => <PopiPage />);

    // 6.0 (page 1) + 1.5 (page 2) = 7.5 active credits, and 2 expanded receipts
    expect(await screen.findByText("7.5")).toBeInTheDocument();
    const toggle = await screen.findByRole("button", { name: "Receipts (2)" });
    fireEvent.click(toggle);
    expect(await screen.findByText("Older Memory Compaction")).toBeInTheDocument();
  });

  it("handles a truncated receipt ledger truthfully for both missing and partial miner receipts", async () => {
    const firstReceipt = SAMPLE_RECEIPTS.items[0]!;
    const secondMinerHotkey = "5HotkeyTest0000000000000000000000000000000000002";

    vi.mocked(getJSON).mockImplementation(async (path: string) => {
      if (path.startsWith("/public/popi/leaderboard")) {
        return {
          ...SAMPLE_BOARD,
          total_active_receipts: 5000,
          entries: [
            {
              ...SAMPLE_BOARD.entries[0]!,
              active_agent_receipts: 2,
            },
            {
              ...SAMPLE_BOARD.entries[0]!,
              miner_hotkey: secondMinerHotkey,
              active_agent_receipts: 1,
            },
          ],
        };
      }
      if (path.startsWith("/public/popi/receipts?")) {
        const isFirstPage = path.includes("offset=0");
        const filler = Array.from({ length: isFirstPage ? 199 : 200 }, (_, i) => ({
          ...firstReceipt,
          receipt_id: `${path}-filler-${i}`,
          miner_hotkey: `5OtherMiner000000000000000000000000000000000${String(i).padStart(4, "0")}`,
        }));
        return {
          items: isFirstPage ? [firstReceipt, ...filler] : filler,
          count: 5000,
          limit: 200,
          offset: isFirstPage ? 0 : 200,
        };
      }
      if (path.startsWith("/public/popi/capabilities")) {
        return SAMPLE_CAPABILITIES;
      }
      throw new Error(`Unexpected path: ${path}`);
    });

    render(() => <PopiPage />);

    // Both miners have incomplete credit sums when truncated
    const incompleteCells = await screen.findAllByText("Incomplete");
    expect(incompleteCells).toHaveLength(2);

    // Partial fetched list shows truncation status
    fireEvent.click(screen.getByRole("button", { name: "Receipts (1)" }));
    expect(
      await screen.findByText(
        /Showing 1 of 2 active receipts \(ledger exceeded the 20-page fetch cap\)/,
      ),
    ).toBeInTheDocument();

    // Missing fetched receipts does not falsely claim no shipped receipts exist
    fireEvent.click(screen.getByRole("button", { name: "Receipts (0)" }));
    expect(
      await screen.findByText(/Receipt ledger exceeded the 20-page fetch cap/),
    ).toBeInTheDocument();
  });

  it("refetches receipts on refreshAllEndpoints and unregisters on unmount", async () => {
    mockStandardEndpoints();
    const { unmount } = render(() => <PopiPage />);

    await screen.findByTestId("popi-mode");
    const callsBefore = vi
      .mocked(getJSON)
      .mock.calls.filter(([p]) => p.startsWith("/public/popi/receipts")).length;
    expect(callsBefore).toBe(1);

    refreshAllEndpoints();
    await vi.waitFor(() => {
      const callsAfter = vi
        .mocked(getJSON)
        .mock.calls.filter(([p]) => p.startsWith("/public/popi/receipts")).length;
      expect(callsAfter).toBe(2);
    });

    unmount();
    refreshAllEndpoints();
    await Promise.resolve();
    const callsAfterUnmount = vi
      .mocked(getJSON)
      .mock.calls.filter(([p]) => p.startsWith("/public/popi/receipts")).length;
    expect(callsAfterUnmount).toBe(2);
  });

  it("distinguishes a failed receipt fetch from an empty receipt ledger", async () => {
    vi.mocked(getJSON).mockImplementation(async (path: string) => {
      if (path.startsWith("/public/popi/leaderboard")) return SAMPLE_BOARD;
      if (path.startsWith("/public/popi/receipts")) throw new Error("receipts offline");
      if (path.startsWith("/public/popi/capabilities")) return SAMPLE_CAPABILITIES;
      throw new Error(`Unexpected path: ${path}`);
    });

    render(() => <PopiPage />);

    expect(await screen.findByText("Unavailable")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Receipts (0)" }));
    expect(
      await screen.findByText(
        /Receipt ledger could not be loaded; credit sums for this hotkey are unavailable\./,
      ),
    ).toBeInTheDocument();
  });

  it("renders an explicit error alert when the PoPI leaderboard fails to load", async () => {
    vi.mocked(getJSON).mockRejectedValue(new Error("offline"));
    render(() => <PopiPage />);

    expect(await screen.findByText(/PoPI leaderboard could not be loaded/)).toBeInTheDocument();
  });

  it("surfaces the Mac Runner Security & Pentest track rubric and capability filter", async () => {
    vi.mocked(getJSON).mockImplementation(async (path: string) => {
      if (path.startsWith("/public/popi/leaderboard")) return SAMPLE_BOARD;
      if (path.startsWith("/public/popi/receipts")) return SAMPLE_RECEIPTS;
      if (path.startsWith("/public/popi/capabilities")) {
        return {
          ...SAMPLE_CAPABILITIES,
          items: [
            ...SAMPLE_CAPABILITIES.items,
            {
              slug: "mac-runner-pf-lockdown",
              title: "pf Isolation Hardening",
              summary: "Blocks VM egress leak on mac-runner.",
              blog_post_url: "https://heyditto.ai/security/pf-lockdown",
              track: "mac_runner_security",
              shipped_at: "2026-12-21T12:00:00Z",
              created_by: "backroom",
              created_at: "2026-12-21T12:00:00Z",
            },
          ],
          count: SAMPLE_CAPABILITIES.count + 1,
        };
      }
      throw new Error(`Unexpected path: ${path}`);
    });

    render(() => <PopiPage />);
    const secSection = await screen.findByTestId("popi-security-track");
    expect(secSection).toHaveTextContent("Mac Runner Security disclosure");
    expect(secSection).toHaveTextContent("ditto-assistant/mac-runner");
    expect(secSection).toHaveTextContent("private_advisory_or_encrypted_submission");
    expect(secSection).toHaveTextContent("8 credits");

    fireEvent.click(screen.getByRole("button", { name: "Mac Runner Security" }));
    expect(screen.getByText("pf Isolation Hardening")).toBeInTheDocument();
    expect(screen.queryByText("Episodic Memory Reranker")).not.toBeInTheDocument();
  });

  it("reflects configured tier credits and public security disclosure policy in the track overview", async () => {
    mockStandardEndpoints({
      tier_credits: { T1: 2, T2: 5, T3: 10 },
      security_track_policy: {
        ...SAMPLE_BOARD.security_track_policy!,
        disclosure_channel: "public",
      },
    });
    render(() => <PopiPage />);

    const tracksOverview = await screen.findByTestId("popi-tracks-overview");
    expect(tracksOverview).toHaveTextContent("T1 (2 cr) / T2 (5 cr) / T3 (10 cr)");
    expect(tracksOverview).not.toHaveTextContent("T1 (1 cr) / T2 (3 cr) / T3 (8 cr)");
    expect(tracksOverview).not.toHaveTextContent("private disclosure until merged");
    expect(tracksOverview).not.toHaveTextContent("withheld until patched");
    expect(tracksOverview).toHaveTextContent("public disclosure channel configured above");
  });

  it("renders generator_semver badges on generator receipts and capabilities when present", async () => {
    vi.mocked(getJSON).mockImplementation(async (path: string) => {
      if (path.startsWith("/public/popi/leaderboard")) {
        return {
          ...SAMPLE_BOARD,
          entries: [
            {
              ...SAMPLE_BOARD.entries[0]!,
              active_generator_receipts: 1,
            },
          ],
        };
      }
      if (path.startsWith("/public/popi/receipts")) {
        return {
          ...SAMPLE_RECEIPTS,
          items: [
            SAMPLE_RECEIPTS.items[0]!,
            {
              ...SAMPLE_RECEIPTS.items[0]!,
              receipt_id: "44444444-4444-4444-4444-444444444444",
              track: "generator" as const,
              feature_slug: "multi-hop-calendar-pack",
              feature_title: "Multi-Hop Calendar Challenge Pack",
              impact_tier: "T2" as const,
              generator_semver: "20.1.0",
            },
          ],
          count: 2,
        };
      }
      if (path.startsWith("/public/popi/capabilities")) {
        return {
          ...SAMPLE_CAPABILITIES,
          items: [
            SAMPLE_CAPABILITIES.items[0]!,
            {
              ...SAMPLE_CAPABILITIES.items[1]!,
              generator_semver: "20.1.0",
            },
          ],
        };
      }
      throw new Error(`Unexpected path: ${path}`);
    });

    render(() => <PopiPage />);

    // Capability card shows v20.1.0 badge only for the capability with generator_semver
    const capBadges = await screen.findAllByTestId("popi-capability-semver");
    expect(capBadges).toHaveLength(1);
    expect(capBadges[0]).toHaveTextContent("v20.1.0");

    // Expanded miner receipts show v20.1.0 badge only for the receipt with generator_semver
    fireEvent.click(await screen.findByRole("button", { name: "Receipts (2)" }));
    const receiptBadges = await screen.findAllByTestId("popi-generator-semver");
    expect(receiptBadges).toHaveLength(1);
    expect(receiptBadges[0]).toHaveTextContent("v20.1.0");
  });

  it("renders expandable How to Submit & Agent Skill guides, copyable SKILL.md URLs, and multi-repo target badges", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    mockStandardEndpoints({
      security_track_policy: {
        track: "mac_runner_security",
        title: "Mac Runner Security & Pentest",
        target_repo: "ditto-assistant/mac-runner",
        target_repos: ["ditto-assistant/mac-runner", "ditto-assistant/ditto-app"],
        disclosure_channel: "private_advisory_or_encrypted_submission",
        reproducible_poc_required: true,
        private_until_fix_merged: true,
        tier_rubric: [
          { tier: "T1", credits: 1, severity: "Low / Medium", summary: "Hardening fix" },
          { tier: "T2", credits: 3, severity: "High", summary: "High vuln + PoC" },
          { tier: "T3", credits: 8, severity: "Critical", summary: "Critical VM escape" },
        ],
      },
      track_instructions: {
        agent: {
          title: "Agent PoPI",
          summary: "Live custom agent summary.",
          submission_channel: "dittobench_agent_upload",
          submission_url: "https://dittobench.ai/reviews",
          skill_repo_url:
            "https://github.com/ditto-assistant/ditto-subnet/blob/main/.agents/skills/mine/SKILL.md",
          how_to_submit: ["Run local rehearsal", "Upload via ditto upload"],
          focus_areas: ["Episodic temporal memory"],
          instructions_markdown: "## Agent guide",
        },
        generator: {
          title: "Generator PoBI",
          summary: "Live custom generator summary.",
          submission_channel: "dittobench_generator_upload",
          submission_url: "https://dittobench.ai/generators",
          skill_repo_url: null,
          how_to_submit: ["Submit via ditto generator upload"],
          focus_areas: ["Un-regexable task families"],
          instructions_markdown: "## Generator guide",
        },
        mac_runner_security: {
          title: "Mac Runner Security",
          summary: "Live multi-repo security scope.",
          submission_channel: "github_private_vulnerability_reporting",
          submission_url: "https://github.com/ditto-assistant/mac-runner/security/advisories/new",
          skill_repo_url:
            "https://github.com/ditto-assistant/mac-runner/blob/main/.agents/skills/sn118-security-popi/SKILL.md",
          how_to_submit: [
            "Link GitHub to hotkey on dittobench.ai",
            "File private advisory with PoC + CLA v1",
          ],
          focus_areas: ["Electron IPC escapes in ditto-app", "Tier 2 VM escapes"],
          instructions_markdown: "## Security guide",
        },
      },
    });

    render(() => <PopiPage />);

    // Multi-repo target badges render on the Security PoPI card
    const repoBadges = await screen.findByTestId("popi-security-target-repos");
    expect(repoBadges).toHaveTextContent("ditto-assistant/mac-runner");
    expect(repoBadges).toHaveTextContent("ditto-assistant/ditto-app");

    // Expandable How to Submit & Agent Skill blocks exist on all 3 tracks
    const secGuide = screen.getByTestId("popi-track-guide-mac_runner_security");
    expect(secGuide).toHaveTextContent("How to Submit & Agent Skill");
    expect(secGuide).toHaveTextContent("Electron IPC escapes in ditto-app");
    expect(secGuide).toHaveTextContent("Link GitHub to hotkey on dittobench.ai");
    expect(secGuide).toHaveTextContent("File private advisory with PoC + CLA v1");

    const secSkillCmd = screen.getByTestId("popi-skill-cmd-mac_runner_security");
    expect(secSkillCmd).toHaveTextContent(
      "curl -fsSL https://platform-api.heyditto.ai/api/v1/public/popi/tracks/mac_runner_security/SKILL.md",
    );

    const agentSkillCmd = screen.getByTestId("popi-skill-cmd-agent");
    expect(agentSkillCmd).toHaveTextContent(
      "curl -fsSL https://platform-api.heyditto.ai/api/v1/public/popi/tracks/agent/SKILL.md",
    );

    const genSkillCmd = screen.getByTestId("popi-skill-cmd-generator");
    expect(genSkillCmd).toHaveTextContent(
      "curl -fsSL https://platform-api.heyditto.ai/api/v1/public/popi/tracks/generator/SKILL.md",
    );

    // Direct GitHub PVR submission link on security track
    expect(screen.getByRole("link", { name: /Report Privately on GitHub/ })).toHaveAttribute(
      "href",
      "https://github.com/ditto-assistant/mac-runner/security/advisories/new",
    );

    // Copy button writes the exact curl command to clipboard
    fireEvent.click(
      screen.getByRole("button", { name: "Copy Mac Runner Security SKILL.md command" }),
    );
    expect(writeText).toHaveBeenCalledWith(
      "curl -fsSL https://platform-api.heyditto.ai/api/v1/public/popi/tracks/mac_runner_security/SKILL.md",
    );
  });

  it("shows a confirmed receipt without a merge, shipped date or writeup", async () => {
    mockStandardEndpoints();
    const base = vi.mocked(getJSON).getMockImplementation()!;
    vi.mocked(getJSON).mockImplementation(async (path: string) =>
      path.startsWith("/public/popi/receipts")
        ? {
            ...SAMPLE_RECEIPTS,
            items: [
              {
                ...SAMPLE_RECEIPTS.items[0]!,
                state: "confirmed",
                state_label: "Improvement confirmed",
                blog_post_url: null,
                private_merge_attestation_sha: null,
                shipped_at: null,
              },
            ],
          }
        : base(path),
    );
    render(() => <PopiPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Receipts (1)" }));
    expect(await screen.findByTestId("popi-receipt-state")).toHaveTextContent(
      "Improvement confirmed",
    );
    expect(screen.queryByRole("link", { name: /Public writeup/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/^Live .*ago$/)).not.toBeInTheDocument();
  });

  it("shows the receipt log and keeps rewarded features apart from shipped ones", async () => {
    mockStandardEndpoints();
    const base = vi.mocked(getJSON).getMockImplementation()!;
    vi.mocked(getJSON).mockImplementation(async (path: string) =>
      path.startsWith("/public/popi/capabilities")
        ? {
            ...SAMPLE_CAPABILITIES,
            items: [
              SAMPLE_CAPABILITIES.items[0]!,
              {
                ...SAMPLE_CAPABILITIES.items[1]!,
                state: "confirmed",
                state_label: "Improvement confirmed",
                blog_post_url: null,
                shipped_at: null,
              },
            ],
          }
        : base(path),
    );
    render(() => <PopiPage />);
    const log = within(await screen.findByRole("region", { name: "Receipt log" }));
    expect(await log.findByText("The feature is on for everyone")).toBeInTheDocument();
    expect(log.getByText(/Live since: not set → 2026-12-10/)).toBeInTheDocument();

    const heading = await screen.findByRole("heading", { name: "Rewarded, not live yet" });
    const rewarded = within(heading.nextElementSibling as HTMLElement);
    expect(rewarded.getByText("Multi-Hop Calendar Challenge Pack")).toBeInTheDocument();
    expect(rewarded.getByText("Improvement confirmed")).toBeInTheDocument();
    expect(rewarded.queryByText("Episodic Memory Reranker")).not.toBeInTheDocument();
    expect(rewarded.queryByText(/^Shipped/)).not.toBeInTheDocument();
  });

  it("shows that accepted work was not rewarded, and why", async () => {
    mockStandardEndpoints();
    const base = vi.mocked(getJSON).getMockImplementation()!;
    vi.mocked(getJSON).mockImplementation(async (path: string) =>
      path.startsWith("/public/popi/evaluations/")
        ? {
            ...SAMPLE_EVALUATION,
            items: [
              {
                ...SAMPLE_EVALUATION.items[0]!,
                council_status: "accepted",
                rejection_code: null,
                not_rewarded: [
                  {
                    label: "Not rewarded",
                    covers: "submission",
                    public_reason: "Too little room for a clear gain.",
                    decided_at: "2026-12-27T16:00:00Z",
                  },
                ],
              },
            ],
          }
        : base(path),
    );
    render(() => <PopiPage />);
    fireEvent.input(screen.getByLabelText("Submission ID"), { target: { value: "sub-one" } });
    fireEvent.click(screen.getByRole("button", { name: "Look up" }));
    const note = await screen.findByTestId("popi-not-rewarded");
    expect(note).toHaveTextContent("Not rewarded");
    expect(note).toHaveTextContent("Too little room for a clear gain.");
    expect(screen.getByTestId("popi-eval-card")).toHaveTextContent("Council: accepted");
  });
});
