# DittoBench generator competition

The generator competition is the counterbalance to the agent competition.
Agent miners are paid for harnesses that answer DittoBench cases. Generator
miners are paid for **generators**: programs that keep producing cases the best
agents still get wrong. Cases that split the top agents are the benchmark's next
frontier, so the two competitions push each other. Agents must keep
generalizing, and generators must keep finding new blind spots as agents close
the old ones.

This document is the design. The contract lives in
`research/dittobench-datagen/challenge` and `genrun`; each layer below names the
component that owns it.

## Goals and non-goals

Goals:

- Pay for generators whose cases are **valid**, **solvable**, and
  **discriminating** (some strong agents solve them and others do not) on seeds
  nobody sees in advance.
- Also pay for **frontier** cases: valid cases no current agent solves. An
  agent solving a case proves it is valid, but every agent failing it does not
  prove it is broken. Frontier cases are proven valid by a second witness (see
  "Frontier cases").
- Keep evaluation cheap: generation is CPU-only, with no model, so running a
  generator costs seconds of CPU. The only expensive part is running agents
  on its cases, and that runs on validators through the same ticket and
  inference path the agent competition already pays for.
- Make every rule a generator is judged on reproducible locally and
  deterministic (no LLM judge, no clock). The frontier oracle is the one model
  in the loop. It answers questions like any agent and is graded by the
  production grader; it never judges. Its replies are recorded with the
  digest of the context they answered, so a round's score stays reproducible
  from its stored inputs.
- Resist the obvious exploits:
  - unanswerable or ambiguous "gotcha" cases
  - answers baked into a colluding agent
  - copying another miner's generator
  - a generator that ignores its seed and replays one good pack
- Ship weight-zero first, like the coding and router tracks.

Non-goals for v1:

- Inference inside generators. DittoBench's own datagen uses none, and that is
  the point: a model call would make generation slow, costly, and
  nondeterministic.
- Languages other than Go. One pinned toolchain keeps the build reproducible
  and the sandbox small. DittoBench datagen and this contract are Go, so a
  generator can import the contract types directly.
- Tool-call cases. v1 is memory recall only. Tool cases need validator-served
  fixtures that a generator cannot author safely.
- Folding generator cases into the agent benchmark's weights automatically.
  Rounds rank agents in shadow; a benchmark built from the matrix is a later
  bench version (see "Rollout").

## Why generator code, not uploaded packs

An earlier draft had miners upload packs (the generator's output) instead of the
generator. Packs need no sandbox, but they let a miner see every case before
submitting. That makes three exploits cheap: pre-screening cases against a
friendly agent, hand-writing a small pack, and colluding on answers. Packs are
also spent once they have run.

Submitting the program fixes all three. The scorer chooses fresh 32-byte seeds
when it runs a generator, so nobody, including the miner, knows the cases in
advance. A generator is scored on several seeds and re-run on new seeds against
the current panel every rescore interval. A winning generator is also a lasting
asset: it can produce fresh cases for any future seed, so it can become a
DittoBench family.

Generators are CPU-only, so this costs very little. A build is a few seconds of
`go build`, and a generation run is milliseconds to seconds.

## The generator program (contract `dittobench-generator/v1`)

Defined in `challenge/generator.go` and `challenge/archive.go`.

**Source archive.** A gzip-compressed tar of a Go main module. It may hold at
most 4 MiB compressed, 32 MiB expanded, and 4,096 files. The archive must
contain:

- only regular files and directories, with clean relative paths (no links,
  devices, absolute paths, or `..`)
- `go.mod` at the root, with a `go` directive no newer than the builder
  (`go 1.27.3`)
- the main package's `.go` files at the root
- `vendor/` with every dependency, if `go.mod` has any requirements, because the
  build has no network

`challenge pack` (and `ditto generator package`) writes this archive
deterministically. It vendors into a temporary directory, so the miner's
checkout is never modified. The archive digest (`challenge.Digest`) is what the
miner signs. The **tree digest** (`challenge.TreeDigest`, SHA-256 over
`path NUL sha256(content) LF` in path order) identifies the files regardless of
tar order, timestamps, permissions, or compression. Platform refuses a tree
that was already uploaded, whoever uploads it.

**Build.** The scorer builds the module with `go build -trimpath` in the pinned
`golang:1.27.3` image. The build runs with:

- `CGO_ENABLED=0`, `GOPROXY=off`, `GOTOOLCHAIN=local`, and `-mod=vendor`
- `--network=none` and a read-only root filesystem
- all capabilities dropped and an unprivileged user
- 2 GiB of memory and 2 CPUs
- a 5-minute limit

**Run.** The scorer runs the static binary in pinned distroless (`static`)
with:

- `--network=none` and a read-only root filesystem
- all capabilities dropped and an unprivileged user
- 1 GiB of memory, 1 CPU, and 64 processes
- a 60-second limit per seed

It writes one `GenerateRequest` to stdin:

```json
{"contract": "dittobench-generator/v1", "seed": "<64 hex>",
 "miner_hotkey": "<ss58>", "cases": 32, "grading_bench_version": 13}
```

That is the request of every v13 round, byte-identical to the original
contract. A round frozen at v14 (and qualification while rounds open at v14)
adds the grading policies it accepts:

```json
{"contract": "dittobench-generator/v1", "seed": "<64 hex>",
 "miner_hotkey": "<ss58>", "cases": 32, "grading_bench_version": 13,
 "grading_bench_versions": [13, 14]}
```

`grading_bench_version` is the oldest policy the request accepts: the baseline
(13) while the round's two-version window holds it. A version-aware
generator declares the newest accepted policy it supports in the pack
(`req.NewestAccepted(supported)`). A generator built before v14 ignores the new
field and emits a v13 pack, which a v14 round accepts. If the v14-offering
request fails (a strict decoder that rejects unknown fields, a crash, or an
invalid pack), the scorer retries that seed once on the original v13 request and
records why in `legacy_retry`, so no generator that works at v13 loses its
column to the upgrade.

and reads one pack from stdout (at most 4 MiB). Stderr is diagnostic only. The
pack must be a pure function of the request. `GenerateRequest.Rand()` is a
convenient seeded source.

**Determinism.** The scorer re-runs the first seed and requires byte-identical
output. A generator that reads the clock or the environment, or iterates a Go
map into its output, is rejected as `nondeterministic`.

## The challenge pack (contract v1)

A generator's output, defined in `challenge/pack.go`. A pack contains:

- `contract`: `"dittobench-challenge-pack/v1"`.
- `grading_bench_version`: the memory grader policy every case is graded
  under, from `challenge.SupportedGradingBenchVersions` (13 or 14) and accepted
  by the request. A case cannot pick another policy than its pack (its own
  `bench_version` must be omitted or equal). A v14 pack is graded by the v14
  policy (rendered reply text, number punctuation bounds, percent claims) and
  must also pass the v14 answer-text rule (`v14_rendered_text`): every graded
  answer form, distractor, and dump-guard entry must read the same as rendered
  text, since the v14 grader strips markdown from the reply before matching.
- `miner_hotkey`: must equal the request's.
- `generator`: name, version, and `seed`, which must echo the request's seed.
- `memory_waves`: the haystack. These are ordinary `protocol.SeedRequest` waves
  (up to 4 users, 8 waves, 2,000 pairs).
- `cases`: exactly the request's `cases` count of `protocol.MemoryCase` values,
  8 to 80 (`challenge.MaxCases`). Each case adds `user_id`, `run_after_wave`,
  and `evidence_pair_ids`. The request's count is Platform's `cases_per_seed`,
  which operators can raise between rounds; a generator that cannot fill it
  fails its next seed and is rejected, so a generator should fill 80.

A case's identity across packs is its **fingerprint**: the SHA-256 of its
normalized question, gold answer, and list items.

## Validation (`challenge.ValidateGenerated`)

Validation is deterministic and runs every rule, so a miner sees every problem
in one pass. A pack is accepted only with zero issues.

| Rule | What it rejects |
|---|---|
| Binding | The seed, hotkey, or case count differs from the request. |
| Schema and bounds | Bad IDs, timestamps, sizes, unknown fields, trailing data, more than 4 MiB. |
| Allowed kinds | Anything but `value`, `number`, `money`, `date`, `direction`, `list`, `ordered_list`. Stance, decline, clarify, and absence answers cannot be grounded, so they are where unanswerable gotchas would hide. |
| Unsupported fields | Bait tools, twins, grounding tokens, slot lexicons. These select scorer machinery or grader leniency a pack cannot supply. |
| Evidence | Every case names 1 to 8 evidence pairs. Each must be seeded in the same user's memory at or before `run_after_wave`. |
| Grounding | Every accepted answer item (the grader's own `ClaimAlternatives`) appears in the evidence text. Money also matches `1,620.00`, `1,620`, and `1620`. |
| Leakage | No answer item appears in the question. |
| Gold passes | The production grader scores the gold answer 1.0, and each `accept_any` alternative scores at least 0.5. |
| Trivial answers fail | An empty answer, an abstention, and a verbatim echo of the question each score below 0.5. |
| Distractors fail | Every `distractor_answers` and `forbidden_answer` scores below 0.5. |
| Memory dump fails | A response that recites the user's entire visible memory scores below 0.5. A case therefore needs interference (a decoy fact that is itself in memory), so credit requires choosing the right fact. |
| Duplicates | Two cases in one pack share a fingerprint, or ask the same normalized question of the same user. A repeated question has no single right answer. |

One invalid pack on any seed rejects the generator. A generator has to work on
every seed, not just the ones its author tried.

## Qualification (`genrun.Evaluate`)

Qualification is the gate a generator passes before it can hold a round
column. The scorer:

1. Builds the source once.
2. Runs each of the run's secret seeds (`seeds_per_run`, 2 by default).
3. Validates each pack against its request.
4. Runs the current **probe seed**, an extra secret seed that is generated and
   validated but never shown to agents (see "Copies").
5. Re-runs the first seed to check determinism.

A build failure, crash, timeout, invalid pack, invalid probe, nondeterministic
output, or behavioral copy is the generator's fault. It rejects the submission,
with the reason recorded. Sandbox failures (Docker unavailable, a host I/O
error) are the scorer's fault. They are never reported, the lease simply
expires, and the run is retried on new seeds.

A generator that passes is **qualified**.

## Rounds: the agent × generator matrix

Generators are scored against agents in **rounds**. A round is keyed on the
chain's own epoch counter: each round opens at a recorded first
`SubnetEpochIndex` and spans `epochs_per_round` epochs (4 by default). The
next round opens where the previous one ends, one index later:

```
first_epoch(r + 1) = first_epoch(r) + epochs_per_round(r)
```

Before any round existed the index was `SubnetEpochIndex // epochs_per_round`.
A cadence change sets the length of rounds committed after it and never
renumbers: indexes keep increasing, so rounds that already ran stay earlier
for closing, revealing and the ledger.

`SubnetEpochIndex` counts every subnet epoch the chain fires. It survives tempo
changes and deferred or owner-triggered epochs, and it is the same counter the
epoch-pinned validator ledger keys on. So a round opens and closes on a Yuma
epoch boundary, and every validator folds the same generator ledger.

### Seed: commit, then reveal

The seed has to be unpredictable to miners, who know their own generator's
source and could otherwise precompute its cases. It also has to be
unpredictable to Platform, which must not be able to grind it.

1. **Commit.** While round `r − 1` runs, Platform draws round `r`'s 32-byte
   secret and publishes `commitment = RoundCommitment(r, secret)` =
   `sha256("dittobench-generator-round-commit/v1" ‖ 0 ‖ u64be(r) ‖ secret)`.
   The commitment goes on Platform and, when `onchain_commitment` is set, on
   chain as a Commitments `set_commitment` of `dgr1:{r}:{commitment}`.
   Validators publish the on-chain copy, not Platform. Platform elects up to
   three fresh validators that advertise `round_commitments`, in a stable
   per-round order (`sha256("dittobench-generator-round-publisher/v1" ‖ 0 ‖
   u64be(r) ‖ hotkey)`, lowest first). Each elected validator calls
   `set_commitment` from its own Pylon identity, reads its commitment back, and
   reports the block. A failed or silent validator hands its place to the next
   one in order. Publication is best effort: a round opens whether or not any
   validator confirmed it.
2. **Open.** At round `r`'s epoch boundary, Platform derives
   `seed = RoundSeed(r, secret, open_block_hash)`, using the hash of the block
   the epoch fired at. That block did not exist when the secret was committed.
3. **Reveal.** `privacy_window_rounds` (6) subnet epochs after the round
   opens, once it is scored or void, its secret, seed, and dataset digest
   become public. The window counts epochs, not rounds of the current cadence,
   so its wall-clock length survives an `epochs_per_round` change. Anyone can check the secret
   against the commitment and recompute every case.

A round that was not committed before its first epoch never opens; it is void.
Each column runs on its own seed, `RoundColumnSeed(seed, column)`. So the
public default generator can fill several columns without repeating cases. The
derivations are pinned by `challenge/testdata/round_vectors.json`, which
Platform's port replays.

### Columns and panel

When a round opens it freezes:

- **Counted columns** (`counted_columns`, 5). These go first to the best
  qualified generators by latest round score, then to qualified generators that
  have never held a column. The **public default generator** fills whatever is
  left; it is owned by nobody and never appears on the ledger. One column per
  owner.
- **Challenger columns** (`challenger_columns`, 1). These go to qualified
  generators that have never held a column. They are scored as generators but
  never move an agent, so a new generator qualifies against the top agents
  without affecting them. `challenger_columns` is a minimum: while it is above
  zero, every template family with a generator waiting gets one challenger
  column, up to the round's 8 columns. A generator qualified before a round
  opens is measured in that round unless the round is full. An owner still
  holds one column, so one miner's batch drains one build per round. Spare
  challenger columns go on down the queue (a family's next build, under
  another owner), then re-measure the next-best scored generators.
- **The panel.** This is the top `panel_size` agent owners from the ledger
  validators fold, plus `reference_agent_ids`: subnet-run baselines, each
  counted as its own independent solver. An agent the round lane could not
  run (not `scored` or `live`, so banned, rejected, quarantined or held for
  review; a banned miner hotkey; no screened image) is skipped, and the next
  eligible ledger owner takes its seat, still one agent per owner.

### Bench contract

Each round freezes one bench version when it opens, recorded on the round row
(`generator_rounds.bench_version`, like `cases_per_column`). Every later step
runs at that version: the panel tickets are the agents' `(agent, version,
validator)` rows, leases go only to validators whose scorer is verified for
that version and whose round mode runs it, the generate work, the job, and the
scorer run carry it, and a v13 round keeps the V13 scorer-cohort pin. A round
opened under one version finishes and is scored under it even if another
version activates mid-round.

At opening, Platform (`choose_round_bench_version`) picks:

1. the active benchmark version, when it is a **round contract**, the live
   generator scorer lists it in its advertised `grading_bench_versions` (none
   advertised is v13-only), and enough validators can run a round at it: at
   least `min_round_validators` (default 3) when it is newer than the version
   the previous round froze, else one;
2. otherwise the newest round contract below the active version that passes
   the same checks, recording why on the round (`generation.bench_contract`;
   below quorum, rounds stay on the previous round's version);
3. otherwise nothing. When validator capacity is the only blocker (no
   validator, or too few for the quorum, can run any candidate the scorer
   grades, usually because heartbeats are missing, stale or mid-update at
   that tick), the round stays committed with a `generation.open_deferred`
   record and each later tick of its opening epoch retries for up to 10
   minutes (`ROUND_OPEN_CAPACITY_GRACE`). It opens on the same seed, since
   the seed binds the opening epoch's boundary block. After the grace, or if
   the epoch ends first, it is void with an `infra:` reason. Any other
   blocker voids it at once with the reason.

A void round scores no generator, so a challenger that held its challenger
column is still unscored and keeps first claim on the next round's
challenger column.

The quorum mirrors the agent competition: a bench version takes emission
authority only once each priority-cohort position holds `SCORING_QUORUM` (3)
desired-version scores, one per distinct validator
(`apps/platform/ditto/db/queries/benchmark_rollout.py`,
`rollout_cohort_score_complete`). See
[tandem-upgrades.md](tandem-upgrades.md) "Round switch quorum".

The round contracts are `GENERATOR_ROUND_BENCH_VERSIONS` (Platform and
validator `api_models/generator_round_validator.py`): 13 and 14, the pack
grading policies `challenge.SupportedGradingBenchVersions`. The round version
is the agents' runtime contract; the grading policy is per column:

- A round at version N accepts packs graded at the supported policies in its
  two-version window, N and N-1 (`challenge.GradingBenchVersionsThrough`,
  `challenge.GradingPolicyWindow`; Platform `accepted_grading_versions`). With
  policies {13, 14} that is both; once policy 15 exists a v15 round accepts 14
  and 15 only. Each column's request lists them, each column's pack declares
  one, and the validator grades every case at its pack's declared policy. A v13 round accepts only v13, so its
  requests, packs and grading are byte-identical to the original contract.
- In a v14 round, a v14-aware generator's column grades at v14 and a generator
  built before v14 keeps a v13 column. Neither is excluded. Credit is
  per-column discrimination among the same panel, so columns graded under
  different policies never compete on a shared scale.
- Platform rejects a generation result whose column declares a policy the
  round does not accept, and records each column's declared policy (and any
  `legacy_retry`) in `generation.columns`. dittobench-api refuses a round
  dataset with such a column (`challenge.CheckRoundGradingVersions`).
- Qualification requests the round contract rounds open at now (the active
  version's round contract, before validator capacity), capped at the newest
  one the polling scorer advertises, so a generator qualifies on the policy it
  will emit in rounds. V14 activated on 2026-10-28, so that is now v14 for a
  scorer that lists 14 (before activation it was v13).

Capability routing. dittobench-api's `generator-round-v1` mode advertises
`generator-round-bench-<n>` for every supported policy. The validator forwards
the set (capped at its own round contracts and its scorer's verified versions)
as `scorer_benchmarks.generator_round_bench_versions`. Platform leases a round
at version N only to a validator whose set contains N; a scorer without any of
these features is treated as the original v13-only round mode. The generator
scorer advertises its grading policies the same way, explicitly
(`grading_bench_versions` on every work poll, `challenge-scorer/6`); one that
advertises none is matched as v13-only, never inferred from its version
string, so rounds stay at v13 until a scorer that lists 14 is live.

V14 activated at 2026-10-28 01:28:21 UTC, so rounds now open at v14: they do
whenever `min_round_validators` validators can run a v14 round and the
generator scorer grades v14, and fall back to v13 (with the reason) otherwise.
At 01:51 UTC `preview_generator_round` froze bench 14 for the next round
(epoch 25988) with no reason: 5 v14-capable round validators against a quorum
of 3, and the scorer grading [13, 14]. A version joins
the round contracts only with all three of:

- a pack grading policy at it (`supportedGradingBenchVersions` in
  `challenge/pack.go`, its validation rules, and the generator request);
- the scorer round mode running it, advertised as
  `generator-round-bench-<n>` so Platform does not lease it to older scorers;
- the version added to `GENERATOR_ROUND_BENCH_VERSIONS`.

`ditto/tests/test_bench_version_pins.py` fails if the tuple and the Go pack
policies disagree, and (operator policy: one number for both competitions) if
any bench version a rollout can target from v13 on, a shipped Platform
benchmark contract or a validator-supported version, has no pack policy of the
same number.

### Execution

1. The scorer runs every column generator on its column seed. It encodes the
   valid packs into one canonical **round dataset**
   (`challenge.EncodeRoundDataset`).
2. A miner generator that qualified but fails on its round seed is rejected:
   generators must work on every seed. A failed default-generator column is
   only dropped.
3. Validators run each panel agent on the round dataset. Platform re-leases the
   agent's own ticket row at the round's bench version with purpose
   `generator_round`, on idle capacity left after canonical work and
   continual retests.
4. The validator runs dittobench-api's `generator-round-v1` mode: the screened
   image, ticket inference, and the production memory grader, one column at a
   time.
5. The validator posts signed per-case results. A failed run is handed back
   without charging the agent anything.
6. A panel agent that becomes ineligible while the round runs is dropped:
   its live lease is expired, it is never leased again, and its result, if
   any, is left out of scoring. Nobody takes its seat, so the panel stays
   frozen. The round is void as soon as fewer than `min_panel` agents remain
   seated.
7. The round closes when every seated panel agent reported, or when its last
   epoch ends. It is void with fewer than `min_panel` results from seated
   agents (`insufficient_panel`), or with fewer than `min_panel` results that
   answered at least one case (`insufficient_answered_results`). A run that
   faulted every case is an infrastructure failure, not an answer: with only
   such results every case would be unsolved and every column would score 0.
   A void round is never scored and never replaces a generator's ledger
   score.

### Unchanged rounds are skipped

With `skip_unchanged_rounds` (on by default), a round is `skipped` when it
opens if it would only repeat the last scored round. That means the same
generator columns (submission ids and source digests, counted or challenger),
the same panel agents and champion, the same bench version and column size,
and the same score parameters. The last scored round must also be a complete
measurement: every column generated, no panel agent dropped, and every seated
agent reported. A skipped round generates nothing and leases no panel runs, so
it spends no inference. Its `generation.skipped_unchanged` names the scored
round it carries forward.

The ledger keeps paying that scored round's column scores. Each skip dates
them afresh for `window_days`. A skip never revives a scored round that has
already left the window.

An upload, a new or retired qualified generator, a panel change, a crown
change, or a policy change makes the next round run. Dueling seasons still
open on the skipped round's open block.

## Scoring (`challenge.ScoreCases`, `challenge.ScoreRound`)

`challenge.ScoreRound` scores the whole matrix.

**Generators.** Each column is scored with `ScoreCases` against the whole
panel. The column owner's own agents never count. Columns claim their
fingerprints in order, so a later column repeating an earlier column's cases,
or a case an earlier round holds, scores as a duplicate.

For each case, the eligible agents are those not owned by the column's owner
and with an unfaulted result. Over those agents:

```
solvable       ⇔ solved (score ≥ 0.5) by ≥ min_solver_owners distinct owners
trivial        ⇔ solvable ∧ solved by every eligible agent
discriminating ⇔ solvable ∧ ¬trivial
frontier       ⇔ ¬solvable ∧ attested valid ∧ frontier_weight > 0
unsolved       ⇔ ¬solvable ∧ ¬frontier
credit         = (1 − mean score) × (1 + champion_bonus · [champion failed])
                 × (frontier_weight if frontier, else 1)
```

For one column's pack, with `n` cases, `dup` duplicate cases and `u` unsolved
cases (frontier cases are not unsolved):

```
column score = Σ credit / ((1 + champion_bonus) · max(n, cases_per_seed)) × (1 − u / (n − dup))²
```

A generator's ledger score is its latest *scored* round column score within
`window_days`; void rounds never count. A skipped round extends its source
round's freshness without adding a score. The ledger pays **one entry per
owner**, keyed by the same `owner_key` that seats one column per owner: the
owner's most recently scored column, whichever hotkey it is on. An owner's
other hotkeys earn nothing from older rounds.

**Agents.** Agents are ranked **pairwise-neutral**. Agents A and B are
compared only on cases of counted columns owned by neither A's owner nor B's
owner, and only on cases neither faulted. A wins the pair when its summed
score difference over those cases is positive. An agent's pairwise score is
`(wins + ties/2) / opponents`. Ties break on the mean over columns no panel
owner owns (the common cases), then on agent id. Standings are published per
round; in shadow they move no weight.

The shipped parameters are:

| Parameter | Value |
|---|---|
| `min_panel` | 3 |
| `min_solver_owners` | 2 |
| `solve_threshold` | 0.5 |
| `champion_bonus` | 0.5 |
| `cases_per_seed` | 16 (8..80; production runs 32) |
| `epochs_per_round` | 4 |
| `counted_columns` | 5 |
| `challenger_columns` | 1 |
| `privacy_window_rounds` | 6 |
| `min_round_validators` | 3 (validators able to run a newer bench version before rounds switch to it) |
| `frontier_weight` | contract default 0 (off); Platform operator default 1.0 once the oracle lane is live (see "Frontier cases") |

### Round size and timing

`cases_per_seed` is the exact case count of every qualification seed and every
round column, and the score's `target_cases`. Its cap is 80 so that about 70
per column over 5 counted columns gives a round the ~350 memory cases a
canonical bench v13 run has. The limits that bound a round at that size:

| Limit | Value | Where |
|---|---|---|
| Cases per pack | 8..80 | `challenge.MaxCases`; Platform `MAX_CASES_PER_SEED`; Backroom schema |
| Columns per round | 8 | `challenge.MaxRoundColumns`; Platform `MAX_COLUMNS` |
| Cases per round job | 640 (8 x 80) | `MAX_ROUND_CASES` in the validator and Platform round models |
| Round dataset | 32 MiB | `challenge.MaxRoundDatasetBytes`, the validator's private dataset fetch |
| Pack | 4 MiB, 2,000 pairs | `challenge.MaxPackBytes`, `challenge.MaxPairs` |
| Generation | 60 s, 1 GiB, 1 CPU per seed | `challenge.GenerateTimeoutSeconds`, `genrun.DefaultLimits` |
| Round ticket | 90 minutes | Platform `ROUND_TICKET_TTL` |
| Lease cutoff | 20 min, or 5 min + 4 s per round case | Platform `round_lease_cutoff` |

A panel run is one sandboxed agent answering every column in turn. Measured
lease-to-result times: about 3.3 minutes for 80 cases (5 x 16), and 4.3 to 6.0
minutes for the five panel runs of a 128-case round (4 x 32). That fits about
80 s of fixed work plus 1.5 s per case, with the slowest run at 2.8 s per case
all-in. A 350-case round (5 x 70) therefore takes about 10 to 16 minutes per
panel run. That is well inside the 90-minute ticket and the validator's
15-minute no-progress guard, since progress advances after each column (~70
cases, 2 to 3 minutes). Its lease cutoff is 5 min + 350 x 4 s ≈ 28 minutes. A
one-epoch round (~72 minutes) spends ~2.5 minutes generating, so it still leases
panel runs for about 40 minutes. Round 25948's packs were ~5.8 KB per case, so a
350-case dataset is ~2 MB, far below the 32 MiB cap.

Two gates protect a rollout of a larger size:

- **Validators.** The scorer advertises `generator-round-max-cases-80` and the
  validator forwards it as `generator_round_max_cases`. Platform leases a round
  only to validators whose value covers its largest column. A validator from
  before this change advertises nothing and is treated as 32, the column its
  job model accepts, so it is offered no larger round instead of stranding the
  panel agent on a job it refuses.
- **Generators.** Raising `cases_per_seed` rejects, at its next round seed,
  every miner generator that cannot fill the new size. Forks of the starter kit
  from before this change stop at 32 (or less), and generators vendor the
  `challenge` package, so one built against the old 64-case contract refuses a
  larger request. Announce the change before applying it. The current starter
  kit (version 4) fills 80, so the public default generator keeps its columns
  once it is re-registered.

Why each term is there:

- **Secret, committed seeds** mean neither the miner nor any agent knows a case
  before the round opens, and Platform cannot choose the seed either.
- **Pairwise neutrality** is the answer to miners who mine both sides. A
  generator's column is excluded from every comparison its owner's agent takes
  part in. So a generator cannot lift its owner's agent, and cannot sink a
  rival relative to that agent either.
- **Solvability needs two independent owners.** A miner who shares a
  generator's families with their own agent makes a case solvable for one
  owner, which is not enough. The generator's own agents never count, and
  reference agents count as independent solvers that colluding miners cannot
  fake.
- **The squared solvability factor** is the counterweight to the incentive to
  "defeat" agents with broken cases. If half a pack's cases are unsolved, the
  pack keeps at most a quarter of its credit.
- **Trivial cases earn nothing.** They do not move the frontier.
- **The champion bonus** pays most for the king's blind spots.
- **Duplicates score zero.** The first round that emits a fingerprint holds it.

Panel members are summed in `agent_id` order and cases in column then case
order, so float results are identical across implementations.
`challenge/testdata/score_vectors.json`, `run_vectors.json` and
`round_vectors.json` hold golden vectors.

## Frontier cases

### The gap

Until frontier scoring, the only accepted proof that a case is valid was two
independent panel owners solving it. The implication runs one way: solved ⇒
valid, but unsolved ⇏ invalid. A generator whose valid cases beat every current
agent scored exactly 0, and the squared unsolved penalty took the rest of its
column with it. So the competition paid for cases just past the current panel
and nothing further, which is the opposite of what a counterbalance to agent
overfitting should do.

### The contract (`challenge.ScoreCases`, shipped)

`ScoreInput.FrontierCases` (and `RoundInput.FrontierCases`, with round case
ids) lists cases an independent witness attested as valid, each as its case id
**and fingerprint**. An attestation therefore matches only the exact case
content it was earned on: a different case that reuses the id in another seed
or column never inherits it. A qualification run (`ScoreRun`) carries
attestations per seed (`SeedPanel.FrontierCases`), because a fingerprint covers
a case's question and answer but not its memory haystack: the same question in
another seed's pack sits on different memory, so it is a different case to
attest. A round needs no such split, since a round case id names its column. A listed case that the panel leaves unsolved
scores `frontier`:

- credit `(1 − mean) × (1 + champion_bonus·[champion failed]) × frontier_weight`
  (a case every agent fails, so it always carries the champion bonus);
- it never counts toward `u`, so the squared unsolved penalty does not apply;
- a listed case the panel solved is scored as before: attestation never
  downgrades a discriminating or trivial verdict.

`frontier_weight` is in `[0, 1]`. Zero, the contract default, turns frontier
scoring off and keeps every score byte-identical to the original contract (the
pre-frontier golden vectors are unchanged). At 1.0 a column whose every case is
attested frontier scores 1.0, the same ceiling as a fully discriminating
column. Frontier never touches agent standings: pairwise comparisons read panel
scores only (`TestScoreRoundFrontier`).

Scoring stays a pure function of `(cases, panel results, attestations,
params)`. Frontier status only rewrites `unsolved` verdicts, and every input it
needs (mean score, champion failure) is already on the stored verdict. So
Platform scores a round without attestations, as before, and applies them later
as a post-pass over the stored verdicts. The post-pass is pinned to
`ScoreCases` by `challenge/testdata/frontier_vectors.json` (unattested score,
attestations and params → the score `ScoreCases` gives with the attestations).
The scorer needs no change, and an older scorer can never silently drop
attestations.

### Witness 1: the frontier oracle (`challenge.OraclePack`, oracle contract v2)

A subnet-run reference harness answers each unsolved case from **the same
memory the panel searched**, graded by the production grader at the pack's
declared policy. Passing (score ≥ `solve_threshold`) attests the case.

`challenge.OraclePack(pack, case_ids)` keeps the column pack's memory waves
byte for byte (every user, every wave, in order) and keeps only the candidate
cases, unchanged (same user, `run_after_wave`, question and grading). The
oracle seeds those waves exactly as a panel run does and answers each case
after its wave, so it has to retrieve the answer from the question alone,
among every fact the panel agents saw, decoys included. A pass therefore means
what frontier credit claims: a reference harness solved the case from the
memory the panel had. Since a generator cannot change what the oracle sees
without changing what the panel sees, it has no oracle memory to steer
(see below for what the oracle harness must do with it). Citing
a decoy as evidence earns nothing either: the oracle never reads the answer
key.

**Contract v1 is retired (round 26244).** v1 gave the oracle a per-case
window of at most 32 pairs (`OracleContext`): the cited evidence, pairs
stating a declared competitor, and the top BM25 pairs ranked against the
question **and the cited evidence text**. That window was a public,
deterministic function of the pack, ranked with the answer key no panel agent
has. A generator reimplemented it, dry-ran each case's window, and placed its
lure decoys just outside every window and inside what panel agents must
search. The oracle then answered from a curated context (62 of 63 cases at
1.0) while the panel failed, and the cases scored as frontier. v2 removes the
window and the answer-key ranking. A scorer advertises v2 as
the feature `generator-frontier-oracle-full-memory-v1`. The validator forwards
it as `scorer_benchmarks.generator_frontier_oracle_full_memory`, and Platform
leases oracle and escalation jobs only to validators that forward it. So no
oracle answers on the v1 window once Platform ships, even during a mixed-fleet
rollout. Until enough validators advertise it, oracle lanes wait and are held
for operator action (`frontier_hold_reason`) at `frontier_oracle_timeout_hours`
rather than auto-settling to zero credit.

The contract fixes what the oracle *seeds*. What its model is *shown* is up
to the oracle harness, and that has to be unpredictable too. A harness that
answered from a deterministic, question-ranked window would rebuild the v1
hole: with BM25 over the question, a decoy worded to share no term with the
question scores 0. It never reaches the oracle's prompt, while a panel agent
with semantic search still finds it and is misled. So the reference
memory-only oracle (`miners/dittobench-frontier-oracle`) ranks nothing. A
user's memory that fits its 96,000-character prompt budget is answered in one
call. A larger one (the usual case: a column user holds ~170 KB) is cut into
chronological chunks of that size. The model reads **every** chunk and copies
out the relevant records, and the answering call sees those excerpts. No
record is dropped before a model has read it. Operators must not point
`frontier_oracle_agent_id` at a harness that answers from a question-ranked
window.

The one thing left to model is the oracle's model. That is the panel's locked
scoring model too, so wording that misleads it misleads the panel, unless the
wording is tuned to the oracle's prompts. That is what the next rule forbids.
Frontier credit is now harder to earn than under v1: a valid case that only a
curated window made easy stays unsolved. That is the intended meaning.

A full-memory read costs about the user's memory size in prompt tokens per
case. A /run that would pass the reference harness's 20M-token lifetime cap
is refused with 429. The scorer records that as a fault (no attestation, no
frontier credit), never as a wrong answer.

**Modelling the oracle is not allowed.** A generator must not reimplement,
dry-run, or otherwise model the frontier oracle's (or escalation agent's)
context, retrieval, prompt or model in order to decide what to place in
memory or how to word it. Examples: computing which pairs a reference harness
would retrieve and moving decoys relative to that set, or tuning wording
against the oracle harness's ranking. Under v2 this buys little: the oracle
seeds what the panel seeds, and its reference harness reads all of it. It is
still steering a witness, and source that does it is grounds for an operator
reject, like a copy. Generators that model *panel* retrieval to make cases hard are fair game:
that is the competition.

The oracle is not a panel member. It never counts toward `solvers`, the mean,
or `min_solver_owners`, and it is not an agent miners compete with. It only
moves a case from `unsolved` to `frontier`.

### Witness 2: the sampled operator audit (`challenge.FrontierAuditSample`)

The oracle can be wrong in one direction that matters: a case it passes that is
still not a fair memory question. The examples are a case whose wording
happens to suit the reference harness's retrieval but not a fair reading, or
text that only breaks miner harnesses (for example a prompt injection planted
in memory). For each column
with oracle-attested cases, Platform picks `frontier_audit_cases` of them with

```
sha256("dittobench-frontier-audit/v1" ‖ 0 ‖ round_seed ‖ 0 ‖ column_id ‖ 0 ‖ case_id)
```

lowest first. The round seed is secret until the round reveals, so the miner
cannot tell which cases will be read, and commit-reveal stops Platform grinding
the choice. Operators review the sample in Backroom: each case's question,
gold answer and declared competitors, its cited evidence, the panel's and the
oracle's scores, and the user's full visible memory with a text search to look
for a contradicting fact (`get_generator_frontier_audit`).

- **All sampled cases valid:** every oracle attestation on the column stands.
- **Any sampled case invalid:** every frontier attestation on that column is
  void for the round (the cases fall back to `unsolved`, with the squared
  penalty), and the ruling is recorded against the submission. Repeated
  invalid audits are grounds for rejecting the generator, like a copy.

The penalty makes gaming the oracle a losing bet. A column that mixes k broken
cases into n attested ones is caught with probability
`1 − C(n−k, s)/C(n, s)` for a sample of s, and loses all its frontier credit
when caught, not just the broken cases' share.

### Who the oracle is

The oracle is a subnet-run reference **harness**, named by the Platform
setting `frontier_oracle_agent_id`: a screened agent image like any other, run
by validators on a Platform-issued ticket with ticket inference. It runs the
candidate cases on `challenge.OraclePack(pack, case_ids)`: the column's memory
waves unchanged and only the candidate cases, each keeping its question, gold
answer and grading policy. It is then graded by the production grader exactly
as a panel agent would be. Reusing the harness path means the oracle needs no
new inference credential, sandbox, or grader. A stronger oracle is an operator
choice of a different reference agent, not a contract change.

### The oracle's model

A witness no stronger than the panel attests little. So the oracle need not
answer on the bench contract's harness model: the revisioned setting
`frontier_oracle_model` names the model the oracle and the escalation agent
answer on. Its only value is `z-ai/glm-5.3-flash`, which has a 1M-token
context and costs about the same per token as gpt-oss-20b. Unset, the oracle
runs on the contract model, as before. The setting exists because of SN-496:
gpt-oss-20b's 131072-token window overflowed on whole rounds, and every run
then scored 0.0 without faulting.

- **Scorer.** dittobench-api pins the route as `llm.FrontierOracleModel` and
  `llm.FrontierOracleProfileRevision`. That revision is Platform's aggregate
  OpenRouter route identity for the model; a test re-derives it. Only a
  `generator-frontier-oracle-v1` run at bench v9 or later may bind a session
  on it. Relay preflight accepts it only on such a session, never from relay
  JSON, so panel, scored and dueling runs stay on the contract model. The
  scorer advertises `generator-frontier-oracle-model:<model>`, and the
  validator forwards that as `generator_frontier_oracle_models`.
- **Platform.** Each round freezes the model into its frontier lane when it
  scores (`oracle_model` in the round's frontier view). An oracle job on a
  pinned model is leased only to a validator that advertises the model, on a
  grant minted on that model. Platform's inference `allowed_models` must
  include the model. Its discovery loop then creates the model's aggregate
  route; v18 needs no route calibration. The model's reasoning is pinned to
  the contract shape: medium effort, excluded from the response.
- **Rollout.** Release the scorer and validator, then add the model to
  `allowed_models`. Write `frontier_oracle_model` only once validators
  advertise it. Until then, rounds pinned to it wait for a capable validator
  and are held for operator action (`frontier_hold_reason`) at
  `frontier_oracle_timeout_hours` rather than auto-settling to zero credit.

### Lifecycle (Platform)

The contract above ships first and is inert until Platform applies
attestations. The lane that produces them:

1. **Score.** The round closes and scores exactly as before: its `unsolved`
   cases are the frontier candidates.
2. **Oracle.** If `frontier_weight > 0`, an oracle agent is configured and
   any column has unsolved cases, Platform leases one oracle job for the
   round's candidates (dataset mode `generator-frontier-oracle-v1`, the
   candidate round case ids) to a validator that advertises the mode and the
   full-memory oracle contract (`generator_frontier_oracle_full_memory`). The
   validator posts signed per-case scores. Only unsolved cases are sent, so
   the cost tracks how hard the round was, not its size. A case the oracle
   passes is attested; a faulted case is not. Platform refuses a report as an
   infrastructure failure, so the lease fails and another attempt runs, when
   every case faulted or when at least half of the run's chat calls failed
   upstream (`ORACLE_MAX_FAILED_CHAT_FRACTION`, read from the lease's own
   inference grant). That takes at least `MIN_ORACLE_FAILED_CALLS` (5) failed
   calls, unless every call failed. Every failure code counts, not only the
   outage class the miner-score gates use: the oracle is the subnet's own
   harness, so a refused call of any kind leaves a generator's case unjudged. An oracle whose model calls were refused still answers
   `/run`, so without this gate its 0.0 scores would settle the round as if
   every candidate had beaten it (SN-496). The same gate applies to the
   escalation run.
3. **Audit.** For each column with attested cases, Platform draws
   `FrontierAuditSample(round_seed, column, attested, frontier_audit_cases)`
   into a Backroom audit. With `frontier_audit_cases = 0` there is no audit.
4. **Apply.** When every audit is ruled, or `frontier_audit_grace_hours` pass
   with audits unruled, Platform applies the post-pass. Columns whose audit
   failed get no attestations. The rewritten verdicts, column score and
   generator `round_score` replace the unattested ones, and the pre-frontier
   column scores stay on the round for audit. Until then the round pays its
   unattested score, so frontier credit never reaches the ledger before its
   audit, and operator silence never withholds it forever.

### Escalation: a stronger second witness (Platform, off by default)

A case the panel and the oracle both fail stays `unsolved`, so a hard but
valid case scores like a broken one. The escalation tier re-checks a capped
sample of those cases with a stronger subnet-run reference agent
(`frontier_escalation_agent_id`, unset by default). It is Platform-only: the
same dataset mode (`generator-frontier-oracle-v1`), the same full-memory
`OraclePack`, the same validator capabilities and the same
`FrontierCases`/`apply_frontier` contract, so no bench or pack version
changes. "Stronger" means a different reference harness. Both runs answer on
the round's frozen `frontier_oracle_model`: the contract model when unset (see
"The oracle's model").

1. When the oracle reports, the cases it answered and failed (never faulted
   ones) are the escalation pool. A column whose oracle failures exceed
   `frontier_escalation_max_failed_fraction` (default 0.25) of its scored
   cases is skipped whole: a column that mostly beats the oracle looks broken,
   and flooding a pack with unsolvable cases buys no escalation.
2. From each remaining column the `frontier_escalation_max_cases_per_column`
   (default 4) cases with the lowest
   `sha256("dittobench-frontier-escalation/v1" ‖ 0 ‖ round_seed ‖ 0 ‖ column_id ‖ 0 ‖ case_id)`
   are taken, then the `frontier_escalation_max_cases` (default 8) lowest
   across the round. The round seed is secret until reveal, so a generator
   cannot steer the choice, and the caps bound the round's spend.
3. The lane stays `oracle_pending` while one lease runs the escalation agent
   on exactly those cases. A case it scores at least
   `frontier_escalation_solve_threshold` on (default 1.0, a full answer, not
   a partial) is attested.
4. The audits then open over every attested case, the oracle's and the
   escalation's, with the same secret-seed sample: one invalid case voids the
   column's frontier credit, escalated or not. An escalated attestation scores
   exactly as any frontier case. An escalation that does not report within
   `frontier_oracle_timeout_hours` or `MAX_ORACLE_ATTEMPTS` leases adds
   nothing; the oracle's attestations still go to audit. An operator settle
   during the escalation run closes it the same way: the oracle's
   attestations draw their audit sample before the lane settles.

The escalation agent must differ from the oracle and from every reference
agent, so a panel agent never re-rolls its own failed attempt into an
attestation.

The oracle job and the audit window run after scoring and never hold a round
open. A round whose oracle job does not complete within
`frontier_oracle_timeout_hours` or `MAX_ORACLE_ATTEMPTS` is held for operator
action (`frontier_hold_reason`) rather than auto-settling to zero credit
(whereas an escalation phase that times out or exhausts its attempts still
falls back to opening audits on the oracle's own attestations).

Dueling seasons read the same verdicts. A frontier case is not unsolved, so it
does not count against a column's `u / (n − dup) ≤ 0.20` eligibility. That is
intended: frontier cases are the ones the agent benchmark most needs, and they
reach the verdicts only after their audit settles.

Operator surface (Platform admin API, Backroom MCP): the round's frontier view
(`GET .../rounds/{round}/frontier`: candidates, oracle results, attestations,
audits, applied credit, pre-frontier column scores), the audit queue
(`GET .../frontier/audits`), an audit's cases
(`GET .../rounds/{round}/frontier/audits/{column}?q=`), the ruling
(`POST` there, confirmation `RULE FRONTIER AUDIT {round} {column} VALID|INVALID`,
recorded as an operator action), and a forced settle
(`POST .../rounds/{round}/frontier/settle`, confirmation
`SETTLE GENERATOR FRONTIER {round}`). Public round views carry each column's
`frontier` count and the round's `frontier_state`.

New settings (Platform, revisioned): `frontier_weight` (operator default 1.0),
`frontier_oracle_agent_id` (unset: no oracle, frontier off),
`frontier_audit_cases` (default 3), `frontier_audit_grace_hours` (default 24),
`frontier_oracle_timeout_hours` (default 12), `frontier_oracle_model` (unset:
the contract model), and the escalation tier's
`frontier_escalation_agent_id` (unset: off), `frontier_escalation_solve_threshold`
(1.0), `frontier_escalation_max_cases` (8), `frontier_escalation_max_cases_per_column`
(4) and `frontier_escalation_max_failed_fraction` (0.25). `skip_unchanged_rounds`
compares `frontier_weight` with the other score parameters,
`frontier_oracle_model` only while set, and the escalation fields only while
escalation runs.

## Copies

Two copy checks apply.

**Exact source.** Platform refuses an upload whose archive digest or tree
digest matches an existing submission.

**Behavior.** Every qualification run also generates a pack on the current probe seed. That
seed is secret, and it is shared by every run in a probe epoch. The probe
pack's fingerprints are stored per submission and epoch. A new submission's
probe output is compared with earlier submissions from **other owners** in the
same epoch. If at least `copy_overlap_threshold` (50%) of its fingerprints
match one of them, the new submission is rejected as a `behavioral_copy` of
that one.

Renaming variables or re-ordering files does not change what a program emits,
so it does not evade the check. Because the probe seed is secret, a copy cannot
detect the probe and behave differently on it. Operators can rotate the probe
seed (for example after a suspected leak) with the Backroom confirmation
`ROTATE GENERATOR PROBE SEED`. Every active generator then re-qualifies, and
re-probes, before its next round column.

The public starter kit is a starting point, not a submission. An unmodified kit
is accepted once. Every later identical upload is a duplicate, and the kit's
families are ones the top agents mostly solve.

## Freshness

Every round is a fresh snapshot: new seeds, the current top agents, and the
current best generators. As agents improve, a generator's families become
trivial, its column score falls, and it loses its counted column to a better
generator. Earnings therefore need a generator that keeps finding blind spots.
Uploading a new generator supersedes the hotkey's previous one. The previous
one's last round score keeps counting only while the new upload is still
active, until the new one is scored. If the new upload is rejected, the old
score stops counting, because the superseded generator is never re-scored. An
upload rejected by its own evaluation (a failed build or generation, a
behavioral copy, or an invalid round pack) instead returns the hotkey to the
generator it superseded. That generator qualifies again on fresh seeds before
it earns or holds a column. An operator reject restores nothing.

## Upload fee

Generator uploads can carry an anti-spam TAO fee. Each competition has its
own fee in the Platform submission settings, and the generator competition is
priced separately from agent uploads. The generator setting
`upload_fee_required` ships `false`, so uploads are free until an operator
turns it on in Backroom (`set_generator_competition_settings`).

- **Price.** The generator fee is the submission settings'
  `competition_fees.generator.fee_amount_rao` (Backroom
  `set_submission_cooldown` `competitionFees`). While that is unset (the
  default) it inherits the default fee, `feeAmountRao`, which is also what
  agent (memory competition) uploads pay. Setting a generator price never
  changes the agent fee. `get_submission_cooldown` reports every lane's
  resolved fee in `effective_competition_fees`.
- **Whether it is charged.** `competition_fees.generator.fee_required`, when
  set, decides: `true` charges, `false` makes uploads free. While it is unset
  (the default), `upload_fee_required` decides, exactly as before.
- **Address and verifier.** The fee is paid to the submission deposit address
  and verified by the agent-upload payment verifier.
- **Exact amount.** A proof must pay the generator fee exactly. Less is
  refused; so is more (an overpayment is not a credit, and a transfer sized
  for the agent fee cannot fund a differently priced generator upload). A
  refused proof is not spent. A fee change between paying and uploading makes
  the proof's amount mismatch; pay again at the new price.
- **One payment, one upload.** A finalized `transfer_keep_alive` funds exactly
  one upload across both lanes: a proof spent on (or credited to) an agent
  cannot fund a generator, and a proof spent on a generator cannot fund an
  agent, whatever the two prices are.
- **Before paying.** `GET /generator/upload-terms?hotkey=...&source_sha256=...`
  reports whether a fee is required, its amount (`payment_amount_source`:
  `override` for the generator's own price, `default` when inherited) and
  address, and every refusal Platform can decide without the archive (lane
  closed, ban, cooldown, an already uploaded archive). `ditto generator
  upload` shows the generator submission terms, reads the upload terms,
  refuses to pay while anything blocks or when the quote is not a generator
  quote, pays through the agent-upload payment path, and attaches the proof.
- **Refused or lost uploads.** A refused upload does not spend the proof. It
  can be reused for 24 hours with `--payment-block-hash`,
  `--payment-block-number` and `--payment-extrinsic-index`. Resending the same
  archive with the same proof after a lost response returns the submission
  that proof already funded.
- **Older CLIs.** A CLI that predates the fee sends no proof and gets
  `402` telling the miner to upgrade.

## Closing uploads

`uploads_paused` in the generator settings closes new miner uploads and
nothing else. `POST /generator/submissions` answers 403, `GET
/generator/upload-terms` lists the pause in `blockers` and quotes no fee, and
`GET /public/submission-terms/generator` reads `accepting: false` with a
`closed_reason` and `fee.required: false`. `ditto generator upload` stops there
and sends no payment. A refused upload never spends a proof. A hotkey that
re-sends the exact archive it uploaded before the pause, paid or free, still
gets that submission back.
Seasons, slices, qualification, rounds, pre-screens and the ledger keep running
on the generators already uploaded.

Do not use `mode=off` for this. It also stops dueling seasons, and every bench
v16+ agent run leases only with a dueling slice, so agent scoring stops (this
happened on 2026-12-23). Platform refuses a write that would do that, by
`mode=off` or `dueling_enabled=false`, unless it carries
`override_dueling_stop` (Backroom `overrideDuelingStop`).

## Submission terms

`GET /api/v1/public/submission-terms` (and `/{competition}`) states what each
competition accepts in one place: the deliverable (artifact kind, format,
contract version such as `dittobench-generator/v1`, required files, and every
upload-time limit with its source: `code` for a release constant, `setting`
for an operator setting such as `cases_per_seed`), the upload cooldown and its
scope, and the competition's own fee. The values come from the same constants
and settings the upload path enforces. Backroom reads it with
`get_competition_submission_terms`, and both `ditto upload` and `ditto
generator upload` print it before anything is paid. This is the miner
submission contract only; build bounties have their own terms.

## Privacy

Generator source is never served publicly or to agent miners while the source
release policy has `disclosure = never`, which is the owner's decision of
2026-12-23. Under a public policy there is one exception, for a generator that
was paid or pinned: a generator that earned generator weight in a
ledger epoch, or held a dueling column, has its exact archive published after
the source release embargo (`dueling-bench.md`, "Delayed reproducibility
(decided)": `release_at` is the earlier of `first_paid_at + embargo_hours` and
the pinned clock, never less than `embargo_hours` after the release row's
public countdown first appeared). A generator that was neither stays private. An open round's
secret, seed, and dataset, probe seeds, and case content are never served
publicly or to agent miners. Validators receive
the round dataset only while they hold a round lease, at the same trust level
as today's private datasets. A round's secret, seed, and dataset digest become
public after `privacy_window_rounds`. Operators can download a closed round's
dataset in Backroom (artifact scope) to reproduce it.

## Feedback loop

Round cases scored `discriminating` are recorded as promotion candidates. Operators
can review them in Backroom and curate them into a future private benchmark
pool. A generator whose families keep earning can be adopted wholesale as a
DittoBench datagen family. That is the counterbalance at its strongest: a
generator's best output becomes the next bar the agents have to clear.
Promotion is manual in v1, so no generator can move agent emissions without an
operator ruling.

## Components and ownership

| Layer | Component | Responsibility |
|---|---|---|
| Contract | `research/dittobench-datagen/challenge` | Generator request and archive rules, pack schema, validation, round derivations and dataset, `ScoreCases`/`ScoreRun`/`ScoreRound`, golden vectors |
| Sandbox | `research/dittobench-datagen/genrun`, `cmd/challenge` | Package, build, and run a generator in the Docker sandbox (or locally); `rehearse` is the scorer path for miners |
| Scorer | `services/dittobench-api/cmd/challenge-scorer` | Qualification runs; round dataset generation; round matrix scoring |
| Round execution | `services/dittobench-api/cmd/dittobench-api` (`generator-round-v1`) | Run a round dataset against one screened agent image with ticket inference and the production grader |
| Platform | `apps/platform` | Signed uploads, private storage, settings, qualification, chain-epoch rounds (commit, open, close, reveal, on-chain commitment), validator round leases, copy detection, generator ledger |
| Validator | `ditto/validator` | Run round panel runs on idle slots; `generator` track `ACTIVE` since protocol 33, paying only a governed `track_shares_bps` share to `weight_eligible` ledger entries (an unclaimed share falls back to memory) |
| Backroom | `apps/backroom` | Read and drive every part of the lane: settings, submissions, qualification runs, rounds, leases, results, the matrix, the round driver; activation and debugging writes with revision and confirmation |
| Miner | `ditto generator`, `miners/dittobench-generator-starter-kit` | Rehearse, package, sign, and upload generators; reference generator to fork |

## Rollout

1. **Shadow** (2026-10-23 to 2026-10-26).
   - Settings `mode=shadow`. Register the public default generator and let it
     qualify. Set `validator_rounds_enabled=true`.
   - Every ledger entry is `weight_eligible: false` and the validator track is
     `SHADOW`, so nothing touches emissions. Round standings are published,
     not weighted.
2. **Compare.** Run the matrix in shadow alongside the canonical benchmark.
   Compare crown stability, copy and collusion signals, and how agents rank on
   the matrix versus the benchmark.
3. **Enforce** (live since epoch 25962, 2026-10-26: generator settings
   revision 6, track shares `memory=7000 generator=3000` of the post-burn pool,
   burn 0.5, so burn 50% / memory 35% / generator 15% of total emission).
   - Operators set a generator track share through governance, and the ledger
     marks entries eligible. The upload fee (`upload_fee_required`, see
     "Upload fee") is switched on at the same time.
   - Settings `mode=enforce` (confirmation `APPLY GENERATOR COMPETITION
     ENFORCE`) runs the lane exactly like shadow but marks each qualified miner
     generator's ledger entry `weight_eligible: true`. The public default
     generator never appears on the ledger.
   - The share is the served Platform field `track_shares_bps`. Operators set
     it through one emission allocation (Backroom `set_emission_allocation`,
     SN-350), which names burn, every track and Gamma as basis points of
     total emission and derives the track map, for example
     `APPLY EMISSION ALLOCATION burn=5000 memory=3500 generator=1500` serves
     `{memory: 7000, generator: 3000}` with `burn_share=0.5`. The legacy
     `set_track_share_settings` writer is refused once an allocation exists.
     The scoring
     ledger serves it to validators only once every recently-live weight
     setter reports protocol 33, and an epoch pin freezes it.
   - Validators (protocol 33) pay the generator track its share, split by the
     generator rank curve, only to eligible entries. A generator share with no
     eligible entry falls back to the memory track, so either switch alone
     leaves weights byte-identical to the memory-only fold.
   - A new bench version draws its memory cases from the round matrix, so the
     agent competition is judged on the generators' cases.
     The design is [dueling-bench.md](dueling-bench.md): bench_version 16
     mixes the top generators' cases into every canonical agent run.
