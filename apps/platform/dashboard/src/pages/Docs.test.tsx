import { cleanup, fireEvent, render, screen, waitFor, within } from "@solidjs/testing-library";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Sidebar } from "../components/shell/Sidebar";
import { getJSON } from "../lib/api";
import { DOCS, MAC_RUNNER_PVR_URL, plainText, searchDocs } from "../lib/docs-content";
import { DOCS_SECTIONS, docsHref, docsSectionFromPathname, isPageName } from "../lib/router";
import type { DocsSection } from "../lib/router";
import {
  currentPage,
  docsSectionRoute,
  initRouteListeners,
  navigateToDocsSection,
  syncFromLocation,
} from "../stores/routeStore";
import { DocsPage } from "./DocsPage";

vi.mock("../lib/api", () => ({ getJSON: vi.fn() }));

const manifest = (track: string, repos: string[] = []) => ({
  track,
  focus_areas: [`Focus for ${track}`],
  how_to_submit: [`Step for ${track}`],
  target_repos: repos,
  skill_url: `/api/v1/public/popi/tracks/${track}/SKILL.md`,
});

// Every number differs from the documented default, so a passing assertion can
// only come from the payload.
const PAYLOADS: Record<string, unknown> = {
  "/public/popi/leaderboard": {
    mode: "hybrid",
    as_of: "2026-12-23T00:00:00Z",
    taper_curve: "power_law",
    taper_tau_days: 20,
    taper_power_p: 2,
    taper_half_life_days: 45,
    bucket_shares_bps: {
      agent_popi: 5000,
      generator_pobi: 2500,
      security_popi: 1000,
      gate_slice: 1500,
    },
    effective_burn_bps: 1229,
    bucket_utilization: {
      agent_popi: { active_load: 14.22, target: 10, utilization: 1, paid_bps: 5000, burned_bps: 0 },
      security_popi: { active_load: 0, target: 4, utilization: 0, paid_bps: 0, burned_bps: 1000 },
    },
    tier_credits: { T1: 2, T2: 5, T3: 9 },
    entries: [],
    total_active_receipts: 7,
    total_capabilities: 20,
    security_track_policy: {
      target_repo: "ditto-assistant/mac-runner",
      target_repos: ["ditto-assistant/mac-runner", "ditto-assistant/second-target"],
      tier_rubric: [{ tier: "T1", credits: 2, severity: "Low / Medium", summary: "Hardening." }],
    },
  },
  "/public/popi/tracks": {
    as_of: "2026-12-23T00:00:00Z",
    agent_gate_quality_floor: 0.74,
    generator_gate_discrimination_floor: 0.19,
    gate_window_days: 21,
    impact_thresholds: {
      owner_confirmed: true,
      min_sample_size: 1500,
      min_confidence_level: 0.95,
      min_gain: 0.03,
      max_neutral_drop: 0.01,
      min_blind_comparisons: 120,
      min_blind_preference: 0.65,
    },
    tracks: [],
    tracks_by_id: {
      agent: manifest("agent"),
      generator: manifest("generator"),
      mac_runner_security: manifest("mac_runner_security"),
    },
  },
  "/public/bench/config": {
    bench_version: 99,
    harness: { canonical_id: "vendor/model-from-api", reasoning_effort: "medium" },
    dataset: { seed_derivation: "derived from a block hash" },
  },
  "/public/submission-terms": {
    competitions: [
      {
        competition: "memory",
        accepting: true,
        closed_reason: null,
        cooldown: { seconds: 600, scope: "owner_coldkey" },
        fee: { required: true, amount_rao: 75_000_000, asset: "TAO" },
      },
      {
        competition: "generator",
        accepting: false,
        closed_reason: "Uploads are paused.",
        cooldown: { seconds: 86_400, scope: "hotkey" },
        fee: { required: false, amount_rao: 75_000_000, asset: "TAO" },
      },
    ],
  },
};

function serve(overrides: Record<string, unknown> = {}): void {
  vi.mocked(getJSON).mockImplementation(async (path: string) => {
    const key = path.split("?")[0] ?? "";
    const payload = key in overrides ? overrides[key] : PAYLOADS[key];
    if (payload === undefined || payload instanceof Error) throw new Error("HTTP 503");
    return payload as never;
  });
}

function open(path: string): void {
  history.replaceState(null, "", path);
  syncFromLocation();
}

const heading = (level: number) => screen.getByRole("heading", { level }).textContent;
const search = () => screen.getByRole("searchbox", { name: "Search the docs" });

beforeEach(() => {
  serve();
  open("/docs");
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("docs routes", () => {
  it("opens every section from its own URL and keeps that URL", () => {
    expect(isPageName("docs")).toBe(true);
    for (const section of DOCS_SECTIONS) {
      open("/docs/" + section);
      expect(currentPage(), section).toBe("docs");
      expect(docsSectionRoute()).toBe(section);
      expect(location.pathname).toBe("/docs/" + section);
    }
  });

  it("reads /docs as the overview and sends unknown sections there", () => {
    expect(docsSectionFromPathname("/docs/")).toBe("overview");
    for (const path of ["/docs/nope", "/docs/security-popi/extra"]) {
      open(path);
      expect(currentPage()).toBe("docs");
      expect(docsSectionRoute()).toBe("overview");
      expect(location.pathname).toBe("/docs");
    }
  });

  it("follows Back and Forward between sections", async () => {
    initRouteListeners(() => undefined);
    navigateToDocsSection("security-popi");
    navigateToDocsSection("agent-popi");
    history.back();
    await waitFor(() => expect(docsSectionRoute()).toBe("security-popi"));
  });

  it("is in the site navigation", () => {
    open("/leaderboard");
    render(() => (
      <Sidebar
        bench={{ active: 7, desired: 7, status: "activated", hasOlderRuns: false }}
        displayVersion={7}
        epoch={() => null}
        onRefresh={() => undefined}
      />
    ));
    const link = document.querySelector('.nav-item[data-page="docs"]');
    if (!link) throw new Error("missing docs nav item");
    expect(link).toHaveAttribute("href", "/docs");
    fireEvent.click(link);
    expect(currentPage()).toBe("docs");
  });
});

describe("docs page", () => {
  it("switches sections from the rail without a page load", () => {
    render(() => <DocsPage />);
    expect(heading(2)).toBe("Overview and economics");
    const nav = screen.getByRole("navigation", { name: "Documentation sections" });
    const link = within(nav).getByRole("link", { name: "Attribution and appeals" });
    expect(link).toHaveAttribute("href", "/docs/attribution-and-appeals");
    fireEvent.click(link);
    expect(location.pathname).toBe("/docs/attribution-and-appeals");
    expect(heading(2)).toBe("Attribution and appeals");
    expect(link).toHaveAttribute("aria-current", "page");
  });

  it("leaves modified clicks to the browser", () => {
    render(() => <DocsPage />);
    const link = screen.getAllByRole("link", { name: "Agent PoPI track" })[0]!;
    fireEvent.click(link, { metaKey: true });
    expect(docsSectionRoute()).toBe("overview");
  });

  it("renders every section with balanced markup and unique ids", () => {
    for (const section of DOCS_SECTIONS) {
      open("/docs/" + section);
      render(() => <DocsPage />);
      const main = document.querySelector(".docs-main")!;
      const prose = Array.from(main.querySelectorAll("p, li, td, th"))
        .map((el) => el.textContent)
        .join("\n");
      expect(prose, section).not.toMatch(/\*\*|`|\]\(/);
      const ids = Array.from(main.querySelectorAll("[id]")).map((el) => el.id);
      expect(new Set(ids).size).toBe(ids.length);
      cleanup();
    }
  });
});

describe("live values", () => {
  it("shows policy from the API, not the documented defaults", async () => {
    render(() => <DocsPage />);
    expect(await screen.findByTestId("docs-popi-mode")).toHaveTextContent("hybrid");
    await waitFor(() => expect(screen.getByTestId("docs-agent-floor")).toHaveTextContent("0.74"));
    expect(screen.getByTestId("docs-generator-floor")).toHaveTextContent("0.19");
    const buckets = screen.getByTestId("docs-buckets");
    expect(buckets.querySelector('[data-bucket="agent_popi"]')).toHaveTextContent(
      "Agent PoPI50%14.2 of 10 credits50%0%",
    );
    expect(buckets.querySelector('[data-bucket="security_popi"]')).toHaveTextContent(
      "0 of 4 credits0%10%",
    );
    expect(screen.getByTestId("docs-taper")).toHaveTextContent("1 / (1 + t / 20 days) ^ 2");
    // 1 / (1 + 180 / 20)^2 = 1%.
    expect(screen.getByRole("row", { name: /Credit kept/ })).toHaveTextContent("1%");
    expect(screen.getByTestId("docs-bench")).toHaveTextContent("DittoBench v99");
    expect(screen.getByTestId("docs-bench")).toHaveTextContent("vendor/model-from-api");
  });

  it("states each competition's fee, cooldown, and closed uploads", async () => {
    render(() => <DocsPage />);
    const table = await screen.findByTestId("docs-uploads");
    expect(table.querySelector('[data-competition="memory"]')).toHaveTextContent(
      "AgentOpen0.075 TAO10 minutesper coldkey",
    );
    expect(table.querySelector('[data-competition="generator"]')).toHaveTextContent(
      "GeneratorClosedNone1 dayper hotkey",
    );
    expect(screen.getByText(/Generator uploads are closed/).parentElement).toHaveTextContent(
      "Uploads are paused.",
    );
  });

  it("labels defaults and says so when the API is unavailable", async () => {
    vi.mocked(getJSON).mockRejectedValue(new Error("HTTP 503"));
    render(() => <DocsPage />);
    await waitFor(() =>
      expect(screen.getAllByText(/Live values are unavailable/).length).toBeGreaterThan(3),
    );
    expect(screen.getByTestId("docs-buckets")).toHaveTextContent("Default share");
    expect(screen.getByTestId("docs-buckets")).toHaveTextContent("64%");
    expect(screen.getByTestId("docs-agent-floor")).toHaveTextContent("0.70 default");
    expect(screen.queryByText(/Live from/)).toBeNull();
  });

  it("does not call a default live when the API predates the floors", async () => {
    const tracks = { ...(PAYLOADS["/public/popi/tracks"] as Record<string, unknown>) };
    delete tracks["agent_gate_quality_floor"];
    serve({ "/public/popi/tracks": tracks });
    open("/docs/agent-popi");
    render(() => <DocsPage />);
    expect(await screen.findByTestId("docs-focus-agent")).toHaveTextContent("Focus for agent");
    expect(screen.getByTestId("docs-agent-floor")).toHaveTextContent("0.70 default");
  });

  it("shows impact thresholds and live SemVer credits", async () => {
    open("/docs/agent-popi");
    render(() => <DocsPage />);
    expect(await screen.findByTestId("docs-impact")).toHaveTextContent("3 points");
    expect(screen.getByTestId("docs-impact")).toHaveTextContent("1,500 or more");
    cleanup();
    open("/docs/generator-pobi");
    render(() => <DocsPage />);
    await waitFor(() =>
      expect(screen.getByRole("row", { name: /MAJOR/ })).toHaveTextContent("MAJOR (T3)9A"),
    );
  });
});

describe("security disclosure", () => {
  it("leads with the exact private report link and the public-post warning", async () => {
    open("/docs/security-popi");
    render(() => <DocsPage />);
    expect(MAC_RUNNER_PVR_URL).toBe(
      "https://github.com/ditto-assistant/mac-runner/security/advisories/new",
    );
    const callout = screen.getByRole("note");
    expect(callout).toHaveTextContent("Never in public");
    expect(within(callout).getByRole("link")).toHaveAttribute("href", MAC_RUNNER_PVR_URL);
    // The live allowlist adds a form per repository.
    const repos = await screen.findByTestId("docs-security-repos");
    await waitFor(() => expect(within(repos).getAllByRole("link")).toHaveLength(2));
    expect(repos).not.toHaveTextContent("default");
    expect(within(repos).getAllByRole("link")[1]).toHaveAttribute(
      "href",
      "https://github.com/ditto-assistant/second-target/security/advisories/new",
    );
  });

  it("keeps the report link and scope when the API is down", async () => {
    vi.mocked(getJSON).mockRejectedValue(new Error("HTTP 503"));
    open("/docs/security-popi");
    render(() => <DocsPage />);
    expect(screen.getByRole("link", { name: /Open a private report/ })).toHaveAttribute(
      "href",
      MAC_RUNNER_PVR_URL,
    );
    const repos = screen.getByTestId("docs-security-repos");
    expect(repos).toHaveTextContent("ditto-assistant/mac-runner");
    expect(repos).toHaveTextContent("default");
  });

  it("asks for every required advisory field", () => {
    const text = JSON.stringify(DOCS.find((section) => section.id === "security-popi"));
    for (const field of [
      "miner_hotkey",
      "miner_coldkey",
      "target_repo",
      "T1 | T2 | T3",
      "Root cause",
      "Reproducible proof of concept",
      "CLA v1",
      "fix_merged=true",
    ]) {
      expect(text, field).toContain(field);
    }
  });
});

describe("buying guide", () => {
  it("opens with the credits use, the risk, and Ditto's interest", () => {
    open("/docs/buy-and-stake");
    render(() => <DocsPage />);
    const block = screen.getByRole("heading", { name: "What you can do with $DITTO" });
    const intro = block.parentElement!;
    expect(intro).toHaveTextContent("use it to pay for Ditto credits");
    expect(intro).toHaveTextContent("You don't need $DITTO or a crypto wallet");
    const [risk, interest] = within(intro).getAllByRole("note");
    expect(risk).toHaveTextContent("You can lose everything you put in");
    expect(interest).toHaveTextContent("runs subnet 118");
    expect(interest).toHaveTextContent("our team holds $DITTO");
  });
});

describe("quick search", () => {
  it("answers the questions miners ask", () => {
    const expected: Array<[string, DocsSection, string]> = [
      ["report vulnerability", "security-popi", "report-privately"],
      ["model rotation", "overview", "benchmark-model"],
      ["cooldown", "overview", "fees"],
      ["attribution review", "attribution-and-appeals", "request-review"],
      ["ALREADY_SHIPPED_IN_PRODUCT", "agent-popi", "rejection-codes"],
      ["semver", "generator-pobi", "semver"],
      ["discord", "validators-and-api", "get-help"],
      ["buy ditto", "buy-and-stake", "pay-with-ditto"],
    ];
    for (const [query, section, block] of expected) {
      expect(
        searchDocs(query).map((hit) => hit.section + "/" + hit.blockId),
        query,
      ).toContain(section + "/" + block);
    }
    expect(searchDocs("   ")).toEqual([]);
  });

  it("opens a result in its section and clears the query", () => {
    render(() => <DocsPage />);
    fireEvent.input(search(), { target: { value: "cla v1 private fork" } });
    const results = screen.getByTestId("docs-results");
    fireEvent.click(within(results).getByRole("link", { name: "Step 4: offer a fix (optional)" }));
    expect(location.pathname).toBe("/docs/security-popi");
    expect(search()).toHaveValue("");
    expect(document.activeElement).toBe(document.getElementById("docs-private-fix"));
  });

  it("says when nothing matches and returns to the section on Escape", () => {
    render(() => <DocsPage />);
    fireEvent.input(search(), { target: { value: "zzzz" } });
    expect(heading(2)).toBe("Nothing matches");
    expect(screen.getAllByRole("status").some((el) => el.textContent === "0 results")).toBe(true);
    fireEvent.keyDown(search(), { key: "Escape" });
    expect(heading(2)).toBe("Overview and economics");
  });
});

describe("copy", () => {
  const strings = DOCS.flatMap((section) => [
    section.title,
    section.summary,
    ...section.blocks.flatMap((block) => [block.title, JSON.stringify(block.nodes)]),
  ]);

  it("has no em dashes and links only to public hosts", () => {
    const text = strings.join("\n");
    expect(text).not.toContain("—");
    const hosts = Array.from(text.matchAll(/https?:\/\/([^/\s"'`)]+)/g)).map((m) => m[1]);
    expect(Array.from(new Set(hosts)).sort()).toEqual([
      "apps.apple.com",
      "chromewebstore.google.com",
      "discord.com",
      "dittobench.ai",
      "github.com",
      "www.bittensor.com",
    ]);
  });

  it("strips inline markup for search", () => {
    expect(plainText("Read **the** [`guide`](/docs) now")).toBe("Read the guide now");
    expect(docsHref("overview")).toBe("/docs");
  });
});
