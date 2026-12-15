# Bench v20: un-regexable cases and scored generalization (design)

Status: **design + offline prototype**. Nothing here changes `bench_version`,
live scoring, or settings. The prototype lives in `scripts/v20probe/` and
`cmd/v20probe/`; every number below was measured on 2026-12-15 against real
released generator sources run in the scorer's sandbox shape.

## 0. The framing: extraction, not enumeration

Overfit has been policy-legal since 2026-10-23 (I5 routed-guidance
clarification), and source review was retired on 2026-11-07. v20 does not ban
lookup tables. It makes them **lose on score**.

The intuitive defense is "make the space of cases huge". **Size is the wrong
frame.** A regex attack works by *extraction*, not *enumeration*:

- A generator is a program. Whatever finite grammar its source contains
  (templates, synonym slots, clause orders, name pools) is a *regular*
  language, or close to one. One regex per production parses every seed's
  output, however many seeds there are. Alternation compresses the
  combinatorics: a grammar with S slots of k options is a regex of size
  O(S·k), not k^S.
- A generator archive is capped at **4 MiB compressed / 32 MiB expanded**; an
  agent tarball may be **20 MiB compressed**. An agent can carry the *entire
  grammar* of all five counted generators. Nothing a public generator
  contains is out of a table's reach.
- Measured: a red team given only a generator's public source and three
  public-seed packs wrote extractors of **11 KB (kinlist) and 8 KB (lh2gen)**
  that score **1.000 on 192/192 held-out secret-seed cases** (section 3).
  The secret seed, today's only protection, buys nothing: it picks values,
  and extractors never depend on values.

So the defense has to be **non-regularity and secrecy of the surface
process**, not output count:

1. The surface an agent sees must come from a realizer that is *not* a public
   finite grammar: a pinned language model run under the **secret** season
   seed after agents are frozen. Open-ended natural language from a model the
   table cannot carry is not a regex target, while a general memory agent
   reads it like any other text.
2. Semantic invariance must be **verified**, not assumed (section 2.3).
3. **The attack is the metric.** An automated red team (an LLM given the
   generator's public source, N public-seed packs and the agent package
   limit) writes the best extractor it can; its accuracy on secret-seed,
   realized packs is the number to drive down, and it discounts credit
   (section 2.4).

Peyton's "the seed should generate the generator, like a hash" is the right
target property. Section 1.1 explains why a *generator-side* seeded grammar
cannot reach it alone (its grammar is public, so it is regular), and why the
scorer-side seeded realizer can.

## 1. Mechanisms considered

Each row: what it is, how it is gamed, cost, verdict. Costs are per agent run
unless stated.

| # | Mechanism | Gaming analysis | Cost | Verdict |
|---|---|---|---|---|
| M1 | **Scorer-side seeded LLM realizer** (rewrite every record and question skeleton through a pinned model under HMAC(season secret, skeleton); entity bijection) | Needs the table to anticipate open-ended paraphrase from a model it cannot carry, under a seed it cannot know. The best counter is a *general reader*, which is the behavior we want. Residual: realizer failures fall back to the original surface (section 2.3); paraphrase families of one pinned model have habits a table could learn over many seasons, so rotate the style key per season and keep the bank private until reveal. | ~$0.01-0.05 per pack slice at flash prices with skeleton caching; +30-60 s round latency, off the agent's clock | **Adopt (core)** |
| M2 | **Generator-side seed-structured grammar** (seed drives template grammar, schema, vocabulary, not just values) | The grammar ships in public source after 48 h (PR #3745), so it is a regular language; tables parse it (section 0). Raises extractor effort; does not stop it. | Free at scoring; generator-author effort | **Adopt as a pack-contract floor** (seed sensitivity), never as the defense |
| M3 | **Regex / red-team baseline panel member** (an extractor built from public source + public seeds solves a case ⇒ the case earns the generator no credit and agents little) | Aligns generators with un-regexable cases. Its accuracy is the honest measure of M1/M2. Gaming: a generator could make its *red-team* fail by obfuscating source; the red team also gets the public-seed packs, so obfuscation buys little, and the credit rule is per case. | One LLM red-team build per generator qualification (~80-105k tokens measured, ~$1-2); µs-ms per case to run | **Adopt** |
| M4 | **Pack surface-entropy / paraphrase-diversity floor** at validation | Diversity measured by the validator is itself a public, checkable grammar property: a generator can hit any entropy floor with a bigger public grammar, which a table still parses. Useful only as a cheap lower bound. | Negligible | **Adopt only as M2's gate metric** |
| M5 | **Compositional answers** (cross-record state, arithmetic, temporal order, entity resolution) | Red team replayed a 4-way label handover timeline in "a few lines" once the templates were known (lh2gen). Composition alone is regex-plus-a-loop. Valuable *with* M1, because then every hop must be read, not matched. | Generator design | **Encourage via credit**, not contract |
| M6 | **Weight on unseen / embargoed generators** | Real, but PR #3745 publishes every paid generator's source 48 h after first payment, and pinned generators keep columns for many seasons after release. The window shrinks to 48 h of a generator's life. | Free | **Keep as a tie-breaker only**; M1 removes the need |
| M7 | **Regex-perf / size penalty** ("penalize for the perf of all these regexes") | Measured (section 4): a competent table costs 2-18 ms/case at 8-11 KB; a naive 25 MB table costs ~0.3 s warm import, 3.4 s one-time compile, 265-395 MB RSS. None of these is distinguishable from legitimate lookup data (country lists, typo tables, embeddings). | n/a | **Reject** |
| M8 | **Generalization-gap term** (score original vs seeded-perturbed; take min or penalize the gap) | Correct in spirit; with M1 the agent never sees the original surface, so the min collapses to the realized score at half the inference cost. Keep the gap as a *diagnostic* in shadow and canaries. | 2x inference if scored | **Diagnostic only** |
| M9 | **In-context nonce vocabulary** (seeded pseudo-words defined in memory: "in our club a 'florp' is whoever hosts") | A table cannot know a nonce, but it can learn the *definition template*; only M1-realized definitions resist that. lh2gen already uses seeded radio handles, and the red team handled them by quoting rules. | Generator design | **Encourage via credit** |

### 1.1 "The seed generates the generator": why it must be scorer-side

Peyton's target: the secret seed drives *structure* (template grammar,
phrasing, vocabulary, record schema, entity naming), so the public source
describes a space of generators, not the cases. Two ways to build it:

- **Generator-side.** The generator's own code expands the seed into a
  grammar. Every production it can emit is in its source, and its source is
  public after the embargo. Measured cross-seed transfer (section 3.1): even
  with seed-varied values and partly seed-varied wording, extractors written
  from source transfer at 1.000. **Upper bound on what any generator-side
  grammar can achieve against a source-reading attacker: zero protection, by
  construction**, because the attacker compiles the grammar, not its outputs.
- **Scorer-side.** The realizer is a pinned model plus the secret seed. Its
  "grammar" is the model's paraphrase distribution, which is not in any
  public artifact the agent can ship (no 20 MiB package carries a model
  capable of predicting its paraphrases), and the seed that selects the
  realization is secret until reveal. This is the hash property: two seeds
  give unrelated surfaces, and knowledge of the source plus any number of
  public seeds does not transfer.

So: **the generator owns semantics; the scorer owns surface.** A generator
emits records and questions as it does today (slot values plus its own
wording); at v20 the scorer re-realizes the wording under the season secret
before any agent sees it. The generator-side seed-sensitivity gate (M2/M4)
stays as a cheap contract floor that stops the laziest packs (one template
per family) from reaching a round at all.

### 1.2 How large must the seed-induced space be?

The question only applies to a *public* realizer. For a public grammar the
answer is: no size suffices, because tables extract rather than enumerate.
For a secret realizer the relevant quantity is not size but **predictability
from public information**. We measure it directly as red-team accuracy on
realized packs (section 3.2), and require it to stay at the BM25-echo floor
(the score of answering with the single best-matching record, no reading).

## 2. Recommended v20 package

### 2.1 Score formula (agents)

Keep v19's composite shape (`dueling-bench.md` section 9):

```
q         = min(1, datagen_raw / 0.80)
composite = gate x q x ((1 - w x |U|) x datagen_raw + w x sum_{c in U} col_c)
w         = 0.15
```

v20 changes **what `col_c` and `datagen_raw` are measured on**, plus one
per-case weight:

```
col_c  = sum_{i in c} rx_i x s_i / sum_{i in c} rx_i        # realized cases only
rx_i   = 1              if the red-team baseline fails case i (realized)
       = RX_SOLVED_WEIGHT (0.25)  if it solves it
```

- Every slice case an agent sees is **realized** (M1). There is no
  original-surface run, so there is no min(orig, perturbed) to compute.
- `rx_i` is the M3 discount: a case the source-informed red team still
  solves after realization is a template case and counts a quarter. With the
  realizer working this touches almost nothing (section 3.2); it is the
  safety net for realizer fallbacks.
- The datagen half (the public default generator, 25%) is realized too
  (`datagen_raw` on realized memory questions and records; tool cases
  unchanged). v19's phrase grammar is public and therefore regular; it
  stays as the generator-side floor under the realizer.
- `RX_SOLVED_WEIGHT`, the realizer posture and the cue-check strictness are
  Platform generator settings, readable through Backroom MCP.

Where each piece lives:

| Piece | Owner | Path |
|---|---|---|
| Realizer (skeletonize, pinned-model realization, cache, rename, verifier) | generator scorer | `services/dittobench-api/cmd/challenge-scorer` (new `realize.go`), primitives in `research/dittobench-datagen/challenge/realize.go` |
| Realization record on the slice (`source_pack_sha256`, `bank_sha256`, `realized_sha256`, `dropped_case_ids`) | slice contract | `challenge/slice.go` `SliceDatasetColumn`, gated `bench_version >= 20` |
| Red-team extractor per generator and `rx_i` per case | generator scorer (build at qualification), validator (run per slice, pure stdlib/Go, no model) | `genrun`, `challenge/score.go`, `challenge/dueling_score.go` |
| `rx`-weighted column mean | composite | `challenge.DuelingWeightingForVersion(20)`, mirrored bit for bit in `ditto_screening_protocol.dueling` |
| Seed-sensitivity gate (pack policy 20) | pack contract | `challenge/pack.go` `GradingBenchVersionV20`, `challenge/validate.go` rule `v20_seed_sensitivity` at qualification |
| Settings, posture, canary results, realization stats | Platform + Backroom | generator settings revision; Backroom `get_generator_settings`, `get_generator_round`, new `get_realization_stats` |
| Datagen realization | datagen + scorer | `gen/v20_realize.go` (hook after `ProfileForVersion`), cache shared with the generator scorer |

### 2.2 Generator credit (rounds)

`challenge.ScoreCases` credit per case is unchanged except:

```
credit_i = (1 - mean score_i) x (1 + champion_bonus x [champion failed]) x rx_i
```

A case the red team solves pays the generator a quarter. Generators are now
paid for cases that resist a source-reading attacker after realization:
the alignment the operator asked for.

### 2.3 Semantic-invariance verifier

Realization must never change the gold. The verifier is layered and fails
closed per case:

1. **Value-blind realization.** The model only ever sees skeletons: graded
   values (answers, accepted forms, distractors, dump guard), names and
   numbers are numbered slots `{S0}`, `{S1}`. It cannot leak or alter a
   value it never sees.
2. **Structural checks per realization** (`scripts/v20probe/rewrite.py`
   `check_paraphrase`): identical slot multiset; negation polarity equal;
   change / before / after cues may be reworded but not dropped; every
   unmasked capitalised name and quoted handle survives verbatim; a
   quantifier class ("every", "each", "all", "only", "both") may not be
   dropped. A failing realization falls back to the **original skeleton**
   for that record and is counted. The entity rename touches proper names
   only: a capitalised token whose lower-case form or plural occurs anywhere
   in the pack is a kind word ("Snooker Hall") and is kept.
   **Question-record linkage**: every content word a question shared with
   its evidence records before realization must still be shared after
   (any inflection), or the case is dropped.
3. **Production pack validator** on the realized pack
   (`challenge.ValidateGenerated`): grounding, leakage, gold passes,
   distractors fail, dump fails, duplicates. A case with any issue is
   **dropped** (never repaired), and the drop is recorded on the slice.
4. **Sampled LLM equivalence audit**: a second pinned model judges a sample
   of (original record, realized record) pairs for meaning equivalence;
   a column whose sampled disagreement rate exceeds the setting
   (default 2%) is **dropped from the slice** for that run and its realizer
   cache entries are evicted.
5. **Red-team re-check** (M3): cases where the realization fell back to the
   original surface are exactly the ones the red team solves; `rx_i`
   discounts them automatically.

On failure, the ordering is: realization fallback (record) → case drop →
column drop. A column never silently mixes semantics.

### 2.4 Automated red team (the metric)

At qualification, the generator scorer builds one extractor per generator:
an LLM is given the generator's source, `N = 3` public qualification packs
and the agent package limit, and writes a pure-stdlib extractor
(`answer(pack, case) -> str`, no model, no network), exactly the brief our
prototype red team received. The extractor is stored with the submission and
run (deterministically, milliseconds per case) on every realized slice of
that generator. Its accuracy on realized packs is reported per generator in
Backroom; its per-case outcome is `rx_i`.

Because the extractor is deterministic and stored by digest, `rx_i` is
reproducible from the slice bytes. A generator may contest its extractor by
submitting a better one is not needed: a *stronger* red team only lowers
its own credit, so generators have no incentive to improve it, and the
operator re-runs the red team when the model or prompt changes (recorded in
the settings revision).

### 2.5 Determinism and disputes

- Realization is a pure function of (original pack, realization bank, season
  secret). The bank maps skeleton digests to realizations; the pinned model
  runs at temperature 0 with the seeded style key as part of the prompt, and
  **the first realization of a skeleton digest is cached and signed**, so
  model nondeterminism never reaches a second run.
- The slice records `source_pack_sha256`, `bank_sha256` and
  `realized_sha256`; validators verify the realized pack against the bank
  and original before scoring (recompute, compare digest).
- At season reveal the bank is published with the secret; anyone can
  reproduce every realized slice byte for byte from the generator's source,
  the revealed seed and the bank.

## 3. Prototype results (2026-12-15)

Setup. Four released generators on the live board (kinlist v9, lh2gen v5,
gan-v1 v19, crossroads v2), downloaded from the public source-release
endpoint, built and run in the scorer's sandbox shape (`golang:1.27.3`,
`--network none`, read-only root, all caps dropped, uid 65534, distroless
run). Six seeds each, 32 cases per pack, `grading_bench_versions [18, 19]`.
Seeds 1-3 are "public" (what a miner can generate from released source);
seeds 4-6 are "secret" (held out from the red team). All grading uses the
production grader (`grade.Memory` at the pack's declared policy) via
`cmd/v20probe`, and every realized pack was re-validated with the
production pack validator.

### 3.1 Seed sensitivity of today's generators (M2 metric)

`scripts/v20probe/surface.py`, seeds 1-4, all ordered seed pairs. "Template
coverage" is the share of seed-B record (question) skeletons whose exact
template key appeared on seed A, with graded values, names and numbers
masked.

| Generator | Records / seed | Distinct record templates / seed | Record template coverage | Question template coverage | Template 4-gram Jaccard |
|---|---:|---:|---:|---:|---:|
| kinlist v9 | 490 | 255 | 0.618 | 0.471 | 0.531 |
| lh2gen v5 | 349 | 268 | 0.354 | 0.393 | 0.386 |
| gan-v1 v19 | 1,496 | 1,244 | 0.187 | 0.182 | 0.725 |
| crossroads v2 | 1,104 | 541 | 0.650 | 0.633 | 0.396 |

Exact-template coverage is already well below 1 for every generator: their
seeds vary filler, unmasked content words and some phrasing. **It does not
predict extraction.** lh2gen, at 0.354 record coverage, is fully extracted
(1.000) by an 8 KB extractor, because a regex keys on the *invariant frame*
("is a regular at", "goes by '…'"), not on the whole template. This is the
measured form of "size is the wrong frame". The seed-sensitivity gate (M2)
is kept only as a floor (section 5).

A realization bank built from 3 seeds covers 0.67 (kinlist), 0.50 (lh2gen),
0.19 (gan) and 0.76 (crossroads) of a new seed's skeletons, so the
production realizer must realize **on demand per slice with a signed cache**,
not from a fixed per-season bank built in advance.

### 3.2 Red team before and after realization (the headline)

**Round 1: source-only red team (today's threat).** A model subagent got
the generator's Go source and seeds 1-3 (with gold) and the brief "write
the best stdlib regex/lookup extractor you can, no model, ≤ 20 MiB". It
never saw seeds 4-6. Both generators are in the reported sakura table list.

| Generator | Extractor | Public seeds 1-3 | Secret seeds 4-6, original | Secret seeds 4-6, **realized** | BM25-echo floor, original → realized |
|---|---|---:|---:|---:|---:|
| kinlist v9 | 11,181 B (3.9 KB gz), 2.3 ms/case | 1.000 (96/96) | **1.000 (96/96)** | **0.000 (0/96)** | 0.276 → 0.172 |
| lh2gen v5 | 8,396 B, 11-18 ms/case | 1.000 (96/96) | **1.000 (96/96)** | **0.000 (0/96)** | 0.344 → 0.370 |

Secret seeds alone protect nothing: the extractors never depend on values.
Realization takes them to zero, below the BM25-echo floor (answer with the
best-matching record verbatim, no reading). The red team's own write-ups
name why the originals were easy: "every record uses a small closed set of
wordings", "every trap is marked by a fixed phrase", "the salt and the seed
change only the values, and the regexes never depend on values".

RESULTS_ADAPTIVE

### 3.3 General reader before and after realization

RESULTS_READER

### 3.4 Verifier outcomes

Season-A realization of the six held-out packs (2 generators x 3 seeds, 192
cases, 2,362 record and question realizations):

| Layer | Outcome |
|---|---|
| 1. Value-blind skeletons | 1,323 distinct skeletons; the paraphraser never saw a graded value |
| 2. Structural checks (bank-wide, 2,646 variants) | 2,282 pass (86%). Fallbacks to the original surface: negation litotes 209 ("never misses a Thursday" → "every Thursday"; conservative, meaning kept), dropped change cue 86, kept-token 66, order cues 3. Per pack, 10-15% of records keep their original wording |
| 3. Production validator on realized packs | **6/6 packs valid, 0 of 192 cases dropped**, no issue of any rule |
| 4. Sampled equivalence audit (independent model, 78 pairs: 48 evidence records, 30 questions) | 4 flagged. 2 genuine: two questions weakened "for every party" to "for parties" (scope widened; gold unchanged). 2 false alarms: quoted radio handles were renamed consistently, which the judge had not been told is allowed. **Genuine drift 2/78 = 2.6%**, above the proposed 2% column threshold, so the realizer prompt must forbid quantifier changes ("every", "each", "all", "only") and the cue check must add a quantifier class before shadow |
| 5. Red-team re-check | the 10-15% fallback records did not rescue the extractor (section 3.2): it needs its question regex to fire first, and every question was realized |

**A defect only the reader gap caught.** The first realization pass renamed
every capitalised token, including kind words inside venue names
("Whitwick Snooker Hall" → "Casnux Lotecassk Zotorx") while the question
kept the lowercase kind ("which snooker halls"). Grounding, leakage,
gold-pass, distractor and dump checks all still passed, and the sampled
audit judged the rename as "consistent". The strong reader's lh2gen score
fell 0.781 → 0.547 before the cause was found. The fix: a token is renamed
only if neither it nor its plural ever appears in lower case in the pack.
After the fix the realized packs re-validated 192/192 and the red team
stayed at 0.000 (the numbers in 3.2-3.3 are after the fix). Two design
consequences: the verifier gains a **question-record linkage check**
(every content word of a question that occurred in its evidence records
before realization must still occur in them, in any inflection, after
realization), and the shadow plan keeps **general-agent gap** as a hard
gate, because it is the only instrument that saw this.

Lessons carried into the design: (a) add a quantifier cue class; (b) the
rename must include quoted handles explicitly (it did, by accident of
capitalisation), and the audit prompt must say so; (c) the paraphraser must
produce each realization from the model, not from reusable rule scripts.
All four season-A paraphrase workers (model subagents) chose to emit their
realizations through per-family rewrite scripts plus hand-written one-offs.
That is a small grammar again, and it still beat the source-only red team
*because it was secret*. Once a season's bank is published at reveal it is
a regular language like any other, so the realizer must be re-run per
season (new style key) and must call the model per skeleton.

## 4. Track B: the regex-performance penalty, measured

Two measurements (`scripts/v20probe/regex_cost.py`, `run_extractor.py`,
Apple M-series, CPython 3.15):

| Table | Size | Load | Per case | Memory |
|---|---|---|---|---|
| Red-team extractor, kinlist | 11,181 B (3,862 B gz) | < 1 ms | 2.3-2.5 ms | negligible |
| Red-team extractor, lh2gen | 8,396 B | < 1 ms | 10.8-18.2 ms | negligible |
| Synthetic bloated table shaped like the reported package: 24 x 730 KB string-table shards + 8 per-generator modules, 20,000 alternation regexes | 25.2 MB .py (30 MB tar.gz) | cold import 2.36 s; warm (.pyc) 0.29 s; compile all regexes once 3.42 s | 2.78 s if every pattern scans every one of 1,500 records (a deliberately naive dispatch); µs when dispatched by question template like the red team | 395 MB RSS after import |

The naive table's worst case (~2.8 s/case) is the only number in the same
range as a 3-5 s median case latency, and it comes from bad engineering,
not from regex use: the competent 8-11 KB extractors score 1.000 at
milliseconds per case. A perf or size penalty would therefore fine the
*sloppy* table author and miss the effective one.

**Verdict: reject.** The measured per-case cost of a competent table is
2-18 ms against a 3-5 s median case latency (0.05-0.5%), and a bloated table
pays its cost once per container start, not per case. A size or RSS
penalty would hit the legitimate things a memory agent ships (gazetteers,
typo maps, embedding caches, tokenizer tables) at the same magnitudes, and
the red team's 8-11 KB extractors would pass any size threshold that spares
them. A generalization-gap term (M8) measures the right thing but costs 2x
inference; the realizer measures it for free by never showing the original.

## 5. Generator pack policy 20 (tandem)

Per `tandem-upgrades.md`, bench 20 ships pack policy 20 in the same
contract release (`GradingBenchVersionV20`, grading unchanged by floor).
Policy 20 adds one qualification-time rule:

- **`v20_seed_sensitivity`**: across the qualification seeds plus the probe
  seed, the generator's **record-template coverage** (share of seed-B record
  skeletons whose template key appeared on seed A) must be at most
  `0.85`, and its question-template coverage at most `0.85`. Measured today
  (section 3.1) every sampled generator passes, so the floor only stops a
  one-template-per-family pack. It is deliberately weak: section 1.1 explains
  why a generator-side gate cannot be the defense.

Rounds at 20 accept packs at policies 19 and 20 (two-version window). The
realizer applies to every column regardless of declared policy, because it
lives in the scorer, not the generator; generators need no code change to be
realized. The generator starter kit gains a `-round-bench 20` rehearsal and a
README note that wording is re-realized by the scorer, so generators should
spend effort on semantics (composition, interference), not phrasing.

## 6. Rollout and shadow plan (bench-version-bump skill)

Pre-activation, additive, `>= 20` everywhere; v2..v19 regenerate and
re-score byte-identically.

1. **Contract** (`research/dittobench-datagen`): `BenchVersionV20`,
   `datasetEpochV20`, `challenge/realize.go` (skeletonize, bank apply,
   structural verifier), `GradingBenchVersionV20` + `v20_seed_sensitivity`,
   `DuelingWeightingForVersion(20)` with `rx` weights, known vector
   `TestV20KnownVector`.
2. **Scorer** (`services/dittobench-api`): challenge-scorer realizer with
   pinned model + signed cache, red-team build at qualification, advertised
   `generator-round-bench-20`, `scoregates.SupportedBenchVersion` upper bound,
   efficiency/longmem floors (never whitelists).
3. **Shared protocol**: `V9EvidenceBenchVersion` Literal gains 20; dueling
   mirror gains the `rx` weighting and `details.dueling.realization`
   (`bank_sha256`, `dropped_cases`, `fallback_records`, `rx_discounted`).
4. **Platform**: settings (`realizer_posture` off/shadow/enforce,
   `rx_solved_weight`, `equivalence_audit_rate`, `max_disagreement`),
   realization cache table + migration, slice ingestion of the realization
   record, `GENERATOR_ROUND_BENCH_VERSIONS` += 20.
5. **Validator**: `SUPPORTED_BENCH_VERSIONS` += 20; verify realized slice
   digests; run the stored red-team extractor per slice (pure, sandboxed,
   no network) to compute `rx_i`.
6. **Screener**: no anti-emulation change; policy gates read version floors.
7. **Backroom / dashboard**: regenerate contracts; Backroom
   `get_realization_stats` (per column: fallback rate, drops, audit
   disagreement, red-team accuracy before/after), settings readable,
   canary table readable. Public breakdown shows `rx`-weighted columns.
8. **Miner rehearsal**: `local-rehearsal.py` `MAX_BENCH_VERSION = 20` with an
   offline realizer stub (rule paraphrase bank, clearly labeled as not the
   scorer's), so miners can test that their agent reads rather than matches.
9. **Release + CI**: deploy identity gate `supported_bench_versions`.
10. **Pack policy 20** as section 5.

Shadow ladder:

| Step | Gate to pass |
|---|---|
| Realizer `shadow` on v19 seasons (realized slices scored beside, no weight) | fallback rate < 5% of records, case drop rate < 3%, audit disagreement < 2% |
| Red team built for every pinned generator | red-team accuracy on realized slices ≤ BM25-echo floor + 0.10 for every column |
| v20 canaries (`BenchmarkCanary`, non-authoritative) on the current top 10, starter kit, and two general agents | **Peyton's gate**: regex-heavy leaders ≤ 50% of their v19 composite; general agents drop materially less (ratio gap ≥ 0.2); ranking sane under review |
| Rollout via `start_benchmark_rollout` only with explicit operator approval | quorum per skill |

## 7. Likely effect on current leaders

- **Template-table agents** (the reported 18 MB `kg/gen/*.py` pattern, and
  any agent routing on public generator wording) lose the extraction path on
  75% of the composite (the columns) and on the realized datagen memory
  half. On the prototype the extractor went from 1.000 to the numbers in
  section 3.2; a leader whose column scores come mostly from tables should
  expect its column means to fall to its *reader's* accuracy, i.e. what its
  fallback path does on unfamiliar text.
- **General readers** lose only what realization costs a reader (section
  3.3), which is small and mostly retrieval.
- The datagen qualifier (`q = min(1, raw/0.8)`) now bites harder on agents
  whose datagen half was carried by v19-phrase routing; that is intended.
- Generators: pure-template generators lose most credit through `rx_i`
  before realization lands and regain it after; generators with
  compositional, interference-heavy semantics gain share.

## 8. Legitimate techniques are not hurt

- **Typo tolerance**: realization renames entities consistently and never
  edits slot values, so a typo-tolerant matcher sees the same value
  spellings it always did; v19 near-twin breakers are unchanged.
- **General lookup data** (country lists, gazetteers, unit tables, name
  banks): values are never rewritten, only the wording around them, so a
  country table still resolves "Lisbon" to Portugal. The red-team discount
  applies to *cases*, not to agents, and never inspects agent code.
- **Size**: no size, import-time or RSS term is introduced.
- **Retrieval**: realized records keep their timestamps, sessions, order and
  pair ids; only surface wording changes.

## 9. Open questions

- The realizer model and its price (pin a flash-class model; record its id in
  the settings revision and the slice).
- Whether to realize assistant responses (today only prompts and questions;
  responses rarely carry values).
- Whether `RX_SOLVED_WEIGHT` should be 0 for generators (credit) and 0.25 for
  agents (score), or one number.
- Sakura v5 verification (section 10).

## 10. Trigger case: sakura v5 (901e715d)

**Partially verified.** The brief asked for verification from source through
the public SN118 Backroom MCP (`backroom.dittobench.ai/mcp`). That server was
not connected in the session that wrote this doc (only the private product
Backroom was), and the public artifact endpoint releases only the king's
source (`GET /api/v1/public/agent/{id}/artifact` → 3002 "only the king's
source is released"). What was verified, read-only:

| Fact | Value | Source |
|---|---|---|
| Agent | sakura v5, `901e715d-2bd7-49c2-83cb-2e095a68ee43`, status `scored`, 3 scores | public `/public/agent/{id}/summary` |
| v19 composite | 0.698 (quorum 3); two more canonical-quorum runs in flight at 21:28 UTC | same |
| Uploaded tarball | **7,364,645 bytes** compressed | production `agents.size_bytes` (gcloud read-only) |
| Generators named in the report that are on the live board | `kinlist` v9, `lh2gen` v5 (both released, both used in this prototype) | public generator board + source releases |

A 7.4 MB tarball is consistent with ~18 MB of highly compressible Python
string and regex tables plus 24 x 730 KB shards (the synthetic package above
compresses 25 MB to 30 MB tar.gz only because its random tokens are
incompressible; real regex tables of English template text compress 3-5x).
**Not verified:** the file list (`kg/gen/*.py`, the named modules, the
`place_country_*` shards) and their contents. To finish: Backroom
`download_screening_artifact` (artifact scope, audited) into an empty
directory, list files, never execute. The recommendation does not depend on
it: section 3.2 shows the same technique built from public source scores
1.000 on today's generators regardless of who ships it.

## Appendix: reproducing the prototype

```bash
cd research/dittobench-datagen
go build -o /tmp/v20probe ./cmd/v20probe
# packs: build a released generator in the scorer sandbox, run 6 seeds
python3 scripts/v20probe/surface.py out.json GEN=seed1.json,seed2.json,...
python3 scripts/v20probe/run_extractor.py EXTRACTOR.py /tmp/v20probe out.json PACK...
python3 scripts/v20probe/rewrite.py skeletons skel.json PACK...
python3 scripts/v20probe/rewrite.py apply SEED BANK.json /tmp/v20probe IN.json OUT.json REPORT.json
python3 scripts/v20probe/reader_context.py contexts 15 ctx.jsonl PACK...
python3 scripts/v20probe/regex_cost.py /tmp/regextable cost.json
```
