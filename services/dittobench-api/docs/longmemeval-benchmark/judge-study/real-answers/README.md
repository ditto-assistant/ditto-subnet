# Judge panel on identical real answers

An independent check of the judge-substitution study one directory up. That
study judged constructed probes and kept only `hypotheses_sha256`, so verdicts
on real memory-system answers could not be compared. This directory does that
comparison.

## What was judged

1,000 real LongMemEval-S answers: the same 500 questions answered by two
memory systems, both with `google/gemini-3.1-pro-preview` as the agent.

- `prod`: Ditto's production agent (DittoBench run `7e06ca53`, backend `d13a6a7a`)
- `cpm`: the same agent with CPM v2 context packing (run `5af35a88`, backend `1887ee7c`)

The answer texts and the original GPT-4o verdicts (2026-12-14) are in
heyditto-stack PR #286 (`scripts/bench/cpm_longmemeval/results/e2e-dittobench/`).
`real_answers.jsonl` is in the probe format `run_judges.py` reads. `gold` is that
original GPT-4o verdict, not a human label. Question and answer text come from
`longmemeval_oracle.json` sha256 `821a2034…`, the same file as the main study.
All 1,000 questions matched it, with zero text mismatches.

## How

`run_judges.py` from the main study, unchanged. The same 9 models and three
settings (`@official`, `@noreason`, `@budget` = 1,024 tokens), 3 replicates,
75,000 calls in total. `drive.sh` is the exact invocation. Two arms were left
out because they rejected every call in the main study: `glm-5.3-flash@noreason`
and `minimax-m3.1-flash@noreason`. `mistral-large-4-0@budget` was also left out,
because the main study stopped it early.

`full.jsonl.gz` holds every per-call record. `python3 -I analyze_real.py
full.jsonl` reproduces `RESULTS-real-answers.txt`. Cost as reported by the
runner: $3.53 for official + reasoning-off and $8.15 for the 1,024-token setting.

## Findings

1. **The silent-failure result holds on real answers.** Under the official
   10-token convention, `qwen3.8-flash`, `deepseek-v4.1-flash` and
   `mistral-large-4-0` return empty content on 100% of calls. Each then scores
   both systems at **0.0%** and raises no error. `glm-5.3-flash` is 92.8% empty
   and scores 1.8 / 1.4. `kimi-k3` (37.2 / 37.2), `gpt-6-luna` (54.0 / 44.6) and
   `minimax-m3.1-flash` (60.6 / 52.8) degrade partially. Only
   `gpt-5.6-luna@official` is usable as-is: 95.7% agreement with 4o, κ 0.849.
2. **Once a model emits an answer, it agrees closely with 4o on identical
   answers.** Every reasoning-off or 1,024-token arm agrees with
   GPT-4o@official on 95.6–97.5% of answers (κ 0.848–0.912). The best are
   `glm-5.3-flash@budget` (97.5%, κ 0.912), `kimi-k3@noreason` (97.2%, 0.905)
   and `qwen3.8-flash@noreason` (97.2%, 0.899). Agreement on these real answers
   is lower than on the main study's probes (e.g. qwen@noreason κ 0.957 there,
   0.899 here).
3. **The system comparison survives every working judge.** 4o@official scores
   prod 88.4 vs CPM 77.2 (+11.2). Each of the 15 working arms ranks prod above
   CPM, with a gap of +10.4 to +12.0 points. Absolute scores move more: prod
   ranges 86.4–90.2.
4. **GPT-4o is reproducible here.** Two days apart, with the same answers and
   prompts, 4o@official agrees with its own earlier verdicts on 99.4% (κ 0.979).
   Its across-replicate instability is 0.6%. Raising the budget to 1,024 tokens
   or sending `reasoning: false` changes 4o's verdicts on only 0.6% and 0.2% of
   answers.
5. **On real agent answers, the off-by-one clause barely moves anything.** On
   the 266 temporal-reasoning answers, every working arm disagrees with 4o on at
   most 10, split both ways. The clause-conformance gap in the main study is
   real for answers built to trigger it. Production-style answers from this
   agent rarely trigger it. That makes it a question of how often the condition
   comes up, not a property of the judge.
6. **Provider behaviour changed since the main study.** `mistral-large-4-0@noreason`
   ran with 0% errors in the main study. It now fails all 3,000 calls with
   HTTP 400: "reasoning_effort none is not supported". A judge configuration is
   not stable over time even with an unchanged request body.

## Limits

- `gold` here is GPT-4o's own verdict, so these numbers measure agreement with
  the incumbent, not correctness. Human labels are a separate, blind step.
- One agent model and two memory systems from one codebase, with an 83% yes
  rate. A weaker system would put more answers near the decision boundary.
- Scores in finding 3 are on the 500 paired questions with all three replicates
  labelled. Arms whose calls are all empty are still "complete" (an empty answer
  is labelled "no"). That is the silent-failure path and is reported as such.
