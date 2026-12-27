# Code Mode executor PoC (P0-CM)

Research only. Nothing here touches a validator, score path or live
`score_version`. It lives under `docs/` (release-ignored).

**Question.** Can a small open model, trained cheaply, be the fast executor
for Ditto's Fast tools and Code Mode? Fast tools today is a Mercury 3 planner
plus one main-model check. Mercury 3 leaves Vercel's catalog on 2026-12-28,
and OpenRouter has already removed it. If a small model can do the job, a
"fast executor" model track is worth designing. If it cannot, the headroom
belongs to large labs.

## Update (2026-11-30): tool discovery solved on v18, executor v3 at 0.852

Two results (§9):
- **Tools head.** A learned tool selector puts every gold tool in the
  16-tool shortlist on all 186 held-out cases, including 28 cases on six apps
  held out of training. IDF keyword search manages 0.371.
- **Executor v3.** It was retrained on those shortlists with filtered
  GLM-5.3-Flash episodes and scores **0.852 [0.80, 0.89]** gold-free. That
  compares with v1 at 0.651 on the same shortlists, v1 at 0.330 with IDF, and
  GLM-5.3-Flash itself at 0.675.

The total GPU cost was under $2 on Lium RTX 5090s.

## TL;DR (2026-11-29)

**Main finding.** A Qwen3.5-2B LoRA trained on the Mac mini, on 1,243
passing gpt-oss-120b turns from 16 training seeds, scores **0.752
[0.692, 0.808]** on 200 held-out DittoBench v18 tool cases. Zero-shot it
scores 0.189, so training adds +0.558 on the same cases (paired CI
[+0.48, +0.63]).

It also beats every reference on the same harness:

| Reference | Score |
| --- | --- |
| gpt-oss-20b | 0.639 |
| Claude Haiku 5.5 | 0.632 |
| gpt-oss-120b (its own teacher) | 0.569 |
| Qwen3.5-27B | 0.499 |

It beats its teacher because training kept only the teacher's passing
episodes, and the bench's case families repeat across seeds.

**What it means.** Training adds a lot, and small models know nothing about
Code Mode until trained. The gain is not only memorised bench families, and it
survives Ditto's real tool interface:

- **Unseen families (§5).** A LoRA trained without the `encounter` and
  `world` families scores 0.684 overall. On `world` it reaches 0.56 (base
  0.01); on multi-hop `encounter` it reaches 0.38 (base 0.07; the full LoRA
  0.62).
- **Production schemas (§6).** With Ditto's real memory tools
  (`fetch_memories({ids})`, `{memories:[{id,...}]}` results), the same LoRA
  scores 0.783. All 33 of its `fetch_memories` scripts passed `ids`, never the
  bench's `pairIds`, so it reads the signatures it is given.

**Tool discovery is the real bottleneck.** Remove the forced gold tools from
the 16-tool shortlist and the references fall to 0.26–0.28. IDF retrieval
finds the gold tools in only 37% of cases, and almost nothing passes without
them. The simulator does not yet offer `search_tools`, which production Code
Mode has, so that arm understates production.

**Advisor: untested.** The one-check advisor (gpt-oss-120b) did not help.
The fine-tuned executor never asks for it, because the teacher data had no
advisor turns.

## 1. Setup

- **Tasks.** DittoBench v18 tool cases from the public generator (`full`
  profile, 50 per seed):
  - held-out evaluation seeds 42, 7, 1234 and 2026 (200 cases);
  - training seeds 1000–1015 (800 cases).
  - Seeds are disjoint, and case families recur across seeds by design.
- **Simulator (`cmsim/main.go`).** Built inside `services/dittobench-api`
  with an alternate modfile; see Reproduce. It runs model-written `run_code`
  scripts the way Ditto's backend does:
  - natively with go-toolscript, falling back to a synchronous goja VM with
    no Promise, as in production;
  - `mcp.<tool>`, `mcp.<server>.<tool>` and `mcp.call` bindings;
  - a 64-call cap per script and a 512-frame JS stack cap;
  - scripts on one episode run one at a time, and each counts only its own
    calls;
  - `/score` ends an episode. At most 1,024 unscored episodes stay live (30
    min idle expiry, least recently used evicted first), each with at most
    1,024 recorded calls.

  It serves tools and grades as follows:
  - Non-memory tools come from the validator's own `toolexec` fixtures.
  - Memory tools are answered by BM25 over the seed's haystack: memory
    waves plus tool prerequisite pairs.
  - Each episode is graded by the production tool-case grader
    (`ScoreToolCaseObservedForVersion`). That includes result-usage
    composition, the v18 unlinked-reply rule, the trajectory-mismatch penalty
    and the unobserved cap.
  - The relay-provenance, catalog-offer and inference-cost gates are not
    applied: they need a live broker.
- **Loop (`cm_run.py`), Fast-tools-shaped.**
  - Up to 6 `run_code` rounds, then a forced plain-text answer from the
    evidence.
  - Tool results are bounded to 4,000 characters.
  - The system prompt carries Ditto's `run_code` calling convention.
- **Shortlist.** The 16 tools offered: the four memory tools, the expected
  tools (except in §4) and IDF top-k from the seed's 1,454–1,986-tool
  catalog, in sorted order.
- **Script recovery.** A script written outside a well-formed tool call (a
  fenced block or a malformed `<tool_call>`) is recovered and counted as a
  format fallback. It never fired on the arms below.
- **Training (`sft_build.py`, `sft_train_torch.py`, `sft_merge.py`).**
  - **Teacher:** gpt-oss-120b on OpenRouter, on the training seeds. It
    averaged 0.579; 429 of 800 episodes passed (score ≥ 0.99).
  - **Examples:** each assistant turn of a passing episode is one example
    (1,243 in all, mean 1,967 tokens), with loss on that turn only.
  - **LoRA:** r16 / α32 on Qwen3.5-2B, fp32 on MPS, 2 epochs, 594 steps of
    4, about 5 h on the Mac mini. Validation loss went from 0.757 to 0.246.
  - The adapter is merged into a copy of the checkpoint and served with MLX.
  - Claude outputs are used only for evaluation, never for training.

## 2. Results (gold tools in the shortlist)

| arm | n | score | 95% CI | pass | episode s (p50) | out tok/ep | scripts/ep | native | script err |
|---|---|---|---|---|---|---|---|---|---|
| Qwen3.5-0.8B zero-shot (Ollama) | 200 | 0.028 | [0.008, 0.050] | 0.03 | 5.1 | 860 | 4.8 | 0.05 | 0.96 |
| Qwen3.5-2B zero-shot (Ollama) | 196 | 0.189 | [0.141, 0.242] | 0.14 | 5.3 | 328 | 3.9 | 0.87 | 0.09 |
| Qwen3.5-4B zero-shot (Ollama) | see §6 | | | | | | | | |
| **Qwen3.5-2B LoRA (MLX)** | 200 | **0.752** | [0.692, 0.808] | 0.72 | 4.5 | 164 | 2.3 | 0.98 | 0.02 |
| Qwen3.5-9B (OpenRouter) | 200 | 0.403 | [0.340, 0.470] | 0.35 | 3.5 | 377 | 3.6 | 0.94 | 0.05 |
| Qwen3.5-27B (OpenRouter) | 200 | 0.499 | [0.434, 0.566] | 0.45 | 11.7 | 365 | 2.8 | 0.86 | 0.15 |
| gpt-oss-20b (OpenRouter, low reasoning) | 200 | 0.639 | [0.574, 0.704] | 0.60 | 1.6 | 228 | 1.8 | 0.98 | 0.04 |
| gpt-oss-120b (OpenRouter, low reasoning) | 198 | 0.569 | [0.505, 0.642] | 0.53 | 2.6 | 258 | 2.1 | 0.94 | 0.03 |
| Claude Haiku 5.5 (OpenRouter) | 200 | 0.632 | [0.562, 0.696] | 0.59 | 3.0 | 395 | 1.7 | 0.98 | 0.02 |

Paired against the zero-shot 2B on the same cases:

| Arm | Difference | 95% CI |
| --- | --- | --- |
| LoRA | +0.558 | [+0.483, +0.628] |
| gpt-oss-20b | +0.447 | [+0.380, +0.518] |
| Haiku 5.5 | +0.450 | [+0.375, +0.525] |

"native" is the share of scripts that go-toolscript ran without the VM.
Zero-shot small models fail in characteristic ways:

- **0.8B:** writes non-JavaScript.
- **2B:** forgets `return`, guesses arguments, and calls decoy tools.
- **4B:** writes Node code (`require('asana')`, `fetch`, its own mock `mcp`
  object).

Training removes all of these: 98% of the LoRA's scripts run natively, and it
needs 2.3 scripts and 164 output tokens per episode.

Per family (mean score, gold shortlist):

| family | 2B zero-shot | 2B LoRA | gpt-oss-20b | Haiku 5.5 | gpt-oss-120b |
|---|---|---|---|---|---|
| connector | 0.56 | 0.89 | 0.92 | 0.67 | 0.77 |
| encounter (multi-hop) | 0.00 | 0.62 | 0.47 | 0.82 | 0.40 |
| v13 | 0.19 | 0.61 | 0.52 | 0.50 | 0.43 |
| world | 0.01 | 0.67 | 0.46 | 0.44 | 0.56 |
| discovery | 0.00 | 0.83 | 0.50 | 0.75 | 0.67 |

## 3. Speed and cost

- **Local LoRA.** On the Mac, MLX bf16 with no prompt cache re-reads about
  1.9k prompt tokens per call. It takes 1.55 s per call and 4.5 s per
  episode (p90 11.9 s).
- **gpt-oss-20b.** On OpenRouter it takes 0.6 s per call and 1.6 s per
  episode.
- **Not measured.** The Mac cannot show what a 2B achieves on a served GPU
  with prefix caching. That needs a GPU host.
- **Turn length.** The LoRA writes the shortest turns of any arm: 47 output
  tokens per call.
- **Spend.** All OpenRouter work (teacher, references, advisor) cost about
  $1.6. The Haiku cost is estimated from tokens, because OpenRouter returned
  no cost for it.

## 4. Without forced gold tools

IDF top-16 alone puts the expected tools in the shortlist for only 69 of 186
non-restraint cases (37%):

| arm | score | score when gold is in the shortlist | score when gold is missing |
|---|---|---|---|
| gpt-oss-20b | 0.284 | 0.765 | 0.000 |
| Haiku 5.5 | 0.258 | 0.598 | 0.011 |
| 2B LoRA / 2B zero-shot | see §6 | | |

Tool discovery dominates once the menu is the real catalog. Production Code
Mode gives the model `search_tools` (and `mcp.search_tools` in scripts),
which this simulator does not. Adding it, with teacher data that uses it, is
the next fidelity step.

## 5. Family holdout (does it transfer?)

Retrained without the `encounter` and `world` families (853 examples, 2
epochs), then scored on all 200 held-out cases:

| family | base | holdout LoRA | full LoRA | gpt-oss-20b |
|---|---|---|---|---|
| world (unseen) | 0.01 | 0.56 | 0.67 | 0.46 |
| encounter (unseen, multi-hop) | 0.07 | 0.38 | 0.62 | 0.47 |
| all 200 | 0.168 | 0.684 [0.617, 0.743] | 0.752 | 0.639 |

The skill largely transfers to task types the model never saw. In-family data
still adds about 0.2 on the multi-hop chains.

## 6. Production tool schemas and late arms

- **Production schemas.** `cmsim -ditto-schemas` serves Ditto's production
  `search_memories` / `fetch_memories` definitions and result shapes and
  refuses a fetch without `ids`:

  | arm | bench schemas | production schemas |
  | --- | --- | --- |
  | 2B LoRA (v1) | 0.752 | **0.783** [0.725, 0.837] |
  | gpt-oss-20b | 0.639 | 0.627 |
  | Haiku 5.5 | 0.632 | 0.599 |

- **Same-stack base.** The base 2B on MLX scores 0.168 [0.124, 0.215]. The
  LoRA's paired gain over it is +0.584 [+0.516, +0.653].
- **Gold-free shortlist.** The 2B LoRA scores 0.330, against gpt-oss-20b
  0.284 and Haiku 0.258. The zero-shot 2B scores 0.124.
- **4B zero-shot.** 0.075. It writes Node code, as §2 describes.
- **Memorisation check.** Only 3 of 200 gold-free LoRA episodes called a
  tool outside the shortlist (Haiku: 4). The LoRA is not replaying memorised
  tool names.
- **Advisor.** With gpt-oss-120b as a one-check advisor, the LoRA scores
  0.762 and never asks for it; the base 2B asks in 21 of 200 episodes and
  scores 0.162. The teacher data had no advisor turns, so this does not test
  the Fast tools advisor shape.
- **v2: more data at equal compute did not help.** A v2 LoRA trained for 1
  epoch on bench plus production-schema teacher turns (2,342 examples, 585
  steps; v1 was 2 epochs on 1,188 examples, 594 steps):

  | arm | bench schemas | production schemas |
  | --- | --- | --- |
  | v1 | 0.752 | 0.783 |
  | v2 | 0.711 | 0.707 |

  Paired against v1 on production schemas, v2 is −0.075 [−0.128, −0.026].
  v1 already reads production signatures, so v1 is the model to test.

## 7. Caveats

- **One training run.** Run-to-run noise in the span PoC was about 0.09.
- **Teacher quality.** Training data is filtered teacher output, so the
  teacher's habits carry over.
- **Shortlist.** Gold-in-shortlist results overstate production; see §4.
- **Grading gaps.** No relay or catalog provenance gates. Under the v10+
  broker rule, Code Mode calls would need a provenance contract that
  attributes script calls to the model's `run_code` emission.
- **Serving mismatch.** Ollama arms are quantized, and MLX arms are bf16.
  The 2B base on MLX is in §6.
- **Ollama 500s.** About 2% of Ollama episodes hit an HTTP 500. They are
  excluded from n, and counting them as 0 moves the 2B to 0.185.
- **Synthetic distribution.** DittoBench cases are synthetic, so real Code
  Mode traffic still needs its own test. §5 and §6 are encouraging, but they
  stay inside the generator's world.

## 8. Product test path (2026-11-29)

- **Weights.** Private Hippius Hub repo
  `ditto/qwen35-2b-codemode-executor:v1` (merged LoRA, 4.3 GB). It was
  uploaded with a 7-day push-only key; the shared robot secret was not
  rotated.
- **Backend.** A draft PR in ditto-assistant/backend adds a `ditto_executor`
  Fast tools mode:
  - the executor writes programs, and `pkg/codemode` runs them;
  - every tool call inside a program passes the pilot's existing read-only
    validation;
  - the selected model answers;
  - operator settings fail closed.
- **Serving.** A draft infra PR adds an inert AWS stack: one g6.xlarge, vLLM
  with the `qwen3_coder` tool parser, Caddy with a bearer and a path
  allowlist. It goes through protected Terraform plan/apply.
- **Activation order.** Nothing is enabled. Activation is merge, protected
  apply, secrets, a canary, then explicit `chat_trajectory` user overrides.

## 9. A learned tool selector and executor v3 (2026-11-30, Lium GPUs)

§4 showed that tool discovery is the bottleneck: with the keyword (IDF)
shortlist, every gold tool is in the 16-tool shortlist in only 37% of cases.
`../tools_head/` trains a selector for it.

**Tools head.** Qwen3.5-0.8B with a LoRA, used as a contrastive bi-encoder.
- **Encoding.** Each tool is encoded on its own, so a user's connected apps
  change only the candidate set, never a tool's vector. Vectors can be
  cached by a hash of the tool definition.
- **Training.** 2,676 cases from seeds 1000–1063, 2 epochs, about 70 minutes
  on one RTX 5090. Negatives are same-app look-alikes, IDF confusions and
  random tools.
- **Held out of training entirely.** Six recurring apps: confluence,
  googledrive, jira, pipedrive, slack and teams. Their tools are absent from
  the training catalogs, and their cases are dropped.

| Selector (executor's held-out seeds, n = 186 cases with a gold tool) | All gold in 16-tool shortlist | Held-out apps (28) | Novel apps (7) |
| --- | --- | --- | --- |
| IDF keywords (today) | 0.371 | 0.357 | 1.000 |
| Untrained encoder | 0.231 | 0.143 | 0.286 |
| **Tools head** | **1.000** | **1.000** | **1.000** |

- **Leak check.** No held-out app's tool names appear in the training data.
  10 of the 200 eval prompts repeat a training prompt verbatim.
- **Why this is a ceiling for v18, not proof for production.** v18 prompts
  name the app ("in Jira", "to Slack"), and each app has only a few tools. A
  tool-discovery benchmark needs harder cases: requests that don't name the
  app, and more look-alike tools.

**End to end.** The executor (MLX, bf16) is driven with
`cm_run.py --shortlist-file`, the selector's shortlists, gold-free.

| Executor | Shortlist | Score [95% CI] | Pass |
| --- | --- | --- | --- |
| v1 | IDF (§4) | 0.330 [0.27, 0.40] | 0.32 |
| v1 | tools head, 16 / 12 / 8 tools | 0.651 / 0.655 / 0.676 | 0.60–0.62 |
| GLM-5.3-Flash (low reasoning) | tools head, 16 | 0.675 [0.61, 0.74] | 0.65 |
| v1 | gold forced in | 0.752 [0.69, 0.81] | 0.72 |
| **v3** | **tools head, 16** | **0.852 [0.80, 0.89]** | **0.82** |
| v3 | gold forced in | 0.829 [0.78, 0.88] | 0.80 |
| Mercury 3 (Vercel, reasoning none) | tools head, 16 | 0.597 [0.54, 0.66] | 0.53 |

- **Why v1 fell short with the tools head.** Even with every gold tool
  present, v1 lost 0.10 against gold-forced. The selector's shortlist holds
  plausible look-alikes (`search_web` or `calendar_search_events` next to
  `search_memories`). v1 was trained on IDF fills, which are mostly
  irrelevant, so it routed wrongly. Shrinking the shortlist did not fix it
  (paired +0.025 [−0.01, +0.06] at 8 tools).
- **v3 recipe.**
  - Teacher: GLM-5.3-Flash, MIT open weights, low reasoning; it rejects
    reasoning disabled.
  - Teacher data: 1,600 episodes on seeds 1000–1031 with the selector's
    shortlists, $0.65 on OpenRouter, 977 passing at ≥0.99.
  - Mixed with v1's teacher data: 3,933 per-turn examples, 2 epochs, the
    same LoRA recipe.
  - Training: about 90 minutes on one RTX 5090 (fp32, gradient
    checkpointing).
- **Result.** Paired against v1 with the same shortlists, v3 gains +0.201
  [+0.14, +0.26]. It beats its teacher because the teacher's episodes are
  filtered to passes and mixed with v1's: GLM is weak on decoy, connector
  and world cases, where v1's data covers it. v3 also improves with gold
  forced in (+0.077 over v1), so it lost nothing.
- **Weak spots.** `stale` (0.36, n = 4) and `schedules` (0.75, n = 4). Both
  are small families.
- **Artifacts (private Hippius Hub).**
  - `ditto/qwen35-tools-head:t08`: the adapter, its evals and shortlists.
  - `ditto/qwen35-2b-codemode-executor:v3`: merged weights.
  - `:v3-adapter`: the LoRA alone.
- **Against Mercury 3 (2026-12-01).** Mercury 3 is today's Fast tools
  planner, and its API ends on 2026-12-28. It ran as the executor on the
  same 200 cases and shortlists (`--model vg:inception/mercury-3`, Vercel AI
  Gateway, temperature 0.5, its minimum).
  - v3 leads by +0.254 [+0.19, +0.32] paired.
  - Mercury 3 takes more turns (4.6 vs 3.3) and more prompt tokens (9.4k vs
    5.7k per episode).
  - It costs $0.67 per 1k episodes at list price. Its p50 model time is
    2.8 s over the network; v3's is 4.1 s on an M-series Mac (bf16), about
    0.3 s per turn on an RTX 5090.
  - It trails most on decoy (0.50 vs 1.00), connector (0.64 vs 0.95) and
    world cases (0.39 vs 0.72).
- **Product consequence.** The live test should use v3 plus the tools head.
  The backend draft does not run the tools head yet; that is the next
  integration step.

## Reproduce

```bash
W=~/cpm-poc/cm                      # keep data out of /tmp; a reboot wipes it
cd services/dittobench-api
mkdir -p cmd/cmsim && cp ../../docs/research/cpm/codemode/cmsim/*.go cmd/cmsim/
cp go.mod $W/cmsim.mod && cp go.sum $W/cmsim.sum
go get -modfile=$W/cmsim.mod github.com/dop251/goja@v0.0.0-20260618133527-c9b2ea77db59 \
  github.com/omniaura/go-toolscript@v0.0.0-20260926160418-25e53390c176
go test -race -modfile=$W/cmsim.mod ./cmd/cmsim
go build -modfile=$W/cmsim.mod -o $W/cmsim ./cmd/cmsim && rm -r cmd/cmsim
$W/cmsim -seeds 42,7,1234,2026 -port 8765 &      # evaluation seeds
$W/cmsim -seeds 1000,...,1015 -port 8766 &       # training seeds

# Zero-shot local / OpenRouter arms (OPENROUTER_API_KEY from your secret store)
python3 -I cm_run.py --model qwen3.5:2b --seeds 42,7,1234,2026 --out runs/zs-2b.jsonl
python3 -I cm_run.py --model or:openai/gpt-oss-20b --seeds 42,7,1234,2026 --out runs/ref-20b.jsonl

# Teacher, data, LoRA (torch on MPS), merge, MLX eval
python3 -I cm_run.py --sim http://127.0.0.1:8766 --save-messages --model or:openai/gpt-oss-120b \
  --seeds 1000,...,1015 --out runs/teacher.jsonl
mlxenv/bin/python -I sft_build.py runs/teacher.jsonl --out sft/train.jsonl
uv run --project services/cpm-scorer python docs/research/cpm/codemode/sft_train_torch.py \
  --data sft/train.jsonl --out adapters/q2b --device mps
uv run --project services/cpm-scorer python docs/research/cpm/codemode/sft_merge.py \
  --adapter adapters/q2b/adapter --out merged/q2b
mlxenv/bin/python -I cm_run.py --mlx-path merged/q2b --model x --seeds 42,7,1234,2026 --out runs/ft.jsonl
python3 -I cm_table.py runs/*.jsonl --base runs/zs-2b.jsonl --by-category
```

**Mac safety:**

- Run one GPU job at a time. The mini kernel-panicked (watchdog) with MLX
  training beside two Ollama models.
- MLX cannot train Qwen3.5: its gated-delta Metal kernel has no VJP, and the
  ops fallback unrolls per token. That is why training uses torch.
