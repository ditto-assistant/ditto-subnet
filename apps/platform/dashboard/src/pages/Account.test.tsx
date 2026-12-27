import { cleanup, fireEvent, render, waitFor } from "@solidjs/testing-library";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { syncFromLocation } from "../stores/routeStore";
import { clearMinerSession, minerSession } from "../stores/sessionStore";
import { API_BASE } from "../lib/config";
import { ReviewsPage } from "./ReviewsPage";

const memory = new Map<string, string>();
const memoryStorage: Storage = {
  get length() {
    return memory.size;
  },
  clear: () => memory.clear(),
  getItem: (key) => memory.get(key) ?? null,
  key: (index) => [...memory.keys()][index] ?? null,
  removeItem: (key) => {
    memory.delete(key);
  },
  setItem: (key, value) => {
    memory.set(key, value);
  },
};

beforeEach(() => {
  memory.clear();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: memoryStorage,
  });
  history.replaceState(null, "", "/#/reviews");
  syncFromLocation();
  clearMinerSession();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("miner sign-in page", () => {
  it("replaces the old ATH reviews hash with a hotkey login", async () => {
    render(() => <ReviewsPage />);
    await waitFor(() => {
      expect(document.querySelector('section.page[data-page="reviews"]')).toBeTruthy();
    });
    const text = document.body.textContent ?? "";
    expect(text).toContain("Sign in with your hotkey");
    expect(text).toContain("uvx");
    expect(text).toContain("/ath");
    expect(text).toContain("Permissions");
  });

  it("persists the poll token and restores it after remount", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/miner-auth/device") && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            user_code: "ABCD-EFGH",
            poll_token: "secret-poll",
            login_command:
              "uvx --from git+https://github.com/ditto-assistant/ditto-subnet.git ditto --network local login --code ABCD-EFGH",
            login_clone:
              "git clone https://github.com/ditto-assistant/ditto-subnet.git\ncd ditto-subnet && uv sync\nuv run ditto --network local login --code ABCD-EFGH",
            verification_uri_complete: "http://localhost/#/reviews?code=ABCD-EFGH",
            scopes: ["read", "profile"],
            ttl_seconds: 3600,
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.includes("/miner-auth/device/ABCD-EFGH") && !url.endsWith("/status")) {
        return new Response(
          JSON.stringify({
            user_code: "ABCD-EFGH",
            status: "pending",
            login_command:
              "uvx --from git+https://github.com/ditto-assistant/ditto-subnet.git ditto --network local login --code ABCD-EFGH",
            login_clone:
              "git clone https://github.com/ditto-assistant/ditto-subnet.git\ncd ditto-subnet && uv sync\nuv run ditto --network local login --code ABCD-EFGH",
            scopes: ["read", "profile"],
            ttl_seconds: 3600,
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.endsWith("/status")) {
        return new Response(JSON.stringify({ status: "pending", scopes: ["read"] }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      return new Response("{}", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);
    const first = render(() => <ReviewsPage />);
    const start = Array.from(document.querySelectorAll("button.btn")).find(
      (el) => el.textContent === "Start sign-in",
    );
    expect(start).toBeTruthy();
    fireEvent.click(start as HTMLButtonElement);
    await waitFor(() => {
      expect(localStorage.getItem("ditto.miner.poll.v1")).toContain("secret-poll");
    });
    first.unmount();
    history.replaceState(null, "", "/#/reviews");
    render(() => <ReviewsPage />);
    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(
          (call) =>
            String(call[0]).includes("/status") &&
            String(call[1]?.body || "").includes("secret-poll"),
        ),
      ).toBe(true);
    });
  });

  it("does not log out on a 403 missing-scope error", async () => {
    const session = {
      token: "ditto_ms_abc",
      hotkey: "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
      scopes: ["read"],
      expiresAt: "2099-01-01T00:00:00.000Z",
    };
    localStorage.setItem("ditto.miner.session.v1", JSON.stringify(session));
    const { setMinerSession } = await import("../stores/sessionStore");
    setMinerSession(session);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/me")) {
          return new Response(
            JSON.stringify({ detail: "miner session is missing the profile scope" }),
            {
              status: 403,
              headers: { "content-type": "application/json" },
            },
          );
        }
        return new Response("[]", { status: 200 });
      }),
    );
    render(() => <ReviewsPage />);
    await waitFor(() => {
      expect(document.body.textContent).toContain("missing the profile scope");
    });
    expect(minerSession()?.token).toBe("ditto_ms_abc");
  });

  it("loads harness logs for a signed-in submission", async () => {
    const session = {
      token: "ditto_ms_abc",
      hotkey: "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
      scopes: ["read"],
      expiresAt: "2099-01-01T00:00:00.000Z",
    };
    localStorage.setItem("ditto.miner.session.v1", JSON.stringify(session));
    const { setMinerSession } = await import("../stores/sessionStore");
    setMinerSession(session);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/me")) {
          return new Response(
            JSON.stringify({
              session: {
                miner_hotkey: session.hotkey,
                scopes: ["read"],
                expires_at: session.expiresAt,
                expires_in: 3600,
              },
              profile: {},
              profile_url: "/miner/" + session.hotkey,
              commands: [],
            }),
            { status: 200, headers: { "content-type": "application/json" } },
          );
        }
        if (url.endsWith("/me/submissions")) {
          return new Response(
            JSON.stringify([
              {
                agent_id: "5fdadd33-bd0f-492d-ba71-49bef159f069",
                name: "alpha",
                status: "evaluating",
                created_at: "2026-08-18T00:00:00Z",
              },
            ]),
            { status: 200, headers: { "content-type": "application/json" } },
          );
        }
        if (url.endsWith("/me/reviews")) {
          return new Response(JSON.stringify({ reviews: [] }), {
            status: 200,
            headers: { "content-type": "application/json" },
          });
        }
        if (url.includes("/harness-logs")) {
          return new Response(
            JSON.stringify({
              agent_id: "5fdadd33-bd0f-492d-ba71-49bef159f069",
              miner_hotkey: session.hotkey,
              agent_status: "evaluating",
              attempts: [
                {
                  validator_hotkey: session.hotkey,
                  bench_version: 12,
                  status: "expired",
                  attempt_count: 1,
                  issued_at: "2026-08-18T00:00:00Z",
                  deadline: "2026-08-18T01:00:00Z",
                  failure_reason: "scoring_error",
                  container_log_tail: "cannot open /data/index",
                  log_tail_attempt: 1,
                  stale: false,
                },
              ],
            }),
            { status: 200, headers: { "content-type": "application/json" } },
          );
        }
        return new Response("[]", { status: 200 });
      }),
    );
    render(() => <ReviewsPage />);
    await waitFor(() => {
      expect(document.body.textContent).toContain("Signed in");
    });
    const submissionsTab = Array.from(document.querySelectorAll("button")).find(
      (button) => button.textContent?.trim() === "submissions",
    );
    expect(submissionsTab).toBeTruthy();
    fireEvent.click(submissionsTab as HTMLButtonElement);
    await waitFor(() => {
      expect(document.body.textContent).toContain("alpha");
    });
    const logs = Array.from(document.querySelectorAll("button")).find(
      (button) => button.textContent?.trim() === "Logs",
    );
    expect(logs).toBeTruthy();
    fireEvent.click(logs as HTMLButtonElement);
    await waitFor(() => {
      expect(document.body.textContent).toContain("cannot open /data/index");
    });
  });
});

describe("gate notes (#1852)", () => {
  it("loads owner-only bench v13 gate notes with citable note ids", async () => {
    const session = {
      token: "ditto_ms_abc",
      hotkey: "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
      scopes: ["read"],
      expiresAt: "2099-01-01T00:00:00.000Z",
    };
    localStorage.setItem("ditto.miner.session.v1", JSON.stringify(session));
    const { setMinerSession } = await import("../stores/sessionStore");
    setMinerSession(session);
    const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/me")) {
        return new Response(
          JSON.stringify({
            session: {
              miner_hotkey: session.hotkey,
              scopes: ["read"],
              expires_at: session.expiresAt,
              expires_in: 3600,
            },
            profile: {},
            profile_url: "/miner/" + session.hotkey,
            commands: [],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.endsWith("/me/submissions")) {
        return new Response(
          JSON.stringify([
            {
              agent_id: "5fdadd33-bd0f-492d-ba71-49bef159f069",
              name: "alpha",
              status: "scored",
              created_at: "2026-09-13T00:00:00Z",
            },
          ]),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      if (url.endsWith("/me/reviews")) {
        return new Response(JSON.stringify({ reviews: [] }), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }
      if (url.endsWith("/gate-notes")) {
        return new Response(
          JSON.stringify({
            agent_id: "5fdadd33-bd0f-492d-ba71-49bef159f069",
            miner_hotkey: session.hotkey,
            agent_status: "scored",
            dispute_submit_url: "/api/v1/public/agent/{agent_id}/dispute",
            runs: [
              {
                validator_hotkey: "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty",
                run_id: "run_gate_1",
                bench_version: 13,
                composite: 0.87,
                generated_at: "2026-09-13T12:00:00Z",
                posture: "shadow",
                catalog_suppression_rate: 0.5,
                flagged_case_count: 1,
                flagged_case_share: 0.2,
                gate_counts: { answer_in_prompt: 1, counterfactual_insensitive: 1 },
                cases: [
                  {
                    case_index: 1,
                    case_id: "memory-9f3a-0002",
                    category: "temporal_reasoning",
                    kind: "memory",
                    score: 1,
                    notes: [
                      { note_id: "0123456789abcdef", gate: "answer_in_prompt", zeroing: true },
                      {
                        note_id: "fedcba9876543210",
                        gate: "counterfactual_insensitive",
                        zeroing: true,
                      },
                    ],
                    relation: "base",
                    cost_factor: 0.87,
                    tools_offered: null,
                    catalog_present: null,
                  },
                ],
              },
            ],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }
      return new Response("[]", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(() => <ReviewsPage />);
    await waitFor(() => {
      expect(document.body.textContent).toContain("Signed in");
    });
    const submissionsTab = Array.from(document.querySelectorAll("button")).find(
      (button) => button.textContent?.trim() === "submissions",
    );
    fireEvent.click(submissionsTab as HTMLButtonElement);
    await waitFor(() => {
      expect(document.body.textContent).toContain("alpha");
    });
    const gateButton = Array.from(document.querySelectorAll("button")).find(
      (button) => button.textContent?.trim() === "Gate notes",
    );
    expect(gateButton).toBeTruthy();
    fireEvent.click(gateButton as HTMLButtonElement);
    await waitFor(() => {
      expect(document.body.textContent).toContain("0123456789abcdef");
    });
    const text = document.body.textContent ?? "";
    expect(text).toContain("shadow · composite 0.870 · 1 flagged case (20.0%)");
    expect(text).toContain("Answer present in harness prompt (would zero) 0123456789abcdef");
    expect(text).toContain(
      "Counterfactual answered with the base answer (would zero) fedcba9876543210",
    );
    expect(text).toContain("case 1 (memory-9f3a-0002) · memory / temporal_reasoning · scored 1.00");
    expect(text).toContain("relation base");
    expect(text).toContain("cost factor 0.87");
    // Nothing the owner view does not carry is invented.
    expect(text).not.toContain("gate-induced loss");
    // The owner read went out with the session bearer token.
    const gateCall = fetchMock.mock.calls.find((call) => String(call[0]).endsWith("/gate-notes"));
    expect(gateCall).toBeTruthy();
    const init = gateCall?.[1] as RequestInit | undefined;
    const headers = new Headers(init?.headers);
    expect(headers.get("authorization")).toBe("Bearer ditto_ms_abc");
  });
});

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

describe("screening review outcome (#1249)", () => {
  const session = {
    token: "ditto_ms_abc",
    hotkey: "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
    scopes: ["read"],
    expiresAt: "2099-01-01T00:00:00.000Z",
  };
  const agentId = "5fdadd33-bd0f-492d-ba71-49bef159f069";

  async function openFeedback(attempts: unknown[]) {
    localStorage.setItem("ditto.miner.session.v1", JSON.stringify(session));
    const { setMinerSession } = await import("../stores/sessionStore");
    setMinerSession(session);
    const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/me")) {
        return json({
          session: {
            miner_hotkey: session.hotkey,
            scopes: ["read"],
            expires_at: session.expiresAt,
            expires_in: 3600,
          },
          profile: {},
          profile_url: "/miner/" + session.hotkey,
          commands: [],
        });
      }
      if (url.endsWith("/me/submissions")) {
        return json([
          { agent_id: agentId, name: "alpha", status: "quarantined", created_at: "2026-09-28" },
        ]);
      }
      if (url.endsWith("/me/reviews")) return json({ reviews: [] });
      if (url.endsWith("/screening-feedback")) {
        return json({
          agent_id: agentId,
          miner_hotkey: session.hotkey,
          agent_status: "quarantined",
          attempts,
        });
      }
      return new Response("[]", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(() => <ReviewsPage />);
    await waitFor(() => {
      expect(document.body.textContent).toContain("Signed in");
    });
    const submissionsTab = Array.from(document.querySelectorAll("button")).find(
      (button) => button.textContent?.trim() === "submissions",
    );
    fireEvent.click(submissionsTab as HTMLButtonElement);
    await waitFor(() => {
      expect(document.body.textContent).toContain("alpha");
    });
    const button = Array.from(document.querySelectorAll("button")).find(
      (item) => item.textContent?.trim() === "Screening feedback",
    );
    fireEvent.click(button as HTMLButtonElement);
    await waitFor(() => {
      expect(document.body.textContent).toContain("policy v13");
    });
    return fetchMock;
  }

  const attempt = {
    attempt_id: "0b8c4d1e-0000-4000-8000-000000000001",
    status: "quarantined",
    policy_version: 13,
    started_at: "2026-09-28T00:00:00Z",
    public_reason: "Submission held for anti-cheat review",
  };

  it("shows only the bounded outcome with fixed neutral next-step copy", async () => {
    const fetchMock = await openFeedback([
      { ...attempt, review_outcome: { outcome: "rejected", next_step: "resubmit_after_fix" } },
      {
        ...attempt,
        attempt_id: "0b8c4d1e-0000-4000-8000-000000000002",
        review_outcome: { outcome: "held_for_operator_review", next_step: "await_operator_review" },
      },
      {
        ...attempt,
        attempt_id: "0b8c4d1e-0000-4000-8000-000000000003",
        review_outcome: { outcome: "cleared", next_step: "none" },
      },
      {
        ...attempt,
        attempt_id: "0b8c4d1e-0000-4000-8000-000000000004",
        review_outcome: { outcome: "rejected", next_step: "contact_operators" },
      },
    ]);
    const outcomes = Array.from(document.querySelectorAll(".account-review-outcome")).map(
      (node) => node.textContent,
    );
    expect(outcomes).toEqual([
      "Source review rejected this submission. Fix the submission and upload a new one, or appeal from the submission page.",
      "Source review is holding this submission for an operator. No action needed now; an operator will decide.",
      "Source review cleared this submission. No action needed.",
      "Source review rejected this submission. Contact the subnet operators for next steps.",
    ]);
    const call = fetchMock.mock.calls.find((c) => String(c[0]).endsWith("/screening-feedback"));
    const headers = new Headers((call?.[1] as RequestInit | undefined)?.headers);
    expect(headers.get("authorization")).toBe("Bearer ditto_ms_abc");
  });

  it("renders an older cached shape with a line-only note and no citations without leaking it", async () => {
    // The pre-#1249-rework response carried notes and the court decision.
    // A line-only note and an adjudication without ``citations`` must neither
    // crash the panel nor be shown: that evidence is operator-side now.
    await openFeedback([
      {
        ...attempt,
        review_notes: [
          {
            kind: "observation",
            category: "prompt_shape_probe",
            path: null,
            line: 9191,
            summary: "Line-only observation about a request classifier",
          },
        ],
        adjudication: {
          decision: "reject",
          reason: "The lookup answers without the model.",
          reject_invariant: "i8_evaluation_independence",
        },
      },
      {
        ...attempt,
        attempt_id: "0b8c4d1e-0000-4000-8000-000000000002",
        status: "failed",
        review_outcome: { outcome: "cleared", next_step: "none" },
      },
    ]);
    const text = document.body.textContent ?? "";
    // Both attempts rendered: the first did not abort the list.
    expect(text).toContain("policy v13 · quarantined");
    expect(text).toContain("policy v13 · failed");
    expect(text).toContain("Source review cleared this submission. No action needed.");
    expect(document.querySelectorAll(".account-review-outcome")).toHaveLength(1);
    for (const hidden of [
      "Line-only observation",
      "prompt_shape_probe",
      "9191",
      "The lookup answers without the model.",
      "i8_evaluation_independence",
      "Cited",
    ]) {
      expect(text).not.toContain(hidden);
    }
  });

  it("renders nothing for an outcome value this dashboard does not know", async () => {
    await openFeedback([
      { ...attempt, review_outcome: { outcome: "future_value", next_step: "none" } },
    ]);
    expect(document.querySelectorAll(".account-review-outcome")).toHaveLength(0);
    expect(document.body.textContent).toContain("policy v13 · quarantined");
  });
});

describe("Ditto account link", () => {
  const session = {
    token: "ditto_ms_abc",
    hotkey: "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
    scopes: ["read", "profile"],
    expiresAt: "2099-01-01T00:00:00.000Z",
  };
  const me = {
    session: {
      miner_hotkey: session.hotkey,
      scopes: session.scopes,
      expires_at: session.expiresAt,
      expires_in: 3600,
    },
    profile: {},
    profile_url: "/miner/" + session.hotkey,
    commands: [],
  };

  async function signIn(): Promise<void> {
    localStorage.setItem("ditto.miner.session.v1", JSON.stringify(session));
    const { setMinerSession } = await import("../stores/sessionStore");
    setMinerSession(session);
  }

  it("offers Sign in with Ditto and sends the browser to the consent URL", async () => {
    await signIn();
    const assign = vi.fn();
    vi.stubGlobal("location", {
      ...location,
      origin: "https://dittobench.ai",
      pathname: "/",
      search: "",
      hash: "#/reviews",
      href: "https://dittobench.ai/#/reviews",
      assign,
    });
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        calls.push({ url, init });
        if (url.endsWith("/me")) return Response.json(me);
        if (url.endsWith("/me/ditto-link") && (!init?.method || init.method === "GET"))
          return Response.json({ enabled: true, link: null });
        if (url.endsWith("/me/ditto-link/start"))
          return Response.json({
            attempt_id: "00000000-0000-4000-8000-000000000001",
            authorize_url: "https://api.heyditto.ai/authorize?client_id=dittobench&state=s",
            expires_in: 600,
          });
        return new Response("[]", { status: 200 });
      }),
    );
    render(() => <ReviewsPage />);
    const card = await waitFor(() => {
      const found = document.querySelector('[data-testid="ditto-account-card"]');
      expect(found).toBeTruthy();
      return found as HTMLElement;
    });
    const button = Array.from(card.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Sign in with Ditto"),
    );
    expect(button).toBeTruthy();
    fireEvent.click(button!);
    await waitFor(() => {
      expect(assign).toHaveBeenCalledWith(
        "https://api.heyditto.ai/authorize?client_id=dittobench&state=s",
      );
    });
    const start = calls.find((c) => c.url.endsWith("/me/ditto-link/start"));
    expect(start?.init?.method).toBe("POST");
    const body = JSON.parse(String(start?.init?.body)) as { client: string; return_to: string };
    expect(body.client).toBe("dashboard");
    expect(body.return_to).toBe("https://dittobench.ai/#/reviews");
    // Only the session bearer travels; the page never names a Ditto user.
    expect(new Headers(start?.init?.headers).get("authorization")).toBe("Bearer ditto_ms_abc");
  });

  it.each([
    { failFirstUnlink: false, proofStatus: "accepted" },
    { failFirstUnlink: true, proofStatus: "accepted" },
    { failFirstUnlink: false, proofStatus: "expired" },
    { failFirstUnlink: false, proofStatus: "missing" },
    { failFirstUnlink: false, proofStatus: "gone" },
    { failFirstUnlink: false, proofStatus: "malformed" },
  ])(
    "restores only live proof hints and clears on successful unlink: %j",
    async ({ failFirstUnlink, proofStatus }) => {
      await signIn();
      history.replaceState(null, "", "/#/reviews?ditto=confirm&attempt=att-1");
      syncFromLocation();
      let linked: { ditto_user_id: string; ditto_email: string; linked_via: string } | null = null;
      const confirms: string[] = [];
      let unlinkFailed = false;
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input);
          if (url.endsWith("/me")) return Response.json(me);
          if (url.endsWith("/me/github-link/attempts/proof-1"))
            return Response.json(
              { status: proofStatus },
              {
                status:
                  proofStatus === "missing"
                    ? 404
                    : proofStatus === "gone"
                      ? 410
                      : proofStatus === "malformed"
                        ? 422
                        : 200,
              },
            );
          if (url.endsWith("/me/ditto-link/attempts/att-1/confirm") && init?.method === "POST") {
            confirms.push(new Headers(init.headers).get("authorization") || "");
            linked = {
              ditto_user_id: "ditto-user-1",
              ditto_email: "miner@example.com",
              linked_via: "dashboard",
            };
            return Response.json({
              attempt_id: "att-1",
              status: "linked",
              link: linked,
              github_proof_attempt_id: "proof-1",
            });
          }
          if (url.endsWith("/me/ditto-link/attempts/att-1"))
            return Response.json({
              attempt_id: "att-1",
              status: linked ? "linked" : "authenticated",
              ditto_user_id: "ditto-user-1",
              ditto_email: "miner@example.com",
              miner_hotkey: session.hotkey,
            });
          if (url.endsWith("/me/ditto-link") && init?.method === "DELETE") {
            if (failFirstUnlink && !unlinkFailed) {
              unlinkFailed = true;
              return Response.json({ detail: "Try again" }, { status: 503 });
            }
            linked = null;
            return new Response(null, { status: 204 });
          }
          if (url.endsWith("/me/ditto-link"))
            return Response.json({
              enabled: true,
              link: linked
                ? { miner_hotkey: session.hotkey, created_at: "2026-09-12T12:00:00Z", ...linked }
                : null,
            });
          return new Response("[]", { status: 200 });
        }),
      );
      render(() => <ReviewsPage />);
      const confirmCard = await waitFor(() => {
        const found = document.querySelector('[data-testid="ditto-link-confirm"]');
        expect(found).toBeTruthy();
        return found as HTMLElement;
      });
      expect(confirmCard.textContent).toContain("miner@example.com");
      expect(confirmCard.textContent).toContain(session.hotkey);
      // Nothing is linked until the miner confirms.
      expect(document.body.textContent).not.toContain("Unlink Ditto account");
      const confirm = Array.from(confirmCard.querySelectorAll("button")).find((b) =>
        b.textContent?.includes("Confirm link"),
      );
      fireEvent.click(confirm!);
      await waitFor(() => {
        expect(document.body.textContent).toContain("Ditto account linked.");
        expect(document.body.textContent).toContain("Unlink Ditto account");
      });
      expect(confirms).toEqual(["Bearer ditto_ms_abc"]);
      expect(location.hash).not.toContain("attempt=");
      expect(document.body.textContent).toContain("--ditto-attempt proof-1");
      expect([...memory.values()].some((value) => value.includes("proof-1"))).toBe(true);
      cleanup();
      render(() => <ReviewsPage />);
      await waitFor(() =>
        expect([...memory.values()].some((value) => value.includes("proof-1"))).toBe(
          proofStatus === "accepted",
        ),
      );
      if (proofStatus === "accepted") {
        await waitFor(() => expect(document.body.textContent).toContain("--ditto-attempt proof-1"));
      } else {
        expect(document.body.textContent).not.toContain("--ditto-attempt proof-1");
      }
      const unlink = Array.from(document.querySelectorAll("button")).find((b) =>
        b.textContent?.includes("Unlink Ditto account"),
      );
      fireEvent.click(unlink!);
      if (failFirstUnlink) {
        await waitFor(() => expect(document.body.textContent).toContain("Try again"));
        expect(document.body.textContent).toContain("--ditto-attempt proof-1");
        fireEvent.click(unlink!);
      }
      await waitFor(() => {
        expect(document.body.textContent).toContain("Ditto account unlinked.");
        expect(document.body.textContent).toContain("Sign in with Ditto");
        expect(document.body.textContent).not.toContain("--ditto-attempt proof-1");
        expect([...memory.values()].some((value) => value.includes("proof-1"))).toBe(false);
      });
    },
  );

  it.each(["proof", "attempt", "attempt-error"])(
    "does not restore in-flight %s after successful unlink",
    async (mode) => {
      await signIn();
      if (mode !== "proof") {
        history.replaceState(null, "", "/#/reviews?ditto=confirm&attempt=att-1");
        syncFromLocation();
      }
      const key = "ditto.miner.ditto-proof.v1:" + API_BASE + ":" + session.hotkey;
      localStorage.setItem(key, JSON.stringify({ attemptId: "proof-1", subject: "ditto-user-1" }));
      let finishProof!: (response: Response) => void;
      let failProof!: (reason: Error) => void;
      let finishStatus!: (response: Response) => void;
      let proofRequested = false;
      let unlinked = false;
      const proof = new Promise<Response>((resolve, reject) => {
        finishProof = resolve;
        failProof = reject;
      });
      const status = new Promise<Response>((resolve) => {
        finishStatus = resolve;
      });
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input);
          if (url.endsWith("/me")) return Response.json(me);
          if (
            (mode === "proof" && url.endsWith("/me/github-link/attempts/proof-1")) ||
            (mode !== "proof" && url.endsWith("/me/ditto-link/attempts/att-1"))
          ) {
            proofRequested = true;
            return proof;
          }
          if (url.endsWith("/me/ditto-link") && init?.method === "DELETE") {
            unlinked = true;
            return new Response(null, { status: 204 });
          }
          if (url.endsWith("/me/ditto-link")) {
            if (unlinked) return status;
            return Response.json({
              enabled: true,
              link: {
                ditto_user_id: "ditto-user-1",
                ditto_email: "miner@example.com",
                linked_via: "dashboard",
                miner_hotkey: session.hotkey,
                created_at: "2026-09-12T12:00:00Z",
              },
            });
          }
          return Response.json([]);
        }),
      );
      render(() => <ReviewsPage />);
      await waitFor(() => expect(proofRequested).toBe(true));
      const unlink = await waitFor(() => {
        const button = Array.from(document.querySelectorAll("button")).find((b) =>
          b.textContent?.includes("Unlink Ditto account"),
        );
        expect(button).toBeTruthy();
        return button!;
      });
      fireEvent.click(unlink!);
      await waitFor(() => expect(document.body.textContent).toContain("Ditto account unlinked."));
      if (mode === "attempt-error") failProof(new Error("stale attempt failure"));
      else
        finishProof(
          Response.json(
            mode === "proof"
              ? { status: "accepted" }
              : {
                  attempt_id: "att-1",
                  status: "linked",
                  github_proof_attempt_id: "proof-1",
                  ditto_user_id: "ditto-user-1",
                },
          ),
        );
      // Flush the response and Solid updates while the status refresh is held.
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(document.body.textContent).not.toContain("--ditto-attempt proof-1");
      expect(document.body.textContent).not.toContain("Ditto account linked.");
      expect(document.body.textContent).not.toContain("stale attempt failure");
      expect(localStorage.getItem(key)).toBeNull();
      finishStatus(Response.json({ enabled: true, link: null }));
      await waitFor(() => expect(document.body.textContent).toContain("Sign in with Ditto"));
      expect(document.body.textContent).not.toContain("--ditto-attempt proof-1");
    },
  );

  it("keeps a confirmed proof when an earlier unlinked status arrives late", async () => {
    await signIn();
    history.replaceState(null, "", "/#/reviews?ditto=confirm&attempt=att-1");
    syncFromLocation();
    let finishStatus!: (response: Response) => void;
    const staleStatus = new Promise<Response>((resolve) => {
      finishStatus = resolve;
    });
    let confirmed = false;
    let statusRequests = 0;
    const link = {
      ditto_user_id: "ditto-user-1",
      ditto_email: "miner@example.com",
      linked_via: "dashboard",
      miner_hotkey: session.hotkey,
      created_at: "2026-09-12T12:00:00Z",
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/me")) return Response.json(me);
        if (url.endsWith("/me/ditto-link/attempts/att-1/confirm") && init?.method === "POST") {
          confirmed = true;
          return Response.json({
            attempt_id: "att-1",
            status: "linked",
            link,
            github_proof_attempt_id: "proof-1",
          });
        }
        if (url.endsWith("/me/ditto-link/attempts/att-1"))
          return Response.json({
            attempt_id: "att-1",
            status: "authenticated",
            ditto_user_id: link.ditto_user_id,
            ditto_email: link.ditto_email,
            miner_hotkey: session.hotkey,
          });
        if (url.endsWith("/me/ditto-link")) {
          statusRequests++;
          if (statusRequests === 1) return staleStatus;
          return Response.json({ enabled: true, link: confirmed ? link : null });
        }
        return Response.json([]);
      }),
    );
    render(() => <ReviewsPage />);
    await waitFor(() => expect(statusRequests).toBe(1));
    // A same-hotkey session refresh starts a second status load while the first
    // request is still in flight. Only that second response can enable the card.
    const { setMinerSession } = await import("../stores/sessionStore");
    setMinerSession({ ...session, token: "ditto_ms_refreshed" });
    const confirm = await waitFor(() => {
      const button = Array.from(document.querySelectorAll("button")).find((b) =>
        b.textContent?.includes("Confirm link"),
      );
      expect(button).toBeTruthy();
      return button!;
    });
    fireEvent.click(confirm);
    await waitFor(() => {
      expect(document.body.textContent).toContain("--ditto-attempt proof-1");
      expect(document.body.textContent).toContain("Unlink Ditto account");
    });
    finishStatus(Response.json({ enabled: true, link: null }));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(document.body.textContent).toContain("--ditto-attempt proof-1");
    expect([...memory.values()].some((value) => value.includes("proof-1"))).toBe(true);
  });

  it("explains when linking is not enabled on this deployment", async () => {
    await signIn();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/me")) return Response.json(me);
        if (url.endsWith("/me/ditto-link")) return Response.json({ enabled: false, link: null });
        return new Response("[]", { status: 200 });
      }),
    );
    render(() => <ReviewsPage />);
    await waitFor(() => {
      expect(document.body.textContent).toContain("Linking is not enabled on this deployment yet.");
    });
  });

  it("shows POST /seed spend controls, 402 balance warning, and saves updated caps", async () => {
    await signIn();
    const seedState = {
      billing_mode: "miner_ditto_balance",
      seed_lane_enabled: true,
      seed_model: "z-ai/glm-5.3-flash",
      platform_default_per_run_cap_microusd: 500_000,
      platform_max_per_run_cap_microusd: 500_000,
      linked: true,
      link_source: "hotkey",
      ditto_user_id: "ditto-user-1",
      ditto_email: "miner@example.com",
      credits_spend_enabled: true,
      paid_seeding_eligible: true,
      ineligible_reason: null,
      per_run_cap_microusd: 500_000,
      daily_cap_microusd: 2_000_000,
      spent_24h_microusd: 150_000,
      spent_30d_microusd: 650_000,
      runs_24h: 2,
      runs_30d: 8,
      balance_paused: true,
      last_balance_exhausted_at: "2026-12-05T00:00:00Z",
      ongoing_spend_notice:
        "Active agents incur POST /seed inference runs across initial quorum, continual retests, and generator/dueling panel rounds.",
      recent_runs: [
        {
          grant_id: "00000000-0000-4000-8000-000000000009",
          agent_id: "00000000-0000-4000-8000-000000000010",
          agent_name: "seed-hero",
          bench_version: 18,
          run_kind: "continual_retest",
          seed_model: "z-ai/glm-5.3-flash",
          seed_billing_mode: "miner_ditto_balance",
          seed_requests: 14,
          seed_prompt_tokens: 80_000,
          seed_completion_tokens: 15_000,
          seed_cost_microusd: 75_000,
          seed_cost_ceiling_microusd: 500_000,
          balance_exhausted: true,
          balance_exhausted_at: "2026-12-05T00:00:00Z",
          created_at: "2026-12-05T00:00:00Z",
        },
      ],
    };
    const puts: Array<unknown> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/me")) return Response.json(me);
        if (url.endsWith("/me/ditto-link")) return Response.json({ enabled: true, link: null });
        if (url.endsWith("/me/seed-billing") && init?.method === "PUT") {
          const parsed = JSON.parse(String(init.body)) as {
            per_run_cap_microusd: number;
            daily_cap_microusd: number | null;
          };
          puts.push(parsed);
          return Response.json({
            ...seedState,
            per_run_cap_microusd: parsed.per_run_cap_microusd,
            daily_cap_microusd: parsed.daily_cap_microusd,
          });
        }
        if (url.endsWith("/me/seed-billing")) return Response.json(seedState);
        return new Response("[]", { status: 200 });
      }),
    );
    render(() => <ReviewsPage />);
    const card = await waitFor(() => {
      const found = document.querySelector('[data-testid="seed-billing-card"]');
      expect(found).toBeTruthy();
      return found as HTMLElement;
    });
    expect(card.textContent).toContain("HTTP 402");
    expect(card.textContent).toContain("seed-hero");
    expect(card.textContent).toContain("Continual retest");

    const perRunInput = card.querySelector(
      '[data-testid="seed-per-run-cap-input"]',
    ) as HTMLInputElement;
    const dailyInput = card.querySelector(
      '[data-testid="seed-daily-cap-input"]',
    ) as HTMLInputElement;
    fireEvent.input(perRunInput, { target: { value: "0.25" } });
    fireEvent.input(dailyInput, { target: { value: "3.50" } });
    const saveBtn = Array.from(card.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Save seeding caps"),
    );
    fireEvent.click(saveBtn!);
    await waitFor(() => {
      expect(card.textContent).toContain("Seeding spend caps saved.");
    });
    expect(puts).toEqual([{ per_run_cap_microusd: 250_000, daily_cap_microusd: 3_500_000 }]);
  });
});

describe("submission versions and private downloads (#2867)", () => {
  const session = {
    token: "ditto_ms_owner",
    hotkey: "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
    scopes: ["download", "read"],
    expiresAt: "2099-01-01T00:00:00.000Z",
  };
  const agentId = "5fdadd33-bd0f-492d-ba71-49bef159f069";

  async function openSubmissions(download: () => Promise<Response>, canDownload = true) {
    const { setMinerSession } = await import("../stores/sessionStore");
    setMinerSession(session);
    const assign = vi.fn();
    vi.stubGlobal("location", { ...location, assign });
    const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/me"))
        return json({
          session: {
            miner_hotkey: session.hotkey,
            scopes: canDownload ? ["download", "read"] : ["read"],
            expires_at: session.expiresAt,
            expires_in: 3600,
          },
          profile: {},
          profile_url: "/miner/" + session.hotkey,
          commands: [],
        });
      if (url.endsWith("/me/submissions"))
        return json([
          {
            agent_id: agentId,
            name: "alpha",
            version: 7,
            status: "rejected",
            created_at: "2026-10-13T00:00:00Z",
          },
          {
            agent_id: "00000000-0000-4000-8000-000000000001",
            name: "legacy",
            version: null,
            status: "quarantined",
            created_at: "2026-07-13T00:00:00Z",
          },
          {
            agent_id: "00000000-0000-4000-8000-000000000002",
            name: "older API",
            status: "scored",
            created_at: "2026-07-12T00:00:00Z",
          },
        ]);
      if (url.endsWith("/me/reviews")) return json({ reviews: [] });
      if (url.endsWith("/artifact")) return download();
      return json([]);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(() => <ReviewsPage />);
    const tab = await waitFor(() => {
      const button = Array.from(document.querySelectorAll("button")).find(
        (b) => b.textContent?.trim() === "submissions",
      );
      expect(button).toBeTruthy();
      return button!;
    });
    fireEvent.click(tab);
    const button = await waitFor(() => {
      const found = document.querySelector<HTMLButtonElement>(
        'button[aria-label="Download submitted source for alpha"]',
      );
      expect(found).toBeTruthy();
      return found!;
    });
    return { button, assign, fetchMock };
  }

  it("shows submission revisions and a legacy fallback alongside time", async () => {
    await openSubmissions(async () => json({}));
    const rows = Array.from(document.querySelectorAll(".account-list > li"));
    expect(rows[0]?.textContent).toContain("v7 · rejected · 2026-10-13T00:00:00Z");
    expect(rows[1]?.textContent).toContain("Unversioned · quarantined · 2026-07-13T00:00:00Z");
    expect(rows[2]?.textContent).toContain("Unversioned · scored");
    expect(document.querySelectorAll(".account-submission-download button")).toHaveLength(3);
  });

  it("requests the owner's link with the bearer and starts an attachment download", async () => {
    const url = "https://storage.example/owner-source?signature=private";
    const { button, assign, fetchMock } = await openSubmissions(async () =>
      json({ download_url: url }),
    );
    fireEvent.click(button);
    await waitFor(() => expect(assign).toHaveBeenCalledWith(url));
    const calls = fetchMock.mock.calls.filter((call) => String(call[0]).endsWith("/artifact"));
    expect(calls).toHaveLength(1);
    expect(String(calls[0]?.[0])).toContain("/me/agents/" + agentId + "/artifact");
    const init = calls[0]?.[1] as RequestInit;
    expect(new Headers(init.headers).get("authorization")).toBe("Bearer ditto_ms_owner");
    expect(init.cache).toBe("no-store");
    expect(document.body.textContent).toContain(
      "Download started. The private link expires in five minutes.",
    );
  });

  it("disables only the selected row while preparing a link", async () => {
    let resolve!: (response: Response) => void;
    const pending = new Promise<Response>((done) => {
      resolve = done;
    });
    const { button, assign, fetchMock } = await openSubmissions(() => pending);
    fireEvent.click(button);
    expect(button.disabled).toBe(true);
    expect(button.textContent).toBe("Preparing download…");
    const other = document.querySelector<HTMLButtonElement>(
      'button[aria-label="Download submitted source for legacy"]',
    );
    expect(other?.disabled).toBe(false);
    fireEvent.click(button);
    expect(
      fetchMock.mock.calls.filter((call) => String(call[0]).endsWith("/artifact")),
    ).toHaveLength(1);
    resolve(json({ download_url: "https://storage.example/source" }));
    await waitFor(() => expect(assign).toHaveBeenCalledOnce());
    expect(button.disabled).toBe(false);
  });

  it("shows a failed request and permits a retry without navigating", async () => {
    let attempt = 0;
    const { button, assign } = await openSubmissions(async () => {
      attempt++;
      return attempt === 1
        ? new Response(JSON.stringify({ detail: "invalid or expired miner session" }), {
            status: 401,
          })
        : json({ download_url: "https://storage.example/source" });
    });
    fireEvent.click(button);
    await waitFor(() =>
      expect(document.body.textContent).toContain("invalid or expired miner session"),
    );
    expect(assign).not.toHaveBeenCalled();
    expect(button.disabled).toBe(false);
    fireEvent.click(button);
    await waitFor(() => expect(assign).toHaveBeenCalledOnce());
    expect(document.body.textContent).not.toContain("invalid or expired miner session");
  });

  it("prompts an older read-only session to sign in with Download enabled", async () => {
    const { button, fetchMock, assign } = await openSubmissions(async () => json({}), false);
    expect(button.disabled).toBe(true);
    expect(document.body.textContent).toContain(
      "Sign in again with Download enabled to get your source.",
    );
    fireEvent.click(button);
    expect(fetchMock.mock.calls.some((call) => String(call[0]).endsWith("/artifact"))).toBe(false);
    expect(assign).not.toHaveBeenCalled();
  });

  it("rejects a missing credential without navigating", async () => {
    const { button, assign } = await openSubmissions(async () => json({}));
    fireEvent.click(button);
    await waitFor(() =>
      expect(document.body.textContent).toContain("The download link is missing. Try again."),
    );
    expect(assign).not.toHaveBeenCalled();
    expect(button.disabled).toBe(false);
  });
});
