import { cleanup, fireEvent, render, screen, waitFor, within } from "@solidjs/testing-library";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { athReviewSnapshot, athSnapshotLabel } from "../components/reviews/ath";
import { REFRESH_MS } from "../lib/config";
import { syncFromLocation } from "../stores/routeStore";
import { installFixtureFetch, loadFixture } from "../test-fixtures";
import type { BountyDetail } from "../types/bounty";
import type { AthSnapshot } from "../types/pipeline";
import { AthPage } from "./AthPage";
import { ReviewsPage } from "./ReviewsPage";
import { clearMinerSession, setMinerSession } from "../stores/sessionStore";

const athFixture = loadFixture<AthSnapshot>("activity-ath");
const firstEntry = (athFixture.entries ?? [])[0] as NonNullable<
  NonNullable<AthSnapshot["entries"]>[number]
>;

let restoreFetch: (() => void) | null = null;
let fetchSpy: ReturnType<typeof vi.spyOn> | null = null;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-07-31T14:00:00Z"));
  history.replaceState(null, "", "/#/ath");
  syncFromLocation();
  restoreFetch = installFixtureFetch();
  fetchSpy = vi.spyOn(globalThis, "fetch");
});

afterEach(() => {
  cleanup();
  fetchSpy?.mockRestore();
  fetchSpy = null;
  restoreFetch?.();
  restoreFetch = null;
  vi.useRealTimers();
});

function fetchedPaths(): string[] {
  return (fetchSpy?.mock.calls ?? []).map((call: unknown[]) => String(call[0]));
}

/** Serve custom ATH snapshots per page number (other paths 404). */
function stubAthFetch(responder: (page: number) => AthSnapshot): void {
  // Unwind the spy first: mockRestore reinstates the fetch it wrapped.
  fetchSpy?.mockRestore();
  restoreFetch?.();
  restoreFetch = null;
  globalThis.fetch = ((input: RequestInfo | URL) => {
    const raw = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const url = new URL(raw, "http://fixtures.test");
    if (!url.pathname.endsWith("/public/activity")) {
      return Promise.resolve(new Response("{}", { status: 404 }));
    }
    return Promise.resolve(
      new Response(JSON.stringify(responder(Number(url.searchParams.get("page")) || 1)), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
  }) as typeof fetch;
  fetchSpy = vi.spyOn(globalThis, "fetch");
}

async function renderPage(): Promise<void> {
  render(() => <AthPage />);
  await waitFor(() => expect(document.getElementById("ath-count")?.textContent).toBe("50"));
}

// ── Row 9: the public queue, its explainer, and the honest states ───────────
describe("public miner-facing ATH review queue (row 9)", () => {
  it("routes as its own page and explains holds without discarding work", async () => {
    await renderPage();
    expect(document.querySelector('section.page[data-page="ath"]')).toBeTruthy();
    const text = document.body.textContent ?? "";
    expect(text).toContain("High scores get a second look.");
    expect(text).toContain("Recorded scores stay preserved");
    expect(text).toContain("emission eligibility pauses");
    // The three outcomes, each with its consequence.
    expect(text).toContain("A clear restores eligibility");
    expect(text).toContain("The submission closes with a public status update.");
    expect(text).toContain("A fresh evaluation replaces the held result");
  });

  it("fans out over the public activity endpoint only", async () => {
    await renderPage();
    const paths = fetchedPaths();
    expect(
      paths.some((path) =>
        path.includes("/public/activity?review=ath&status=under_review&limit=200&page=1"),
      ),
    ).toBe(true);
    // Public data only: no admin endpoint, no credential on any request.
    expect(paths.every((path) => path.includes("/public/"))).toBe(true);
    expect(paths.some((path) => path.includes("/admin/"))).toBe(false);
    for (const call of fetchSpy?.mock.calls ?? []) {
      const init = call[1] as RequestInit | undefined;
      const headers = (init?.headers ?? {}) as Record<string, string>;
      expect(Object.keys(headers).map((k) => k.toLowerCase())).not.toContain("authorization");
    }
    expect(document.body.textContent).not.toContain("Authorization");
  });

  it("summarizes the queue and labels the snapshot's age honestly", async () => {
    await renderPage();
    expect(document.getElementById("ath-count")?.textContent).toBe("50");
    expect(document.getElementById("ath-oldest")?.textContent).toBe("14d ago");
    expect(document.getElementById("ath-scores")?.textContent).toBe("93");
    // Fixture generated_at is ~2h before the frozen clock: older than two
    // refresh ticks, so the label says cached — never fresh-as-live.
    const snapshot = document.getElementById("ath-snapshot") as HTMLElement;
    expect(snapshot.textContent).toBe("Cached snapshot · 2h ago");
    expect(snapshot.classList.contains("stale")).toBe(true);
    expect(snapshot).toHaveAttribute("role", "status");
    // The combined loading/empty state is hidden while entries render.
    const state = document.getElementById("ath-review-state") as HTMLElement;
    expect(state.hidden).toBe(true);
    expect(document.getElementById("ath-review-list")).toHaveAttribute("aria-live", "polite");
  });

  it("renders each held card with anchors, copy controls, and preserved scores", async () => {
    await renderPage();
    const card = document.querySelector(".ath-review-card") as HTMLElement;
    expect(card).toHaveAttribute("aria-label", "ATH review for silica, Submission v1");
    // Agent + miner identities are entity anchors with copy controls.
    const agentAnchor = card.querySelector('[data-entity-link="agent"]');
    expect(agentAnchor).toHaveTextContent("silica, Submission v1");
    expect(card.querySelector(".ath-id-line code")?.textContent).toBe(firstEntry.agent_id);
    expect(card.querySelector('.ath-id-line .copy[data-copy-label="agent ID"]')).toHaveAttribute(
      "data-key",
      firstEntry.agent_id,
    );
    const minerCopy = card.querySelector('.ath-hotkey .copy[data-copy-label="miner hotkey"]');
    expect(minerCopy).toHaveAttribute("data-key", firstEntry.miner_hotkey);
    expect(card.querySelector('[data-entity-link="miner"]')).toBeTruthy();
    // Submitted / Held (review_opened_at) grid, preserved composite, count.
    expect(card.textContent).toContain("Submitted");
    expect(card.textContent).toContain("Held");
    expect(card.textContent).toContain("ATH review pending");
    const scores = card.querySelector(".ath-score") as HTMLElement;
    expect(scores.textContent).toContain("Scores recorded");
    expect(scores.querySelectorAll("strong")[0]?.textContent).toBe(String(firstEntry.score_count));
    expect(scores.querySelectorAll("strong")[1]?.textContent).toBe(
      Number(firstEntry.preserved_composite).toFixed(3),
    );
    // #622: the hold reason is the CURRENT operator reason.
    const hold = card.querySelector(".ath-hold-reason") as HTMLElement;
    expect(hold.querySelector("b")?.textContent).toBe("Current operator reason");
    expect(hold.textContent).toContain(String(firstEntry.review_reason));
  });

  it("stitches a deep queue through bounded fan-out pagination", async () => {
    const entry = (overrides: Record<string, unknown>): Record<string, unknown> => ({
      ...firstEntry,
      ...overrides,
    });
    stubAthFetch((page) =>
      page === 1
        ? {
            entries: [entry({ agent_id: "p1-a" }), entry({ agent_id: "p1-b" })] as never,
            total_pages: 3,
            generated_at: "2026-07-31T13:59:30Z",
          }
        : {
            entries: [entry({ agent_id: "p" + page })] as never,
            total_pages: 3,
            generated_at: "2026-07-31T13:59:30Z",
          },
    );
    render(() => <AthPage />);
    await waitFor(() => expect(document.getElementById("ath-count")?.textContent).toBe("4"));
    const pages = fetchedPaths()
      .filter((path) => path.includes("review=ath"))
      .map((path) => new URLSearchParams(path.split("?")[1] ?? "").get("page"));
    expect(pages).toEqual(["1", "2", "3"]);
    expect(document.querySelectorAll(".ath-review-card").length).toBe(4);
    // A fresh stitch (generated seconds ago) is labeled as the public
    // snapshot, not cached.
    expect(document.getElementById("ath-snapshot")?.textContent).toBe("Public snapshot · 30s ago");
  });

  it("shows empty and failed states in honest words — no example data", async () => {
    stubAthFetch(() => ({ entries: [], total_pages: 1, generated_at: "2026-07-31T13:59:59Z" }));
    render(() => <AthPage />);
    await waitFor(() =>
      expect(document.getElementById("ath-review-state")?.textContent).toContain(
        "No active ATH reviews.",
      ),
    );
    expect((document.getElementById("ath-review-state") as HTMLElement).hidden).toBe(false);
    cleanup();

    // Cold failure: no cached snapshot to fall back on.
    fetchSpy?.mockRestore();
    globalThis.fetch = (() => Promise.reject(new Error("down"))) as typeof fetch;
    fetchSpy = vi.spyOn(globalThis, "fetch");
    render(() => <AthPage />);
    await waitFor(() =>
      expect(document.getElementById("ath-review-state")?.textContent).toContain(
        "Could not load active reviews.",
      ),
    );
    const state = document.getElementById("ath-review-state") as HTMLElement;
    expect(state.classList.contains("error")).toBe(true);
    expect(state.textContent).toContain("No example or private data is shown.");
    expect(document.getElementById("ath-count")?.textContent).toBe("–");
    expect(document.getElementById("ath-snapshot")?.textContent).toBe(
      "Public review snapshot unavailable",
    );
  });

  it("labels a failed refresh as the last public snapshot (unit)", () => {
    const snapshot: AthSnapshot = { entries: [], generated_at: "2026-07-31T13:59:30Z" };
    const now = Date.now();
    expect(athSnapshotLabel(snapshot, false, now)).toEqual({
      text: "Public snapshot · 30s ago",
      stale: false,
    });
    // Older than two refresh ticks: cached, stale.
    const old = { ...snapshot, generated_at: new Date(now - REFRESH_MS * 2 - 1000).toISOString() };
    expect(athSnapshotLabel(old, false, now).text).toContain("Cached snapshot · ");
    expect(athSnapshotLabel(old, false, now).stale).toBe(true);
    // A failed refresh keeps the cache visible but says so.
    expect(athSnapshotLabel(snapshot, true, now)).toEqual({
      text: "Refresh failed · showing last public snapshot",
      stale: true,
    });
  });

  it("builds the fan-out from page 1's total_pages (unit)", async () => {
    stubAthFetch((page) => ({
      entries: [{ agent_id: "unit-p" + page }] as never,
      total_pages: 2,
      generated_at: "2026-07-31T13:59:59Z",
    }));
    const snapshot = await athReviewSnapshot();
    expect(snapshot.entries?.map((e) => e.agent_id)).toEqual(["unit-p1", "unit-p2"]);
    expect(snapshot.count).toBe(2);
    expect(snapshot.total).toBe(2);
  });
});

// ── Weekend drift #622: current review reason, initial hold as history ──────
// An operator can revise the hold reason or reopen a review. The card's
// status names the event, the lead reason is the CURRENT one, and the
// initial hold reason stays visible as labeled history when it differs.
describe("current ATH review reason (#622)", () => {
  it("names a reopened review and keeps the initial hold reason as history", async () => {
    stubAthFetch(() => ({
      entries: [
        {
          ...firstEntry,
          review_event: "reopened",
          review_reason: "manual re-check of tool-call provenance",
          review_original_reason: "content near-duplicate of agent abc",
        },
      ] as never,
      total_pages: 1,
      generated_at: "2026-07-31T13:59:59Z",
    }));
    render(() => <AthPage />);
    await waitFor(() => expect(document.querySelector(".ath-review-card")).toBeTruthy());
    const card = document.querySelector(".ath-review-card") as HTMLElement;
    expect(card.querySelector(".ath-review-status")?.textContent).toBe("ATH review reopened");
    const holds = Array.from(card.querySelectorAll(".ath-hold-reason"), (hold) => [
      hold.querySelector("b")?.textContent,
      hold.querySelector("span")?.textContent,
    ]);
    expect(holds).toEqual([
      ["Current operator reason", "manual re-check of tool-call provenance"],
      ["Initial hold reason", "content near-duplicate of agent abc"],
    ]);
  });

  it("shows no history block when the reason never changed", async () => {
    stubAthFetch(() => ({
      entries: [
        {
          ...firstEntry,
          review_event: "opened",
          review_reason: "held for review",
          review_original_reason: "held for review",
        },
      ] as never,
      total_pages: 1,
      generated_at: "2026-07-31T13:59:59Z",
    }));
    render(() => <AthPage />);
    await waitFor(() => expect(document.querySelector(".ath-review-card")).toBeTruthy());
    const card = document.querySelector(".ath-review-card") as HTMLElement;
    expect(card.querySelector(".ath-review-status")?.textContent).toBe("ATH review pending");
    expect(card.querySelectorAll(".ath-hold-reason").length).toBe(1);
    expect(card.textContent).not.toContain("Initial hold reason");
  });
});

async function checkWallet(): Promise<void> {
  fireEvent.click(await screen.findByRole("button", { name: "Connect Bittensor wallet" }));
  await waitFor(() => {
    expect(screen.getByRole("button", { name: "Check coldkey link" })).toBeEnabled();
  });
  fireEvent.click(screen.getByRole("button", { name: "Check coldkey link" }));
}

describe("Ditto account linking in the miner console", () => {
  const hotkey = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY";
  const coldkey =
    loadFixture<BountyDetail>("bounty-detail").revisions.at(-1)!.terms.fee_escrow_coldkey;
  const attempt = "afeb26bd-7177-4613-a45e-adcbaa0ff694";
  const authorize = "https://api.heyditto.ai/oauth/authorize?client_id=dittobench-0f6392";
  const linked = {
    miner_coldkey: coldkey,
    ditto_user_id: "coldkey-holder",
    ditto_email: "coldkey@example.test",
    granted_scopes: ["openid", "email", "credits:spend"],
    credits_spend_enabled: true,
  };

  beforeEach(() => {
    history.replaceState(null, "", "/reviews");
    setMinerSession({
      token: "miner-session",
      hotkey,
      scopes: ["read"],
      expiresAt: "2099-01-01T00:00:00Z",
    });
  });

  afterEach(() => {
    clearMinerSession();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function serveMiner(
    status: object,
    coldkeyResponse: (path: string, request?: RequestInit) => Response = () =>
      new Response(null, { status: 404 }),
  ): void {
    fetchSpy?.mockImplementation(async (input: RequestInfo | URL, request?: RequestInit) => {
      const path = String(input).replace(/^\/api\/v1/, "");
      if (path === "/me") {
        return Response.json({
          session: { miner_hotkey: hotkey, expires_at: "2099-01-01" },
          profile: {},
          commands: [],
        });
      }
      if (path === "/me/submissions") return Response.json([]);
      if (path === "/me/reviews") return Response.json({ reviews: [] });
      if (path === "/me/ditto-link") return Response.json(status);
      return coldkeyResponse(path, request);
    });
  }

  function stubWallet() {
    const signRaw = vi.fn(async (_payload: { address: string; data: string; type: string }) => ({
      signature: "0x01" + "ab".repeat(64),
    }));
    vi.stubGlobal("injectedWeb3", {
      talisman: {
        enable: vi.fn(async () => ({
          accounts: {
            get: async () => [{ address: coldkey, name: "Cold wallet", type: "sr25519" }],
          },
          signer: { signRaw },
        })),
      },
    });
    return signRaw;
  }

  const consent = /Allow Ditto credits spending/;

  it("shows the coldkey callback in the OAuth tab without querying the hotkey attempt", () => {
    history.replaceState(null, "", "/#/reviews?coldkey-ditto=1&ditto=confirm&attempt=" + attempt);
    render(() => <ReviewsPage />);
    expect(screen.getByRole("heading", { name: "Coldkey sign-in" })).toBeInTheDocument();
    expect(screen.getByText(/Return to the original tab/)).toBeInTheDocument();
    expect(fetchedPaths()).toEqual([]);
  });

  it("shows the linked hotkey and coldkey with their own spending permissions", async () => {
    serveMiner({
      enabled: true,
      allow_spend_scope: true,
      link: {
        ditto_user_id: "hotkey-holder",
        ditto_email: "hotkey@example.test",
        granted_scopes: ["openid", "email"],
        credits_spend_enabled: false,
      },
      coldkey_link: linked,
    });
    render(() => <ReviewsPage />);
    const hot = await screen.findByRole("region", { name: "Hotkey Ditto account" });
    const cold = screen.getByRole("region", { name: "Coldkey Ditto account" });
    expect(within(hot).getByText("hotkey@example.test")).toBeInTheDocument();
    expect(within(hot).getByText("Identity only")).toBeInTheDocument();
    expect(within(cold).getByText("coldkey@example.test")).toBeInTheDocument();
    expect(within(cold).getByText("Credits spending enabled")).toBeInTheDocument();
    expect(within(cold).getByText(coldkey)).toBeInTheDocument();
  });

  it.each([false, true])("gates the hotkey consent checkbox (allowed: %s)", async (allowed) => {
    const assign = vi.fn();
    vi.stubGlobal("location", {
      ...location,
      origin: "https://dittobench.ai",
      pathname: "/reviews",
      search: "",
      hash: "",
      assign,
    });
    const start = vi.fn();
    serveMiner({ enabled: true, allow_spend_scope: allowed, link: null }, (path, request) => {
      if (path !== "/me/ditto-link/start") return new Response(null, { status: 404 });
      start(JSON.parse(String(request?.body)));
      return Response.json({ authorize_url: authorize });
    });
    render(() => <ReviewsPage />);
    const hot = within(await screen.findByRole("region", { name: "Hotkey Ditto account" }));
    if (allowed) {
      const toggle = hot.getByRole("checkbox", { name: consent });
      expect(toggle).toBeEnabled();
      expect(toggle).not.toBeChecked();
      fireEvent.click(toggle);
    } else {
      expect(hot.queryByRole("checkbox", { name: consent })).not.toBeInTheDocument();
      expect(hot.getByText(/credits spending is unavailable/)).toBeInTheDocument();
    }
    fireEvent.click(hot.getByRole("button", { name: "Sign in with Ditto" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith(authorize));
    expect(start).toHaveBeenCalledWith({
      client: "dashboard",
      return_to: "https://dittobench.ai/reviews#/reviews",
      ...(allowed ? { enable_payments: true } : {}),
    });
  });

  it("signs, polls with the attempt token, confirms, and unlinks the selected coldkey", async () => {
    const signRaw = stubWallet();
    const replace = vi.fn();
    vi.spyOn(window, "open").mockReturnValue({
      opener: window,
      closed: false,
      location: { replace },
      close: vi.fn(),
    } as unknown as Window);
    const calls: Array<{
      path: string;
      body?: Record<string, string>;
      authorization: string | null;
    }> = [];
    let status = "identity_verified";
    serveMiner({ enabled: true, allow_spend_scope: true, link: null }, (path, request) => {
      calls.push({
        path,
        body: request?.body ? JSON.parse(String(request.body)) : undefined,
        authorization: new Headers(request?.headers).get("authorization"),
      });
      switch (path) {
        case "/public/cla":
          return Response.json({ netuid: 118 });
        case "/coldkey/ditto-link/status":
          return Response.json({ enabled: true, allow_spend_scope: true, link: null });
        case "/coldkey/ditto-link/start":
          return Response.json({
            attempt_id: attempt,
            authorize_url: authorize,
            expires_in: 600,
            poll_token: "attempt-secret",
          });
        case "/coldkey/ditto-link/attempts/" + attempt:
          return Response.json({ ...linked, status });
        case "/coldkey/ditto-link/attempts/" + attempt + "/confirm":
          return Response.json({ status: "linked", coldkey_link: linked });
        case "/coldkey/ditto-link/unlink":
          return new Response(null, { status: 204 });
        default:
          return new Response(null, { status: 404 });
      }
    });
    render(() => <ReviewsPage />);
    await checkWallet();
    const cold = within(screen.getByRole("region", { name: "Coldkey Ditto account" }));
    const start = await cold.findByRole("button", { name: "Link coldkey to Ditto" });
    expect(
      cold.getByText(
        /agents on any hotkey with no link of its own whose latest evaluation payment/,
      ),
    ).toBeInTheDocument();
    fireEvent.click(cold.getByRole("checkbox", { name: consent }));
    fireEvent.click(start);
    expect(await cold.findByRole("link", { name: "Open Ditto sign-in" })).toHaveAttribute(
      "href",
      authorize,
    );
    expect(replace).toHaveBeenCalledWith(authorize);
    expect(cold.queryByRole("button", { name: "Confirm coldkey link" })).not.toBeInTheDocument();
    status = "authenticated";
    const confirm = await cold.findByRole(
      "button",
      { name: "Confirm coldkey link" },
      { timeout: 3500 },
    );
    expect(cold.getByText("coldkey@example.test")).toBeInTheDocument();
    fireEvent.click(confirm);
    const unlink = await cold.findByRole("button", { name: "Unlink coldkey" });
    expect(cold.getByText("Credits spending enabled")).toBeInTheDocument();
    fireEvent.click(unlink);
    expect(await cold.findByRole("status")).toHaveTextContent("Coldkey unlinked from Ditto.");
    expect(cold.queryByText("coldkey@example.test")).not.toBeInTheDocument();

    const signed = calls.filter((call) => call.body);
    expect(signed.map(({ path }) => path.split("/").at(-1))).toEqual([
      "status",
      "start",
      "confirm",
      "unlink",
    ]);
    expect(
      signed.every(
        ({ body }) => body?.miner_coldkey === coldkey && body.signature === "0x" + "ab".repeat(64),
      ),
    ).toBe(true);
    expect(signed[1]?.body).toMatchObject({ client: "dashboard", enable_payments: true });
    expect(new Set(signed.map(({ body }) => body?.nonce)).size).toBe(4);
    const payloads = signRaw.mock.calls.map(([message]) =>
      Buffer.from(message.data.slice(2), "hex").toString(),
    );
    const tail = (index: number) =>
      signed[index]!.body!.nonce + ":" + signed[index]!.body!.issued_at;
    expect(payloads).toEqual([
      "ditto-coldkey-ditto-link-status:v1:118:" + coldkey + ":" + tail(0),
      "ditto-coldkey-ditto-link-start:v1:118:" + coldkey + ":dashboard:1:" + tail(1),
      "ditto-coldkey-ditto-link-confirm:v1:118:" + attempt + ":" + coldkey + ":" + tail(2),
      "ditto-coldkey-ditto-link-unlink:v1:118:" + coldkey + ":" + tail(3),
    ]);
    expect(signed[0]?.body?.issued_at).toMatch(/\.\d{6}Z$/);
    expect(
      calls.filter(({ path }) => path.endsWith(attempt)).map(({ authorization }) => authorization),
    ).toEqual(["Bearer attempt-secret", "Bearer attempt-secret"]);
  });

  it("reports a rejected signature and a declined OAuth attempt and allows retry", async () => {
    clearMinerSession();
    const signRaw = stubWallet();
    signRaw.mockRejectedValueOnce(new Error("User rejected the signature"));
    vi.spyOn(window, "open").mockReturnValue(null);
    const startBody = vi.fn();
    serveMiner({}, (path, request) => {
      if (path === "/public/cla") return Response.json({ netuid: 118 });
      if (path.endsWith("/status"))
        return Response.json({ enabled: true, allow_spend_scope: false, link: null });
      if (path.endsWith("/start")) {
        startBody(JSON.parse(String(request?.body)));
        return Response.json({
          attempt_id: attempt,
          authorize_url: authorize,
          expires_in: 600,
          poll_token: "secret",
        });
      }
      return Response.json({ status: "failed", error: "declined by the Ditto account holder" });
    });
    render(() => <ReviewsPage />);
    await checkWallet();
    expect(await screen.findByRole("alert")).toHaveTextContent("User rejected the signature");
    fireEvent.click(screen.getByRole("button", { name: "Check coldkey link" }));
    fireEvent.click(await screen.findByRole("button", { name: "Link coldkey to Ditto" }));
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("declined by the Ditto account holder"),
    );
    expect(screen.queryByRole("checkbox", { name: consent })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Link coldkey to Ditto" })).toBeEnabled();
    expect(startBody).toHaveBeenCalledWith(expect.objectContaining({ enable_payments: false }));
  });

  it("stops polling and lets the miner confirm when the attempt is already linked", async () => {
    stubWallet();
    vi.spyOn(window, "open").mockReturnValue(null);
    let polls = 0;
    serveMiner({ enabled: true, allow_spend_scope: true, link: null }, (path) => {
      switch (path) {
        case "/public/cla":
          return Response.json({ netuid: 118 });
        case "/coldkey/ditto-link/status":
          return Response.json({ enabled: true, allow_spend_scope: true, link: null });
        case "/coldkey/ditto-link/start":
          return Response.json({
            attempt_id: attempt,
            authorize_url: authorize,
            expires_in: 600,
            poll_token: "attempt-secret",
          });
        case "/coldkey/ditto-link/attempts/" + attempt:
          polls += 1;
          return Response.json({ ...linked, status: "linked", coldkey_link: linked });
        case "/coldkey/ditto-link/attempts/" + attempt + "/confirm":
          return Response.json({ status: "linked", coldkey_link: linked });
        default:
          return new Response(null, { status: 404 });
      }
    });
    render(() => <ReviewsPage />);
    await checkWallet();
    const cold = within(screen.getByRole("region", { name: "Coldkey Ditto account" }));
    fireEvent.click(await cold.findByRole("button", { name: "Link coldkey to Ditto" }));
    const confirm = await cold.findByRole("button", { name: "Confirm coldkey link" });
    expect(polls).toBe(1);
    expect(cold.getByText("coldkey@example.test")).toBeInTheDocument();
    fireEvent.click(confirm);
    expect(await cold.findByRole("button", { name: "Unlink coldkey" })).toBeInTheDocument();
    expect(cold.getByRole("status")).toHaveTextContent("Coldkey linked to Ditto.");
  });
});
