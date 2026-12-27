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
2. **Surface is not enough; structure must be read too.** An adaptive red
   team that knew about the realizer wrote a 13 KB extractor that ignores
   wording and keys on *entity signatures* (how many people, handles and
   places a note names, replayed in time order). It scored **0.927** on a
   held-out realized season. The realizer therefore also injects **seeded
   semantic decoys**: records with the same entity signature as a real fact
   and a different meaning (never went, used to, turned it down), whose
   values are registered distractors. That took the structural extractor
   to **0.193**, below the no-reading floor (section 3.2).
3. Semantic invariance must be **verified**, not assumed (section 2.3).
4. **The attack is the metric.** An automated red team (an LLM given the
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
| M10 | **Seeded semantic decoys** (realizer adds records with a real fact's entity signature and a different meaning; fresh values registered as distractors) | Defeats structural extractors (0.927 → 0.193 measured). Counter: learn negation cues; blocked because generators' positive facts use negation words ("never misses") and the model realizer phrases decoys open-endedly. Counter 2: detect decoy values as "never-before-seen names"; every value in a realized pack is a pseudo-name, so novelty carries no signal. Risk: a decoy that accidentally entails the fact; the reverse equivalence audit (decoy must NOT entail) and the production validator (distractor must fail, gold must pass) guard it | One extra realizer call per case; +2 records per case | **Adopt (core)** |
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

- Every slice case an agent sees is **realized** (M1) and carries
  **`DECOYS_PER_CASE` (default 2) semantic decoys** (M10). There is no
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
| Realizer (skeletonize, pinned-model realization, cache, rename, semantic decoys, verifier) | generator scorer | `services/dittobench-api/cmd/challenge-scorer` (new `realize.go`), primitives in `research/dittobench-datagen/challenge/realize.go` |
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
4. **Decoy checks**: every decoy value is fresh (not a value, name or
   distractor anywhere in the pack) and is appended to its case's
   `distractor_answers`, so the production validator proves the decoy
   answer fails and the gold still passes. The sampled audit also runs in
   reverse on decoys: the judge must say the decoy does **not** entail the
   fact it shadows.
5. **Sampled LLM equivalence audit**: a second pinned model judges a sample
   of (original record, realized record) pairs for meaning equivalence;
   a column whose sampled disagreement rate exceeds the setting
   (default 2%) is **dropped from the slice** for that run and its realizer
   cache entries are evicted.
6. **Red-team re-check** (M3): cases where the realization fell back to the
   original surface are exactly the ones the red team solves; `rx_i`
   discounts them automatically.

On failure, the ordering is: realization fallback (record) → case drop →
column drop. A column never silently mixes semantics.

### 2.4 Automated red team (the metric)

At qualification, the generator scorer builds one extractor per generator.
It must be the **adaptive** red team (round 2 above), not the source-only
one: a model is given the generator's source, `N = 3` qualification packs
in both original form and **realized under a throwaway season** (fresh
style key, decoys included), a description of the realizer, and the agent
package limit, and writes a pure-stdlib extractor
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

**Round 2: adaptive red team (knows v20).** A fresh red team got the same
source and originals, **plus seeds 1-3 realized under an independent
season B** (different paraphrase workers, different seed, gold included),
the previous extractor, and a description of the realizer. It never saw
season A (the held-out scoring season).

| Generator | Extractor | Season B (train proxy) | Season A held-out, realized | + semantic decoys (M10) |
|---|---|---:|---:|---:|
| lh2gen v5 | 13,124 B, < 1.5 ms/case | 1.000 | **0.927** (0.922 / 0.906 / 0.953) | **0.193** (0.141 / 0.156 / 0.281) |
| kinlist v9 | 19,236 B + 3 KB pools from source, ~150 ms/case | 1.000 | **0.953** (0.984 / 0.953 / 0.922) | **0.401** (0.438 / 0.312 / 0.453) |

kinlist's round-2 extractor joins its three-hop chain through the
lowercase pool phrases the realizer keeps ("Wednesday seed swap", "kit
steward", "camera club") and bans trap items by a 60-term cue lexicon
("still", "for now", "recommend", "cousin", ...). Its decoy result needed
two corrections, both now in the design:

- **Decoys must be written from the fact record, by the model.** Six
  generic frames ("was offered V at a party and turned it down") left it at
  0.870: they lacked the category cues ("a chapter every night", "keeps a
  bottle in the rack") the extractor uses to recognise a fact record.
  Record-derived decoys (a model rewrote each real fact record into two
  non-entailing variants keeping its cues: "P's nephew is completely
  hooked on V at the moment ...", "P tried V at a friend's place and was
  bored within minutes ...") are signature-identical.
- **Decoys must land anywhere in the visible timeline.** Placed only in the
  last wave they still left it at 0.891, because it takes the
  chronologically first plain item. Seeded placement across all visible
  waves gives 0.401.

Its residual 0.401 is the deep chain item, which the prototype did not
shadow (only the plain-fact record got decoys). Production decoys cover
every evidence record type, chain links included.

**Surface realization does not stop a structural extractor.** The lh2gen
round-2 extractor matches no wording at all. It reduces every note to its
entity signature (people = capitalised runs never seen lower case; handles
= quoted single words; places = a capitalised word before a known place
kind; dates = explicit date else timestamp), infers the note type from the
counts (person + place = "regular at"; person + handle = handover; two
people + two handles = swap) and replays handle ownership in date order.
Renaming keeps entities consistent and paraphrase keeps the entity count
per note, so the case logic survives any meaning-preserving rewording. It
even survived handle quotes being stripped (0.94-0.97 on its own stress
test).

**Semantic decoys stop it.** `scripts/v20probe/decoy.py` adds two records
per case with the *same entity signature* as a real fact and a different
meaning ("walked past X Noodle Bar and decided against going in", "years
ago went to X a lot, but that stopped", "has never once set foot in X"),
with a fresh pseudo-value registered as a distractor of the case. The
production validator accepts all 96 cases (0 dropped). The structural
extractor falls from 0.927 to 0.193, below the BM25-echo floor (0.261 on
the decoyed packs). Its remaining solves are the cases the prototype had
no decoy frame for. A cue-word counter-attack (treat "never", "not",
"stopped" as negative) is blocked by the generators' own positive
phrasings: lh2gen's "X never misses a Thursday at Y" is a positive fact
with a negation word in it, and a model realizer expresses negation
open-endedly.

**Decoys do not hurt a reader.** The Sonnet top-25 general reader on
decoyed, realized seed 4 scores 0.781 / 0.797 (two decoy placements) on
lh2gen against 0.781 original, and 0.266 on kinlist against 0.172
original. A model reads "decided against going in" or "the grown-ups
merely put up with it" correctly; a signature counter cannot. (The kinlist
reader prompt listed "disliked, merely heard of, someone else's" among the
exclusions, a mild hint a production agent would not get.)

**Headline: share of the original score each agent keeps under the full
v20 surface (realized + record-derived, timeline-placed decoys).**

| Agent | kinlist original → v20 | lh2gen original → v20 | Kept (mean) |
|---|---:|---:|---:|
| Regex table, source-only (round 1) | 1.000 → 0.000 | 1.000 → 0.000 | **0%** |
| Structural extractor, adaptive (round 2) | 1.000 → 0.401 | 1.000 → 0.193 | **30%** |
| BM25 echo (no reading) | 0.276 → 0.057 | 0.344 → 0.261 | 48% |
| General reader, Sonnet top-25 (seed 4) | 0.172 → 0.266 | 0.781 → 0.781 | **≥ 100%** |

The regex-heavy agents land well under Peyton's 50% gate; the general
reader keeps its score. Small samples (32-96 cases, ±0.06-0.08 for the
reader), two generators, synthetic agents: this is evidence for the
mechanism, not a canary result.

### 3.3 General reader before and after realization

**Synthetic stand-ins, stated plainly.** No real SN118 agent was run: the
SN118 Backroom (artifact scope) was not connected, agent sources other than
the king's are not public, and this session had no OpenRouter key for the
local rehearsal. The "general agent" is retrieve-then-read: BM25 over the
user's visible memory, top-K records with timestamps, then a model answers
from those records only. Two readers: Claude Haiku 5.5 (top-15, a flash-class
reader like the v19 harness model) and Claude Sonnet 5.5 (top-25). The
"regex agent" is the red team's extractor. Same held-out packs, same grader.

| Agent | Generator / sample | Original | Realized | Change |
|---|---|---:|---:|---:|
| Regex table (red team round 1) | kinlist, seeds 4-6, 96 cases | 1.000 | 0.000 | **-1.000** |
| Regex table (red team round 1) | lh2gen, seeds 4-6, 96 cases | 1.000 | 0.000 | **-1.000** |
| BM25 echo (no reading) | kinlist, 96 | 0.276 | 0.172 | -0.104 |
| BM25 echo (no reading) | lh2gen, 96 | 0.344 | 0.370 | +0.026 |
| General reader, Haiku top-15 | kinlist, seed 5, 32 | 0.172 | 0.172 | 0.000 |
| General reader, Haiku top-15 | lh2gen, seeds 4-5, 64 | 0.531 | 0.648 | +0.117 |
| General reader, Sonnet top-25 | kinlist, seed 4, 32 | 0.172 | 0.109 | -0.063 |
| General reader, Sonnet top-25 | lh2gen, seed 4, 32 | 0.781 | 0.781 | 0.000 |

Reading the table:

- **Gap ratio, the number Peyton's gate needs.** The regex table keeps 0%
  of its score; general readers keep 63-122% (mean change ≈ +0.02, within
  the ±0.06-0.08 noise of 32-case samples: a repeat Sonnet run on realized
  kinlist scored 0.219 vs 0.109). This is the "general agents drop
  materially less" guardrail, met by a wide margin on this sample.
- **Absolute reader levels are retrieval-limited**, not realization-limited:
  kinlist's deep items sit three hops from the named person, and BM25 on
  the question does not retrieve hop records that never name them. A real
  memory agent with entity linking would score higher on both columns.
- **Realization can make a case easier.** lh2gen plants one-letter
  look-alike radio handles as interference; the seeded rename maps the
  look-alike pair to unrelated pseudo-names and erases the trap (Haiku
  +0.117). Production rename must **preserve edit-distance structure**:
  near-twin names map to near-twin pseudo-names (same edit distance),
  which the rename can do by deriving a twin's pseudo-name from its
  partner's by the same edit. Until then, handles inside a near-twin pair
  are not renamed.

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

### 3.5 Model spend

No OpenRouter or provider API key was used. Every model step ran as a
Claude Code subagent: red teams on Opus 5.5, paraphrase banks, decoy writer,
audit and strong reader on Sonnet 5.5, weak reader on Haiku 5.5. Subagent
token totals (including cached context re-reads): red team round 1 187k,
round 2 232k, paraphrase season A 324k, season B 433k, decoy writer 59k,
audit 55k, Haiku readers 755k, Sonnet readers 965k; **≈ 3.0 M tokens
total**, about a third of which re-ran readers after the two realizer bugs
above were fixed. Production cost per slice is estimated in section 1 (M1).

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
| Adaptive red team built for every pinned generator | adaptive red-team accuracy on realized + decoyed slices ≤ BM25-echo floor + 0.10 for every column; decoy reverse-audit entailment < 2% |
| Rename and decoy policy checks | near-twin distance preserved; gazetteer entities untouched; question-record linkage holds on 100% of kept cases |
| v20 canaries (`BenchmarkCanary`, non-authoritative) on the current top 10, starter kit, and two general agents | **Peyton's gate**: regex-heavy leaders ≤ 50% of their v19 composite; general agents drop materially less (ratio gap ≥ 0.2); ranking sane under review |
| Rollout via `start_benchmark_rollout` only with explicit operator approval | quorum per skill |

## 7. Likely effect on current leaders

- **Template-table agents** (the reported 18 MB `kg/gen/*.py` pattern, and
  any agent routing on public generator wording) lose the extraction path on
  75% of the composite (the columns) and on the realized datagen memory
  half. On the prototype a source-only table kept 0% and an adaptive
  structural extractor 30% of its score (section 3.2). A leader whose
  column scores come mostly from tables should expect its column means to
  fall to its *reader's* accuracy, i.e. what its fallback path does on
  unfamiliar text with decoys. With columns at 75% of the composite, a
  table-carried leader plausibly lands near or below half of its v19
  composite; that is a prediction to be measured by canaries, not a result.
- **General readers** kept their scores on the prototype (section 3.3);
  their absolute level is set by retrieval and multi-hop reading.
- The datagen qualifier (`q = min(1, raw/0.8)`) now bites harder on agents
  whose datagen half was carried by v19-phrase routing; that is intended.
- Generators: pure-template generators lose most credit through `rx_i`
  before realization lands and regain it after; generators with
  compositional, interference-heavy semantics gain share.

## 8. Legitimate techniques are not hurt

- **Typo tolerance**: the realizer never edits a value's spelling, and the
  production rename must map near-twin names to near-twin pseudo-names
  (same edit distance). The prototype did not, and erased lh2gen's
  one-letter look-alike handle trap (10 such pairs in one pack), which made
  realized cases *easier*. A typo budget then behaves exactly as before:
  right on typos, wrong on twins. v19 near-twin breakers are datagen cases
  and keep their designed distances.
- **General lookup data** (country lists, gazetteers, unit tables): the
  rename must cover only invented or pool-drawn names (people, handles,
  fictional venues and clubs). Real-world entities that a lookup table can
  legitimately resolve (countries, cities, languages, currencies, units)
  are kept, checked against a public gazetteer allowlist. The prototype
  renamed every mid-sentence capitalised token that is never lower-case in
  the pack, so it would have broken "Lisbon → Portugal"; this is a required
  production change, and the canary set must include an agent that relies
  on a gazetteer. The red-team discount applies to *cases*, not to agents,
  and never inspects agent code.
- **Size**: no size, import-time or RSS term is introduced.
- **Retrieval**: realized records keep their timestamps, sessions, order and
  pair ids; only surface wording changes.

## 9. Open questions

- The realizer model and its price (pin a flash-class model; record its id in
  the settings revision and the slice).
- Whether to realize assistant responses (today only prompts and questions;
  responses rarely carry values).
- Whether `RX_SOLVED_WEIGHT` should be 0 for generators (credit) and 0.25 for
  agents (score), or one number (v20 ships `0.25` as the shared default,
  operator-tunable through Platform generator settings).

## 10. Verified live audit: sakura v5/v9 and v19 Top-5 (2026-12-18)

All eight audited submissions were inspected read-only through SN118 Backroom
(`get_leaderboard`, `list_screening_source_files`, `read_screening_source_file`,
`get_screening_artifact`) in an isolated scratch directory, without executing
any untrusted code.

### 10.1 Trigger case: `sakura v5` and `sakura v9`

| Agent | Archive (gz / uncompressed) | `kg/gen/*.py` (excl. `tables/`) | `place_country_*.py` shards | v19 standing (2026-12-18) |
|---|---:|---:|---:|---|
| `sakura v5` (`901e715d-2bd7-49c2-83cb-2e095a68ee43`, policy 14) | 7.36 MB / 20.70 MiB (129 files) | **82 files, 2.84 MiB** | 24 shards × 728–740 KB = **16.81 MiB** | 0.698 (prior #3) |
| `sakura v9` (`052048d6-4337-404d-bd02-45872f5f5341`) | 7.67 MB / 25.48 MiB (238 files) | **183 files, 6.01 MiB** (+622 KB `__init__.py`) | 24 shards = **16.81 MiB** | **#1 raw (0.8202)** |

Every reported module in `sakura v5` is verified present (`kg/gen/kinlist.py`
170.5 KB, `bujhmml.py` 110.8 KB, `wrengen2_trap3_hide_decoy_v10.py` 38.2 KB,
`e44bc500.py` 31.2 KB, `forgegen_loan_chain.py` 18.3 KB, `lh2gen.py` 9.9 KB,
`gen118.py` 7.2 KB, `f_06de7b78.py` 3.6 KB), and `sakura v9` has already
expanded to **183 compiled generator modules** (`a6_*`, `airsplice`,
`column_*_registry`, `kg/crate_permits.py`, `kg/datescan.py`, `kg/casefold.py`)
plus `kg/slip.py` (dictionary-backed non-word typo repair against the compiled
question frame words so v19 typo noise still hits the regex frames). Each
module is emitted by `tools/compile_family.py` as `ops.Frame(...)` regexes plus
Python `ops` plans, and `kg/__init__.py` lists 44 `VALUE_FAMILIES` answered
directly from compiled extractors.

The 16.81 MiB `place_country_0..23.py` shards are tab-separated
`place<TAB>iso_country` lookup data (`ops.Table`), not regexes. This confirms
the Track B conclusion (section 4): a size or perf penalty would hit the
16.8 MiB lookup table while sparing the compact compiled extractors.

### 10.2 Full v19 Top-5 + peer audit

Ranks 1–8 on live v19 (2026-12-18) all descend from the same Python harness
family (`quartz-47` lineage: `answer.py`, `focus.py`, `lookup.py`, `program.py`,
`seeding.py`, `store.py`, `text.py`), while #9 (`wren-mem v93`) is the Rust
starter-kit lineage:

| Agent (v19 rank, composite) | Size (gz / uncomp) | Brittle shortcuts & assumptions found | Legitimate general techniques to preserve | How v20 addresses it |
|---|---:|---|---|---|
| **`sakura v9`** (#1, `0.8202`) | 7.67 MB / 25.48 MiB | 183 compiled per-generator regex/plan modules (`kg/gen/*.py`, `ops.Frame`), `kg/slip.py` closed-frame typo repair, `kg/datescan.py`, `kg/casefold.py`, `skema_columns` | `place_country_*` gazetteer shards, base reader fallback | Seeded LLM realization + semantic decoys break `ops.Frame` regexes & entity-signature fallbacks; `rx_i` discounts any residual template case; gazetteer names preserved by allowlist |
| **`quartz-47 v25`** (#2 / champ `ecc46e67`, `0.7470` / `0.7787`) | 82 KB / 262 KB | **68 compiled regexes in `answer.py` (`READING_GUIDES`, `NOTE_CLAUSES`)**: cue-word regex triggers (`TAKES_BACK`, `REPLACES`, `STANDS_IN`, `_RESOLVED_ALIAS`, `TIES_NAME`, `OUT_UNNAMED`, `NTH`/`RECURS`, `SETTING`, `INTERNALLY`) that inject benchmark-specific policy macros + `focus.py` `logged()` (`count(";") >= 3`) | BM25 + multi-hop retrieval, sandboxed Python calculator (`program.py`) | Realization paraphrases cue verbs (`REPLACES`, `TAKES_BACK`, `STANDS_IN`, `TIES_NAME`) into open-ended prose and drops fixed punctuation structure; v20 datagen breakers test implicit state transitions, non-quoted alias/cover prose, and post-means conditions without cue words |
| **`kestrel v7`** (#3, `0.7612`) | 89 KB / 271 KB | Inherits `quartz-47 v12` `answer.py` cue-word `READING_GUIDES` + `NOTE_CLAUSES` | `gazetteer.py` (ISO 4217/3166/IATA), `numerals.py`, `links.py`, `tally.py` (reader-driven ordered-list calculator) | Preserves gazetteer/numeral/calculator utility while v20 realization + implicit transition breakers defeat the inherited cue-word regex macros |
| **`RavenCapital v7`** (#4, `0.7551`) | 94 KB / 292 KB | Inherits `quartz-47 v13` cue-word triggers + hardcoded phonetic-alphabet / initialism / order-invariant `noun=number` indexing | Spoken-number/Roman normalization, session-window traversal | Preserves general number/session indexing; realization + decoys force semantic verification of linked notes rather than surface-pattern matching |
| **`Snake v9`** (#5, `0.7401`) | 136 KB / 425 KB | Inherits `quartz-47 v12` cue-word triggers; `sweep.py` `absent_subject()` assumes capitalized multi-word names appear verbatim in notes | Whole-set entity timeline sweep (`sweep.py`) | Consistent entity renaming + gazetteer preservation keeps `sweep.py` working on real names while semantic decoys force reading every entity's notes instead of taking first/last occurrence |
| **`marram v3`** (#8, `0.6803`) | 91 KB / 282 KB | Inherits `quartz-47 v16` cue-word triggers; `handles.py` extracts nicknames via 6 closed regex templates (`answers to`, `goes by`, `known as`, `aka`, `everyone calls`) | `forms.py` (numbers, initials, model-decoded codes) | Seeded realization + v20 implicit-alias prose breaks closed handle-regex extraction (`handles.py`) while keeping consistent handle spelling |
| **`wren-mem v93`** (#9, `0.6612`) | 6.18 MB / 13.13 MiB | 53 specialized Rust `*link.rs`/`*look.rs` lane heuristics (`lhlink.rs` 4-word verbatim anchor run, `rxread.rs` range regex) + `route_clf.rs` 768-dim logistic classifier fitted offline on 300 v18 datagen seeds | Compact policy prompt, Rust BM25/embedder retrieval | Realization breaks verbatim 4-word anchor matching (`lhlink.rs`) and shifts request phrasing distribution beyond the v18-fitted `route_clf.rs` linear boundary |

### 10.3 Concrete v20 implications from the Top-5 audit

Two findings sharpen the v20 design beyond pure `sakura`-style regex tables:

1. **Cue-word prompt-injection triggers (`quartz-47` lineage) are the second
   dominant v19 exploit.** Even non-regex-table leaders hardcode 60+ regexes
   keyed on generator-specific phrasing (`TAKES_BACK`, `REPLACES`, `STANDS_IN`,
   `TIES_NAME`, `INTERNALLY`, `logged()` semicolon counts, `handles.py`
   nickname verbs). Scorer-side realization + v20 datagen breakers targeting
   **implicit/paraphrased state transitions, un-cued retractions, implicit
   stand-in/cover handovers, and unquoted/indirect alias ties** neutralize
   those triggers without hurting genuine reading.
2. **Legitimate general tools must stay untouched.** Gazetteers (`place_country`,
   ISO/IATA codes), numeral parsers, entity timeline sweeps, and reader-driven
   calculators (`tally.py`, `program.py`) represent real memory-agent
   engineering. v20's gazetteer-safe entity rename, edit-distance-preserving
   near-twin rename, and case-level (never agent-size-level) `rx_i` discount
   preserve all of them.

## Appendix: reproducing the prototype

```bash
cd research/dittobench-datagen
go build -o /tmp/v20probe ./cmd/v20probe
# packs: build a released generator in the scorer sandbox, run 6 seeds
python3 scripts/v20probe/surface.py out.json GEN=seed1.json,seed2.json,...
python3 scripts/v20probe/run_extractor.py EXTRACTOR.py /tmp/v20probe out.json PACK...
python3 scripts/v20probe/rewrite.py skeletons skel.json PACK...
python3 scripts/v20probe/rewrite.py apply SEED BANK.json /tmp/v20probe IN.json OUT.json REPORT.json
python3 scripts/v20probe/decoy.py SEED /tmp/v20probe REALIZED.json OUT.json 2                       # place mode
python3 scripts/v20probe/decoy.py SEED /tmp/v20probe REALIZED.json OUT.json 2 POOLS.json DECOYS.json  # item mode
python3 scripts/v20probe/reader_context.py contexts 15 ctx.jsonl PACK...
python3 scripts/v20probe/regex_cost.py /tmp/regextable cost.json
```
