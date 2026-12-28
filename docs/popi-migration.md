# SN118 Proof of Product Improvement (PoPI / PoBI) — Operator Migration Runbook

This runbook walks an SN118 operator through verifying the Platform + Backroom PoPI deployment, seeding the initial **Public Shipped-Capabilities Catalog**, stepping cleanly through **`off → shadow → hybrid → enforce`** via Backroom MCP (`https://backroom.dittobench.ai/mcp`), enabling Stage-1 cost-cut toggles, running the Multi-Model Council evaluator, and executing an instant rollback to `off`.

> **Control plane:** All production PoPI reads and mutations go through Backroom MCP (`backroom:read` / `backroom:write`). Never mutate production Postgres directly.

---

## 1. Verify Platform + Backroom Deployment

### 1.1 Confirm Alembic migrations are applied

Confirm both PoPI migrations are applied on production Platform Postgres:

| Migration file | Revision | Purpose |
| --- | --- | --- |
| `apps/platform/alembic/versions/2026_12_20_add_popi_mechanism.py` | `e92a4b7d3f10` | Creates `popi_settings`, `popi_settings_audit`, `popi_capabilities`, `popi_receipts`, `popi_evaluations` (default `mode = 'off'`, all cost-cut toggles `false`). |
| `apps/platform/alembic/versions/2026_12_20_za_add_popi_dynamic_burn.py` | `f14c8d2a9b31` | Adds dynamic innovation-scaled burn capacity fields (`agent_target_active_credits`, `generator_target_active_credits`, `gate_target_active_submissions`, `min_burn_bps`). |
| `apps/platform/alembic/versions/2026_12_23_add_popi_eval_retry_and_generator_semver.py` | `e61c3f9a8b52` | Adds evaluation retry superseding metadata (`superseded_at`, `superseded_by`, `superseded_reason`) and optional `generator_semver` tracking on `popi_receipts` and `popi_capabilities`. |
| `apps/platform/alembic/versions/2026_12_23_ze_add_popi_impact_records.py` | `c3f81d7a2e96` | Adds append-only `popi_impact_records`, the impact columns on `popi_receipts`, and `popi_settings.impact_thresholds`. Existing receipts are not rewritten. |

Check the live migration head (read-only):

```bash
cd apps/platform && uv run alembic current
# Expected: f14c8d2a9b31 (head) or a descendant revision
```

### 1.2 Verify Backroom MCP `get_popi_status` is live

Call `get_popi_status` via Backroom MCP (empty object `{}`):

```json
{}
```

Verify the baseline response before making any changes:
- `settings_view.version == 0` (fresh deploy)
- `settings_view.settings.mode == "off"`
- `settings_view.settings.disable_continual_retests == false`
- `settings_view.settings.disable_dueling_seasons == false`
- `settings_view.settings.disable_top5_confirmations == false`
- `settings_view.settings.single_pass_generator_gate == false`
- `bucket_utilization` exposes `agent_popi`, `generator_pobi`, and `gate_slice`

Also confirm the public read endpoints respond `200 OK`:

```bash
curl -sf https://dittobench.ai/api/v1/public/popi/leaderboard | jq '{mode, effective_burn_bps, total_active_receipts, total_capabilities}'
curl -sf https://dittobench.ai/api/v1/public/popi/capabilities | jq '{count}'
curl -sf https://dittobench.ai/api/v1/public/popi/receipts | jq '{count}'
```

---

## 2. Seed the Initial Public Shipped-Capabilities Catalog

Before the Multi-Model Council evaluates miner submissions, seed `popi_capabilities` with capabilities **already live in HeyDitto and DittoBench** so the council can deterministically issue `ALREADY_SHIPPED_IN_PRODUCT` rejections with a public blog citation (and zero private backend internals).

> **Note:** `mint_popi_receipt` adds the feature to `popi_capabilities` in the same state as the receipt. Only a live feature is listed as shipped. The council reads every state, so a rewarded feature blocks a later copy before it ships.

### 2.1 Initial Catalog Seed List

Save the initial seed manifest (adjust `blog_post_url` and `shipped_at` to match published HeyDitto release posts):

```json
[
  {
    "slug": "hybrid-memory-retrieval",
    "title": "Hybrid Semantic and Lexical Memory Retrieval",
    "summary": "Combines dense vector search with lexical matching and subject-scoped recall for long-horizon conversational memory.",
    "blog_post_url": "https://heyditto.ai/blog/hybrid-memory-retrieval",
    "track": "agent"
  },
  {
    "slug": "memory-supersede-dedup",
    "title": "Memory Superseding and Near-Duplicate Collapsing",
    "summary": "Resolves updated user facts against older memories and collapses near-duplicate memory fragments before prompt assembly.",
    "blog_post_url": "https://heyditto.ai/blog/memory-supersede-dedup",
    "track": "agent"
  },
  {
    "slug": "codemode-tool-catalog-search",
    "title": "Code Mode On-Demand Tool Catalog Search",
    "summary": "Dynamically discovers and invokes large connected tool catalogs on demand without overflowing the context window.",
    "blog_post_url": "https://heyditto.ai/blog/codemode-tool-catalog-search",
    "track": "agent"
  },
  {
    "slug": "conversational-continuity",
    "title": "Cross-Session Conversational Continuity",
    "summary": "Maintains structured cross-turn and cross-session user context, open commitments, and entity references.",
    "blog_post_url": "https://heyditto.ai/blog/conversational-continuity",
    "track": "agent"
  },
  {
    "slug": "tool-execution-approval-gates",
    "title": "User Approval Gates for Sensitive Tool Calls",
    "summary": "Requires explicit user confirmation before executing sensitive external mutations across connected tools.",
    "blog_post_url": "https://heyditto.ai/blog/tool-execution-approval-gates",
    "track": "agent"
  },
  {
    "slug": "dittobench-v20-multi-call-generator",
    "title": "DittoBench v20 Multi-Call Tool and Memory Evaluation Pack",
    "summary": "Baseline synthetic task generator covering scaled tool catalogs, multi-step tool encounters, and long-horizon memory recall.",
    "blog_post_url": "https://heyditto.ai/blog/dittobench-v20",
    "track": "generator"
  }
]
```

### 2.2 Apply the Seed in Backroom

Call `upsert_popi_capability` once per entry. It is idempotent on `slug` and updates an existing entry in place. A new entry needs `shipped_at`.

Do not call Platform directly with the admin token. PoPI writes belong in Backroom, which signs each one with the signed-in operator's identity. See [Verified operators](#verified-operators).

Verify via Backroom MCP `list_popi_capabilities` (`{}`) that `count` matches the seeded entries.

---

## 3. Running the Multi-Model Council Evaluator

Before stepping into `shadow` or `hybrid`, validate the automated Multi-Model Council on gate-passing submissions in `--dry-run` mode first:

```bash
cd apps/platform

# 1. Dry-run (prints blind votes & consensus JSON, writes nothing to Postgres)
uv run python -m ditto.api_server.popi_council \
  --track agent \
  --submission-id "<submission_uuid>" \
  --miner-coldkey "<coldkey_ss58>" \
  --miner-hotkey "<hotkey_ss58>" \
  --source-sha256 "<64_hex_sha256>" \
  --submission-dir /path/to/extracted_submission \
  --base-dir /path/to/starter_kit_base \
  --stage1-score 0.86 \
  --dry-run

# 2. Live persistence into popi_evaluations (requires DATABASE_URL + POPI_COUNCIL_API_KEY)
uv run python -m ditto.api_server.popi_council \
  --track agent \
  --submission-id "<submission_uuid>" \
  --miner-coldkey "<coldkey_ss58>" \
  --miner-hotkey "<hotkey_ss58>" \
  --source-sha256 "<64_hex_sha256>" \
  --submission-dir /path/to/extracted_submission \
  --base-dir /path/to/starter_kit_base \
  --stage1-score 0.86
```

- `unanimous_accept` / `tiebreaker_accept` → persisted as `council_status = "accepted"` with conservative `recommended_tier` (`T1`/`T2`/`T3`); queue for private productization. Once merged and blogged, mint the receipt. An agent receipt first needs a measured impact (section 3.3).
- `unanimous_reject` / `tiebreaker_reject` → persisted as `council_status = "rejected"` with structured `rejection_code` and sanitized `public_rationale`.
- Split without tiebreaker, or any model/JSON/schema error → fails closed to `council_status = "needs_human_review"`.

### 3.1 Inspecting and Retrying Evaluations via Backroom MCP

Use Backroom MCP `list_popi_evaluations` (`backroom:read`, filterable by `track`, `councilStatus`, `submissionId`, `minerColdkey`, `includeSuperseded`) to inspect council outcomes and triage `needs_human_review` rows.

To requeue a stale or transient-error evaluation (for example a single-vote `needs_human_review` row caused by an upstream timeout) without deleting audit history, call `retry_popi_evaluation` (`backroom:write`) with `evaluationId`, `reason` (`>= 8` chars), and `confirmation: "RETRY POPI EVALUATION <evaluationId>"`. Platform validates council-loop eligibility before mutating the row (Stage-1 gate-passing `agent` or `generator` evaluations with an eligible backing submission; manual `mac_runner_security` evaluations or inactive/copy-held/missing submissions return `409` unchanged), stamps `superseded_at` / `superseded_by` / `superseded_reason`, clears any in-memory backoff in `popi_council_loop`, and lets the next council tick recover and re-evaluate `(track, submission_id, source_sha256)` even if the submission has aged past `gate_window_days`.

---

## 3.2 Generator PoBI Semantic Versioning (`generator_semver`)

`dittobench-datagen` releases tied to Generator PoBI improvements follow `MAJOR.MINOR.PATCH` semantic versioning (`^\d+\.\d+\.\d+$`, e.g. `20.0.1`, `20.1.0`, `21.0.0`), recorded optionally via `generator_semver` on `mint_popi_receipt` and `upsert_popi_capability` (and rendered as a version badge on `/popi`):

| Bump | Example | PoBI Tier | Scope & Leaderboard Impact |
| --- | --- | --- | --- |
| `PATCH` (`x.y.z`) | `20.0.1` | `T1` | Bug, verifier, or realism fixes within the current benchmark. No leaderboard reset. |
| `MINOR` (`x.y.0`) | `20.1.0` | `T2` | Reusable new failure-mode or simulator family ported from a miner; additive/rolling minor within the active integer `bench_version`. |
| `MAJOR` (`x.0.0`) | `21.0.0` | `T3` | Structural benchmark paradigm shift introducing a new integer `bench_version`. |

## 3.3 Measured Impact Before an Agent Receipt

A new agent receipt needs an on/off test of its feature. Platform checks this when the receipt is minted. A `human_override` council verdict does not get around it. Generator and security receipts keep their own rules.

| Outcome | Rule | Can it be minted? |
| --- | --- | --- |
| `gain` | The metric improves by at least `min_gain`, and the interval is entirely above zero | Yes |
| `neutral` | The interval rules out a drop of more than `max_neutral_drop` | Only if a blind side-by-side comparison clearly prefers the feature |
| `harm` | The interval is entirely below zero | No. Fix the feature and measure again |
| `not_measured` | No record, too few questions, or an interval too wide to rule out a meaningful drop | No |

Platform decides the outcome from the numbers. The operator does not choose it.

### Thresholds

Peyton approved these defaults on 2026-12-23. The deploy does not record that approval: `owner_confirmed` stays `false`, and the public guide calls the numbers proposed, until an operator makes the call below. Every change is audited.

| Setting | Default | Meaning |
| --- | --- | --- |
| `min_sample_size` | `1000` | Fewest questions answered both on and off |
| `min_confidence_level` | `0.95` | Lowest accepted interval level |
| `min_gain` | `0.02` | Smallest improvement called a gain (2 points). A smaller real gain is `neutral` |
| `max_neutral_drop` | `0.01` | A `neutral` result must rule out a larger drop than this (1 point) |
| `min_blind_comparisons` | `100` | Fewest blind comparisons, ties included |
| `min_blind_preference` | `0.60` | Share that must prefer the feature, with a tie counted as half. The 95% interval must also exclude an even split |

A `neutral` result usually needs more than the minimum sample: at least 1,900 questions if 5% of answers differ between on and off, and at least 3,800 if 10% differ.

To record the approval, read `settings_view.version` and `settings_view.settings.mode` from `get_popi_status`, then call `set_popi_settings`. Use the live mode in the confirmation phrase. This example is for `enforce`:

```json
{
  "expectedVersion": "<settings_view.version as a number>",
  "settings": {
    "impact_thresholds": {
      "owner_confirmed": true,
      "min_sample_size": 1000,
      "min_confidence_level": 0.95,
      "min_gain": 0.02,
      "max_neutral_drop": 0.01,
      "min_blind_comparisons": 100,
      "min_blind_preference": 0.6
    }
  },
  "reason": "Peyton approved the PoPI impact thresholds on 2026-12-23",
  "confirmation": "APPLY POPI ENFORCE"
}
```

A later threshold change that leaves out `owner_confirmed` resets it to `false`. Send `true` only when the owner approved the new numbers.

### Minting an agent receipt

1. Find the accepted evaluation with `list_popi_evaluations` and note its `evaluation_id`.
2. Run the on/off test on the build you plan to ship. It does not have to be merged. Commit to the question set before the run.
3. Call `record_popi_impact` with `evaluation_id`, `feature_slug`, `metric`, `sample_size`, `off_value`, `on_value`, the interval, `eval_set_commitment`, `code_revision`, and `confirmation: "RECORD POPI IMPACT <feature_slug>"`. Values are fractions, so 2 points is `0.02`. Add `blind_comparison` counts if a comparison was run.
4. Read `outcome` and `mintable` in the response. `outcome_detail` says which rule decided it.
5. If `mintable` is `true`, open **Ready to reward** in Backroom, or call `list_popi_ready_to_reward`. Each item has the mint request filled in. Rewrite the title and summary in plain words, then confirm with `MINT POPI RECEIPT <feature_slug>`. Nothing is minted automatically.

To correct a record or measure a fixed feature again, call `record_popi_impact` with `supersedes_id` set to the current record and a `correction_reason`. The old record stays, and the newest one decides. `list_popi_impact` shows the full history.

A record must also meet the thresholds in force on the day of minting.

### Shipping details

`blog_post_url`, `private_merge_attestation_sha` and `shipped_at` are optional when minting. Leave them out until they are real. Placeholders are refused.

| State | When | Meaning |
|---|---|---|
| Improvement confirmed | No merge proof, no shipped date | The miner is paid. The feature is not merged |
| Merged | Merge proof only | The code is merged but may be switched off |
| Live | `shipped_at` is set | Users have it |

Add, correct or clear them with `update_popi_receipt`. Pass `expectedVersion` from `list_popi_receipts`, a `reason`, and `confirmation: "UPDATE POPI RECEIPT <receipt_id>"`. A field left out is kept, and `null` clears it. Nothing else on a receipt can be updated.

**Merge proof.** There is one format: the SHA-256 of the text `<owner>/<repo>:<full merge commit>`, all lowercase, with no trailing newline. Pass `merge` with the `repo` and the full 40-character `commit`, and Backroom computes it. The tools do not accept a digest typed by hand. Backroom sends only the digest to Platform, so the repo and commit are never stored or shown. Before you mint or update, check that the commit is on the repo's main branch: Backroom cannot check that for you.

A made-up example:

```bash
printf 'example-org/example-repo:0123456789abcdef0123456789abcdef01234567' | shasum -a 256
# f849777b7bbf13e5d0042274a3d069fd5f4f5d53bb24b74dff3e1a654526f72e
```

Two receipts from the same merge get the same proof.

Receipts minted before 2026-12-27 are correct and stay as they are, but most use one of two older texts:

- Agent receipts: `<owner>/<repo>:<commit>#<pull request>`, with `:<name>` added when two receipts share a pull request.
- Security receipts: `<owner>/<repo>@<commit>:<advisory id>`.

**Payout clock.** The taper counts from `taper_started_at`, which is set when the receipt is minted. A database trigger refuses any change to it. Receipts minted before 2026-12-27 keep the date they already tapered from.

**Receipt log.** Every mint, update and revocation is added to `popi_receipt_audit`, which is append-only. `GET /api/v1/public/popi/receipt-audit` and the PoPI page show it with your reason but not your email. Private repo names and commit hashes are removed from the public text, but still write reasons for the public.

**Catalog.** The feature enters the catalog at mint in the same state as the receipt. The public list shows live features only, unless `include_unshipped=true` is passed. The council reads every state, so a copy is rejected before the original ships. Revoking a receipt that was never merged frees its feature again. Security fixes that are not merged are left out of both.

### Overrides

To mint without a qualifying result, add `impact_override_reason` and `impact_override_confirmation: "OVERRIDE POPI IMPACT <feature_slug>"` to `mint_popi_receipt`. The receipt is then marked as an override everywhere, and **the reason is public**, so leave out private details.

### Existing receipts

Agent receipts minted before this rule keep paying and are labelled "Impact not measured". To record a later test, pass `receipt_id` instead of `evaluation_id`. That changes the public label only. Lowering or revoking a receipt is a separate decision.

Public endpoints, the dashboard and `ditto popi receipts` show the label only. The numbers, metric, sample size, set commitment and date stay in Backroom (`list_popi_impact`).

### Declining a reward

When accepted work will not be rewarded, record that with `decide_popi_reward`. Otherwise it stays in the accepted list and could be minted later by mistake.

```json
{
  "evaluationId": "<evaluation_id>",
  "action": "decline",
  "publicReason": "<shown to the miner, 8 to 500 characters>",
  "reason": "<Backroom only>",
  "confirmation": "DECLINE POPI REWARD <evaluation_id>"
}
```

- **Scope.** Without `featureSlug`, the whole submission is declined. With it, only that feature is, and the slug is added at the end of the confirmation. Use the slug on the impact record. A slug without one is accepted only for the rest of a partly paid submission, when no measured feature is still waiting. Once one feature has a receipt, only the others can be declined, one by one.
- **Effect.** The work leaves **Ready to reward** and `accepted_unminted_count`, and minting it returns 409. `accepted_declined_count` counts submissions declined as a whole. The public evaluation shows "Not rewarded" with the public reason.
- **What stays the same.** The council's verdict and votes, the score, the gate slice, every receipt and the catalog. A decline belongs to one submission, so a later version starts fresh.
- **Undo.** Use `"action": "undo"` without `publicReason`, and `UNDO POPI DECLINE <evaluation_id>`. Both steps stay in the append-only log, shown as `reward_decisions` in `list_popi_evaluations`.

### Verified operators

Backroom signs every PoPI write with the signed-in operator's identity, and Platform checks that proof on every write route, revoke included. The verified person is recorded, never the name in the request.

The host setting `DITTO_POPI_OPERATOR_PROOF_MODE` decides what happens to a write without a valid proof:

| Mode | Unverified write |
|---|---|
| `record` (default) | Accepted, with an alert |
| `require` | Refused with 403, or 503 if Platform has no secret, with an alert. Nothing changes |

There is no admin route for this setting. Anyone who holds the admin token could use one to switch the check off.

**Checking it.** `get_popi_status` is signed like a write and changes nothing. Read `operator_proof` (your own session), `operator_proof_mode`, and `unverified_writes_7d`. Each unverified write is also a watcher event: `list_watcher_events` with `run_id` `platform:popi-operator-proof`. It names the route and the problem, not the person. At most 200 a day are stored; the server log has all of them.

**Turning it on**
1. Check that `operator_proof` is `verified` and that `unverified_writes_7d` is all zeros, or that you can explain every entry.
2. Set `platform_popi_operator_proof_mode: require` in `infra/ansible/host_vars/ditto-platform-prod.yml` and merge it.
3. From `infra/ansible`, preview and then apply. The playbook changes this one setting and refuses to run if the secret is missing:
   ```bash
   GCP_OSLOGIN_USER=YOUR_OS_LOGIN ansible-playbook -i inventory/gcp.yml \
     playbooks/gcp-platform-popi-operator-proof.yml --limit ditto-platform-prod --check
   GCP_OSLOGIN_USER=YOUR_OS_LOGIN ansible-playbook -i inventory/gcp.yml \
     playbooks/gcp-platform-popi-operator-proof.yml --limit ditto-platform-prod
   ```
4. Restart Platform by running the Platform deploy workflow for `prod` at the revision that is already live.
5. Check that `get_popi_status` shows `operator_proof_mode: require` and `operator_proof: verified`.

**If verified operators are refused.** Reads keep working, so `get_popi_status` shows the cause:
- `invalid`: the two secrets differ, or a clock is more than five minutes out. Install the same secret on both sides.
- `missing`: Backroom has no secret. Run `apps/backroom/scripts/install-operator-proof-binding.sh`.
- `unavailable`: Platform has no secret.

If that takes too long, set the mode back to `record` and repeat steps 2 to 5. When rotating the secret, set `record` first, change both sides, check that `operator_proof` is `verified`, then set `require` again.

---

## 4. Staged Rollout: `off → shadow → hybrid → enforce`

Every `set_popi_settings` call requires:
1. `expectedVersion`: current `settings_view.version` from `get_popi_status` (CAS guard).
2. `settings`: partial patch merged onto current settings.
3. `reason`: audit string (`>= 8` characters).
4. `confirmation`: exact phrase `"APPLY POPI <MODE>"` matching the target mode.

Always call `get_popi_status` before and after each step to read the latest `version` and inspect `shadow_vs_live_diff`, `shadow_l1_distance`, `effective_burn_bps`, and `bucket_utilization`.

### Step 4.1 — `off → shadow` (zero emission impact, live observability)

In `shadow` mode, Platform serves `popi_weight_envelope` on `LedgerResponse`, validators log shadow weights, and **100% of on-chain weights remain KOTH**.

```json
{
  "expectedVersion": 0,
  "settings": {
    "mode": "shadow"
  },
  "reason": "Step 1 PoPI migration: enable shadow mode to observe weight diffs and dynamic burn",
  "confirmation": "APPLY POPI SHADOW"
}
```

**Observe in `get_popi_status` over 1–3 weight epochs:**
- `shadow_vs_live_diff` and `shadow_l1_distance` behave as expected given minted receipts and rolling `gate_window_days` evaluations.
- `bucket_utilization.{agent_popi,generator_pobi,gate_slice}` shows accurate `active_load / target`, `paid_bps`, and `burned_bps`.
- `gate_slice.active_load` counts owner coldkeys, not uploads: each owner holds one slot per `gate_window_days`, and `ALREADY_SHIPPED_IN_PRODUCT` or `NO_MATERIAL_NOVELTY` rejections hold none.
- `effective_burn_bps` matches `10000 - sum(paid_bps)` (confirming under-utilized buckets burn cleanly instead of overpaying capital).
- Validators adopt the `popi_weight_envelope` without errors.

### Step 4.2 — `shadow → hybrid` (blended KOTH + PoPI emissions)

Once at least one PoPI receipt or gate-eligible evaluation batch is verified in `shadow`, step into `hybrid` (default `hybrid_popi_share_bps: 5000` = 50% PoPI / 50% KOTH; start lower such as `2000` if desired):

```json
{
  "expectedVersion": 1,
  "settings": {
    "mode": "hybrid",
    "hybrid_popi_share_bps": 2500
  },
  "reason": "Step 2 PoPI migration: enable 25% hybrid PoPI weight blend after clean shadow epochs",
  "confirmation": "APPLY POPI HYBRID"
}
```

**Observe in `get_popi_status`:**
- Confirm on-chain validator weights blend `hybrid_popi_share_bps / 10000` PoPI (including dynamic burn fraction to burn UID) with `(10000 - hybrid_popi_share_bps) / 10000` KOTH.
- Ramp `hybrid_popi_share_bps` (e.g. `2500 → 5000 → 7500`) as active receipts and utilization climb.

### Step 4.3 — Enable Stage-1 Cost-Cut Toggles

Once `hybrid` is stable (or immediately upon entering `enforce`), disable legacy KOTH spend that PoPI replaces:

```json
{
  "expectedVersion": 2,
  "settings": {
    "mode": "hybrid",
    "disable_continual_retests": true,
    "disable_dueling_seasons": true,
    "disable_top5_confirmations": true,
    "single_pass_generator_gate": true
  },
  "reason": "Step 3 PoPI migration: enable Stage-1 cost-cut toggles to retire retests, dueling, and top-5 confirmations",
  "confirmation": "APPLY POPI HYBRID"
}
```

| Toggle | Effect when `true` |
| --- | --- |
| `disable_continual_retests` | Stops background continual retest scheduling on active KOTH agents. |
| `disable_dueling_seasons` | Stops head-to-head KOTH dueling seasons. |
| `disable_top5_confirmations` | Stops expensive top-5 confirmation reruns. |
| `single_pass_generator_gate` | Pauses multi-epoch rounds. New generators then get their score from the single-pass scorer (Step 4.3.1), which has its own switch. |

While `single_pass_generator_gate` is `true`, rounds are paused and no generator gets a first score unless the single-pass scorer is on; see 4.3.1.

Pausing every round also lets ledger scores lapse after `window_days`; an empty generator ledger hands its share to the agent track, and dueling seasons fall back to the public default generator in every column. To keep both supplied, set `paused_round_interval_days` in the generator competition settings (0, the shipped default, runs none; it must stay below `window_days`). One ordinary round then opens once that many days have passed since the last measured one, with one retry if a round that ran agents was not scored. It leases no further panel run once its metered inference reaches `paused_round_max_cost_usd` (default 10); runs already leased finish. Set the interval back to 0 to stop, including a round under way.

#### Step 4.3.1 — Score waiting generators with the single-pass scorer

The council reads `round_score`. The single-pass scorer writes it for each never-scored generator from one panel run, or two for a close call (`apps/platform/ditto/api_server/generator_single_pass.py`). It ships off (`single_pass_mode`, a generator competition setting) and spends inference, so turn it on only with explicit approval.

1. Read `get_generator_single_pass` (`{}`). `waiting` is the queue, paid first, then oldest. The only blocker should be `single_pass_mode is off`.
2. Read `get_generator_competition_settings` and send every effective field back with `set_generator_competition_settings`, changing only `single_pass_mode` to `"shadow"`. Keep `mode` as it is, normally `enforce`, so the confirmation is `APPLY GENERATOR COMPETITION ENFORCE`. **To close uploads while the scorer works through the queue, set `uploads_paused` to `true` in the same write.** New uploads are then refused and charged nothing, while the scorer, dueling seasons and pay keep running. Do not use `mode=off` for that: it also stops dueling seasons, and bench v16+ agent runs lease only with a ready dueling slice, so agent scoring stalls. Platform refuses such a write unless it carries `overrideDuelingStop`.
3. A batch opens within a minute. Read `get_generator_single_pass` with its `batchIndex`: panel, runs, scores, live families, `frontier_ceiling`, and metered cost.
   Without `batchIndex`, `checks` lists every recorded score and what it still
   needs (see **Checks** below).
4. When the evidence looks right, repeat step 2 with `"enforce"`. The next tick copies the `final` shadow scores to `round_score` without running anyone again. The others follow as their checks finish, so you can switch while `checks` still shows `oracle` or `second_pass`. Then the council picks up each generator at or above `generator_gate_discrimination_floor`.
5. To stop, set `single_pass_mode` to `"off"`. Recorded scores stay. An open batch leases nothing more and is void when it expires, which returns its generators to the queue.

A generator whose own build or pack fails gets no score. A batch is judged by the mode it opened under, so a shadow batch rejects nobody, even if you switch to `enforce` while it runs. Its failures appear in `failed_in_shadow`. After the switch each gets one more pass on a fresh seed, and only failing that one rejects it, with the reason in the submission's `status_reason`. Review `failed_in_shadow` before step 4 if you want to warn those miners first.

A normal round can later measure a generator that has only a single-pass score. If the frontier oracle still owes that round's column answers, `round_score` keeps the single-pass score until the round's frontier lane settles, so it never drops only because credit is missing. The settled round score then replaces it, higher or lower. Until then the generator counts as still being measured and gets no further challenger place. The ledger pays from the round's own columns as before.

An infrastructure failure never scores a generator: it returns to the queue after `retry_backoff_seconds`, up to `single_pass_max_attempts`. Raise that setting to requeue one shown as `exhausted`.

**Checks.** A recorded score is provisional until these are done, in `shadow` and in `enforce`. Only a `final` one is ever applied, including scores recorded before the checks existed.

- **Five independent agents (`rerun`).** An owner's own agent never counts for their generator. A generator whose owner holds a panel seat therefore runs alone, with the next ranked owner in that seat, which needs one more runnable ranked owner than `panel_size`. A pass that had fewer is set aside and run again. The setting-aside costs the generator nothing, and its old cases are not claimed against it.
- **Oracle (`oracle`).** A generator below the floor that would reach it if its unsolved cases were valid is not failed. The frontier oracle (`frontier_oracle=builtin`: the one built into the scorer, never an uploaded agent) answers those cases and the score is recomputed with `frontier_weight`. All of them are asked by default. With a lower `single_pass_oracle_max_cases` nothing is extrapolated: the generator is decided only when the unanswered cases can no longer change the result, and waits otherwise. A failed, faulted or missing run also leaves it waiting. `oracle_held` says what to change: turn `frontier_oracle` on, raise `single_pass_oracle_max_cases` or `single_pass_oracle_max_attempts`, or rule on answers that solved nothing. Unlike in a round there is no operator audit, because this score pays nothing and the council reads the generator next.
  - *Which oracle.* Only the current built-in oracle's answers count. Answers stored by an uploaded agent, or by an earlier version, are set aside, passes included, even on a score that read `final`; the check reopens and asks again by itself, and uses up no attempt. `oracle` names the oracle behind the counted answers and `retired_oracles` the others.
  - *Solved nothing.* An oracle that answered 8 or more cases and solved none fails nobody by itself (`oracle_unbelieved`). Read some of the questions, then use `rule_generator_oracle`: `RULE ORACLE {batch} {column} ACCEPT` lets the answers stand, `RERUN` asks again.
  - *Switching it on.* Check that `oracle_validators` in `get_generator_single_pass` is above zero: that many online validators run a scorer with the current oracle. Then set `frontier_oracle` to `builtin` with `set_generator_competition_settings` and change nothing else. Turning it on early is safe: undecided generators wait.
- **Close call (`second_pass`).** When the floor is within `single_pass_close_margin` (0.05) of the first pass, one more pass runs on a fresh seed and the score is the mean of the two. There is never a third. As within any run, cases repeated from the first pass count as duplicates.

`apps/platform/scripts/simulate_single_pass_margin.py` compares the options with noise fitted to the past rounds described under **Scale** (71% on the same side, 0.069 apart):

| Rule | Wrong side of the floor | Run twice |
| --- | --- | --- |
| One pass | 21.8% | 0% |
| Mean, margin 0.03 | 18.2% | 23% |
| Mean, margin 0.05 (default) | 17.3% | 37% |
| Mean, margin 0.10 | 16.6% | 67% |
| Everyone twice | 16.5% | 100% |
| Second pass only, 0.05 | 17.8% | 37% |
| Either passes, 0.05 | 19.8% | 37% |
| Both must pass, 0.05 | 19.7% | 37% |

A margin of 0.05 gets most of what running everyone twice would. The mean has the fewest errors, split evenly between wrong passes and wrong fails; "either passes" and "both must pass" each trade one kind for the other. The model is simple (normal noise), and a second pass reduces the noise without removing it.

**Uploads.** Set `uploads_paused` to close them (step 2), and back to `false` to reopen. While uploads are open, new generators join the queue and are scored too, at about $0.50 each. Paid ones always go first, and unpaid ones go last. A miner who uploads again replaces their waiting generator, so a paid place is lost if the replacement is unpaid.

**Sharing with dueling and agent scoring.** A batch does not starve either:

- Dueling slices have their own workers and leases on the challenge scorer. The scorer host runs four generators at a time across all its work, and a default batch uses at most three (`single_pass_columns`), so it always leaves one place for a slice. At 4 or more a slice can wait for one of the batch's generators to finish. Season batteries take turns with batches, as they did with rounds.
- On validators, a panel run, or an oracle run when no panel run is waiting, takes the slot `generator_round_reserved_slots` already holds back for rounds. Each validator runs one at a time, and canonical agent work keeps its other slots. Slots are reserved for as long as the scorer is on or `mode` is not `off`, whether or not a batch is running.

**Scale.** A pass uses a round column's cases, panel and formula, so the 0.15 floor keeps its meaning. Replaying the 589 miner columns of the v19 and v20 rounds (76 rounds, 197 generators) reproduced every pre-frontier column score to within 0.00001, and showed what a cheaper pass would change:

| Pass | Bias | Mean error | Same side of 0.15 |
| --- | --- | --- | --- |
| 70 cases, 5 agents (shipped) | 0 | 0 | 100% |
| 32 cases, 5 agents | 0.000 | 0.015 | 94.6% |
| 70 cases, 4 agents | -0.032 | 0.035 | 86.7% |
| 70 cases, 3 agents | -0.068 | 0.070 | 68.8% |

Two limits. The same generator in two successive rounds, on new seeds and a changed panel, differed by 0.069 on average and landed on the same side of the floor 71% of the time, so one pass near 0.15 is as noisy as one round. That is why a close call runs twice. And 44 of those 589 columns (7.5%) passed 0.15 only because an oracle later attested their unsolved cases, which is why the oracle checks such a generator here too.

### Step 4.4 — `hybrid → enforce` (100% PoPI / PoBI + dynamic burn)

When `shadow_vs_live_diff` is understood, receipts are flowing, and cost-cut toggles are verified:

```json
{
  "expectedVersion": 3,
  "settings": {
    "mode": "enforce",
    "disable_continual_retests": true,
    "disable_dueling_seasons": true,
    "disable_top5_confirmations": true,
    "single_pass_generator_gate": true
  },
  "reason": "Step 4 PoPI migration: switch to full enforce mode with dynamic innovation-scaled burn",
  "confirmation": "APPLY POPI ENFORCE"
}
```

Confirm in `get_popi_status` that `settings_view.settings.mode == "enforce"`, `effective_burn_bps` matches expected utilization burn, and `recent_audit` records the full operator trail.

---

## 5. Instant Rollback to `off`

If anything unexpected occurs at any stage, roll back immediately via Backroom MCP `set_popi_settings` (read current `version` from `get_popi_status` first):

```json
{
  "expectedVersion": "<current_version_from_get_popi_status>",
  "settings": {
    "mode": "off",
    "disable_continual_retests": false,
    "disable_dueling_seasons": false,
    "disable_top5_confirmations": false,
    "single_pass_generator_gate": false
  },
  "reason": "Emergency rollback: return PoPI mode to off and restore legacy KOTH weight envelope",
  "confirmation": "APPLY POPI OFF"
}
```

**Effect:** On the very next validator ledger poll, `build_weight_envelope` returns `null` (`popi_weight_envelope: None`), restoring the byte-identical legacy KOTH `LedgerResponse` and resuming normal KOTH scoring with zero redeploy and zero data loss (all receipts, capabilities, evaluations, and audit rows remain intact).
