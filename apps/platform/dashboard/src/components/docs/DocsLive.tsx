// Live readouts for the documentation. Every number here is served by a public
// endpoint; when a read fails the readout says so and names the documented
// default where one exists, so a default never passes for a live value.
import { For, Match, Show, Switch, createContext, useContext } from "solid-js";
import type { JSX } from "solid-js";

import { useEndpoint } from "../../data/useEndpoint";
import type { ResourceState } from "../../data/useEndpoint";
import { API_BASE } from "../../lib/config";
import type { DocsLiveView } from "../../lib/docs-content";
import { fmtBpsPct, num, relTime } from "../../lib/format";
import type { BenchConfigPayload } from "../../types/bench";
import type {
  PopiImpactTier,
  PopiPublicLeaderboardResponse,
  PopiPublicTracksResponse,
  PopiTrack,
} from "../../types/popi";
import type { SubmissionTermsPayload } from "../../types/submission-terms";
import { PageLink } from "../DocsLink";
import { DocsText } from "./DocsText";

interface DocsLiveData {
  board: ResourceState<PopiPublicLeaderboardResponse>;
  tracks: ResourceState<PopiPublicTracksResponse>;
  bench: ResourceState<BenchConfigPayload>;
  terms: ResourceState<SubmissionTermsPayload>;
}

const LiveContext = createContext<DocsLiveData>();

/** One read per endpoint for the whole page, shared by every readout. */
export function DocsLiveProvider(props: { children: JSX.Element }): JSX.Element {
  const data: DocsLiveData = {
    board: useEndpoint<PopiPublicLeaderboardResponse>("/public/popi/leaderboard?limit=1"),
    tracks: useEndpoint<PopiPublicTracksResponse>("/public/popi/tracks"),
    bench: useEndpoint<BenchConfigPayload>("/public/bench/config"),
    terms: useEndpoint<SubmissionTermsPayload>("/public/submission-terms"),
  };
  return <LiveContext.Provider value={data}>{props.children}</LiveContext.Provider>;
}

function useLive(): DocsLiveData {
  const data = useContext(LiveContext);
  if (!data) throw new Error("Docs live readouts need a DocsLiveProvider");
  return data;
}

/** The payload, or undefined while loading or after a failed read. */
function read<T>(resource: ResourceState<T>): T | undefined {
  return resource.error() ? undefined : resource.data();
}

function Status(props: { resource: ResourceState<unknown>; endpoint: string }): JSX.Element {
  return (
    <p class="docs-live-status" role="status">
      <Show when={props.resource.error()} fallback="Loading live values…">
        Live values are unavailable right now. Try{" "}
        <a href={API_BASE + props.endpoint} target="_blank" rel="noopener noreferrer">
          the endpoint
        </a>{" "}
        directly.
      </Show>
    </p>
  );
}

function Source(props: { endpoint: string; asOf?: string }): JSX.Element {
  return (
    <p class="docs-live-source">
      <span class="docs-live-dot" aria-hidden="true" />
      Live from{" "}
      <a href={API_BASE + props.endpoint} target="_blank" rel="noopener noreferrer">
        {props.endpoint.replace("/public", "")}
      </a>
      <Show when={props.asOf}>{(asOf) => <> · {relTime(asOf())}</>}</Show>
    </p>
  );
}

function Fact(props: { label: string; children: JSX.Element }): JSX.Element {
  return (
    <div>
      <dt>{props.label}</dt>
      <dd>{props.children}</dd>
    </div>
  );
}

// ── PoPI policy ──────────────────────────────────────────────────────────────

const BUCKETS = [
  { key: "agent_popi", label: "Agent PoPI", defaultBps: 6400, unit: "credits" },
  { key: "generator_pobi", label: "Generator PoBI", defaultBps: 1600, unit: "credits" },
  { key: "security_popi", label: "Security PoPI", defaultBps: 800, unit: "credits" },
  { key: "gate_slice", label: "Gate slice", defaultBps: 1200, unit: "owners" },
] as const;

function PopiStatus(): JSX.Element {
  const { board } = useLive();
  return (
    <div class="docs-live">
      <Show
        when={read(board)}
        fallback={<Status resource={board} endpoint="/public/popi/leaderboard" />}
      >
        {(data) => (
          <>
            <dl class="docs-facts">
              <Fact label="Mode">
                <span data-testid="docs-popi-mode">{data().mode}</span>
              </Fact>
              <Fact label="PoPI share burned">{fmtBpsPct(data().effective_burn_bps)}</Fact>
              <Fact label="Active receipts">{data().total_active_receipts}</Fact>
              <Fact label="Shipped capabilities">
                <PageLink page="popi">{data().total_capabilities}</PageLink>
              </Fact>
            </dl>
            <Source endpoint="/public/popi/leaderboard" asOf={data().as_of} />
          </>
        )}
      </Show>
    </div>
  );
}

function Buckets(): JSX.Element {
  const { board } = useLive();
  const data = () => read(board);
  return (
    <div class="docs-live">
      <div class="docs-table-scroll">
        <table class="docs-table" data-testid="docs-buckets">
          <caption class="visually-hidden">PoPI buckets</caption>
          <thead>
            <tr>
              <th scope="col">Bucket</th>
              <th scope="col" class="num">
                {data() ? "Share" : "Default share"}
              </th>
              <th scope="col">Filled now</th>
              <th scope="col" class="num">
                Paid
              </th>
              <th scope="col" class="num">
                Burned
              </th>
            </tr>
          </thead>
          <tbody>
            <For each={BUCKETS}>
              {(bucket) => {
                const util = () => data()?.bucket_utilization[bucket.key];
                return (
                  <tr data-bucket={bucket.key}>
                    <th scope="row">{bucket.label}</th>
                    <td class="num">
                      {fmtBpsPct(data()?.bucket_shares_bps[bucket.key] ?? bucket.defaultBps)}
                    </td>
                    <td>
                      <Show when={util()} fallback="–">
                        {(u) =>
                          `${Number(u().active_load.toFixed(1))} of ${num(u().target)} ${bucket.unit}`
                        }
                      </Show>
                    </td>
                    <td class="num">{util() ? fmtBpsPct(util()!.paid_bps) : "–"}</td>
                    <td class="num">{util() ? fmtBpsPct(util()!.burned_bps) : "–"}</td>
                  </tr>
                );
              }}
            </For>
          </tbody>
        </table>
      </div>
      <Show
        when={data()}
        fallback={<Status resource={board} endpoint="/public/popi/leaderboard" />}
      >
        {(d) => <Source endpoint="/public/popi/leaderboard" asOf={d().as_of} />}
      </Show>
    </div>
  );
}

function Gate(): JSX.Element {
  const { tracks } = useLive();
  // A Platform build that predates these fields answers without them; that is
  // the same to a reader as a failed read.
  const value = (live: number | undefined, fallback: string, format: (v: number) => string) =>
    live === undefined ? (
      <>
        {fallback} <small>default</small>
      </>
    ) : (
      format(live)
    );
  const data = () => read(tracks);
  const isLive = () => data()?.agent_gate_quality_floor !== undefined;
  return (
    <div class="docs-live">
      <dl class="docs-facts">
        <Fact label="Agent quality floor">
          <span data-testid="docs-agent-floor">
            {value(data()?.agent_gate_quality_floor, "0.70", (v) => v.toFixed(2))}
          </span>
        </Fact>
        <Fact label="Generator discrimination floor">
          <span data-testid="docs-generator-floor">
            {value(data()?.generator_gate_discrimination_floor, "0.15", (v) => v.toFixed(2))}
          </span>
        </Fact>
        <Fact label="Gate window">
          {value(data()?.gate_window_days, "14 days", (v) => `${v} days`)}
        </Fact>
      </dl>
      <Show
        when={isLive()}
        fallback={
          <Show
            when={data()}
            fallback={<Status resource={tracks} endpoint="/public/popi/tracks" />}
          >
            <p class="docs-live-status" role="status">
              Live values are unavailable right now.
            </p>
          </Show>
        }
      >
        <Source endpoint="/public/popi/tracks" asOf={data()?.as_of} />
      </Show>
    </div>
  );
}

const TAPER_DAYS = [0, 30, 90, 180, 365] as const;

function taperAt(days: number, data: PopiPublicLeaderboardResponse): number {
  return data.taper_curve === "exponential"
    ? 0.5 ** (days / data.taper_half_life_days)
    : 1 / (1 + days / data.taper_tau_days) ** data.taper_power_p;
}

function Taper(): JSX.Element {
  const { board } = useLive();
  return (
    <div class="docs-live">
      <Show
        when={read(board)}
        fallback={<Status resource={board} endpoint="/public/popi/leaderboard" />}
      >
        {(data) => (
          <>
            <p data-testid="docs-taper">
              {data().taper_curve === "exponential" ? "Exponential" : "Power-law"} curve. Credit
              kept at age t:{" "}
              <code>
                {data().taper_curve === "exponential"
                  ? `0.5 ^ (t / ${num(data().taper_half_life_days)} days)`
                  : `1 / (1 + t / ${num(data().taper_tau_days)} days) ^ ${num(data().taper_power_p)}`}
              </code>
            </p>
            <div class="docs-table-scroll">
              <table class="docs-table">
                <caption class="visually-hidden">Share of credit kept by receipt age</caption>
                <thead>
                  <tr>
                    <th scope="col">Age</th>
                    <For each={TAPER_DAYS}>
                      {(days) => (
                        <th scope="col" class="num">
                          {days === 0 ? "New" : `${days} days`}
                        </th>
                      )}
                    </For>
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <th scope="row">Credit kept</th>
                    <For each={TAPER_DAYS}>
                      {(days) => <td class="num">{Math.round(taperAt(days, data()) * 100)}%</td>}
                    </For>
                  </tr>
                </tbody>
              </table>
            </div>
            <Source endpoint="/public/popi/leaderboard" />
          </>
        )}
      </Show>
    </div>
  );
}

const DEFAULT_CREDITS: Record<PopiImpactTier, number> = { T1: 1, T2: 3, T3: 8 };

/** Credits for a tier, marked when the live value could not be read. */
function Credits(props: { tier: PopiImpactTier }): JSX.Element {
  const { board } = useLive();
  const value = () => read(board)?.tier_credits[props.tier];
  return (
    <>
      {num(value() ?? DEFAULT_CREDITS[props.tier])}
      <Show when={value() === undefined}>
        {" "}
        <small>default</small>
      </Show>
    </>
  );
}

function TierTable(props: {
  caption: string;
  head: string;
  rows: ReadonlyArray<{ label: string; tier: PopiImpactTier; text: string }>;
}): JSX.Element {
  return (
    <div class="docs-live">
      <div class="docs-table-scroll">
        <table class="docs-table">
          <caption class="visually-hidden">{props.caption}</caption>
          <thead>
            <tr>
              <th scope="col">{props.head}</th>
              <th scope="col" class="num">
                Credits
              </th>
              <th scope="col">What it is</th>
            </tr>
          </thead>
          <tbody>
            <For each={props.rows}>
              {(row) => (
                <tr>
                  <th scope="row">{row.label}</th>
                  <td class="num">
                    <Credits tier={row.tier} />
                  </td>
                  <td>
                    <DocsText text={row.text} />
                  </td>
                </tr>
              )}
            </For>
          </tbody>
        </table>
      </div>
    </div>
  );
}

const TIER_ROWS = [
  { label: "T1", tier: "T1", text: "A targeted improvement." },
  { label: "T2", tier: "T2", text: "A substantial improvement with several parts." },
  { label: "T3", tier: "T3", text: "A breakthrough in architecture." },
] as const;

const SEMVER_ROWS = [
  {
    label: "PATCH (T1)",
    tier: "T1",
    text: "Fixes to cases, verifiers, or realism in the current benchmark. No leaderboard reset. Example: `20.0.1`.",
  },
  {
    label: "MINOR (T2)",
    tier: "T2",
    text: "A reusable new family of cases in the current benchmark. Example: `20.1.0`.",
  },
  {
    label: "MAJOR (T3)",
    tier: "T3",
    text: "A structural change that starts a new benchmark version. Example: `21.0.0`.",
  },
] as const;

function Impact(): JSX.Element {
  const { tracks } = useLive();
  return (
    <div class="docs-live">
      <Show
        when={read(tracks)?.impact_thresholds}
        fallback={<Status resource={tracks} endpoint="/public/popi/tracks" />}
      >
        {(t) => (
          <>
            <dl class="docs-facts" data-testid="docs-impact">
              <Fact label="Smallest gain">{num(t().min_gain * 100)} points</Fact>
              <Fact label="Questions, on and off">
                {t().min_sample_size.toLocaleString("en-US")} or more
              </Fact>
              <Fact label="Confidence level">{num(t().min_confidence_level * 100)}% or higher</Fact>
              <Fact label="Largest drop still called neutral">
                {num(t().max_neutral_drop * 100)}{" "}
                {t().max_neutral_drop === 0.01 ? "point" : "points"}
              </Fact>
              <Fact label="Blind preference for a neutral result">
                {num(t().min_blind_preference * 100)}% of {t().min_blind_comparisons} or more
              </Fact>
            </dl>
            <Source endpoint="/public/popi/tracks" />
          </>
        )}
      </Show>
    </div>
  );
}

// ── Security ─────────────────────────────────────────────────────────────────

const DEFAULT_TARGET_REPO = "ditto-assistant/mac-runner";

function SecurityPolicy(): JSX.Element {
  const { board } = useLive();
  const policy = () => read(board)?.security_track_policy;
  const liveRepos = () => {
    const live = policy();
    if (live?.target_repos?.length) return live.target_repos;
    return live?.target_repo ? [live.target_repo] : [];
  };
  const repos = () => (liveRepos().length ? liveRepos() : [DEFAULT_TARGET_REPO]);
  return (
    <div class="docs-live">
      <p>Repositories in scope:</p>
      <ul data-testid="docs-security-repos">
        <For each={repos()}>
          {(repo) => (
            <li>
              <code>{repo}</code> ·{" "}
              <a
                href={`https://github.com/${repo}/security/advisories/new`}
                target="_blank"
                rel="noopener noreferrer"
              >
                private report form
              </a>
              <Show when={!liveRepos().length}>
                {" "}
                <small>default</small>
              </Show>
            </li>
          )}
        </For>
      </ul>
      <Show
        when={policy()}
        fallback={
          <Show
            when={read(board)}
            fallback={<Status resource={board} endpoint="/public/popi/security-policy" />}
          >
            <p class="docs-live-status" role="status">
              The live tier rubric is unavailable right now.
            </p>
          </Show>
        }
      >
        {(live) => (
          <>
            <div class="docs-table-scroll">
              <table class="docs-table">
                <caption class="visually-hidden">Security severity tiers</caption>
                <thead>
                  <tr>
                    <th scope="col">Tier</th>
                    <th scope="col">Severity</th>
                    <th scope="col" class="num">
                      Credits
                    </th>
                    <th scope="col">What qualifies</th>
                  </tr>
                </thead>
                <tbody>
                  <For each={live().tier_rubric}>
                    {(row) => (
                      <tr>
                        <th scope="row">{row.tier}</th>
                        <td>{row.severity}</td>
                        <td class="num">{num(row.credits)}</td>
                        <td>{row.summary}</td>
                      </tr>
                    )}
                  </For>
                </tbody>
              </table>
            </div>
            <Source endpoint="/public/popi/security-policy" />
          </>
        )}
      </Show>
    </div>
  );
}

// ── Track instructions ───────────────────────────────────────────────────────

function TrackInstructions(props: { track: PopiTrack }): JSX.Element {
  const { tracks } = useLive();
  const manifest = () => read(tracks)?.tracks_by_id?.[props.track];
  return (
    <div class="docs-live">
      <Show
        when={manifest()}
        fallback={<Status resource={tracks} endpoint="/public/popi/tracks" />}
      >
        {(m) => (
          <>
            <Show when={m().focus_areas.length > 0}>
              <p class="docs-live-title">What maintainers want most right now</p>
              <ul data-testid={"docs-focus-" + props.track}>
                <For each={m().focus_areas}>{(area) => <li>{area}</li>}</For>
              </ul>
            </Show>
            <details>
              <summary>Official steps for this track</summary>
              <ol>
                <For each={m().how_to_submit}>{(step) => <li>{step}</li>}</For>
              </ol>
            </details>
            <p>
              For a coding agent, use the{" "}
              <a href={m().skill_url} target="_blank" rel="noopener noreferrer">
                live SKILL.md for this track
              </a>
              .
            </p>
            <Source endpoint="/public/popi/tracks" />
          </>
        )}
      </Show>
    </div>
  );
}

// ── Uploads and benchmark ────────────────────────────────────────────────────

const COMPETITION_LABELS: Record<string, string> = {
  memory: "Agent",
  generator: "Generator",
  model_context: "Context model",
  model_training: "Model training",
};

const competitionLabel = (id: string): string => COMPETITION_LABELS[id] ?? id.replace(/_/g, " ");

const RAO_PER_TAO = 1e9;

function cooldownText(seconds: number): string {
  if (seconds <= 0) return "None";
  const [value, unit] =
    seconds >= 86400 && seconds % 86400 === 0
      ? [seconds / 86400, "day"]
      : seconds >= 3600 && seconds % 3600 === 0
        ? [seconds / 3600, "hour"]
        : [Math.ceil(seconds / 60), "minute"];
  return `${value} ${unit}${value === 1 ? "" : "s"}`;
}

function Uploads(): JSX.Element {
  const { terms } = useLive();
  return (
    <div class="docs-live">
      <Show
        when={read(terms)}
        fallback={<Status resource={terms} endpoint="/public/submission-terms" />}
      >
        {(data) => (
          <>
            <div class="docs-table-scroll">
              <table class="docs-table" data-testid="docs-uploads">
                <caption class="visually-hidden">Upload fees and cooldowns</caption>
                <thead>
                  <tr>
                    <th scope="col">Competition</th>
                    <th scope="col">Uploads</th>
                    <th scope="col">Fee</th>
                    <th scope="col">Cooldown</th>
                  </tr>
                </thead>
                <tbody>
                  <For each={data().competitions}>
                    {(row) => (
                      <tr data-competition={row.competition}>
                        <th scope="row">{competitionLabel(row.competition)}</th>
                        <td>{row.accepting ? "Open" : "Closed"}</td>
                        <td class="docs-nowrap">
                          {row.fee.required
                            ? `${row.fee.amount_rao / RAO_PER_TAO} ${row.fee.asset}`
                            : "None"}
                        </td>
                        <td class="docs-nowrap">
                          {cooldownText(row.cooldown.seconds)}
                          <small class="docs-cell-note">
                            {row.cooldown.scope === "owner_coldkey" ? "per coldkey" : "per hotkey"}
                          </small>
                        </td>
                      </tr>
                    )}
                  </For>
                </tbody>
              </table>
            </div>
            <For each={data().competitions.filter((row) => !row.accepting && row.closed_reason)}>
              {(row) => (
                <p class="docs-live-status">
                  <strong>{competitionLabel(row.competition)} uploads are closed:</strong>{" "}
                  {row.closed_reason}
                </p>
              )}
            </For>
            <Source endpoint="/public/submission-terms" />
          </>
        )}
      </Show>
    </div>
  );
}

function Bench(): JSX.Element {
  const { bench } = useLive();
  const seedRule = (data: BenchConfigPayload) => {
    const rule = data.dataset?.["seed_derivation"];
    return typeof rule === "string" ? rule : null;
  };
  return (
    <div class="docs-live">
      <Show
        when={read(bench)}
        fallback={<Status resource={bench} endpoint="/public/bench/config" />}
      >
        {(data) => (
          <>
            <dl class="docs-facts" data-testid="docs-bench">
              <Fact label="Benchmark">
                <PageLink page="benchmark">
                  {data().bench_version ? "DittoBench v" + data().bench_version : "Not reported"}
                </PageLink>
              </Fact>
              <Fact label="Answering model">
                <code>{data().harness?.canonical_id ?? "Not reported"}</code>
              </Fact>
              <Show when={data().harness?.reasoning_effort}>
                {(effort) => <Fact label="Reasoning effort">{effort()}</Fact>}
              </Show>
            </dl>
            <Show when={seedRule(data())}>
              {(rule) => (
                <p>
                  <strong>Seed:</strong> {rule()}.
                </p>
              )}
            </Show>
            <Source endpoint="/public/bench/config" asOf={data().generated_at} />
          </>
        )}
      </Show>
    </div>
  );
}

export function DocsLive(props: { view: DocsLiveView }): JSX.Element {
  return (
    <Switch>
      <Match when={props.view === "popi-status"}>
        <PopiStatus />
      </Match>
      <Match when={props.view === "buckets"}>
        <Buckets />
      </Match>
      <Match when={props.view === "gate"}>
        <Gate />
      </Match>
      <Match when={props.view === "taper"}>
        <Taper />
      </Match>
      <Match when={props.view === "tiers"}>
        <TierTable caption="Impact tiers and credits" head="Tier" rows={TIER_ROWS} />
      </Match>
      <Match when={props.view === "semver"}>
        <TierTable caption="Generator release tiers" head="Release" rows={SEMVER_ROWS} />
      </Match>
      <Match when={props.view === "impact"}>
        <Impact />
      </Match>
      <Match when={props.view === "uploads"}>
        <Uploads />
      </Match>
      <Match when={props.view === "bench"}>
        <Bench />
      </Match>
      <Match when={props.view === "security-policy"}>
        <SecurityPolicy />
      </Match>
      <Match when={props.view === "track-agent"}>
        <TrackInstructions track="agent" />
      </Match>
      <Match when={props.view === "track-generator"}>
        <TrackInstructions track="generator" />
      </Match>
      <Match when={props.view === "track-security"}>
        <TrackInstructions track="mac_runner_security" />
      </Match>
    </Switch>
  );
}
