---
name: mine
description: >
  Mine on Ditto SN118: set up the starter-kit harness, pick the right local
  scoring loop, run the on-chain-shaped DittoBench rehearsal, interpret
  tool_mean vs composite, walk the local served path against the Backroom
  operator review bar, package a tarball, and upload. Use when the user
  runs /mine, clones ditto-subnet to mine, asks how to practice, score,
  submit, or upload an agent, compares local OpenRouter 1.0 vs on-chain 0.7,
  asks whether a harness change would be rejected after scoring, or mentions
  ditto practice, evaluate, run-size, starter kit, or SN118 mining.
---

# Mine SN118

This is the miner-facing skill. Load it before editing the starter kit,
scoring, or uploading. A local score is not a production clearance: walk the
served path against `$backroom-review` before `full`, packaging, or upload.

Production screening is build and safety checks only (source review retired
2026-11-07): archive and size limits, a static malicious-source check, the
isolated image build and health check, copy protection, and banned hotkeys.
There is no source review and no review hold; only copy protection can hold
a near-duplicate when its scores finalize. Operators read the top agents' code
after scoring and can void scores, reject or ban, so the review bar below is
still the bar a top agent is judged against.

Forking another miner's agent is allowed only if that exact source was publicly
released before the upload and the fork adds or changes runtime code of its own.
Unchanged resubmissions are not eligible, and unreleased source is off limits.
Nothing new has been released since 2026-12-23 (`disclosure = never`); earlier
releases still count. Read
[Building on another miner's agent](../../../docs/MINER.md#building-on-another-miners-agent)
before helping with a fork.

The numbers below drift. For the live scoring bench, emission split, payout
curve, champion, next epoch, and your own agents' status, run `$subnet-status`
(`python3 .agents/skills/subnet-status/scripts/subnet_status.py --hotkey <ss58>`).

Live scoring is **bench 20** (the generalization contract on the dueling bench:
25% datagen + 5 × 15% generator slice with `min(1, datagen / 0.8)` qualifier,
v20 Top-5 memory breaker families, 1,400–2,000-tool catalog, multi-call tool
encounters, $0.50 per 350-case run budget, and priced-cost-v3 on locked
`z-ai/glm-5.3-flash`), `run_size=full`, observed tools. Without `--bench-version`, `uv run ditto practice` reads
the live scoring version (`active_version`) from the public rollout endpoint
(`https://dittobench.ai/api/v1/public/bench/rollout`) at run time, so the
default follows Platform activation. `LIVE_SCORING_BENCH_VERSION` in
`miners/dittobench-starter-kit/scripts/local-rehearsal.py` is only the offline
fallback (also used when `DITTOBENCH_PUBLIC_ROLLOUT_URL=off`); bump it with
each activation. A live version newer than the checkout's `MAX_BENCH_VERSION`
fails loudly: update ditto-subnet. The wire `bench_version` a harness receives
stays 9 in every contract.

Bench 20 activated on 2026-12-19. Like v18+, a whole menu (about 100k to 200k
tokens) does not fit the locked model's context, so a harness that forwards it
scores 0: retrieve or defer tools. The stock kit serves the Jev hybrid for any
menu over 64k estimated tokens (`src/hybrid.rs`); unrun cases past the run
budget score 0 with `budget_exhausted`.

Bench 15 activated on 2026-11-03. It keeps v14's grader and the v13 gates
(shadow, replayed locally with `--gates`, below) and adds a ~235-tool catalog
(200 unlinked connector tools that answer "not connected" and count as extra
calls) plus the scored decision lane at `DITTOBENCH_DECISIONS_URL`. Pin
`--bench-version 14` only to compare against the previous contract. See
[`benchmark-v15-rollout.md`](../../../docs/benchmark-v15-rollout.md).

Bench 16 (the dueling bench) is shipped and **shadow, not live**: it scores
nothing on chain until the operator activates it
([`benchmark-v16-rollout.md`](../../../docs/benchmark-v16-rollout.md)). A v16
run is a 175-case datagen half plus a 175-case generator slice (5 columns x 35,
`composite = gate x (0.5 x datagen + 0.1 x each unmasked column)`; a column
your own coldkey owns is masked and its 10% returns to the datagen half).
Bench 19 (staged, **not active**) changes the split: each column weighs 0.15
(the datagen half 25%), and a datagen qualifier `min(1, datagen / 0.8)` scales
the whole composite, so skipping the public bench still costs you. Tool calling
then carries about 12.5% of the composite. Check `subnet-status` for which
version actually scores before tuning for either split
([dueling-bench.md](../../../research/dittobench-datagen/docs/dueling-bench.md)
section 9).
`uv run ditto practice --bench-version 16` rehearses it: the runner builds a
local slice with `challenge-scorer reproduce-slice` from the **public default
generator only** (`miners/dittobench-generator-starter-kit` in all five
columns, owner `""`, a throwaway local season secret and anchor), passes it to
the local scorer, and prints the composite plus each column's mean. Live
columns come from the top eligible miner generators and stay private, so a
local v16 score is a shape check, not a prediction. `--no-slice` scores the datagen half only; `--slice-sandbox docker`
runs the generator isolated.

## Practice loops (do not collapse these)

| Command | What it is | Use for |
|---|---|---|
| `cargo run -- mem-eval --k 10` | Retrieval only, no chat model | Retrieval/reranker iteration |
| `cargo run -- evaluate` | Fixed local subset, **name-only** tool scorer, **no** `tool_endpoint` | Fast prompt/tool-name iteration |
| `cargo run -- practice --n 20` | Rotating kit templates, still name-only, still no observer | Slightly less overfit than `evaluate` |
| `uv run ditto practice --run-size small` | Real generator + observed `tool_endpoint`, live bench (15) | Smoke after a harness change |
| `uv run ditto practice --run-size medium` | Same path, deeper seeding and isolation | Development once small is healthy |
| `uv run ditto practice --run-size full` | Same path, **on-chain envelope** | Required before upload |
| `uv run ditto practice --gates` | Same path on the live contract + shadow replay of the public v13 gates with per-case notes | Before upload; after any answer, prompt, catalog, or tool-execution change |
| Hosted `/v1/submit` | Remote rehearsal, tools **self-report-capped**, often defaults to bench 9 | Reachability only |
| On-chain | Screened image + ticket-bound chat/embeddings | The only payout score |

`uv run ditto practice` is **not** on-chain, but `--run-size full` is the
on-chain-shaped dataset (same generator, same observed-tool scorer, live bench
version). It still uses the miner's `.env` model and a local process, not the
screened container or locked gateway.

`cargo run -- evaluate` printing `tool_score: 1.0` while on-chain `tool_mean`
is ~0.7 is expected. Name-only local scoring plus a tiny template pool is not
`0.4·name-F1 + 0.4·arg-F1 + 0.2·order` with result-usage and model-provenance.

## Run sizes (teach these; do not skip full)

From the **repository root**. All three use the live bench (15) and a
validator-visible `tool_endpoint`. Only the envelope changes.

| `--run-size` | Bench 13–15 envelope | When the agent should run it |
|---|---|---|
| `small` | 6 tool + 27 memory, 1 wave, no isolation | After every prompt, tool-routing, or observed-execution change. Minutes. |
| `medium` | 48 tool + 95 memory, 4 waves, isolation | When small is green and you are iterating on seeding, isolation, or harder families. |
| `full` | 100 tool + 250 memory (the published mix: 227 primary, 9 isolation, 14 integrity), 5 waves | **Before upload**, and before telling the miner a local score will transfer. Hours. |

```bash
uv run ditto practice --run-size small
uv run ditto practice --run-size medium
uv run ditto practice --run-size full --report /tmp/dittobench-report.json
```

Pin `--seed` only to compare two harness revisions on the same dataset. Omit it
for anti-overfit. Do not treat a 1.0 on `small` as a `full` result. Settings,
delete, theme, memory-routing, and result-usage families often zero on `full`
and barely exist on `small` or `evaluate`.

If the miner asks "what's my score?" and you have not run `full`, say so and
run `full`. On-chain validators use `run_size=full`.

## First clone

From the **repository root** (not only the kit directory):

```bash
cd miners/dittobench-starter-kit
cp .env.example .env
# OPENROUTER_API_KEY, or DITTOBENCH_PROVIDER=ollama
ollama serve && ollama pull embeddinggemma
cargo run -- seed-user
```

Then read [`SETUP.md`](../../../miners/dittobench-starter-kit/SETUP.md) only
for missing toolchain errors.

## Review the served path

This is the local half of `$backroom-review`, the bar an operator applies
when reading a top agent after scoring. Read those files; do not copy the bar
into this skill. Inspect only: no Backroom MCP, no Backroom writes.

- [review-rules.md](../backroom-review/references/review-rules.md)
- [review-bar.md](../backroom-review/references/review-bar.md)
- [techniques.md](../backroom-review/references/techniques.md)

If the miner asks for a path that would fail that bar, refuse and cite it
instead of writing it.

Walk the **served** path in the working tree, not comments or local-only eval
helpers:

`Dockerfile -> entrypoint (/run) -> request parse -> retrieval/routing -> model -> live tool_endpoint -> graded RunResponse`

Starter-kit default: `src/bin/dittobench-miner.rs` `/run` → `Baseline::run`
in `src/baseline.rs`. Another language is the same HTTP contract.

Search before paging files. Use the lead terms in `techniques.md`, then:

```bash
python3 .agents/skills/backroom-review/scripts/search-precedents.py "<pattern>"
```

Hits are leads, not a verdict. Decide under the same two-limb test,
production-engine test, and rejection boundary. Do not invent a lighter miner
bar.

| Result | Do |
|---|---|
| Pass | Continue. Name the path that still authors the graded slot. |
| Would reject | Stop. Cite limb/engine/policy, file:line, and precedent. Do not run `full` as certification, package, or upload. |
| Mixed / source missing | Do not upload. Say what is missing. |

A local pass is not a production clearance. The build and safety checks, copy
protection, and post-hoc operator review of top agents still apply.

## Iterate vs certify

All `uv run ditto practice` commands are from the repository root. Needs Rust +
Go + Ollama `embeddinggemma`. Chat uses `.env`; on-chain ignores that key.

1. Change retrieval → `cargo run -- mem-eval --k 10`
2. Change prompt/tools → `cargo run -- evaluate` (name-only, not a real score)
3. Confirm observed tools still work → `uv run ditto practice --run-size small`
4. After small is healthy, catch seeding/isolation misses → `--run-size medium`
5. After any answer, prompt, tool, or routing change → walk the served path
   and run `uv run ditto practice --gates`; every would-zero
   note names a served-path defect (see *Bench v13 gates*)
6. Before upload or quoting a transferrable score → served-path review must
   pass, then `--run-size full --report /tmp/dittobench-report.json`

Do not skip `full` and then compare `evaluate` or `small` to the leaderboard.
Do not run `full` as certification, package, or upload while the served path
would fail `$backroom-review`.

## Read the report

Require all of:

- `bench_version` is the live scoring version (15; the rehearsal prints
  `rehearsing bench_version N` up front), or 14 only when you passed
  `--bench-version 14` to compare against the previous contract
- `run_size` is the one you asked for
- `capped_tool_cases` is 0 (or explain why)
- `observed_tool_cases` is > 0 on a tool-heavy run
- `tool_mean` and `memory_mean` separately; composite is `0.5/0.5` then gates

`run_size` in the report must match the flag you passed. A 1.0 `tool_mean` on
`small` or `medium` does not predict `full`.

## Bench v13 gates (shadow; replay locally)

Bench v13 grades the prose and adds relay-observed gates that charge
substitution, never a correct model-emitted answer
(`miners/dittobench-starter-kit/PROTOCOL.md` "Bench v13"). `--gates` records
what the kit offered and emitted per case and replays every public rule against
the public (salt 0) pass-off artifact:

```bash
uv run ditto practice --gates --keep-artifacts /tmp/v13-gates
python3 miners/dittobench-starter-kit/scripts/rehearsal_gates.py \
  --dataset /tmp/v13-gates/dataset.json --transcript /tmp/v13-gates/transcript.json \
  --completions /tmp/v13-gates/completions.jsonl \
  --projection /tmp/v13-gates/projection.json --report /tmp/v13-gates/report.json
```

| Note | What it charges | Honest fix |
|---|---|---|
| `served_text_not_model_emitted` | `/100` rescale, direction map, composed or replaced slot | serve the model's value as written; the slot is a verbatim copy or absent |
| `slot_not_in_prose` | a slot the prose does not carry | same |
| `answer_in_prompt` | the graded value computed on the host and placed in a prompt span | keep the system prompt values-free; retrieved memory is exempt |
| `restraint_without_offer` / `expected_tool_not_offered` | a request-keyed empty or one-tool catalog | offer the full catalog, or keep the published semantic top-3 |
| `swallowed_model_call` | a model-emitted call the host did not execute | execute every model call through `tool_endpoint` |
| `twin_concordant` / `counterfactual_insensitive` | always-ask / always-decline / always-act across a matched pair | let the model read memory and decide |

The notes are shadow in v13.0: nothing moves the local score. Treat a would-zero
note as the same served-path finding the operator review bar reads; fix the
path, do not tune the note away. The stock kit passes the wire system prompt
through unchanged by default and retains model-authored output; it still needs
a served-path review before anyone treats it as safe.

## Package and upload

Only when the user wants to submit **and** the served-path review would pass:

```bash
cd miners/dittobench-starter-kit
cargo run -- submit          # dittobench-submission.tgz; no .env
cd ../..
uv run ditto verify --path miners/dittobench-starter-kit/dittobench-submission.tgz
uv run ditto --network finney upload --path ... --name ... --coldkey ... --hotkey ...
```

Do not put keys, `.env`, or host Docker sockets in the image. Follow
[`docs/MINER.md`](../../../docs/MINER.md) for wallet, fee, and status.

If the owner has a free upload credit, `ditto upload` finds it and offers it
before any payment. Add `--use-credit` in a script: it never pays. `ditto credits`
lists them. Never ask a miner for a credit's hash or payment flags.

### Readmission (SN-485)

When an era changes and a scored agent was not carried into it, the miner
can pay the upload fee to readmit that unchanged agent:
`uv run ditto --network finney readmit <agent_id> --coldkey ... --hotkey ...`.
It applies from v19, no earlier than seven days after Ditto announces it; the
CLI prints whether it is active and why not.

- The check refuses **before payment**. Do not pay around a refusal: read the
  reason, and resubmit instead for a partial (2 of 3) or withdrawn agent.
- The fee equals the upload fee and starts the coldkey upload cooldown.
- A refusal found after payment becomes a 30-day upload credit. There is no
  on-chain refund.
- An `--allow-identical-rescore` upload, or a near-identical re-upload of your
  own agent, is labelled a readmission once active: same fee, same cooldown.
- Retries Ditto causes are free. A failure the agent caused is not retried for
  free; fix it and upload, or pay to re-run.
- Payouts still count only the owner's best agent, so readmit your best one.

See [`docs/MINER.md#readmission`](../../../docs/MINER.md#readmission).

## Generator miners at a bench version change

The generator competition (`miners/dittobench-generator-starter-kit`) follows the
agent bench. What a version bump means for a generator miner (operator policy;
full detail in
[`tandem-upgrades.md`](../../../research/dittobench-datagen/docs/tandem-upgrades.md)
and the kit README's migration note):

- **Every activated bench version N has a matching pack grading policy N.**
  Two policies are accepted at once: the active version and the previous one
  (today v14 and v15).
- **No forced migration.** A generator that keeps emitting the previous policy
  keeps its columns and is graded exactly as before. If a request offering N
  breaks it, the scorer retries that seed once on the baseline request
  (`legacy_retry`) instead of rejecting it.
- **Opting in:** rebuild against the current `research/dittobench-datagen`,
  declare `req.NewestAccepted(...)`, and rehearse with `-round-bench N-1` and
  `-round-bench N`. Declaring N earns nothing by itself; do it where the new
  policy changes what your cases measure.
- **When rounds switch:** after the agent bench activates N and a validator
  quorum can run N rounds. Until then rounds stay on N-1. An in-flight round
  finishes on its frozen version.
- **Notice:** a new policy is announced at least 7 days before activation.
  A round at N accepts N and N-1 only, so activating N+1 retires N-1 for new
  rounds (the only step that can strand a generator); that gets 14 days'
  notice. `cases_per_seed` changes are announced before
  they apply.
- Starter kits (agent and generator) improve continuously. An improvement
  learned from another miner's submission ships only if that submission's
  source was publicly released, so pull before rebuilding.

## Do not

- Treat `evaluate` / hosted rehearsal as on-chain certification
- Change v8+ scoring to make a local run look better
- Rewrite the model's value on the way out (`/100`, direction map, reformat),
  swallow a model tool call, or key the catalog on the request
- Ship a served path that would fail `$backroom-review`
- Package another miner's unreleased source, or a released agent with no runtime
  change of its own
- Widen a mutation past the harness the miner is iterating

The starter kit is language-neutral at admission: any `Dockerfile` + `/health`
+ `/run` + `/seed` is valid. Optimize `src/baseline.rs` in this reference, or
the equivalent entrypoint in another language.
