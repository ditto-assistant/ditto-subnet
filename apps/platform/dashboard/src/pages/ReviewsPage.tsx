// Miner sign-in and private console. The public ATH queue moved to /ath.
import { For, Show, createEffect, createMemo, createSignal, onCleanup } from "solid-js";
import type { JSX } from "solid-js";

import { HandleBadge } from "../components/ui/HandleBadge";
import { MinerAvatar } from "../components/ui/MinerAvatar";
import { API_BASE } from "../lib/config";
import {
  ColdkeyDittoLink,
  DittoLinkBadge,
  DittoLinkedAccount,
  PaymentConsent,
} from "../components/account/ColdkeyDittoLink";
import type { ColdkeyLink, DittoAccountLink, DittoLinkAvailability } from "../lib/ditto-link";
import { SubmissionDownload } from "../components/account/SubmissionDownload";
import { authJSON, HTTPError, postJSON } from "../lib/api";
import { copyText } from "../lib/copy";
import { dashboardHref, fullEntityHref, spaHref, spaQuery } from "../lib/router";
import {
  clearMinerSession,
  minerSession,
  sessionAuthHeader,
  setMinerSession,
} from "../stores/sessionStore";
import { gateNoteLabel, percentage, postureState } from "../components/evidence/GateEvidence";
import { eraChangedLabel } from "../components/pipeline/status";
import type { EraChange } from "../types/pipeline";
import type { GatePosture, NameHandle } from "../types/leaderboard";

const SCOPES: Array<{ id: string; label: string; hint: string }> = [
  { id: "read", label: "Read", hint: "Required. Profile, my submissions, reviews, harness logs" },
  { id: "profile", label: "Profile", hint: "Set picture, X, GitHub, Discord" },
  { id: "download", label: "Download", hint: "Download my own submissions" },
  { id: "upload", label: "Upload", hint: "Returns a ditto upload command" },
  { id: "handle", label: "Username", hint: "Returns a ditto name claim command" },
  { id: "challenges", label: "Challenges", hint: "Returns dispute / appeal commands" },
];

const POLL_STORAGE_KEY = "ditto.miner.poll.v1";

const HOURS = [
  { hours: 1, label: "1 hour" },
  { hours: 8, label: "8 hours" },
  { hours: 24, label: "24 hours" },
  { hours: 168, label: "7 days" },
  { hours: 720, label: "30 days" },
];

interface DeviceStart {
  user_code: string;
  poll_token: string;
  login_command: string;
  login_clone?: string | null;
  verification_uri_complete: string;
  scopes: string[];
  ttl_seconds: number;
}

interface DevicePublic {
  user_code: string;
  status: string;
  login_command: string;
  login_clone?: string | null;
  scopes?: string[];
  ttl_seconds?: number;
  miner_hotkey?: string | null;
  oauth?: boolean;
}

interface DeviceStatus {
  status: string;
  access_token?: string | null;
  session?: {
    miner_hotkey: string;
    scopes: string[];
    expires_at: string;
  } | null;
  continue_url?: string | null;
  oauth?: boolean;
}

interface MinerMe {
  session: {
    miner_hotkey: string;
    scopes: string[];
    expires_at: string;
    expires_in: number;
  };
  profile: { x_url?: string | null; github_url?: string | null; discord_handle?: string | null };
  name_handle?: NameHandle | null;
  avatar_url?: string | null;
  profile_url: string;
  commands: Array<{ action: string; command: string; reason: string }>;
}

interface DittoLinkStatus extends DittoLinkAvailability {
  link: DittoAccountLink | null;
  coldkey_link?: ColdkeyLink | null;
}

interface SeedBillingRunView {
  grant_id: string;
  agent_id: string;
  agent_name?: string | null;
  bench_version: number;
  run_kind: string;
  seed_model: string;
  seed_billing_mode: "platform" | "miner_ditto_balance";
  seed_requests: number;
  seed_prompt_tokens: number;
  seed_completion_tokens: number;
  seed_cost_microusd: number;
  seed_cost_ceiling_microusd: number;
  balance_exhausted: boolean;
  balance_exhausted_at?: string | null;
  created_at: string;
}

interface SeedBillingStatus {
  billing_mode: "platform" | "miner_ditto_balance";
  seed_lane_enabled: boolean;
  seed_model?: string | null;
  platform_default_per_run_cap_microusd: number;
  platform_max_per_run_cap_microusd: number;
  linked: boolean;
  link_source?: "hotkey" | "coldkey" | null;
  ditto_user_id?: string | null;
  ditto_email?: string | null;
  credits_spend_enabled: boolean;
  paid_seeding_eligible: boolean;
  ineligible_reason?: string | null;
  per_run_cap_microusd: number;
  daily_cap_microusd?: number | null;
  spent_24h_microusd: number;
  spent_30d_microusd: number;
  runs_24h: number;
  runs_30d: number;
  balance_paused: boolean;
  last_balance_exhausted_at?: string | null;
  ongoing_spend_notice: string;
  recent_runs: SeedBillingRunView[];
}

function formatMicroUsd(microusd: number): string {
  const usd = microusd / 1_000_000;
  return "$" + (usd >= 0.01 || usd === 0 ? usd.toFixed(2) : usd.toFixed(4));
}

function parseUsdToMicroUsd(raw: string): number | null {
  const trimmed = raw.trim().replace(/^\$/, "");
  if (trimmed === "") return null;
  const num = Number(trimmed);
  if (!Number.isFinite(num) || num < 0) return Number.NaN;
  return Math.round(num * 1_000_000);
}

function formatRunKind(kind: string): string {
  switch (kind) {
    case "canonical_quorum":
      return "Initial quorum";
    case "continual_retest":
      return "Continual retest";
    case "generator_round":
      return "Generator / dueling round";
    case "benchmark_canary":
      return "Canary";
    default:
      return kind.replace(/_/g, " ");
  }
}

interface DittoLinkAttempt {
  attempt_id: string;
  status: "pending" | "identity_verified" | "authenticated" | "linked" | "failed" | "expired";
  error?: string | null;
  ditto_user_id?: string | null;
  ditto_email?: string | null;
  miner_hotkey?: string | null;
  github_proof_attempt_id?: string | null;
  link?: DittoAccountLink | null;
  credits_spend_enabled?: boolean;
}

interface MinerSubmission {
  agent_id: string;
  name: string;
  version?: number | null;
  status: string;
  /** Set only on an `era_changed` row (SN-485). */
  era_change?: EraChange | null;
  created_at: string;
}

interface MinerScreeningFailure {
  attempt_id: string;
  status: string;
  policy_version: number;
  started_at: string;
  finished_at?: string | null;
  reason_code?: string | null;
  public_reason?: string | null;
  provider?: string | null;
  lane?: string | null;
  detail?: string | null;
  log_tail?: string | null;
  captured_at?: string | null;
  /**
   * Bounded source-review outcome (#1249). Review notes, cited locations, and
   * the court's basis stay operator-side, so the panel never reads any other
   * review field, including from older cached response shapes.
   */
  review_outcome?: MinerScreeningReviewOutcome | null;
}

interface MinerScreeningReviewOutcome {
  outcome: string;
  next_step: string;
}

const REVIEW_OUTCOME_COPY: Record<string, string> = {
  cleared: "Source review cleared this submission.",
  rejected: "Source review rejected this submission.",
  held_for_operator_review: "Source review is holding this submission for an operator.",
};

const REVIEW_NEXT_STEP_COPY: Record<string, string> = {
  none: "No action needed.",
  await_operator_review: "No action needed now; an operator will decide.",
  resubmit_after_fix:
    "Fix the submission and upload a new one, or appeal from the submission page.",
  contact_operators: "Contact the subnet operators for next steps.",
};

/** Fixed neutral copy for a known outcome; unknown values render nothing. */
function reviewOutcomeCopy(review?: MinerScreeningReviewOutcome | null): string {
  if (!review) return "";
  const outcome = REVIEW_OUTCOME_COPY[review.outcome];
  if (!outcome) return "";
  const next = REVIEW_NEXT_STEP_COPY[review.next_step];
  return next ? `${outcome} ${next}` : outcome;
}

interface MinerScreeningFeedback {
  agent_id: string;
  agent_status: string;
  attempts: MinerScreeningFailure[];
}

interface MinerGateNote {
  note_id: string;
  gate: string;
  /** Whether the finding zeroes the case when its gate runs in enforce. */
  zeroing?: boolean;
}

interface MinerGateNoteCase {
  case_index?: number | null;
  case_id?: string | null;
  category?: string | null;
  kind?: string | null;
  score?: number | null;
  notes: MinerGateNote[];
  relation?: string | null;
  cost_factor?: number | null;
  tools_offered?: number | null;
  catalog_present?: boolean | null;
}

interface MinerGateNotesRun {
  validator_hotkey: string;
  run_id: string;
  bench_version: number;
  composite: number;
  posture?: GatePosture | null;
  catalog_suppression_rate?: number | null;
  flagged_case_count?: number;
  flagged_case_share?: number | null;
  gate_counts?: Record<string, number>;
  cases: MinerGateNoteCase[];
}

/** Owner-only bench v13+ per-case gate notes (`/me/agents/{id}/gate-notes`). */
interface MinerGateNotes {
  agent_id: string;
  agent_status: string;
  runs: MinerGateNotesRun[];
  dispute_submit_url?: string;
}

interface MinerReview {
  kind: string;
  agent_id: string;
  name: string;
  status: string;
  opened_at: string;
  detail?: string | null;
}

interface MinerHarnessLogAttempt {
  validator_hotkey: string;
  bench_version: number;
  status: string;
  attempt_count: number;
  issued_at: string;
  failed_at?: string | null;
  failure_reason?: string | null;
  failure_detail?: string | null;
  container_log_tail?: string | null;
  log_tail_attempt?: number | null;
  stale: boolean;
}

interface MinerHarnessLogs {
  agent_id: string;
  agent_status: string;
  attempts: MinerHarnessLogAttempt[];
}

interface StoredPollGrant {
  user_code: string;
  poll_token: string;
  expires_at: number;
}

function loginParams(): URLSearchParams {
  return spaQuery();
}

function persistPollGrant(userCode: string, pollToken: string): void {
  try {
    const record: StoredPollGrant = {
      user_code: userCode,
      poll_token: pollToken,
      expires_at: Date.now() + 15 * 60 * 1000,
    };
    localStorage.setItem(POLL_STORAGE_KEY, JSON.stringify(record));
  } catch {
    // storage can be unavailable; in-memory pending still works.
  }
}

function readPollGrant(): StoredPollGrant | null {
  try {
    const raw = localStorage.getItem(POLL_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as StoredPollGrant;
    if (!parsed.user_code || !parsed.poll_token || !parsed.expires_at) return null;
    if (parsed.expires_at <= Date.now()) {
      localStorage.removeItem(POLL_STORAGE_KEY);
      return null;
    }
    return parsed;
  } catch {
    return null;
  }
}

/** The OIDC callback lands on `#/reviews?ditto=linked|error&reason=…`, which
 * boot canonicalizes to `/reviews?ditto=…` (both are page-scoped params). Read
 * it once, then drop it from the URL so a reload does not repeat the notice. */
function readDittoResult(): { ok: boolean; text: string; attempt?: string } | null {
  const params = loginParams();
  const outcome = params.get("ditto");
  if (!outcome) return null;
  const reason = params.get("reason") || "";
  const attempt = params.get("attempt") || "";
  params.delete("ditto");
  params.delete("reason");
  params.delete("attempt");
  history.replaceState(history.state ?? {}, "", spaHref("reviews", params));
  if (outcome === "linked") return { ok: true, text: "Ditto account linked." };
  if (outcome === "confirm" && attempt) {
    return { ok: true, text: "Ditto signed you in. Confirm the link below.", attempt };
  }
  return { ok: false, text: "Ditto sign-in did not complete" + (reason ? ": " + reason : ".") };
}

function writeLoginHash(userCode: string, completeToken?: string): void {
  const params = new URLSearchParams({ code: userCode });
  if (completeToken) params.set("complete", completeToken);
  history.replaceState(history.state ?? {}, "", spaHref("reviews", params));
}

export function ReviewsPage(): JSX.Element {
  const params = () => loginParams();
  const presetCode = () => params().get("code") || params().get("login") || "";
  const completeToken = () => params().get("complete") || "";

  // The separate OAuth tab returns here after the Ditto side has decided.
  // The original tab holds the attempt token and the selected wallet.
  if (params().get("coldkey-ditto") === "1") {
    const result = params().get("ditto");
    const text =
      result === "confirm"
        ? "Ditto approved the sign-in. Return to the original tab to confirm with your coldkey."
        : "Return to the original tab to check the result of your Ditto sign-in.";
    return (
      <section class="page active account-page" data-page="reviews">
        <div class="account-card">
          <h2>Coldkey sign-in</h2>
          <p>{text}</p>
        </div>
      </section>
    );
  }

  return (
    <section class="page active account-page" data-page="reviews">
      <Show
        when={minerSession()}
        fallback={
          <>
            <SignInPanel presetCode={presetCode()} completeToken={completeToken()} />
            <div class="account-card" aria-label="Ditto account">
              <h3>Ditto account</h3>
              <ColdkeyDittoLink />
            </div>
          </>
        }
      >
        <AccountPanel />
      </Show>
    </section>
  );
}

function SignInPanel(props: { presetCode: string; completeToken: string }): JSX.Element {
  const [hours, setHours] = createSignal(24);
  const [scopes, setScopes] = createSignal<string[]>(["read", "profile", "download"]);
  const [pending, setPending] = createSignal<DeviceStart | null>(null);
  const [status, setStatus] = createSignal("idle");
  const [error, setError] = createSignal("");
  const [copied, setCopied] = createSignal(false);
  const [oauth, setOauth] = createSignal(false);
  let stopped = false;

  const command = createMemo(() => pending()?.login_command || "");
  const terminal = (value: string) =>
    value === "expired" || value === "denied" || value === "consumed";

  createEffect(() => {
    if (pending()) return;
    const hashCode = props.presetCode;
    const hashComplete = props.completeToken;
    const stored = readPollGrant();
    void (async () => {
      const code = hashCode || stored?.user_code || "";
      const pollToken = hashComplete || stored?.poll_token || "";
      if (!code) return;
      if (!pollToken) {
        setError("This browser cannot finish that sign-in. Start a new one here.");
        return;
      }
      try {
        const publicDevice = await authJSON<DevicePublic>(
          "/miner-auth/device/" + encodeURIComponent(code),
        );
        if (stored && stored.user_code !== publicDevice.user_code && !hashCode) {
          return;
        }
        const grant: DeviceStart = {
          user_code: publicDevice.user_code,
          poll_token: pollToken,
          login_command: publicDevice.login_command,
          login_clone: publicDevice.login_clone,
          verification_uri_complete: location.href,
          scopes: publicDevice.scopes || [],
          ttl_seconds: publicDevice.ttl_seconds || 0,
        };
        persistPollGrant(grant.user_code, pollToken);
        setOauth(Boolean(publicDevice.oauth) || Boolean(hashComplete));
        setPending(grant);
        setStatus(publicDevice.status);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Could not load that login code.");
      }
    })();
  });

  createEffect(() => {
    const grant = pending();
    if (!grant) return;
    stopped = false;
    if (!grant.poll_token) {
      setError("This browser cannot finish that sign-in. Start a new one here.");
      return;
    }
    void poll(grant);
    const timer = window.setInterval(() => {
      if (!stopped) void poll(grant);
    }, 2000);
    onCleanup(() => window.clearInterval(timer));
  });

  async function start(): Promise<void> {
    setError("");
    const requested = scopes().includes("read") ? scopes() : ["read", ...scopes()];
    try {
      const started = await postJSON<DeviceStart>("/miner-auth/device", {
        scopes: requested,
        ttl_seconds: hours() * 3600,
      });
      persistPollGrant(started.user_code, started.poll_token);
      writeLoginHash(started.user_code);
      setOauth(false);
      setPending(started);
      setStatus("pending");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start sign-in.");
    }
  }

  async function finishOauth(grant: DeviceStart): Promise<void> {
    try {
      const result = await authJSON<{ redirect_to?: string }>("/mcp/oauth/complete", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ code: grant.user_code, complete: grant.poll_token }),
      });
      if (result.redirect_to) location.assign(result.redirect_to);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not finish MCP login.");
    }
  }

  async function poll(grant: DeviceStart): Promise<void> {
    try {
      const result = await authJSON<DeviceStatus>(
        "/miner-auth/device/" + encodeURIComponent(grant.user_code) + "/status",
        {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ poll_token: grant.poll_token }),
        },
      );
      setStatus(result.status);
      if (result.access_token && result.session) {
        setMinerSession({
          token: result.access_token,
          hotkey: result.session.miner_hotkey,
          scopes: result.session.scopes,
          expiresAt: result.session.expires_at,
        });
        try {
          localStorage.removeItem(POLL_STORAGE_KEY);
        } catch {
          // ignore
        }
      }
      if ((result.oauth || oauth()) && result.status === "approved" && grant.poll_token) {
        stopped = true;
        await finishOauth(grant);
        return;
      }
      if (terminal(result.status) && !result.access_token) {
        stopped = true;
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Polling failed.");
    }
  }

  function toggleScope(id: string): void {
    if (id === "read") return;
    setScopes((current) =>
      current.includes(id) ? current.filter((item) => item !== id) : [...current, id],
    );
  }

  return (
    <div class="account-sign">
      <div class="account-hero">
        <p class="ath-eyebrow">Miner console</p>
        <h2>Sign in with your hotkey</h2>
        <p>
          Copy the <code>uvx</code> command, run it, and this page becomes your private backroom. No
          clone required. The CLI will offer to pick your coldkey and hotkey from{" "}
          <code>~/.bittensor/wallets</code>. No TAO moves.
        </p>
      </div>
      <div class="account-grid">
        <div class="account-card">
          <h3>Permissions</h3>
          <For each={SCOPES}>
            {(item) => (
              <label class="account-scope">
                <input
                  type="checkbox"
                  checked={scopes().includes(item.id)}
                  disabled={item.id === "read" || Boolean(props.presetCode)}
                  onChange={() => toggleScope(item.id)}
                />
                <span>
                  <strong>{item.label}</strong>
                  <em>{item.hint}</em>
                </span>
              </label>
            )}
          </For>
        </div>
        <div class="account-card">
          <h3>Session length</h3>
          <div class="account-hours">
            <For each={HOURS}>
              {(item) => (
                <button
                  class="btn ghost"
                  classList={{ active: hours() === item.hours }}
                  disabled={Boolean(props.presetCode)}
                  onClick={() => setHours(item.hours)}
                >
                  {item.label}
                </button>
              )}
            </For>
          </div>
          <Show when={!pending()}>
            <button class="btn" onClick={() => void start()} disabled={!scopes().length}>
              Start sign-in
            </button>
          </Show>
        </div>
      </div>
      <Show when={command()}>
        <div class="account-command">
          <div>
            <span class="ath-eyebrow">Run this locally</span>
            <pre>{command()}</pre>
            <p class="muted">
              Omit <code>--coldkey</code> / <code>--hotkey</code> — the CLI asks to search your
              local wallets and uses <code>fzf</code> when it is installed.
            </p>
            <Show when={pending()?.login_clone}>
              {(clone) => (
                <>
                  <span class="ath-eyebrow">Or clone the repo</span>
                  <pre>{clone()}</pre>
                </>
              )}
            </Show>
            <p class="muted">Status: {status()}</p>
          </div>
          <button
            class="btn ghost"
            onClick={() => {
              void copyText(command()).then(() => setCopied(true));
            }}
          >
            {copied() ? "Copied" : "Copy command"}
          </button>
        </div>
      </Show>
      <Show when={error()}>
        <p class="account-error">{error()}</p>
      </Show>
      <p class="muted">
        Public ATH holds now live at <a href={dashboardHref("ath")}>/ath</a>. Your submissions stay
        on <a href={dashboardHref("submissions")}>/submissions</a>.
      </p>
    </div>
  );
}

function AccountPanel(): JSX.Element {
  const [me, setMe] = createSignal<MinerMe | null>(null);
  const [tab, setTab] = createSignal<"profile" | "submissions" | "reviews" | "mcp">("profile");
  const [subs, setSubs] = createSignal<MinerSubmission[]>([]);
  const [reviews, setReviews] = createSignal<MinerReview[]>([]);
  const [logAgent, setLogAgent] = createSignal<string | null>(null);
  const [logs, setLogs] = createSignal<MinerHarnessLogs | null>(null);
  const [logsError, setLogsError] = createSignal("");
  const [screeningAgent, setScreeningAgent] = createSignal<string | null>(null);
  const [screening, setScreening] = createSignal<MinerScreeningFeedback | null>(null);
  const [screeningError, setScreeningError] = createSignal("");
  const [gateAgent, setGateAgent] = createSignal<string | null>(null);
  const [gateNotes, setGateNotes] = createSignal<MinerGateNotes | null>(null);
  const [gateError, setGateError] = createSignal("");
  const [xUrl, setXUrl] = createSignal("");
  const [github, setGithub] = createSignal("");
  const [discord, setDiscord] = createSignal("");
  const [error, setError] = createSignal("");
  const [saved, setSaved] = createSignal("");
  const [dittoLink, setDittoLink] = createSignal<DittoLinkStatus | null>(null);
  const initialDittoNotice = readDittoResult();
  const [dittoNotice, setDittoNotice] = createSignal(initialDittoNotice);
  const [dittoBusy, setDittoBusy] = createSignal(false);
  const [dittoPayments, setDittoPayments] = createSignal(false);
  const [dittoAttempt, setDittoAttempt] = createSignal<DittoLinkAttempt | null>(null);
  let dittoLinkGeneration = 0;
  const proofHintKey = () =>
    "ditto.miner.ditto-proof.v1:" + API_BASE + ":" + (minerSession()?.hotkey ?? "");

  function clearProofHint(key = proofHintKey()): void {
    try {
      localStorage.removeItem(key);
    } catch {
      // Storage is optional; the server remains the source of truth.
    }
  }

  function retainProofHint(attempt: DittoLinkAttempt): void {
    const subject = attempt.link?.ditto_user_id ?? attempt.ditto_user_id;
    if (attempt.status !== "linked" || !attempt.github_proof_attempt_id || !subject) return;
    try {
      localStorage.setItem(
        proofHintKey(),
        JSON.stringify({ attemptId: attempt.github_proof_attempt_id, subject }),
      );
    } catch {
      // A blocked browser store must not turn a saved pairing into a failure.
    }
  }

  async function restoreProofHint(
    link: DittoAccountLink,
    key: string,
    generation: number,
  ): Promise<void> {
    try {
      const raw = localStorage.getItem(key);
      if (!raw) return;
      let record: { attemptId?: unknown; subject?: unknown } | null;
      try {
        record = JSON.parse(raw);
      } catch {
        clearProofHint(key);
        return;
      }
      if (
        !record ||
        record.subject !== link.ditto_user_id ||
        typeof record.attemptId !== "string"
      ) {
        clearProofHint(key);
        return;
      }
      // An attempt ID is a recovery hint, never authorization. Revalidate it
      // with the current hotkey session, including its server-side expiry.
      const proof = await authJSON<{ status: string }>(
        "/me/github-link/attempts/" + encodeURIComponent(record.attemptId),
        { headers: sessionAuthHeader() },
      );
      if (
        generation !== dittoLinkGeneration ||
        key !== proofHintKey() ||
        dittoLink()?.link?.ditto_user_id !== link.ditto_user_id
      )
        return;
      if (proof.status !== "accepted" && proof.status !== "linked") {
        clearProofHint(key);
        return;
      }
      setDittoAttempt({
        attempt_id: record.attemptId,
        status: "linked",
        github_proof_attempt_id: record.attemptId,
      });
    } catch (err) {
      if (generation !== dittoLinkGeneration || key !== proofHintKey()) return;
      if (
        err instanceof HTTPError &&
        (err.status === 404 || err.status === 410 || err.status === 422)
      ) {
        clearProofHint(key);
      }
      // Keep the non-authoritative hint when the service is unavailable.
      // A later visit can retry; no command is shown without verification.
    }
  }
  const [seedBilling, setSeedBilling] = createSignal<SeedBillingStatus | null>(null);
  const [seedPerRunUsd, setSeedPerRunUsd] = createSignal("0.50");
  const [seedDailyUsd, setSeedDailyUsd] = createSignal("");
  const [seedBillingBusy, setSeedBillingBusy] = createSignal(false);
  const [seedBillingNotice, setSeedBillingNotice] = createSignal("");

  createEffect(() => {
    void loadMe();
    void loadDittoLink();
    void loadSeedBilling();
    const pending = initialDittoNotice?.attempt;
    if (pending) void loadDittoAttempt(pending);
  });

  /** The callback only parks who signed in on Ditto; the pairing with this
   * hotkey is written when the signed-in miner confirms it here. */
  async function loadDittoAttempt(attemptId: string): Promise<void> {
    const generation = dittoLinkGeneration;
    const key = proofHintKey();
    try {
      const attempt = await authJSON<DittoLinkAttempt>(
        "/me/ditto-link/attempts/" + encodeURIComponent(attemptId),
        { headers: sessionAuthHeader() },
      );
      if (generation !== dittoLinkGeneration || key !== proofHintKey()) return;
      setDittoAttempt(attempt);
      retainProofHint(attempt);
      if (attempt.status === "identity_verified") {
        setDittoNotice({
          ok: true,
          text: "Ditto verified the sign-in. Approve linking this hotkey on the Ditto page first, then confirm here.",
        });
      } else if (attempt.status !== "authenticated") {
        setDittoNotice({
          ok: attempt.status === "linked",
          text:
            attempt.status === "linked"
              ? "Ditto account linked."
              : "That Ditto sign-in is " +
                attempt.status +
                (attempt.error ? ": " + attempt.error : "."),
        });
      }
    } catch (err) {
      if (generation !== dittoLinkGeneration || key !== proofHintKey()) return;
      setDittoAttempt(null);
      setDittoNotice({
        ok: false,
        text: err instanceof Error ? err.message : "Could not load the Ditto sign-in.",
      });
    }
  }

  async function confirmDittoLink(): Promise<void> {
    const attempt = dittoAttempt();
    if (!attempt) return;
    const generation = dittoLinkGeneration;
    const key = proofHintKey();
    setDittoBusy(true);
    setError("");
    try {
      const confirmed = await authJSON<DittoLinkAttempt>(
        "/me/ditto-link/attempts/" + encodeURIComponent(attempt.attempt_id) + "/confirm",
        { method: "POST", headers: sessionAuthHeader() },
      );
      if (generation !== dittoLinkGeneration || key !== proofHintKey()) return;
      dittoLinkGeneration++;
      setDittoAttempt(confirmed.github_proof_attempt_id ? confirmed : null);
      retainProofHint(confirmed);
      setDittoNotice({ ok: confirmed.status === "linked", text: "Ditto account linked." });
      await loadDittoLink();
      void loadSeedBilling();
    } catch (err) {
      if (generation !== dittoLinkGeneration || key !== proofHintKey()) return;
      setError(err instanceof Error ? err.message : "Could not confirm the Ditto link.");
    } finally {
      setDittoBusy(false);
    }
  }

  function declineDittoLink(): void {
    setDittoAttempt(null);
    setDittoNotice({ ok: false, text: "Not linked. The sign-in expires on its own." });
  }

  async function loadDittoLink(): Promise<void> {
    const key = proofHintKey();
    const generation = dittoLinkGeneration;
    try {
      const status = await authJSON<DittoLinkStatus>("/me/ditto-link", {
        headers: sessionAuthHeader(),
      });
      if (generation !== dittoLinkGeneration || key !== proofHintKey()) return;
      setDittoLink(status);
      if (!status.link) {
        clearProofHint(key);
        if (dittoAttempt()?.status === "linked") setDittoAttempt(null);
      } else if (!dittoAttempt() && !dittoNotice()?.attempt) {
        await restoreProofHint(status.link, key, generation);
      }
    } catch {
      if (generation !== dittoLinkGeneration || key !== proofHintKey()) return;
      // An older Platform has no link endpoint; the card simply stays hidden.
      setDittoLink(null);
    }
  }

  async function loadSeedBilling(): Promise<void> {
    try {
      const data = await authJSON<unknown>("/me/seed-billing", { headers: sessionAuthHeader() });
      if (data && typeof data === "object" && !Array.isArray(data) && "billing_mode" in data) {
        const parsed = data as SeedBillingStatus;
        setSeedBilling(parsed);
        setSeedPerRunUsd((parsed.per_run_cap_microusd / 1_000_000).toFixed(2));
        setSeedDailyUsd(
          parsed.daily_cap_microusd != null
            ? (parsed.daily_cap_microusd / 1_000_000).toFixed(2)
            : "",
        );
      } else {
        setSeedBilling(null);
      }
    } catch {
      setSeedBilling(null);
    }
  }

  async function saveSeedBilling(): Promise<void> {
    const current = seedBilling();
    if (!current) return;
    setError("");
    setSeedBillingNotice("");
    const perRun = parseUsdToMicroUsd(seedPerRunUsd());
    if (perRun === null || Number.isNaN(perRun)) {
      setError("Per-run cap must be a non-negative dollar amount (for example 0.50 or 0).");
      return;
    }
    const daily = parseUsdToMicroUsd(seedDailyUsd());
    if (daily !== null && Number.isNaN(daily)) {
      setError("Daily cap must be blank or a non-negative dollar amount.");
      return;
    }
    setSeedBillingBusy(true);
    try {
      const updated = await authJSON<SeedBillingStatus>("/me/seed-billing", {
        method: "PUT",
        headers: { ...sessionAuthHeader(), "content-type": "application/json" },
        body: JSON.stringify({
          per_run_cap_microusd: perRun,
          daily_cap_microusd: daily,
        }),
      });
      setSeedBilling(updated);
      setSeedPerRunUsd((updated.per_run_cap_microusd / 1_000_000).toFixed(2));
      setSeedDailyUsd(
        updated.daily_cap_microusd != null
          ? (updated.daily_cap_microusd / 1_000_000).toFixed(2)
          : "",
      );
      setSeedBillingNotice("Seeding spend caps saved.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save seeding spend caps.");
    } finally {
      setSeedBillingBusy(false);
    }
  }

  async function startDittoLink(): Promise<void> {
    setDittoBusy(true);
    setError("");
    try {
      const started = await authJSON<{ authorize_url: string }>("/me/ditto-link/start", {
        method: "POST",
        headers: { ...sessionAuthHeader(), "content-type": "application/json" },
        body: JSON.stringify({
          client: "dashboard",
          return_to: location.origin + location.pathname + "#/reviews",
          ...(dittoLink()?.allow_spend_scope === true && dittoPayments()
            ? { enable_payments: true }
            : {}),
        }),
      });
      location.assign(started.authorize_url);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start Sign in with Ditto.");
      setDittoBusy(false);
    }
  }

  async function unlinkDitto(): Promise<void> {
    const proofKey = proofHintKey();
    setDittoBusy(true);
    setDittoNotice(null);
    setError("");
    try {
      await authJSON<unknown>("/me/ditto-link", { method: "DELETE", headers: sessionAuthHeader() });
      dittoLinkGeneration++;
      setDittoAttempt(null);
      clearProofHint(proofKey);
      setDittoPayments(false);
      setSaved("Ditto account unlinked.");
      await loadDittoLink();
      void loadSeedBilling();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not unlink the Ditto account.");
    } finally {
      setDittoBusy(false);
    }
  }

  async function loadMe(): Promise<boolean> {
    try {
      const body = await authJSON<MinerMe>("/me", { headers: sessionAuthHeader() });
      setMe(body);
      setXUrl(body.profile.x_url || "");
      setGithub(body.profile.github_url || "");
      setDiscord(body.profile.discord_handle || "");
    } catch (err) {
      const message = err instanceof Error ? err.message : "Session expired.";
      setError(message);
      if (message.includes("HTTP 401") || message.includes("invalid or expired")) {
        clearMinerSession();
      }
      return false;
    }
    try {
      const mine = await authJSON<MinerSubmission[]>("/me/submissions", {
        headers: sessionAuthHeader(),
      });
      setSubs(mine);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load submissions.");
    }
    try {
      const held = await authJSON<{ reviews: MinerReview[] }>("/me/reviews", {
        headers: sessionAuthHeader(),
      });
      setReviews(held.reviews);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load reviews.");
    }
    return true;
  }

  async function loadLogs(agentId: string): Promise<void> {
    setLogAgent(agentId);
    setLogs(null);
    setLogsError("");
    try {
      const body = await authJSON<MinerHarnessLogs>(`/me/agents/${agentId}/harness-logs`, {
        headers: sessionAuthHeader(),
      });
      setLogs(body);
    } catch (err) {
      setLogsError(err instanceof Error ? err.message : "Could not load harness logs.");
    }
  }

  async function loadScreening(agentId: string): Promise<void> {
    setScreeningAgent(agentId);
    setScreening(null);
    setScreeningError("");
    try {
      const body = await authJSON<MinerScreeningFeedback>(
        `/me/agents/${agentId}/screening-feedback`,
        { headers: sessionAuthHeader() },
      );
      setScreening(body);
    } catch (err) {
      setScreeningError(err instanceof Error ? err.message : "Could not load screening feedback.");
    }
  }

  async function loadGateNotes(agentId: string): Promise<void> {
    setGateAgent(agentId);
    setGateNotes(null);
    setGateError("");
    try {
      const body = await authJSON<MinerGateNotes>(`/me/agents/${agentId}/gate-notes`, {
        headers: sessionAuthHeader(),
      });
      setGateNotes(body);
    } catch (err) {
      setGateError(err instanceof Error ? err.message : "Could not load gate notes.");
    }
  }

  async function saveProfile(): Promise<void> {
    setError("");
    setSaved("");
    try {
      const body = await authJSON<MinerMe>("/me", {
        method: "PATCH",
        headers: { ...sessionAuthHeader(), "content-type": "application/json" },
        body: JSON.stringify({
          x_url: xUrl() || null,
          github_url: github() || null,
          discord_handle: discord() || null,
        }),
      });
      setMe(body);
      setSaved("Profile saved.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save profile.");
    }
  }

  async function uploadAvatar(file: File): Promise<void> {
    const data = new FormData();
    data.append("file", file);
    setError("");
    setSaved("");
    try {
      const response = await fetch(API_BASE + "/me/avatar", {
        method: "POST",
        headers: sessionAuthHeader(),
        body: data,
      });
      const payload: unknown = await response.json().catch(() => ({}));
      if (!response.ok) {
        const detail =
          typeof payload === "object" &&
          payload !== null &&
          typeof (payload as { detail?: unknown }).detail === "string"
            ? (payload as { detail: string }).detail
            : "Could not upload picture.";
        if (response.status === 401 || detail.includes("invalid or expired")) {
          clearMinerSession();
        }
        throw new Error(detail);
      }
      if (await loadMe()) setSaved("Picture updated.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not upload picture.");
    }
  }

  const handle = () => me()?.name_handle ?? null;
  const title = () => handle()?.stem || minerSession()?.hotkey || "Miner";

  return (
    <div class="account-console">
      <header class="account-head">
        <MinerAvatar url={me()?.avatar_url} size="lg" />
        <div>
          <p class="ath-eyebrow">Signed in</p>
          <h2>{title()}</h2>
          <HandleBadge handle={handle()} />
          <p class="mono muted">{me()?.session.miner_hotkey}</p>
          <p class="muted">Expires {me()?.session.expires_at}</p>
        </div>
        <div class="account-head-actions">
          <a class="btn ghost" href={fullEntityHref("miner", me()?.session.miner_hotkey || "")}>
            Public profile
          </a>
          <button class="btn ghost" onClick={() => clearMinerSession()}>
            Log out
          </button>
        </div>
      </header>
      <nav class="account-tabs">
        <For each={["profile", "submissions", "reviews", "mcp"] as const}>
          {(item) => (
            <button
              class="btn ghost"
              classList={{ active: tab() === item }}
              onClick={() => setTab(item)}
            >
              {item}
            </button>
          )}
        </For>
      </nav>
      <Show when={tab() === "profile"}>
        <div class="account-card">
          <h3>Profile</h3>
          <label class="account-field">
            Picture
            <input
              type="file"
              accept="image/png,image/jpeg,image/webp"
              onChange={(ev) => {
                const file = ev.currentTarget.files?.[0];
                if (file) void uploadAvatar(file);
              }}
            />
          </label>
          <label class="account-field">
            X
            <input
              value={xUrl()}
              onInput={(ev) => setXUrl(ev.currentTarget.value)}
              placeholder="https://x.com/you"
            />
          </label>
          <label class="account-field">
            GitHub
            <input
              value={github()}
              onInput={(ev) => setGithub(ev.currentTarget.value)}
              placeholder="https://github.com/you"
            />
          </label>
          <label class="account-field">
            Discord
            <input
              value={discord()}
              onInput={(ev) => setDiscord(ev.currentTarget.value)}
              placeholder="handle"
            />
          </label>
          <p class="muted">
            Username is your reserved handle. Claim or change it with{" "}
            <code>ditto name claim --name &lt;handle&gt;</code>.
          </p>
          <button class="btn" onClick={() => void saveProfile()}>
            Save profile
          </button>
        </div>
        <Show when={dittoLink()}>
          {(status) => (
            <div class="account-card" data-testid="ditto-account-card">
              <h3>Ditto account</h3>
              <section class="ditto-link-section" aria-label="Hotkey Ditto account">
                <h4>Hotkey</h4>
                <Show when={dittoNotice()}>
                  {(notice) => (
                    <p class={notice().ok ? "muted" : "account-error"}>{notice().text}</p>
                  )}
                </Show>
                <Show when={dittoAttempt()?.status === "authenticated" && dittoAttempt()}>
                  {(attempt) => (
                    <div data-testid="ditto-link-confirm">
                      <p>
                        Link hotkey <span class="mono">{attempt().miner_hotkey}</span> to Ditto
                        account <strong>{attempt().ditto_email || attempt().ditto_user_id}</strong>?{" "}
                        <DittoLinkBadge enabled={attempt().credits_spend_enabled} />
                      </p>
                      <p class="muted">
                        Only confirm if this is the account you just signed in with and accepted on
                        the Ditto page. Both sides agree before anything is written: the Ditto
                        account holder accepts this hotkey there, and you confirm here.
                      </p>
                      <button
                        class="btn"
                        disabled={dittoBusy()}
                        onClick={() => void confirmDittoLink()}
                      >
                        Confirm link
                      </button>{" "}
                      <button class="btn ghost" disabled={dittoBusy()} onClick={declineDittoLink}>
                        Not me
                      </button>
                    </div>
                  )}
                </Show>
                <Show
                  when={
                    dittoAttempt()?.status === "linked" && dittoAttempt()?.github_proof_attempt_id
                  }
                >
                  {(attemptId) => (
                    <div>
                      <p>
                        GitHub is connected through your Ditto account. If you need a miner GitHub
                        proof, finish the hotkey signature in your terminal:
                      </p>
                      <code>ditto link-github --ditto-attempt {attemptId()}</code>
                      <p class="muted">
                        This uses the same sign-in. Existing signed proofs and their history remain
                        available.
                      </p>
                    </div>
                  )}
                </Show>
                <Show
                  when={status().link}
                  fallback={
                    <>
                      <p class="muted">
                        Link this hotkey to attribute Router inference and Feedback Track
                        contributions to your Ditto account.
                      </p>
                      <Show
                        when={status().enabled && dittoAttempt()?.status !== "authenticated"}
                        fallback={
                          <Show when={!status().enabled}>
                            <p class="muted">Linking is not enabled on this deployment yet.</p>
                          </Show>
                        }
                      >
                        <PaymentConsent
                          allowed={status().allow_spend_scope}
                          checked={dittoPayments()}
                          disabled={dittoBusy()}
                          onChange={setDittoPayments}
                        />
                        <button
                          class="btn"
                          disabled={dittoBusy()}
                          onClick={() => void startDittoLink()}
                        >
                          Sign in with Ditto
                        </button>
                      </Show>
                      <p class="muted">
                        From a terminal: <code>ditto link-ditto</code> (uses your saved{" "}
                        <code>ditto login</code> session).
                      </p>
                    </>
                  }
                >
                  {(link) => (
                    <>
                      <DittoLinkedAccount link={link()} />
                      <button
                        class="btn ghost"
                        disabled={dittoBusy()}
                        onClick={() => void unlinkDitto()}
                      >
                        Unlink Ditto account
                      </button>
                    </>
                  )}
                </Show>
              </section>
              <ColdkeyDittoLink
                linked={status().coldkey_link}
                enabled={status().enabled}
                onChange={() => {
                  void loadDittoLink();
                  void loadSeedBilling();
                }}
              />
            </div>
          )}
        </Show>
        <Show when={seedBilling()}>
          {(sb) => (
            <div class="account-card" data-testid="seed-billing-card">
              <h3>Seeding inference budget &amp; spend</h3>
              <p class="muted">{sb().ongoing_spend_notice}</p>
              <p>
                Mode:{" "}
                <strong>
                  {sb().billing_mode === "miner_ditto_balance"
                    ? "Miner Ditto credits"
                    : "Platform-funded"}
                </strong>
                <Show when={sb().seed_model}>
                  <span class="muted"> · model {sb().seed_model}</span>
                </Show>
                <span class="muted">
                  {" "}
                  · platform max {formatMicroUsd(sb().platform_max_per_run_cap_microusd)}/run
                </span>
              </p>
              <Show when={sb().balance_paused}>
                <p class="account-error" data-testid="seed-balance-paused">
                  Paid seeding paused: your linked Ditto credit balance returned HTTP 402
                  (exhausted). Top up your Ditto credits to resume paid <code>POST /seed</code>{" "}
                  runs. Uploads, screening, live QA, and emissions continue unaffected.
                </p>
              </Show>
              <Show when={!sb().paid_seeding_eligible && sb().ineligible_reason}>
                <p class="muted" data-testid="seed-ineligible-note">
                  {sb().ineligible_reason === "unlinked"
                    ? "No Ditto account linked — paid POST /seed LLM inference is disabled ($0). Normal mining, hosted embeddings, and live QA are unaffected."
                    : sb().ineligible_reason === "spend_consent_missing"
                      ? "Your linked Ditto account does not have credits:spend enabled — re-link with credits:spend to enable paid POST /seed inference."
                      : sb().ineligible_reason === "per_run_cap_zero"
                        ? "Paid POST /seed inference is paused because your per-run cap is $0.00."
                        : sb().ineligible_reason === "daily_cap_reached"
                          ? "Paid POST /seed inference is paused because your rolling 24h daily cap has been reached."
                          : "Dedicated POST /seed inference is currently disabled."}
                </p>
              </Show>
              <p class="muted">
                Last 24h: <strong>{formatMicroUsd(sb().spent_24h_microusd)}</strong> (
                {sb().runs_24h} runs) · Last 30d:{" "}
                <strong>{formatMicroUsd(sb().spent_30d_microusd)}</strong> ({sb().runs_30d} runs)
              </p>
              <Show when={sb().linked}>
                <label class="account-field">
                  Per-run cap (USD, $0.00 pauses paid seeding)
                  <input
                    data-testid="seed-per-run-cap-input"
                    value={seedPerRunUsd()}
                    onInput={(ev) => setSeedPerRunUsd(ev.currentTarget.value)}
                    placeholder="0.50"
                  />
                </label>
                <label class="account-field">
                  Optional rolling 24h daily cap (USD, blank = no daily cap)
                  <input
                    data-testid="seed-daily-cap-input"
                    value={seedDailyUsd()}
                    onInput={(ev) => setSeedDailyUsd(ev.currentTarget.value)}
                    placeholder="e.g. 5.00"
                  />
                </label>
                <Show when={seedBillingNotice()}>
                  <p class="muted">{seedBillingNotice()}</p>
                </Show>
                <button
                  class="btn"
                  disabled={seedBillingBusy()}
                  onClick={() => void saveSeedBilling()}
                >
                  Save seeding caps
                </button>
              </Show>
              <Show when={sb().recent_runs.length > 0}>
                <h4>Recent POST /seed runs</h4>
                <ul class="account-list" data-testid="seed-recent-runs">
                  <For each={sb().recent_runs}>
                    {(run) => (
                      <li>
                        <strong>{run.agent_name || run.agent_id}</strong>{" "}
                        <span class="muted">
                          · {formatRunKind(run.run_kind)} · {run.seed_requests} req ·{" "}
                          {formatMicroUsd(run.seed_cost_microusd)} /{" "}
                          {formatMicroUsd(run.seed_cost_ceiling_microusd)}
                          {run.balance_exhausted ? " · 402 balance exhausted" : ""} ·{" "}
                          {run.created_at}
                        </span>
                      </li>
                    )}
                  </For>
                </ul>
              </Show>
            </div>
          )}
        </Show>
      </Show>
      <Show when={tab() === "submissions"}>
        <div class="account-card">
          <h3>My submissions</h3>
          <Show when={subs().length} fallback={<p class="muted">No submissions yet.</p>}>
            <ul class="account-list">
              <For each={subs()}>
                {(item) => (
                  <li>
                    <a href={"/agent/" + item.agent_id}>{item.name}</a>
                    <span class="muted">
                      {item.version == null ? "Unversioned" : "v" + item.version} ·{" "}
                      {item.status === "era_changed" ? eraChangedLabel(item) : item.status} ·{" "}
                      {item.created_at}
                    </span>
                    <div class="account-submission-actions">
                      <SubmissionDownload
                        agentId={item.agent_id}
                        name={item.name}
                        canDownload={me()?.session.scopes.includes("download") === true}
                      />
                      <button class="btn ghost" onClick={() => void loadLogs(item.agent_id)}>
                        Logs
                      </button>
                      <button class="btn ghost" onClick={() => void loadScreening(item.agent_id)}>
                        Screening feedback
                      </button>
                      <button class="btn ghost" onClick={() => void loadGateNotes(item.agent_id)}>
                        Gate notes
                      </button>
                    </div>
                    <Show when={logAgent() === item.agent_id}>
                      <Show when={logsError()}>
                        <p class="account-error">{logsError()}</p>
                      </Show>
                      <Show when={logs()}>
                        <ul class="account-logs">
                          <For each={logs()?.attempts || []}>
                            {(attempt) => (
                              <li>
                                <p>
                                  v{attempt.bench_version} · attempt {attempt.attempt_count} ·{" "}
                                  {attempt.status}
                                  <Show when={attempt.stale}>
                                    <span class="muted">
                                      {" "}
                                      · stale from attempt {attempt.log_tail_attempt ?? "prior"}
                                    </span>
                                  </Show>
                                </p>
                                <Show when={attempt.failure_reason}>
                                  <p class="muted">{attempt.failure_reason}</p>
                                </Show>
                                <Show when={attempt.failure_detail}>
                                  <p class="muted">{attempt.failure_detail}</p>
                                </Show>
                                <Show when={attempt.container_log_tail}>
                                  <pre>{attempt.container_log_tail}</pre>
                                </Show>
                              </li>
                            )}
                          </For>
                        </ul>
                      </Show>
                    </Show>
                    <Show when={gateAgent() === item.agent_id}>
                      <Show when={gateError()}>
                        <p class="account-error">{gateError()}</p>
                      </Show>
                      <Show when={gateNotes()}>
                        {(notes) => (
                          <Show
                            when={notes().runs.length}
                            fallback={
                              <p class="muted">
                                No bench v13+ gate notes yet. Runs scored before v13, or before the
                                scorer reported gate telemetry, carry none.
                              </p>
                            }
                          >
                            <ul class="account-logs account-gate-notes">
                              <For each={notes().runs}>
                                {(run) => (
                                  <li>
                                    <p>
                                      v{run.bench_version} · {run.validator_hotkey.slice(0, 8)}… ·{" "}
                                      {postureState(run.posture)[0].toLowerCase()} · composite{" "}
                                      {run.composite.toFixed(3)}
                                      <span class="muted">
                                        {" "}
                                        · {run.flagged_case_count ?? 0} flagged{" "}
                                        {(run.flagged_case_count ?? 0) === 1 ? "case" : "cases"}
                                        {typeof run.flagged_case_share === "number"
                                          ? ` (${percentage(run.flagged_case_share)})`
                                          : ""}
                                      </span>
                                    </p>
                                    <Show
                                      when={run.cases.length}
                                      fallback={<p class="muted">No case tripped a gate.</p>}
                                    >
                                      <ul class="account-gate-cases">
                                        <For each={run.cases}>
                                          {(c) => (
                                            <li>
                                              <p>
                                                <span class="muted">
                                                  case {c.case_index ?? "?"}
                                                  {c.case_id ? ` (${c.case_id})` : ""} ·{" "}
                                                  {[c.kind, c.category].filter(Boolean).join(" / ")}
                                                  {typeof c.score === "number"
                                                    ? ` · scored ${c.score.toFixed(2)}`
                                                    : ""}
                                                </span>
                                              </p>
                                              <For each={c.notes}>
                                                {(note) => (
                                                  <p>
                                                    {gateNoteLabel(note.gate)}
                                                    {note.zeroing ? (
                                                      <span class="muted"> (would zero)</span>
                                                    ) : null}{" "}
                                                    <code
                                                      class="account-gate-note-id"
                                                      title="Cite this id in a dispute"
                                                    >
                                                      {note.note_id}
                                                    </code>
                                                  </p>
                                                )}
                                              </For>
                                              <Show when={c.relation}>
                                                <p class="muted">relation {c.relation}</p>
                                              </Show>
                                              <Show
                                                when={
                                                  typeof c.cost_factor === "number" ||
                                                  typeof c.tools_offered === "number"
                                                }
                                              >
                                                <p class="muted">
                                                  {[
                                                    typeof c.cost_factor === "number"
                                                      ? `cost factor ${c.cost_factor.toFixed(2)}`
                                                      : "",
                                                    typeof c.tools_offered === "number"
                                                      ? `${c.tools_offered} tools offered`
                                                      : "",
                                                    c.catalog_present === false
                                                      ? "no catalog offered"
                                                      : "",
                                                  ]
                                                    .filter(Boolean)
                                                    .join(" · ")}
                                                </p>
                                              </Show>
                                            </li>
                                          )}
                                        </For>
                                      </ul>
                                    </Show>
                                  </li>
                                )}
                              </For>
                            </ul>
                          </Show>
                        )}
                      </Show>
                    </Show>
                    <Show when={screeningAgent() === item.agent_id}>
                      <Show when={screeningError()}>
                        <p class="account-error">{screeningError()}</p>
                      </Show>
                      <Show when={screening()}>
                        <ul class="account-logs">
                          <For each={screening()?.attempts || []}>
                            {(attempt) => (
                              <li>
                                <p>
                                  policy v{attempt.policy_version} · {attempt.status}
                                  <Show when={attempt.provider || attempt.lane}>
                                    <span class="muted">
                                      {" "}
                                      ·{" "}
                                      {[attempt.provider, attempt.lane].filter(Boolean).join(" / ")}
                                    </span>
                                  </Show>
                                </p>
                                <Show when={attempt.reason_code || attempt.public_reason}>
                                  <p class="muted">
                                    {[attempt.reason_code, attempt.public_reason]
                                      .filter(Boolean)
                                      .join(": ")}
                                  </p>
                                </Show>
                                <Show when={attempt.detail}>
                                  <pre>{attempt.detail}</pre>
                                </Show>
                                <Show when={attempt.log_tail}>
                                  <pre>{attempt.log_tail}</pre>
                                </Show>
                                <Show when={reviewOutcomeCopy(attempt.review_outcome)}>
                                  {(copy) => <p class="account-review-outcome">{copy()}</p>}
                                </Show>
                              </li>
                            )}
                          </For>
                        </ul>
                      </Show>
                    </Show>
                  </li>
                )}
              </For>
            </ul>
          </Show>
        </div>
      </Show>
      <Show when={tab() === "reviews"}>
        <div class="account-card">
          <h3>My reviews</h3>
          <Show when={reviews().length} fallback={<p class="muted">No ATH holds or disputes.</p>}>
            <ul class="account-list">
              <For each={reviews()}>
                {(item) => (
                  <li>
                    <a href={"/agent/" + item.agent_id}>
                      {item.kind}: {item.name}
                    </a>
                    <span class="muted">
                      {item.status} · {item.detail || ""}
                    </span>
                  </li>
                )}
              </For>
            </ul>
          </Show>
        </div>
      </Show>
      <Show when={tab() === "mcp"}>
        <div class="account-card">
          <h3>Miner MCP</h3>
          <p>
            Add <code>{location.origin}/mcp</code> to your coding agent. The agent opens this page,
            you run the copied <code>ditto login</code> command, and the session is authorized for
            the hours you picked.
          </p>
          <p class="muted">
            Tools that still need a hotkey signature return the matching <code>ditto</code> command
            instead of signing remotely.
          </p>
          <ul class="account-list">
            <For each={me()?.commands || []}>
              {(item) => (
                <li>
                  <strong>{item.action}</strong>
                  <pre>{item.command}</pre>
                  <span class="muted">{item.reason}</span>
                </li>
              )}
            </For>
          </ul>
        </div>
      </Show>
      <Show when={saved()}>
        <p class="muted">{saved()}</p>
      </Show>
      <Show when={error()}>
        <p class="account-error">{error()}</p>
      </Show>
    </div>
  );
}
