# CPM: open questions for ML review

Status: answered by ML review on 2026-11-22 (see
[ML review answers](#ml-review-answers-2026-11-22) at the end). Opened
2026-11-20. The CPM (`model_context`) track is built and
deployed with `mode = off`. It pays nothing until an owner-approved step after
P0-S ([competition-v1.md](competition-v1.md) §7, §9). These are the questions
where ML judgement changes the design. Each lists the evidence, the current
behaviour and the options we see. Please comment inline on this file.

Background: [competition-v1.md](competition-v1.md) (the contract),
[bittensor-compute.md](bittensor-compute.md) (where the scorer runs),
`services/cpm-scorer/`, `miners/cpm-starter-kit/`, and memo Part 0 in
[../sn118-model-competition.md](../sn118-model-competition.md).

## Q1. Within-season train-on-test (highest priority)

**Evidence.** Season seeds are
`sha256("dcpm-season:{season}:{k}:{season_open_block_hash}")` (§4.1). The
generator and the label exporter are public (§4.2). A submission screened
mid-season is queued straight into the current season. Platform's
`accept_screened` calls `enqueue_submission_run(session, row,
season.season)`, and nothing compares `commitment_block` with the season's
`open_block` (`apps/platform/ditto/api_server/model_context_competition.py`).

**Consequence.** Once a season opens, anyone can generate its exact cases and
gold labels, train on them, and submit. That model is scored on the data it
was trained on until the next rotation re-scores it on fresh seeds (§4.1).
During a season, the board and the ledger can reward memorising the test
set, not generalisation. This is distinct from the policy-legal overfit to the
generator distribution: here the test cases themselves are known.

**Options.**
1. Score a submission only on seasons that open after its commitment block.
   A mid-season submission waits for the next rotation. This costs up to
   `season_days` of latency.
2. Derive the seeds from a block hash after a commitment cutoff
   (commit-then-reveal). Every submission committed before the cutoff is
   scored together, and seeds reveal only after that.
3. Keep public seeds for practice, and add a private held-out seed per season
   that counts toward the score and is revealed at season close.

**Ask.** Which option, and whether three seeds per season is enough once the
seeds are hidden (see Q2).

## Q2. Score noise against spread (P0-S not run)

- **Score.** The mean over 3 seeds of
  `0.6 · recall@2048 · (1 − 0.5 · distractor_rate) + 0.4 · tool_recall@8`
  (§4.4).
- **Floor.** The unmodified base + `floor_margin` 0.01 (§4.5).
- **Payment gate.** None of the spread is measured. Emissions wait on P0-S
  showing that the spread is larger than the noise.

**Ask:**
- Is 3 seeds enough?
- Is a 0.01 margin above the base meaningful, or inside seed noise?
- What dethrone margin should rank 1 need?

The board currently ranks by score, then by commitment block, with no margin.

## Q3. Copying and leader fine-tunes

- **The gap.** Weights are public at submit (§3.1), and only exact
  `weights_sha256` duplicates are rejected (§3.3). Near-duplicate detection
  (behavioural and ΔW distance) is v2 and is only logged in shadow.
- **The attack.** A miner can take the public leader, fine-tune it lightly
  and outrank it on score.

**Ask:**
- Which near-duplicate measure is robust enough to enforce before the track
  pays: ΔW norm per layer, LoRA subspace overlap, or behavioural agreement on
  held-out cases?
- Alternatively, should rank 1 need a margin over any model it descends from
  (the same idea as #3309 for the harness track)?

## Q4. The v1 task and metric

- **Interface.** A pointwise yes/no relevance logit (§2.4), on Qwen3.5
  0.8B/2B (vision-language checkpoints used text-only). Candidates are
  truncated to 768 tokens and queries to 256. Packing is greedy to 2,048
  tokens of the base tokenizer.
- **Gold labels.** `v10_evidence_pair_ids` from the public generator
  (`export_cpm.py`).
- **Tool prerequisites.** The tool cases' `prerequisite_pairs` hold 56% of the
  relevant memory ids on v18 seed 42 (§4.2).

**Ask:**
- Does a pointwise interface cap what miners can show compared with a
  listwise one? The starter kit already trains listwise
  (`miners/cpm-starter-kit/train_lora.py`).
- Are the 0.6/0.4 and 0.5 weights sensible?
- Does the 56% prerequisite share let a model score by spotting the
  prerequisite pattern rather than by judging relevance?
- Does the 768-token cut hide evidence in long pairs?

## Q5. Determinism and portability of the scorer

The scorer needs bitwise-equal scores for the same weights, seeds and GPU SKU
(§2.4). Quorum in [bittensor-compute.md](bittensor-compute.md) §4.2 depends
on that holding across machines, not just across re-runs on one host.

**What the scorer pins today** (`services/cpm-scorer/cpm_scorer/model.py`):
- `torch.use_deterministic_algorithms(True)` and
  `CUBLAS_WORKSPACE_CONFIG=:4096:8`;
- SDPA's math backend, in bf16;
- a pure-torch Gated DeltaNet path. `fla`, `causal_conv1d` and `kernels` are
  refused because they change numerics, and the short convolution runs
  through `shift_causal_conv1d`.

**Ask:**
1. Will bits match across two L40S hosts with different drivers? The release
   image needs CUDA 13.2 (driver r595), but every L40S on Lium runs r580 (CUDA
   13.0). That means forward-compat libraries, or a rebuild against CUDA 13.0
   wheels. Either way, phase B0 must measure it.
2. Is the pure-torch DeltaNet path fast enough? The run time per submission is
   unmeasured, and it sets the compute cost.
3. Audits on another SKU compare scores within `audit_tolerance` (proposed
   1e-3). Recall moves in discrete steps: one packing flip changes
   recall by `1/|relevant|` for that case, divided by the number of cases. So
   1e-3 may be too tight for cross-SKU bf16. What tolerance, or which
   per-component check, would you use?

## Q6. Starter kit and the floor

The starter kit trains a LoRA with a listwise softmax loss on exporter data
(`miners/cpm-starter-kit/train_lora.py`). The contract also promises a
baseline adapter (§6.3), but **the kit does not ship one yet**: it holds only
the README and the trainer. Nobody has trained the kit on a GPU, so we do not
know whether it clears `floor(base) + 0.01` on fresh seeds.

**Ask:**
- Should we train and publish the baseline before season 1?
- Should that baseline, rather than the unmodified base, be the "beat this"
  floor?
- Are the trainer's defaults sensible: the listwise loss, the
  gradient-accumulation windows and the LoRA targets?

## ML review answers (2026-11-22)

An ML reviewer answered Q1–Q6 inline on the PR that added this file. This
section condenses those answers. The numbers are the reviewer's measurements
on v18 seeds with the scorer's metric code and pinned tokenizer.

**Later work.** Two later research drafts change how some answers apply:
- The span-v2 pivot (`span-v2.md`, added by #3607) replaces
  pointwise whole-memory ranking with span extraction over raw text. That
  removes the pointwise cap and the 768-token cut (Q4) for v2. v1 stays as
  specified.
- The recall study (`span-v2.md` §14, #3657) packs 0.971 of answers on the wide
  held-out set (0.927 at 4–8k) at about 130–140 tokens per packet. v1's top 3
  memories pack 0.779 at 467 tokens.
- §13 of `span-v2.md` also measures two independently seeded span models 0.013
  apart, which is the first fine-tune spread Q2 asks for, though for v2 rather
  than v1.

### Q1. Train-on-test: option 2, blocking for leaving shadow

- Use **commit-then-reveal from the chain**, not a Platform-held secret, so
  the seed stays verifiable:
  - Split a season into a commit window `[open_block, cutoff_block]` and a
    reveal at `cutoff_block + Δ`, with Δ past any realistic reorg.
  - Derive `seed_k = H("dcpm-season:{season}:{k}:{blockhash(cutoff_block + Δ)}")`.
  - Score only submissions with `commitment_block ≤ cutoff_block`.
  - A mid-season submission waits for the next reveal. With
    `season_days = 7` that wait is acceptable in shadow.
- Keep re-scoring the whole board at each reveal. A model then never sees its
  test seeds before they exist.
- **Avoid option 3.** A private held-out seed makes the score owner-attested.
  It also puts a secret on the scorer host, which any untrusted Lium host
  could leak.
- **Three seeds are enough** if the statistic is computed per case (about
  150 cases × 3 seeds ≈ 460 paired observations; see Q2). More seeds mostly
  add tool-scoring compute.

### Q2. Noise: 0.01 is about one standard error

**Measured** over 10 seeds:
- BM25 per-seed sd is 0.018, so a 3-seed mean has sd ≈ 0.010.
- Two similar rankers differ by a paired per-seed sd of 0.016, so the 3-seed
  paired SE is ≈ 0.009.
- The scorer is deterministic, so all of this is seed sampling.

**Recommendations:**
1. **Dethrone on a paired per-case bootstrap.** Resample (seed, case) units
   with the seed as the block. Require the one-sided lower bound of
   `score(challenger) − score(incumbent)` to be above 0 at α = 0.01, plus a
   minimum effect such as 0.005.
2. **Floor.** Apply the same test against the floor model at α = 0.05,
   instead of a fixed `+0.01`.
3. **BM25 reference arm.** Run it every season; it costs seconds of CPU and
   scores 0.55. If the unmodified base lands below BM25, the base is a
   meaningless floor.
4. **P0-S still needs GPU numbers.** Measure the base, the starter adapter,
   and 2–3 independently seeded fine-tunes. Their spread is the noise floor
   for copy detection (Q3) and for the margin.

### Q3. Copying: require a margin over the ancestor

Building on the leader is the point of public weights (R3.2). The rule
should be "a descendant must beat its ancestor by the Q2 dethrone test", so
detecting lineage is enough. Precedence follows the commitment block.

- **Weight space first (cheap).** For each earlier public submission A on the
  same base, compare per-module `ΔW = W − W_base`. For LoRA, use the effective
  `B·A·α/r`, because raw A/B are not identifiable. Flag S as a descendant
  when `‖ΔW_S − ΔW_A‖_F / ‖ΔW_A‖_F` is small and `cos(ΔW_S, ΔW_A)` is high,
  aggregated over modules.
- **Behaviour as a backstop.** Use Kendall τ of relevance scores on a fixed
  probe set. It catches full-fine-tune permutations that hide ΔW geometry.
  Independent good models also correlate, so treat it only as corroboration.
- **Calibrate both thresholds** on 3+ independently seeded starter-kit runs
  before enforcing.

### Q4. Task and metric

- **Pointwise.** It does cap the task: it cannot see redundancy,
  supersession or multi-hop complementarity. It is still right for v1, since
  it is deterministic and cheap and can be trained listwise. The oracle ceiling
  under the current packer is 0.964, so the cap does not bind yet.
- **Tool weight (0.4) mostly rewards a memorisable prior.**
  - Across 10 seeds the expected tools come from about 81 distinct names, out
    of 1,454–1,954-tool catalogs.
  - A query-blind prior (target frequency on seeds 101–107) gets tool
    recall@8 of 0.41–0.45 on held-out seeds. BM25 with the query gets
    0.34–0.40.
  - Options: widen the generator's target pool, report tool recall relative to
    the season's query-blind prior, or cut the weight to about 0.2 until the
    pool is wider.
- **Distractor weight (0.5) is almost inert, and its labels are noisy.**
  - Measured distractor rates are 0.007–0.05, so the multiplier stays at or
    above 0.975.
  - 35% of distractor span matches are numbers of three characters or fewer
    (#3571).
  - To make the term move, score it by rank instead, for example the share of
    distractor-bearing candidates ranked above the lowest gold pair.
- **Prerequisites are not a shortcut.** 55–59% of gold ids are tool-prereq
  pairs, but an oracle "prereq first, then BM25" ranker drops recall from
  0.66 to 0.42–0.46. Each seed has about 360 prereq pairs, and the model still
  has to pick the right one.
- **768-token cut.**
  - 4% of gold pair-occurrences (about 5% of cases) exceed 768 tokens.
  - Every candidate over 768 tokens is gold for some case. This is a generator
    artefact that the model can see as mid-sentence truncation.
  - 12–19 cases per seed have gold summing to more than B = 2,048, which is
    why the oracle tops out at 0.964.
- **Add an "as of" time anchor** to the template before v1 freezes (memo
  §I.2). Temporal and supersession cases cannot be judged without it, and
  adding it later needs a `cpm_score_version` bump.

### Q5. Determinism, speed and the audit check

1. **Drivers.** Kernel numerics come from the CUDA libraries in the image,
   not the driver. Forward-compat libraries on r580 should therefore match
   r595 on the same SKU if the same cuBLAS and kernels load.
   - B0 should compare one full seed's `scores_sha256`, not just the
     aggregate.
   - Record the torch CUDA backend settings and the cuBLAS version in the run
     JSON.
2. **Speed (estimate; measure it).** About 17M rendered tokens per seed, or
   about 70M per submission over 4 passes. That is roughly 45–90 min on an
   L40S at 25–30% bf16 utilisation, unless the pure-torch DeltaNet path is the
   bottleneck (likely).
   - The easy win is a shared prefix: compute the system prompt and query
     state once per case and batch only the documents, for about 1.5–2× on
     memory cases.
   - The prefix path changes the computation order, so it needs its own
     determinism check.
3. **Replace the scalar 1e-3 tolerance with an explainable-flip check.**
   - Compare per-case packed sets.
   - Accept a difference only where the swapped candidates' raw logits on
     the trusted run differ by less than ε.
   - Set ε from measured cross-SKU logit noise on the season's reference model
     (bf16 gives roughly 1e-2 relative).
   - Any flip outside ε is a real mismatch.

### Q6. Publish the baseline, and make it the floor

- **Train and publish the baseline before season 1.** Set the floor to
  max(base, starter baseline), so running the kit unchanged is not paid.
- **Fix `train_lora.py` first:**
  1. **Keep LoRA weights and AdamW state in fp32.** Casting the whole net to
     bf16 puts many lr-1e-4 updates below bf16 resolution. Run the frozen
     base under `torch.autocast(bfloat16)` instead.
  2. **Match the loss to recall@B.** `logsumexp(all) − logsumexp(pos)` is
     satisfied once any positive dominates, but cases average 3.6 gold pairs.
     Use a per-positive softmax against the negatives, or add a pairwise/BCE
     term.
  3. **Use harder, cleaner negatives.** Mine them from BM25 or the base
     model's top-k. Mask non-gold candidates that contain the answer string,
     which occur in 46% of cases (#3571).
  4. **Add held-out evaluation and a schedule.** Use warmup plus cosine, run
     `cpm-scorer score --limit-cases` on held-out seeds each epoch, and keep
     the best checkpoint.
  5. **Minor.** Log the window-mean loss, not the last group's.
- The other defaults look fine (rank 16, α 32, all allowed targets).
