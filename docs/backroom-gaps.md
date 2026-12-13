# Backroom MCP gaps for an automated subnet watcher

Audit date: 2026-12-10. Scope: the SN118 Backroom MCP
(`https://backroom.dittobench.ai/mcp`, `apps/backroom`) measured against one
workflow. An automated watcher, run as a Ditto workflow or a Ditto Code job:

1. watches the subnet;
2. replies to miners;
3. files GitHub issues;
4. dispatches coding jobs;
5. asks miners to review pull requests. It never merges them itself.

Each gap below is marked **added** (shipped with this change), **open** (safe,
not built yet), **out of boundary** (belongs to another system by design), or
**decision** (needs an owner's call before anyone builds it).

## What this change adds

| Tool | Scope | Effect |
|---|---|---|
| `get_miner_status_brief` | `backroom:read` | Reads a hotkey's public miner profile and its newest agents' public summaries. Every field is what the miner already sees on dittobench.ai, so the watcher can quote it. |
| `prepare_miner_reply` | `backroom:read` | Checks a draft before it is posted. Credentials, presigned URLs, another miner's SS58 address and overlong Discord messages block it. Emails, likely seeds, private-review wording and promises of money, rulings or merges raise warnings. Returns the miner's public status for grounding. Sends nothing. |
| `prepare_github_issue` | `backroom:read` | Builds the issue body with a hidden `backroom-watcher:<fingerprint>` marker derived from `dedupeKey`. Returns a dedupe check against the watcher log and GitHub, and the `gh issue create` argv. Scans for leaks as for a public repository. Files nothing. |
| `prepare_pr_review_request` | `backroom:read` | Looks up each reviewer by hotkey or numeric GitHub id through their verified signed GitHub link. Drops the PR author, unlinked or revoked reviewers, and duplicates. Returns the comment that mentions the rest, plus `gh` argv. `merge_policy` is fixed: the requester never merges, approves or enables auto-merge. Posts nothing. |
| `record_watcher_event` | `backroom:read` (append-only telemetry) | Appends one self-reported event to Platform's `watcher_events` log. Kinds: observation, decision, miner_reply, issue_filed, job_dispatched, review_requested, skipped, error. `eventId` makes a replay idempotent. The signed-in operator is recorded as actor and the MCP client as `client_name`. It changes no subnet state. |
| `list_watcher_events` | `backroom:read` | Pages the log newest first. Filters by run, kind, agent, hotkey, `dedupeKey`, repo, PR, issue, job id or `since`. `counts_by_kind` ignores the kind filter, so one call summarizes a whole run. |
| `get_backroom_access.session_expires_at` | `backroom:read` | The operator-session deadline. An unattended connection stops working at this time (see Ditto Code access below). |

Platform side: migration `6209002d979c` adds the append-only `watcher_events`
table. UPDATE and DELETE are rejected by trigger, and each row carries a
payload digest for replay checks. Two admin routes serve it:
`POST /api/v1/admin/watcher-events` and `GET /api/v1/admin/watcher-events`.

`record_watcher_event` is the one deliberate exception to "mutations require
`backroom:write`" (`TELEMETRY_APPEND_TOOL_NAMES` in `mcp-contract.server.ts`).
It only appends telemetry, so a least-privilege watcher can keep its audit
trail without holding a grant that can move TAO. If you would rather require
`backroom:write`, move the name into `WRITE_TOOL_NAMES`. The watcher's grant
then has to be write-level.

## 1. Watching the subnet

Point-in-time reads are already extensive: the leaderboard, the review and
quarantine queues, stuck submissions, screening failures, validator
fleet/capacity, inference metrics, screener capacity, provider outages, the
dueling season and the emission settings.

| # | Gap | Status |
|---|---|---|
| W1 | **No change feed.** Every read is a snapshot, so a watcher has to diff passes itself. Only `list_screening_review_events` is append-only, and only for review decisions. A `since`-cursor activity feed would cover uploads, holds opened or resolved, scores accepted, rulings, and settings revisions. | open (needs a Platform event model) |
| W2 | **No one-call digest.** A full health pass takes about eight reads: queue age, active quarantines, stuck submissions, validator health, inference failures, screener capacity, outages and the board top. | open (could compose existing service calls) |
| W3 | **No operator-activity read.** Platform publishes `GET /api/v1/public/admin-activity`, a redacted projection of who changed which setting, but no MCP tool reads it. A watcher cannot tell an operator change from an incident. | open (read-only and public; small) |
| W4 | **Pull only.** MCP has no subscription or webhook, so the watcher polls on a schedule (Ditto workflow cron). | out of boundary |
| W5 | **The watcher's own state.** Between passes it needs to know what it already handled. | added: `dedupeKey` plus `list_watcher_events` |

## 2. Replying to miners

| # | Gap | Status |
|---|---|---|
| M1 | Miner-safe status that cannot leak private evidence. | added: `get_miner_status_brief` reads public projections only |
| M2 | A leak and over-promise check before a reply goes out. | added: `prepare_miner_reply`. It is pattern-based: a guard rail, not a proof |
| M3 | **No inbound channel.** Backroom cannot read Discord channels, DMs or GitHub mentions. The watcher needs a Discord connector of its own. | out of boundary |
| M4 | **No send.** Backroom holds no Discord or email credential, by design. Posting is the channel tool's job, and `record_watcher_event kind=miner_reply` records that it happened. | out of boundary (deliberate) |
| M5 | **No verified Discord ↔ hotkey identity.** The public profile's `discord_handle` is self-declared. A watcher cannot prove that the person asking owns the hotkey they cite, so it should answer only with public status. A signed Discord link like the GitHub link would close this. | decision |
| M6 | **Appeals.** Miners file disputes with the signed CLI. The watcher cannot open one for them; it should point them to the CLI. `list_screening_disputes` covers the read side. | no gap |

## 3. Filing GitHub issues

| # | Gap | Status |
|---|---|---|
| G1 | Deduplicated, leak-scanned issue bodies and a filing command. | added: `prepare_github_issue` |
| G2 | **Backroom cannot file, search or label issues itself.** It holds no GitHub credential, and a public operator console should not hold a repo-write token. Filing and the GitHub half of the dedupe check run with the job's own `gh` and GitHub App access. | out of boundary (deliberate) |
| G3 | **Jira.** SN-* tickets live in Jira. Backroom does not file them; the endpoint's Jira connection does. | out of boundary |
| G4 | **Label vocabulary.** Backroom cannot list the repository's labels, so a non-existent label fails at `gh issue create`. | open (low value) |

## 4. Dispatching coding jobs

| # | Gap | Status |
|---|---|---|
| J1 | **Backroom cannot dispatch a Ditto Code job.** That would cross into the private product API, which `subnet-surface.test.ts` forbids. Dispatch goes through Ditto's own tools. | out of boundary (deliberate) |
| J2 | Recording what was dispatched and why. | added: `record_watcher_event kind=job_dispatched` with `jobId` |
| J3 | **No job read-back.** Backroom cannot see whether a job finished or opened a PR. The watcher polls Ditto's task status and records an outcome event (`decision`, `error`, `review_requested`). | out of boundary |

## 5. Requesting PR review from miners

| # | Gap | Status |
|---|---|---|
| R1 | Picking reviewers from verified identities and leaving out the author. | added: `prepare_pr_review_request` |
| R2 | **No formal review request.** GitHub only accepts requested reviewers who are repository collaborators. Miners are mentioned in a comment instead, and must never be added as collaborators to get around this. | out of boundary |
| R3 | **"Never self-merge" is policy text, not enforcement.** Enforcement belongs in GitHub: branch protection on `main` requiring maintainer (CODEOWNERS) approval, and no bypass for the Ditto Code GitHub App. Backroom cannot read branch protection to check this. | decision: confirm branch protection |
| R4 | **No reviewer recommender.** Nothing suggests which miners a change affects, such as agents built on the touched starter-kit area. | open |
| R5 | **No review incentive.** Build bounties exist (`get_bounty_board`) but have no review-claim flow. | decision |

## 6. Observability

| # | Gap | Status |
|---|---|---|
| O1 | An append-only log of watcher decisions and dispatched jobs. | added: `watcher_events` plus the two tools |
| O2 | **Events are self-reported.** A row proves only that the watcher said so. Check the external action (issue, comment, job) at its source. | by design (`self_reported: true`) |
| O3 | **No console page.** The log is readable only through MCP. | open |
| O4 | **No dead-man's switch.** Nothing alerts when the watcher stops recording events. | open |
| O5 | **No retention policy** for `watcher_events`. Volume is low, but the table grows without bound. | open |

## Ditto Code access from the sandbox

This was traced in the backend at `origin/main` `aa49011ea` on 2026-12-10.

- **How tools reach a job.** A Ditto Code job does not get MCP servers in its
  sandbox config beyond Ditto's own `/mcp` memory tools. Tools come from the
  Router through the space's system "Ditto Code" endpoint, in Code Mode
  (`search_tools` / `run_code`). That endpoint has no company id, so the
  Router opens only the **job owner's personal MCP connections**. The org
  `subnet` endpoint in `.ditto/endpoints/subnet.toml`, with its
  `sn118_backroom` connection, is not used. Neither is
  `.ditto/config.toml` `default_endpoint`: no backend code reads it.
- **Working setup today.** The job owner connects
  `https://backroom.dittobench.ai/mcp` as a personal MCP connection named
  `sn118_backroom`. On consent they pick **read** for a watcher: every tool in
  this change works at read level. They pick artifact only if the watcher must
  read miner source, and never write. Jobs must run on the pi harness. Under
  claude-code the job has no MCP at all, and codex/cursor get only the `ditto`
  server.
- **Session deadline.** Backroom access tokens never outlive the 7-day
  operator session. After that the Router's refresh gets `invalid_grant`, the
  connection is marked `oauth_not_connected`, and its tools **silently drop
  out** of later jobs. The watcher should call `get_backroom_access` at the
  start of each pass. If the tool is missing or `session_expires_at` is under
  24 hours away, it should record an `error` event or alert, and an operator
  re-authorizes. **Decision:** a dedicated, narrowly scoped watcher grant (like
  the treasury observer scope) would remove the weekly re-authorization. It
  would also be a new standing credential.
- **Approval holds.** The Ditto Code endpoint runs approval mode `park` and
  holds tools that declare `destructiveHint`. Every helper here is
  `readOnlyHint: true`. `record_watcher_event` is `readOnlyHint: false,
  destructiveHint: false`, so its annotations should not park it. Ditto's
  separate tool review classifier was not inspected, so confirm on the first
  live run.
- **Network.** Job egress is open, and Backroom has no WAF or IP allowlist on
  `/mcp`. Tool calls run on Ditto's servers through the Router anyway, so no
  sandbox network change is needed.
- **Backend change to make this durable (not in this repository).** Let
  `codetasks.endpointFor`/`mintKey` accept a requested endpoint, with access
  checks, and read `[repository].default_endpoint`. Then a job in this repo
  uses the org `subnet` endpoint and its managed `sn118_backroom` connection
  instead of each owner's personal one.

## Suggested watcher loop

1. `get_backroom_access`: confirm the tools are present and check
   `session_expires_at`.
2. Read the subnet: queues, stuck submissions, fleet, failures.
3. Before acting on anything, `list_watcher_events dedupeKey=…` to see
   whether an earlier pass already handled it.
4. For each action, prepare it (`prepare_github_issue`, `prepare_miner_reply`,
   `prepare_pr_review_request`). Act only when `ready` is true, through the
   job's own GitHub, Discord or Ditto tools.
5. `record_watcher_event` for every decision and every external action, with
   the same `dedupeKey`, the `runId`, and the external id or URL.
6. Never merge, approve or enable auto-merge on a pull request.
