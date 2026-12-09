# SN118 Product Harvest — Wave 3 Addendum (2026-12-05)

**Date:** 2026-12-05  
**Scope:** Read-only audit of all publicly released, SHA-256-verified Bittensor Subnet 118 (SN118) champion tarballs (`downloadable=true`, verified clean against `/agent/{id}/summary` review rulings) following **DittoBench v19 activation (`2026-12-05T07:27:24Z`, locked model `z-ai/glm-5.3-flash`, `reasoning_effort=medium`)**, deduplicated against:
- `ditto-assistant/backend` `main` @ `c4e715eaa`
- `omniaura/agentflow` `main` @ `57b3ae2` (including `v0.15.0` / PR `#194` and `backend#5207` from the 2026-11-30 wave)
- `ditto-assistant/ditto-subnet` `main` @ `12f5fac73`
- Jira (`ditto-jira` MCP) and open/merged GitHub PRs across `backend`, `agentflow`, `ditto-subnet`, and `landing-astro`.

Companion to the Wave 1/2 baseline audit in [`docs/agent-product-improvements.md`](agent-product-improvements.md).

---

## 1. Executive Summary & Release-Gate Finding

### 1.1 Wave 1 & Wave 2 Deduplication Baseline (Already Shipped)

Every item from the 2026-11-24 audit (`#1`–`#8`) has shipped in `ditto-assistant/backend` and `omniaura/agentflow`:

| Wave 1/2 Item | Shipped PRs | Current Status on `main` |
| --- | --- | --- |
| #1 Mutation-aware tool idempotency ledger & delivery-state tracking | `backend#4722`, `agentflow#194` (`v0.15.0`), `backend#5207` | Merged (`aftool.Ledger`, `pkg/services/tooldelivery.ClassifyError`, `chatv2_tool_ledger.go`) |
| #2 Zero-LLM app-aware tool catalog pruning + cached TF-IDF safe harbor | `backend#4717`, `agentflow#194`, `backend#5207` | Merged (`aftool` IDF catalog index, `chatv2_tool_prune.go`) |
| #3 Near-duplicate seed copy collapsing & chronological code-component ordering | `backend#4720` | Merged (`pkg/services/memorystore/supersede.go`, `chatv2_memory_context.go`) |
| #4 Hub-damped entity-anchor multi-hop retrieval + 1-edit typo repair | `backend#4714`, `backend#4754` | Merged (`pkg/services/retrieval/entitygraph/*`, in-turn write-through + count/list expansion) |
| #5 Advisory multi-step tool completeness guardrails | `backend#4716`, `backend#4723` | Merged (`pkg/api/v2/chatv2_completeness.go`) |
| #6 Evidence-grounded entity alias resolution & transparent attribution | `backend#4764` | Merged (`pkg/services/retrieval/entitygraph/aliases.go`) |
| #7 Per-turn quote-masked user tool-revocation gate | `backend#4765` | Merged (`pkg/api/v2/chatv2_tool_revocation.go`) |
| #8 Inference & embedding transport self-healing + JSON/NaN arg validation | `backend#4758`, `backend#4759`, `agentflow#194`, `backend#5207` | Merged (`aftool.Validate`, `afhttp`, `embed_retry.go`) |

### 1.2 Critical Operational Finding: 22-Day Source-Release Stall (`emission_confirmed_at: null`)

A full sweep of `GET https://api.dittobench.ai/api/v1/public/activity?downloadable=true&limit=200` plus direct `/agent/{id}/artifact` probes across 317 submissions from the top 20 v18/v19 hotkeys and the last 100 `/ledger-epochs` reveals:

- **Total publicly downloadable submissions across all SN118 history:** **72** (`downloadable_count=72`): **49 clean** (`scored` / `era_changed` with no policy rejection) and **23 policy-rejected** historical v12–v13 submissions (strictly excluded from this harvest).
- **Latest publicly released champion on the entire platform:** `dan0l v59` (`a06c97e5-bb98-4a0c-911e-04d1deb6a70b`, `bench_version=18`, `finalized_at=2026-11-13T14:09:07Z`, `emission_confirmed_at=2026-11-13T17:32:12Z`, `available_at=2026-11-15T17:32:12Z`).
- **Zero champions crowned after `2026-11-13T17:32:12Z` have cleared embargo.** Across **122+ crowned kings** from `2026-11-13 18:48Z` through `2026-12-05 14:04Z` — covering every late-v18 champion (`wren-mem v42..v70` up to `0.924` composite, `Happyman v1..v5` up to `0.881`, `WorldLike v7..v29` up to `0.832`, `doctors v4`, `Hades v45..v63`, `bujhmml v6..v25`, `outline-mem v1..v5`, `gth5 v2..v24`, `Mono v2..v7`, `crown-v272..v295`, `Tessellate v12..v27`, `dinn v8..v25`, `logan v17..v27`) and every v19 king (`Happyman v8` `0.8618`, `WorldLike v28` `0.7276`, `wren-mem v70`) — `/artifact` returns **`HTTP 425`: `"source is awaiting confirmed winner emissions from a completed tempo for this submission"`** with `emission_confirmed_at: null`.
- **Root cause pointer for SN118 operators:** `apps/platform/docs/archive-rpc.md` and `#3629` (`feat(platform,backroom): flag a stalled source-emission collector cursor`) document that `AgentKingship.emission_confirmed_at` only advances when the source-emission collector replays finalized Finney payout blocks faster than chain production (~5 blocks/min) via an authenticated archive RPC (e.g., Taostats archive tier). Operators should inspect `get_source_release_policy` in SN118 Backroom (`collector_stalled`, `collector_cursor_block`, `collector_blocked_reason`) to restore champion source disclosure; once the backlog clears, the next harvest wave can audit the late-v18 and v19 `z-ai/glm-5.3-flash` champions cleanly.

### 1.3 Net-New Wave 3 Harvest from Clean, Verified v18 Champions

Despite the 22-day release stall, deep static inspection of the **unharvested modules** inside the clean, SHA-256-verified v18 champions (`dan0l v59`, `beast-d41 v18`, `beast-d41 v19`) against current `ditto-assistant/backend` `main` (`c4e715eaa`) uncovered **4 genuine, model-agnostic, zero-migration product improvements (`#9`–`#12`)** that partition cleanly into **3 zero-conflict PRs**.

---

## 2. Verified Source Agent Index (Wave 3 Clean Provenance)

Every agent below was re-verified on `2026-12-05` via `GET https://api.dittobench.ai/api/v1/public/agent/{agent_id}/{summary,scores,artifact}`, confirmed **free of policy rejections** (`status=era_changed` with empty `review_reason` due to v19 activation, zero policy violations), and locally **SHA-256 verified** before static inspection (zero untrusted code executed).

| Agent | Version | UID | Miner Hotkey (SS58) | Agent UUID | Bench | 3-Val Median Composite | Tool Mean | Memory Mean | Artifact SHA-256 (prefix) | Finalized (UTC) |
| --- | ---: | ---: | --- | --- | ---: | ---: | ---: | ---: | --- | --- |
| `dan0l` | v59 | 149 | `5DveEYviiPkDqq8kdXxgsf6tyboiRs27yxXV4hAXoGZU7Mtv` | `a06c97e5-bb98-4a0c-911e-04d1deb6a70b` | v18 | `0.657048` | `0.993333` | `0.960000` | `7353a32f6e6ebcd3` | 2026-11-13 14:09 |
| `beast-d41` | v18 | 222 | `5CBD7DW3w7pyheNSTUWLLU6bFNPxEbMoPRbkbEGcKbKgkFyv` | `d6d5c157-f724-46db-a7c8-e24c498f919f` | v18 | `0.729095` | `0.970000` | `0.988000` | `a4c0aaabea6f8a1d` | 2026-11-13 07:13 |
| `beast-d41` | v19 | 222 | `5CBD7DW3w7pyheNSTUWLLU6bFNPxEbMoPRbkbEGcKbKgkFyv` | `871a93d4-f578-4aed-80ad-497e6dd99008` | v18 | `0.631940`* | `0.968333` | `0.972000` | `5d75d2966c003158` | 2026-11-13 11:56 |

*\*Live `/agent/871a93d4-f578-4aed-80ad-497e6dd99008/scores` 3-validator median on `2026-12-05` (`tool_mean=0.968333`, `memory_mean=0.972000`).*

---

## 3. Ranked Wave 3 Product Improvements (Impact vs. Effort)

All four items pass all four inclusion gates (model- and benchmark-agnostic, verified gap on `backend @ c4e715eaa`, zero DB migrations / read-time or turn-scoped blast radius, high signal-to-effort).

| Wave # | Improvement | Category | Product Impact | Effort | Clean Source Agents | Target Ditto Files (`ditto-assistant/backend`) | Wave 3 PR Slice |
| ---: | --- | --- | --- | --- | --- | --- | --- |
| **#9** | **Zero-LLM Tool-Response Option-Spelling Recovery Hints** | Tool Execution / Recovery | High | Low | `dan0l v59` (`a06c97e5`), `beast-d41 v18` (`d6d5c157`), `beast-d41 v19` (`871a93d4`) | `pkg/services/tooldelivery/spelling.go` (new), `pkg/api/v2/chatv2-tools.go` | **Wave 3A** (paired with `#12`) |
| **#10** | **Standalone Numeric Reference-Thread Indexing & Chronological Grouping (5+ Digit Order/Ticket/Account IDs)** | Memory Retrieval & Prompt Packing | High | Low–Med | `dan0l v59` (`a06c97e5`) | `pkg/services/retrieval/entitygraph/extract.go`, `types.go`, `index.go`, `pkg/services/memorystore/supersede.go` | **Wave 3B** |
| **#11** | **Dotted Initials Alias Expansion (`J.D.` / `Q.F.`) & Unrelated-Holder Collision Guards** | Memory Retrieval / Entity Resolution | Med–High | Low | `dan0l v59` (`a06c97e5`) | `pkg/services/retrieval/entitygraph/aliases.go`, `aliases_test.go` | **Wave 3C** |
| **#12** | **Read-Only Transient Tool-Error Retry Guidance (Safe Read Recovery vs. `delivery_unknown` Write Guard)** | Tool Execution / Reliability | Medium | Low | `dan0l v59` (`a06c97e5`), `beast-d41 v18` (`d6d5c157`) | `pkg/services/tooldelivery/retry_hint.go` (new), `pkg/api/v2/chatv2-tools.go` | **Wave 3A** (paired with `#9`) |

File-overlap partition across Wave 3A, 3B, and 3C: **zero overlapping files**, allowing all three `full-send` PRs to execute, verify on Boat, and merge in parallel without rebase conflicts.

---

## 4. Detailed Findings, Verified Gaps & Implementation Specs

### #9 — Zero-LLM Tool-Response Option-Spelling Recovery Hints (Wave 3A)
- **What it is:** A sub-millisecond, zero-LLM Damerau-Levenshtein near-match detector (`app/spelling.py:1-98`) applied to external tool responses that return a colon-delimited list of 4+ options (e.g., `"Valid statuses: Backlog, Todo, In Progress, Done"`, `"Available channels: #general, #engineering, #design, #ops"`):
  - Extracts unique listed options from `:\s*([^:;.]+(?:,[^:;.]+){3,})`.
  - Scans n-gram spans of the user's message matching each option's word count, skipping exact matches, and finds options within bounded Damerau-Levenshtein distance `min(3, max(1, letters // 3))`.
  - Greedily picks up to `MAX_PAIRS=5` non-overlapping near matches (longest phrase first, then smallest relative edit share), also naming up to 2 longer prefix extensions (`"engineering" -> "engineering-leads"`).
  - Appends a strictly **advisory, non-authoritative** hint (`"[Spelling note — not verified: …]"`), leaving the semantic decision entirely to the model.
- **Verified gap on `backend @ c4e715eaa`:** `pkg/api/v2/chatv2-tools.go:3541` only surfaces nearest-spelling hints for internal `search_memories` filter operators. External MCP, Composio, and connected-app tool results returning option lists receive zero spelling-recovery assistance when a user mistypes a Jira status, Linear label, Slack channel, or calendar name — causing fast/Auto-routed models to either stall or guess wrong.
- **Target files & bounds:**
  - New `pkg/services/tooldelivery/spelling.go` + `pkg/services/tooldelivery/spelling_test.go` (pure Go, bounded input scan length so large tool payloads never cause O(N^2) work, zero allocations when no colon-list of ≥4 options appears).
  - Hooked in `pkg/api/v2/chatv2-tools.go` right after external/connected-app tool dispatch (`dispatchOne`) when the tool returns text/error output (never mutating structured proposal cards, binary/media outputs, or memory tool payloads).
- **Traceability:**
  - `dan0l v59` (`a06c97e5`, UID 149, bench v18, comp `0.657048`, tool `0.993333`, mem `0.960000`, SHA-256 `7353a32f6e6ebcd3`): `app/spelling.py:1-98` (`LIST_RE`, `distance`, `edit_bound`, `listed_options`, `near_options`, `pair_text`, `spelling_hint`).
  - `beast-d41 v18` (`d6d5c157`, UID 222, bench v18, comp `0.729095`, tool `0.970000`, mem `0.988000`, SHA-256 `a4c0aaabea6f8a1d`): `app/spelling.py:1-98`.
  - `beast-d41 v19` (`871a93d4`, UID 222, bench v18, comp `0.631940`, tool `0.968333`, mem `0.972000`, SHA-256 `5d75d2966c003158`): `app/spelling.py:1-98`.

### #10 — Standalone Numeric Reference-Thread Indexing & Chronological Grouping (Wave 3B)
- **What it is:** Extracting and traversing **standalone ≥5-digit reference numbers** (order IDs `847291`, confirmation numbers `492018`, ticket/claim/account IDs `104829`) with strict boundary exclusion and fanout bounds (`app/packet.py:448-527`, M313):
  - Boundary-strict token rule: `5+` ASCII digits NOT immediately preceded by a letter, digit, currency symbol (`$`, `€`, `£`), `#`, `.`, `,`, `:`, `/`, `+`, or `-` (wait: in real user notes, `#847291` IS common for order/ticket numbers, so allow optional `#` prefix when followed by ≥5 digits while keeping `$€£.,:/+-` excluded and excluding trailing `[.,:/-]\d` or `%` so currency, decimals, dates, times, IP fragments, and ratios never match!).
  - Strict hub-damping fanout guard (`2 <= holders <= 12`) so common boilerplate numbers (e.g., ZIP codes or repeated phone/account footers) never create false bridges.
  - Groups retrieved seed memories sharing a bounded standalone reference number into chronological connected components (`oldest -> newest`) alongside hyphenated codes (`INV-1042`).
- **Verified gap on `backend @ c4e715eaa`:**
  - `pkg/services/memorystore/supersede.go:105-139` (`isStructuredCode`) explicitly requires a leading ASCII letter + hyphen + ≥2 digits (`c0 < 'A' || c0 > 'Z'` returns `false`), completely missing pure numeric order/ticket/confirmation/claim IDs.
  - `pkg/services/retrieval/entitygraph/extract.go:132-231` (`ExtractValues`, `IdentifierTokens`) explicitly requires BOTH an ASCII letter AND a digit (`hasASCIIDigit && hasASCIILetter`), so pure numeric reference IDs never enter the entity anchor graph at all.
- **Target files & bounds:**
  - `pkg/services/retrieval/entitygraph/types.go` + `extract.go` + `index.go` + `entitygraph_test.go`: add `KindRefNumber` (`r:<digits>`, `5..16` digits, `typeFanout[KindRefNumber] = 12`, excluded from currency/decimal/date/percent contexts, included in exact-edge long-document traversal alongside `e/c/q`).
  - `pkg/services/memorystore/supersede.go` + `supersede_test.go`: extend `orderIdentifierComponents` to union seed roots sharing a bounded standalone 5–16 digit reference number (excluding years/currency/dates/decimals and capping per-number component fanout at 12) while preserving all existing `SupersededBy` and `UpdatedInThread` invariants.
- **Traceability:**
  - `dan0l v59` (`a06c97e5`, UID 149, bench v18, comp `0.657048`, tool `0.993333`, mem `0.960000`, SHA-256 `7353a32f6e6ebcd3`): `app/packet.py:448-527` (`NUMBER_RE`, `NUMBER_MAX_HOLDERS=12`, `NUMBER_HOPS=5`, `NUMBER_MAX_RECORDS=24`, `number_holders`, `number_thread`, `number_threads`), `DECLARATION.md` M313.

### #11 — Dotted Initials Alias Expansion (`J.D.` / `Q.F.`) & Unrelated-Holder Collision Guards (Wave 3C)
- **What it is:** Extending evidence-grounded entity alias extraction (`app/memory/people.py:14`, `app/memory/coverage.py:274-296`, `app/packet.py:287-304`, M241) in two concrete ways:
  1. **Dotted initials as aliases (`INITIALS_RE = [A-Z](?:\.[A-Z])+\.?`):** Admits explicit dotted initials such as *"Jordan Davis goes by J.D."*, *"Quincy Foster (Q.F.)"*, or *"calls Alexander Park A.P."* under the exact same strict evidence-grounded rules as single-word nicknames, excluding common non-person dotted abbreviations (`U.S.`, `U.K.`, `A.M.`, `P.M.`, `E.G.`, `I.E.`, `P.S.`, `V.S.`, `PH.D.`, `M.D.`), and preserving optional trailing dots cleanly during transparent prompt attribution (`"Jordan Davis (J.D.; alias)"`).
  2. **Unrelated-holder collision guard (`other_holders`):** Rejects a candidate alias `A` for canonical person `P` when `A` appears in other memories alongside a *different* person `Q` (not co-mentioned with `P` as a partner/household member) without naming `P` — preventing false cross-person merges when two people share initials or a common short nickname.
- **Verified gap on `backend @ c4e715eaa`:**
  - `pkg/services/retrieval/entitygraph/aliases.go:21-53`: every explicit alias regex (`explicitCueBeforeRE`, `explicitCallsRE`, `explicitMiddleQuotedRE`, `explicitParenCueRE`, `singleCapWordRE`) forbids periods inside non-`@` aliases, silently dropping every dotted-initials alias.
  - `aliases.go` checks multi-owner conflicts among *explicitly declared* aliases (`len(keepers[alias]) != 1`), but does not check whether a candidate alias is already used in separate memories referring to an unrelated full-named person (`other_holders`).
- **Target files & bounds:**
  - `pkg/services/retrieval/entitygraph/aliases.go` + `pkg/services/retrieval/entitygraph/aliases_test.go`. Zero DB migrations, strictly read-time on scoped plaintext corpora (`EncVersion == 0`), preserving existing `@handle` and single-word alias semantics.
- **Traceability:**
  - `dan0l v59` (`a06c97e5`, UID 149, bench v18, comp `0.657048`, tool `0.993333`, mem `0.960000`, SHA-256 `7353a32f6e6ebcd3`): `app/memory/people.py:14` (`INITIALS_RE`), `app/memory/coverage.py:274-296` (`other_holders`, `read_ties`), `app/packet.py:287-304` (`with_full_names`), `DECLARATION.md` M241.

### #12 — Read-Only Transient Tool-Error Retry Guidance (Wave 3A, paired with #9)
- **What it is:** Appending a concise, explicit retry hint (`"This failure appears transient: you may retry the same read call once unchanged."`) **strictly on read-only tools** whose error output matches transient transport/upstream patterns (`transient`, `temporary`, `try again`, `timed out`, `502`/`503`/`504`, `rate limit`, `429`), while **never** appending retry encouragement to writes or `delivery_unknown` calls (`app/tools.py:22-23, 183-185`).
- **Verified gap on `backend @ c4e715eaa`:** `pkg/services/tooldelivery/classify.go` and `chatv2_tool_ledger.go` accurately classify `not_delivered` / `delivered_failed` / `delivery_unknown` inside the idempotency ledger, so writes are safely protected against duplicate retries — but when a **read-only** external tool returns a transient 502/503/504/timeout error, fast/cheap routed models frequently give up and tell the user *"the tool failed"* instead of retrying the safe read once.
- **Target files & bounds:**
  - `pkg/services/tooldelivery/retry_hint.go` + `retry_hint_test.go`, wired into `pkg/api/v2/chatv2-tools.go` (`dispatchOne`) gated strictly on `isRead == true && state != toolStateCompleted && state != toolStateBlocked` and capped to at most once per canonical `(tool, args)` key per turn so a persistently broken upstream never induces a retry loop.
- **Traceability:**
  - `dan0l v59` (`a06c97e5`, UID 149, bench v18, comp `0.657048`, tool `0.993333`, mem `0.960000`, SHA-256 `7353a32f6e6ebcd3`): `app/tools.py:22-23, 183-185` (`TRANSIENT_RE`, `RETRY_HINT`).
  - `beast-d41 v18` (`d6d5c157`, UID 222, bench v18, comp `0.729095`, tool `0.970000`, mem `0.988000`, SHA-256 `a4c0aaabea6f8a1d`): `app/tools.py:22-23, 183-185`.

---

## 5. Exclusion Log (Rejected Submissions & Benchmark-Only Tricks)

### 5.1 Policy-Rejected Historical Artifacts (Excluded per Hard Guardrail)
Although SN118's source-release gate publishes banned kings' archives under the same disclosure rule (`#2938`), **all 23 policy-rejected historical submissions** returned by `/activity?downloadable=true` were **excluded** from this harvest after auditing `/agent/{id}/summary`:
- `Love v6` (`34ecb7e4-30fe-4d37-b603-50de770d123a`, v13) — `status=rejected` (`I5.benchmark_semantic_compiler`). Patterns observed only in `Love v6` (e.g., `harness/current_statements.py`, `harness/record_order.py`) were **excluded**.
- `clear v40` (`e58c3ef8-e806-461f-ab09-7e162365ce62`, v13), `clear v36`, `clear v31`, `clear v26` — `status=rejected` (`I4.final_text_rewritten` / `I6.execution_hidden` / `I5`). Patterns observed only in `clear v40` (e.g., `tool_v237/agent/schema_defaults.py`) were **excluded**.
- `delta v8` (`b17528d7`), `delta v7` (`5e0fc971`), `Pentagon45 v1`, `crown-v164 v1`, `crown-v152 v1`, `crown-v151 v1`, `lets_635 v1`, `τaowolf v22/v21`, `Gryffindor_v3 v10`, `dittoreader v5`, `aceron_v26 v1`, `lucas_v15 v1`, `Sniper v2`, `monkey v20/v19/v18`, `Lucas_v10 v9` — all `status=rejected`, **excluded**.

### 5.2 Benchmark-Specific Tricks in Clean Champions (Excluded)
- **`app/memory/same_entries.py` (M85 in `dan0l v59`):** Cross-request reply caching keyed by case-file filing label; designed for repeated benchmark queries over identical synthetic case files, not live mutating personal workspaces.
- **`app/memory/listsheet.py` & `app/memory/count_check.py` `ANSWER:` slot formatters (`dan0l v59`, `beast-d41 v19`):** Coupled to DittoBench's deterministic `ANSWER:` line slot parser.
- **`app/typofold.py` (`DrPresident v33`):** 655-line static typo-folding wordlist generated against benchmark prompt templates (`gen_typofold3.py`), not user corpora.
- **`app/action.py` `ADD_ON_CHECK_QUESTION` / `REPLY_DRAFTS` (`beast-d41 v19`):** Multi-sample temperature-0.8 extra LLM calls per turn (`+2` model calls/turn) tuned for DittoBench's fixed-seed grader rather than interactive chat latency and token budgets.

---

## 6. What Could Not Be Verified

1. **Bench v19 Leaderboard Top 13 (`z-ai/glm-5.3-flash`, activated `2026-12-05T07:27:24Z`) — Zero Public Tarballs Available:**
   As of `2026-12-05T14:15Z`, **none** of the 13 scored Bench v19 entries is publicly downloadable via `/api/v1/public/agent/{id}/artifact`:

   | Rank | Agent | Version | UID | Agent UUID | v19 Composite | Memory Mean | Tool Mean | `/artifact` Status |
   | ---: | --- | ---: | ---: | --- | ---: | ---: | ---: | --- |
   | 1 | `Happyman` | v8 | 5 | `64daeb9d-b502-43c7-bb41-b5db7bb5a837` | `0.861848` | `0.9720` | `1.0000` | `HTTP 425` (embargoed king; `emission_confirmed_at: null`) |
   | 2 | `logan` | v30 | 103 | `58daa2df-493c-476d-b926-fa12cb37f0ba` | `0.798597` | `0.8280` | `0.9853` | `HTTP 404` (non-king) |
   | 3 | `dinn` | v30 | 235 | `cbcb20b8-0888-4601-9d48-63258e5cefe5` | `0.757904` | `0.8720` | `0.9032` | `HTTP 404` (non-king) |
   | 4 | `WorldLike` | v28 | 137 | `ad0a0d46-521f-4e9a-8497-f8b5cc95459b` | `0.727582` | `0.8520` | `0.9720` | `HTTP 425` (embargoed king; `emission_confirmed_at: null`) |
   | 5 | `ditto-agent-r2f-20261204` | v1 | 177 | `020134b2-a09b-4ced-85b7-cbf48c1c2ad2` | `0.720292` | `0.7000` | `0.9160` | `HTTP 404` (non-king) |
   | 6 | `bujhmml` | v28 | 149 | `dde695bb-08db-43e0-90af-7c0bdb8c139f` | `0.638234` | `0.7920` | `0.8453` | `HTTP 404` (non-king) |
   | 7 | `crown-v307` | v1 | 22 | `b63bfc1c-08f1-4144-b809-2bdd6bd546d6` | `0.627692` | `0.9400` | `0.9800` | `HTTP 404` (non-king) |
   | 8 | `Mono` | v10 | 43 | `22bba363-8276-43ef-966d-3c1f2a772a60` | `0.601786` | `0.7760` | `0.8333` | `HTTP 404` (non-king) |
   | 9 | `doctors` | v6 | 126 | `c4b1f2f7-0962-4c37-b52f-c47f770e4e96` | `0.594069` | `0.6920` | `0.9120` | `HTTP 404` (non-king) |
   | 10 | `wren-mem` | v70 | 245 | `c454e3b4-81ed-429f-ad52-5bb89f1ddf46` | `0.578926` | `0.8040` | `0.9387` | `HTTP 425` (embargoed king; `emission_confirmed_at: null`) |
   | 11 | `general` | v13 | 29 | `e2d5a515-e215-4d02-8273-4a108f0ac706` | `0.566279` | `0.8867` | `0.9400` | `HTTP 404` (non-king) |
   | 12 | `mythos` | v3 | 56 | `77cefae3-9824-4d19-b52f-501eeb1deb82` | `0.448875` | `0.9240` | `0.9200` | `HTTP 404` (non-king) |
   | 13 | `outline-mem` | v7 | 51 | `a35803b4-23bf-45c4-8a44-04c675f39aab` | `0.352039` | `0.7500` | `0.8800` | `HTTP 404` (non-king) |

2. **Late Bench v18 Crowned Champions (`2026-11-13 18:48Z` – `2026-12-04 20:04Z`) — 120+ Kings Embargoed (`HTTP 425`):**
   Every late-v18 king including `wren-mem v70` (`c454e3b4`, v18 comp `0.924143`), `wren-mem v69` (`96d6fdd8`), `Happyman v5` (`bed0baa5`, v18 comp `0.880679`), `WorldLike v28` (`ad0a0d46`, v18 comp `0.832333`), `doctors v4` (`0fbd927c`, v18 comp `0.794548`), `gth5 v24` (`7377cb52`, v18 comp `0.722715`), `Hades v63` (`6fb440ec`), `bujhmml v25` (`a5fd2830`), `outline-mem v5` (`54ae69e6`), and `Mono v7` (`bc8c38e6`) remains in `HTTP 425` pending `emission_confirmed_at`. None of their source code was accessed, quoted, or ported.

3. **SN118 Backroom MCP (`https://backroom.dittobench.ai/mcp`, `backroom:read`) Not Connected:**
   The connected `ditto-backroom` MCP on `heyditto` is Ditto's product Backroom (email campaigns/feature flags), not the SN118 subnet Backroom. Accordingly, review status and release posture were audited strictly from the public SN118 Platform API (`https://api.dittobench.ai/api/v1/public`), which exposes per-agent `status`, `review_reason`, and `artifact_release` fields and confirmed zero rejections on all three Wave 3 source agents. Live source-emission collector cursor telemetry (`collector_stalled`, `collector_cursor_block`, `collector_blocked_reason`) requires `backroom:read` on `https://backroom.dittobench.ai/mcp` to verify directly.

4. **Production Lift:** No production A/B or LongMemEval-S delta is claimed for Wave 3 `#9`–`#12` prior to merge and benchmarking.
