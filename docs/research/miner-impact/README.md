# Measuring what miner work does for the Ditto product

**Status: proposal, not policy.** No receipt, payout or product setting changes because of this document. It contains no measured result.

A PoPI receipt today records that a miner's idea was accepted and merged. It does not record what the idea changed for people who use Ditto. This document says how to measure that, what a result would mean for a receipt, and what to publish so miners can check it.

## The number

Two quantities decide what a feature is worth, and both must be reported:

- **Effect:** the change in answer correctness when the feature is on instead of off, on questions where it does something.
- **Reach:** the share of real requests where it does something.

Product impact is effect times reach. A feature that fixes 20% of the questions it touches, but touches 1% of requests, moves the product by 0.2 points. A benchmark score alone hides this, because a benchmark can be full of questions that trigger the feature.

Reach is counted from production as totals only: how many requests ran the feature, how many had a changed result, and how many could not run it (switched off, or memories it is not allowed to read). No request content is needed.

## The experiment

Each feature gets its own off switch. The same build answers the same questions twice, on and off, with the same memories, reader model and prompt.

| Arm | Purpose |
| --- | --- |
| All on | Production as it is |
| All on except feature X | What we would lose by removing X. This is the number for the receipt |
| All off | Whether the whole set of features helps |
| All on, repeated | How much the answers move with no change at all |

Remove-one is the main contrast because it credits a feature only for what the others do not already do. If two features each look worthless but removing both hurts, they overlap: report the pair, and do not call either one useless.

### Metrics

| Metric | Role |
| --- | --- |
| Answer correctness, graded blind to the arm | Primary |
| Share of the needed memories in the results | Primary for retrieval features; needs no model calls |
| Added latency, median and 95th percentile | Limit: agreed before the run |
| Added model cost per turn | Limit: agreed before the run |
| Wrong answers on questions with no answer in memory | Limit: must not rise |

Retrieval recall is a filter, not proof. A feature that adds notes to a memory can improve answers without changing recall, and better recall can fail to improve answers. A receipt needs the correctness number.

Use at least two reader models that Ditto serves, because a strong reader can hide a retrieval gain. Grade with a judge checked against people on a sample from this test set. The existing [judge study](../../../services/dittobench-api/docs/longmemeval-benchmark/judge-study/) shows why: some judges silently score everything zero under the official settings.

### Sample size

On/off answers are paired, so only questions where the two arms disagree carry information. For 80% power at 95% confidence, the number of questions is about `7.85 × disagreement rate ÷ effect²`:

| Smallest effect to detect | 5% disagree | 10% disagree | 15% disagree |
| --- | --- | --- | --- |
| 5 points | 157 | 314 | 471 |
| 3 points | 436 | 872 | 1,308 |
| 2 points | 981 | 1,962 | 2,943 |

A few hundred questions cannot support a claim about a 2-point gain. For a narrow feature, first find the questions it touches, then sample enough of those, and scale the result by reach. Questions whose prompt is identical in both arms do not need a second model call: their true difference is zero.

Intervals are 95% bootstraps over questions. When several questions come from one person's history, resample people, not questions. With only a few people, say that the result describes those people and nobody else.

## The test sets

| Set | Contents | Who can see it | What it shows |
| --- | --- | --- | --- |
| Public | LongMemEval-S | Everyone | A result others can compare |
| Private synthetic | New questions written to match how people ask, not how DittoBench asks | Ditto; published after retirement | The receipt number |
| Team conversations | Direct Ditto conversations from team members with a written consent record | Ditto only, never published | Whether the synthetic result holds on real use |

DittoBench scores are reported beside these but never count as product evidence. Miners tune against DittoBench, so a gain there is expected.

Team conversations follow the rules already set for the [private evaluation](../sn118-model-competition.md): direct conversations only, no connected-app content, nothing another person wrote, and nobody's data without their own consent record.

### Keeping miners from fitting to the private set

1. **Freeze before the feature.** The set is committed before the submission's code is frozen, so neither can be fitted to the other.
2. **Return little.** Miners get the verdict and a rounded interval, never questions or per-topic scores.
3. **One attempt per merged feature.** Repeated attempts turn the private set into a training signal. A changed feature waits for the next set.
4. **Retire on a schedule.** Replace the set each quarter, or after 20 features, whichever comes first. Then publish the synthetic part.
5. **Watch the gap.** Report the gain on the public and private sets side by side. A gain that appears only on DittoBench or the public set is a sign of fitting.

## From merged feature to receipt

1. The feature merges behind an off switch.
2. Ditto publishes the run plan and the commitment to the test set (below).
3. The experiment runs on the build that production will serve.
4. The rule below gives the verdict.
5. Reach is counted for 14 days in production.
6. The receipt is minted with the effect, interval, reach, build and commitment attached.

The verdict is fixed before the run. The suggested smallest effect worth claiming is 2 points.

| Verdict | Rule for the 95% interval | What happens |
| --- | --- | --- |
| Improvement | Entirely above zero, and every limit is met | Mint. Turn on |
| No improvement | Includes zero, and entirely below +2 points | No product-impact receipt. Leave off or delete the code. Publish the result |
| Unresolved | Includes zero, and reaches +2 points or more | No claim. One larger run, with its size set in advance, then treat as no improvement |
| Harm | Entirely below zero | Turn off. Publish the result |

An interval above zero but with a mean below 2 points is a real, small improvement: say so with the number, and do not round it up. An improvement that breaks a latency or cost limit stays off until it is fixed.

About 1 in 20 useless features will have an interval that excludes zero by chance, half of them in the good direction. Publish how many features were tested, and rerun a surprising win on the next set.

## What miners can check

**Before the run**, publish:

- the commitment to the test set, from [`commit_set.py`](commit_set.py), and the number of questions per category;
- the run plan: arms, metrics, limits, sample size, verdict rule, reader and judge models, and the build's commit hash;
- a timestamp Ditto cannot move. A public git commit is the minimum. An on-chain commitment is stronger.

**After the run**, publish, for every feature tested and including those that failed:

- effect, interval, reach, latency, cost and verdict;
- one row per question with its position in the set and whether each arm was right, without the question. Anyone can recompute the interval with [`analyze.py`](analyze.py).

**On challenge**, a future block hash picks synthetic questions at random. Ditto opens those with their proofs, and anyone can run `commit_set.py verify`. Opened questions leave the set.

**After retirement**, publish the synthetic questions and their salts, so anyone can check the whole set.

### What this does and does not prove

| Claim | Evidence |
| --- | --- |
| The questions were not changed after the results were known | Proven by the commitment |
| The interval follows from the published rows | Anyone can recompute it |
| No failed feature was hidden | Only if every run plan is published first. A missing result is then visible |
| Ditto ran the build it named and reported the answers honestly | Not proven. It needs an outside auditor, or a run inside attested hardware |
| The questions represent real use | Not proven. The team set and an online test are the evidence |

The commitment uses a random salt per question. A plain hash would let someone confirm a guessed question. Team conversations are committed too, but are never opened in public; an auditor under agreement can check them.

The last step is an online test: keep a random share of consenting users on the version without the feature, and compare how often people have to correct Ditto or ask again. It is the only direct evidence of product value, and it needs far more traffic than the offline test.

## How other subnets show value

Read on 2026-12-23.

| Subnet | What it publishes | What SN118 can take from it |
| --- | --- | --- |
| [Zeus, SN18](https://github.com/Orpheus-AI/Zeus) | Miners commit a hash of each forecast on chain, then reveal it. Forecasts are scored against ERA5 weather records and a sample is public, with a [verification notebook](https://huggingface.co/datasets/orpheus-zeus/Zeus-API-forecasts/blob/main/trustless_verification_tutorial.ipynb) | Commit first, reveal later, and let anyone check the bytes. Zeus has an outside source of truth; Ditto does not |
| [Ridges, SN62](https://docs.ridges.ai/ridges/ridges-way.md) | Hidden, randomized problems, [three validators that must agree](https://docs.ridges.ai/scoring.md), and agent code published after it stops earning. Test names and logs stay hidden because miners had hardcoded them | Hide per-question detail. Independent runs that must agree |
| [Affine, SN120](https://affine.io/llms.txt) | Each challenger and the current best answer the same randomly drawn tasks. The task count is fixed before training, and scores use the paired differences and their variance. [Results are public](https://affine.io/public/evals.json) | The same paired design, with size fixed in advance and all results published |
| Chutes, SN64 | Sells inference, so its evidence is usage and revenue. [One outside review](https://ownyourmind.ai/tokenomics/chutes-bittensor-revenue-machine/) could check only the part that goes through OpenRouter | Outside usage is strong evidence, but only the part outsiders can see |

These subnets sell or score the miner's output directly. SN118 ports an idea into a larger product, so it has one more thing to prove: that the product got better because of the idea. None of the pages above reports an on/off test of a miner's contribution inside a customer product.

## Tools here

```bash
# Paired on/off analysis. The harness that produces runs.jsonl needs the product build.
python3 docs/research/miner-impact/analyze.py items.jsonl runs.jsonl --contrast all:no_feature_x --k 5 --margin 0.02

python3 docs/research/miner-impact/commit_set.py commit set.jsonl salts.json > commitment.json   # keep salts.json private
python3 docs/research/miner-impact/commit_set.py open set.jsonl salts.json ITEM_ID > opening.json
python3 docs/research/miner-impact/commit_set.py verify commitment.json opening.json

uvx pytest -q docs/research/miner-impact
```

## Decisions for the owner

1. Whether a receipt must carry a measured number before it is minted, and what happens to receipts already minted without one.
2. The smallest effect worth claiming, and the latency and cost limits.
3. Whether results that show no improvement are published with the feature's name.
4. Who can audit the private set.
5. Whether to run an online test on real users, and how they are told.
