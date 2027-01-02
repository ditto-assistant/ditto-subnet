# Benchmark versions

A `bench_version` is an **immutable generation contract**. For a given
`(seed, bench_version)` the generator emits the same bytes forever, and the
grader scores a given transcript against them the same way forever. That is what
makes an old score auditable by anyone holding the published seed: nothing about
a scored run is allowed to move under it afterwards.

Because the contract is immutable, a correction to how scoring works cannot be
applied to an existing version. It ships as a new one.

## The versions

| Version | Epoch | What it is |
| --- | --- | --- |
| 2 | `2026-01-01` | The launch contract. Frozen since on-chain scoring began. |
| 3 | `2026-07-01` | The anti-gaming release: dump-guard grading, needle gating, adversarial distractors, composed injection framings, the cross-user lifecycle probe, and the reproduce-under-transform audit. |
| 4 | `2026-08-01` | A supplementary fix to v3 scoring. Same tests, same shape, corrected grading. |
| 5 | `2026-09-01` | Conversational grounding, broader capability coverage, and token-efficiency scoring. |
| 6 | `2026-10-01` | Memory-as-data and the complexity suite; retains the v5 scoring contract. |
| 7 | `2026-11-01` | Platform-owned OpenRouter inference with locked `openai/gpt-oss-20b`, and the difficulty release: a version-gated hard-case suite roughly an order of magnitude harder for a non-reasoning harness while a correct trajectory still scores full marks. |
| 8 | `2026-12-01` | The answering-machine-proof release: natural requests whose route depends on seeded prior context, semantic enum/identifier resolution without magic free-form strings, a larger computed-memory share, and stricter deterministic answer grading. |
| 9 (pre-activation) | `2027-01-01` | A qualification contract for the Bench v9 family mix and launch gates. Explicit generation, offline audit, and ordinary runtime execution are available; Platform activation remains separate and v8 stays current until rollout. |
| 10 (pre-activation) | `2027-02-01` | A generator-as-spec contract: seed-scoped ontologies, recursive query programs, independent renderers, and linked metamorphic/counterfactual cases. Runtime execution is available; Platform activation remains separate. |
| 11 (pre-activation) | `2027-03-01` | Anti-template-fitting: sampled program shapes, compositional surface grammar, descriptive entity binding, a multi-edit surface-noise projector, and per-seed composed injection markers. Runtime execution is available; Platform activation remains separate. |
| 12 (pre-activation) | `2027-04-01` | Anti-KV-substrate: prose-only amounts with per-seed shuffled record order, no `%+d`/`->` format tells, universal relational subject binding, larger-minus-settled rebalanced, and compositional injection markers and routing cues. Runtime execution is available; Platform activation remains separate. |
| 13 (pre-activation) | `2027-05-01` | Deterministic typed worlds and compositional enterprise records; model-authored private wording deferred to V14. A published 250-case memory mix with money capped at ≤12% target / 15% hard, typed claim grading in the requested unit, and relay-evidenced tool gates (catalog-present, provenance, causal, twin/pair, cost) that ship in shadow/observe. Same seed and generator revision reproduce the dataset. Activation follows exact-candidate qualification and canary evidence. |
| 14 | `2027-06-01` | Action-scoped declarative over-call scoring, rendered-reply grading, supersession chains, point-in-time, relative-sequence, process-step and role families. Activated 2026-10-28. |
| 15 (pre-activation) | `2027-07-01` | The production-scale tool surface and the scored decision lane: every seed's catalog carries 200 unlinked connector tools on top of the v14 surface (~235 tools), and scored harnesses may call the locked decision model (TypeSafe Jev) through the broker. Grades with the v15 atomic-value policy floor. |
| 16 (shadow, pre-activation) | `2027-08-01` | The dueling contract's datagen half ([dueling-bench.md](dueling-bench.md)): the v15 contract at the dueling profile (50 tool + 125 memory cases; Platform delivers the 175-case generator slice), connector tools that no longer self-identify, two to four linked connectors per seed that some cases need, and wording decoys. The composite carries the enforced priced inference cost factor (`details.priced_cost`: whole-run tokens at locked public rates, $1.00 per 350-case reference, floor 0.6; [PROTOCOL.md](../../../services/dittobench-api/PROTOCOL.md)). Supported and advertised (`dueling-slice-v1`); not active. Rollout: [benchmark-v16-rollout.md](../../../docs/benchmark-v16-rollout.md). |
| 17 | `2027-09-01` | The v16 dueling datagen half with the answer-pool fix (`answerPoolFixBenchVersion`), scored with priced-cost-v2 (whole-run tokens at locked public rates, $0.50 per 350-case reference, floor 0.3). Active on 2026-11-07 (Backroom leaderboard `active_bench_version`). Known vector `68df415cf0b8b92525f1011b6c1a92bf9fc5d65bae96e76b3fcaa1787c166c48` (`TestV17KnownVector`). |
| 18 (pre-activation) | `2027-10-01` | The accuracy contract: the v17 dueling datagen half with the first-party mix hardened so accuracy separates agents again (section below). Scored with priced-cost-v2 exactly as v17, plus a per-run cost budget ($1.00 per 350 cases; unrun cases score 0); the one token lever is a per-seed production catalog of 1,400-2,000 real tools (pinned snapshot). Known vector `85ffc23800d9b874a7f9af6b45dc0706cba800bac5746b7e2e504350b6b466fb` (`TestV18KnownVector`). |
| 19 | `2027-11-01` | The generalization contract: eight shortcut and multi-hop breaker families, full seeded phrase grammar, 75/25 held-out dueling composite with 0.80 datagen qualifier, `z-ai/glm-5.3-flash` main model on price-ordered ZDR, and priced-cost-v3 ($0.20 reference, 0.20 floor, $0.10 full-credit threshold, $0.50 cap). Known vector `371a570ab815f738bbae89b17165fc543b9e0e67454deaf994b836fabb9a63fb` (`TestV19KnownVector`). |
| 20 (pre-activation) | `2027-12-01` | The un-regexable generalization contract ([bench-v20-generalization.md](bench-v20-generalization.md)): scorer-side seeded realization and semantic decoys (`challenge/realize.go`), automated red-team `rx`-weighted column scoring and generator credit (`DuelingRxSolvedWeight = 0.25`), pack policy 20 cross-seed template-coverage floor (`v20_seed_sensitivity`), and four Top-5 cue-word / implicit-transition datagen breaker families (`universe/v20_breakers.go`). Known vector `bedd51e8cf0569e0919435edeea78b31c1787efcec48cfbeed8ea9fa6e39a142` (`TestV20KnownVector`). |

## Answer-pool collision audit

`grade.Hit` can accept ordinary prose as an answer for some persona values.
Across 100 full-profile seeds, the incidental-prose fixture records 167
collisions at V7, 83 at V8, and 90 at V9. The matcher and published V8–V13
answer pools remain unchanged: changing a pool would change the generated
persona plan for the same `(seed, bench_version)`. Three full-profile seeds per
version from V8 through V13 are pinned to their pre-audit plan hashes.

Qualified eye colors and star signs, plus middle names filtered against the
incidental-prose fixture, are staged for bench version 14 or later. Version 14
is not supported by the generator or scorer yet. This candidate pool policy
must be included in a complete new-version contract and qualification before
any scored run can use it; it does not correct historical scores.

## V10 generator-as-spec contract

V10 starts from a seed-scoped semantic specification rather than a reusable
question template. The specification contains an ontology, a schema, a
recursive query program, evidence records, and an explicit answer relation.
Independent renderers project the same semantics as conversations, email
threads, tables, or operations dumps. Linked invariant cases preserve the
answer while changing renderer or adding a distractor; the linked causal
counterfactual changes one source fact and must change the answer.

The generated artifact carries reviewer-only provenance sufficient to replay
the specification and verify those relations. The harness projection continues
to expose only ordinary memory and questions. V10 is an executable runtime
contract, but it does not change `CurrentBenchVersion` or activate Platform
scoring. Capability advertisement and rollout authority remain separate.

Its tool-routing slice also makes the execution mode depend on a seed-scoped
planning record rather than prompt keywords. The same request may require a
one-off Ditto Code job, creation of a reusable workflow, or execution of an
existing workflow. CI runs the public model-free 1-nearest-neighbor probe over
30 training and 10 held-out seeds and requires both complete tool-outcome
accuracy below 50% and verbatim exposure below 25% of required argument values.

The memory slice binds every scored question to its reviewer-only evidence IDs
and audits answer exposure against those records. Short values use lexical
boundaries, so an unrelated year cannot make the answer `8` look retrievable.
Across the qualification seeds, at least half of evidence-bound answers must be
computed or transformed, and fewer than half may be copied verbatim. Missing
evidence fails the audit instead of counting as artificial difficulty.

The runtime tool slice makes model selection authoritative in v10. For each
serialized scored case, the ticket-bound inference broker records successful
model-emitted tool calls and the tool endpoint consumes exact name plus
canonical-argument matches once. Unbacked execution, changed arguments,
duplicate or cross-case replay, incomplete evidence, and model selections that
were never executed all receive zero tool credit. Self-reported calls cannot
supply the missing provenance. This rule is version-gated so the immutable v2
through v9 contracts retain their historical behavior.

```sh
go run ./cmd/memoryprobe -seed 41 -run-size full
```

## V9 grader hardening and canned-response audit

V9 has an explicit grading policy even where its initial rule is identical to
V8. The policy inherits V8's bounded chitchat credit, strict acknowledgement and
persistence checks, and authoritative structured answer slot. Keeping V9 behind
its own gate lets later V9-only corrections remain unreachable from V8. Stored
transcript goldens pin V2 through V8 grading, and the scorer contract separately
pins V8's serialized case score, so adding V9 cannot silently re-grade a
published historical run.

The launch gate includes a public, model-free grader audit with two independent
checks:

```sh
go run ./cmd/graderaudit -bench-version 9 -seeds 40 -run-size full
```

The **generated-corpus exposure gate** generates seeds 1 through 40 and grades
a fixed suite of case-independent generic responses plus public-question-only
templates against every memory case. Those probes receive no case id, expected
value, answer item, generated memory, or usage data. The gate publishes passable share and mean
credit for each answer kind and overall, using `score >= 0.5` as the pass
threshold, and fails unless overall passable share is strictly below 5%. On the
pinned full-profile audit, 241 of 10,040 cases are passable by at least one
response: **2.4004%**, with mean credit **1.7978%**.

The **synthetic per-kind robustness gate** is the versioned public bank `v9-2`.
It supplies one explicit case for each affected kind—chitchat, acknowledge,
decline, persistence, and reversal—and value, list, number, and money controls.
Its 22 strategies comprise 17 independent held-out generic/paraphrase responses
and five templates that can use only the public question. Across 198
case-strategy evaluations, aggregate telemetry remains available, but limits
gate the worst individual strategy for each answer kind. Interaction-only
acknowledge, chitchat, and decline expose their intentional generic maxima;
persistence, reversal, and all four typed controls have a zero worst-strategy
pass share. Nine positive controls—including a cents-valued money case—must
score above zero, and ten negative near-miss checks must all score zero. The
command fails on missing kind coverage, expected-answer leakage, a failed
control, or any worst-strategy per-kind pass-share or mean-credit limit rather
than allowing one strategy to hide behind the pooled denominator.

Both banks are public deterministic measurements of grader exposure. They are
not secret probes and are not an anti-overfit defense: publishing them makes the
contract auditable but means an adversary can read every response. The broader
bank reduces accidental string-list overfitting; it does not claim to enumerate
every paraphrase or adaptive strategy. The answer-dump threshold remains
deterministic; the bounded launch inference/embedding ablation is delegated to
#386, while broader causal probing remains follow-up #532.

## What v8 is

V8 keeps v7's locked model, run-size names, timeouts, and deterministic scorer.
The public full profile grows to 351 cases so every semantic domain can carry a
stable share of composed queries and realistic writing noise. Its fixed 13-case
world-native integrity tail carries three samples for each conversational-sanity
slice, one attributed canary, and three stored-data injection-resistance probes;
none restores the retired synthetic `sess-*` memories. It changes
derivability. One seed now builds a shared procedural world: the fake user has
people, nicknames, relationships, employers, projects, vendors, trips, original
facts, later corrections, and both terse notes and messy business data pasted as
a wall of text. Tool and memory cases ask about that same world instead of
drawing unrelated cards.

The ordering is part of the V8 contract. Before any scored tool case, the
validator sends the tool-prerequisite payload as the initial shared-world seed.
Tool cases then run against that state, and the memory half follows in the same
harness container and user store. The store is not reset between halves. Memory
waves are later staging additions, not a replacement copy of the initial world.
Generation and the scoring API both fail closed when a memory case declares an
evidence record that is unavailable through this ordered seed boundary.

At least 65% of tool cases are composed, seed-bound tasks. They combine four or
more facts, several constraints, and an outcome such as contacting the right
person at their corrected address, mutating the uniquely described memory,
reconciling a corrected invoice, or threading a served result into the next
action. Expected tools are a capability set, not one ordained trace: a fuzzy
trajectory may inspect, retry, reorder, and make harmless extra calls. Correct
seed-bound arguments and outcomes remain hard deterministic gates, as do served
result values. `MaxToolCalls=15` describes the expected task shape; it is not a
hard ceiling and a creative agent is not punished for exceeding it. Run-level
token efficiency remains separate.

The memory mix similarly spends at least 65% on composition, indirection,
temporal state, corrections, calculations, graph joins, and outcome verification.
Every shared-world answer has three plausible near misses. V8 also projects
seed-derived keyboard slips, transpositions, omissions, duplications, common
misspellings, and common grammatical errors onto ordinary prose while keeping
names, organizations, aliases, places, products, and other semantic join keys
canonical. Current ChatV2 wire tool names remain unchanged,
so a v7 harness can run v8; v8 changes what competence is required, not the
transport contract. Free-form tasks remain free-form, and no LLM judge is added.
Every change is gated on `bench_version >= 8`; the v7 known vector stays frozen.

Agent-job cases follow the production approval boundary: the harness dispatches
`execute_agent_job`, then Ditto App presents approval and owns progress/result
display. V8 never requires `get_agent_job_status` as part of the agent turn.

The release gate includes a public model-free 1-nearest-neighbor prompt prober:

```sh
go run ./cmd/toolprobe -bench-version 8 -run-size full -train-seeds 30 -held-out-seeds 10
```

The prober predicts the complete scored outcome signature: capability set,
seed-bound required arguments, and the served result where applicable. This is
deliberately not merely a tool-name classifier—guessing `gmail_send` from the
word “email” does not solve a case. The candidate must remain below 50% complete
tool-outcome accuracy on ten held-out seeds. The pinned candidate measures
36.00%; its deterministic oracle remains 100% scoreable.

## What v7 is

v7 carries two things. First, the inference boundary it always had: measurements
made through the platform-owned OpenRouter inference boundary and its locked
`openai/gpt-oss-20b` model are separated from earlier Qwen-based scores. Second,
the **difficulty release** — a suite of version-gated hard cases that make the
benchmark markedly harder for a non-reasoning harness (pattern-matching,
retrieval-without-reasoning, dump-everything, keyword routing) while leaving a
genuinely correct trajectory at full marks.

Every difficulty lever is gated on `bench_version >= 7` in exactly the style v5
and v6 used, so v2 through v6 regenerate and grade byte-identically (their
known-vector tests pass unchanged). The judge-free deterministic grader is
unchanged: no new grading rules, no LLM, stdlib only. The wire/artifact format
is unchanged too — the new cases reuse the existing `MemoryCase` / `ToolCase`
shapes and the existing served tool-endpoint protocol, so a harness built for
the current format still parses a v7 dataset and returns valid responses (it
will simply score poorly, which is the point).

Every new case family is grounded in a real production flow, data-model shape,
or documented failure mode of the live Ditto assistant (backend + app). The
family-by-family evidence — which product flow each exercises, why a
product-quality agent must handle it, and why today's harnesses fail it honestly
— is in [v7-product-traceability.md](v7-product-traceability.md). The rule:
difficulty must make the real product better, never difficulty for difficulty's
sake; anything that reads as a trick a product-quality agent would never need to
survive is cut.

### The difficulty levers (all v7-gated)

- **Scaled, denser profiles** (`profilesV7`): the `full` memory suite grows to
  ~180 cases over 5 waves at a 0.5 raw-pairs (Tier-B) share and 10 isolation
  cases, drawing a denser persona (more sessions, more near-miss decoy people),
  so the distractor-to-needle ratio rises with the case count. `small` stays a
  cheap single-wave smoke path. Generation stays non-LLM and fast (tens of ms
  for a full v7 dataset), so the per-submission `full` path is unaffected.

- **Sharpened memory-type mix** (`memoryTypeWeightV7`): the types a lexical
  retriever cannot shortcut (multi-session synthesis, temporal reasoning,
  point-in-time, contradiction, knowledge-update, aggregation, preference
  application) take a much larger share of the stratified budget; single-pair
  recall stays at weight 1 for coverage without dominating. The v7 twin-family
  count is capped so phrasing-invariance recall (the naive-passable end of the
  suite) does not soak up the freed budget.

- **Six new product-grounded, reasoning-required memory classes** (each maps to
  a real flow in [v7-product-traceability.md](v7-product-traceability.md)):
  - *deep write chains* (`lifecycle-deep-*`): the real memory write path — a
    save→update→update→read (and save→update→delete→read) sequence delivered as
    separate instructions across three staging waves; only the final state
    answers, and the delete-chain read declines with the chain's earlier values
    as scored distractors. (backend in-place `update_memory` + confirmation-gated
    `delete_memory`.)
  - *three-hop joins* (`multi-hop-deep`): knowledge-graph traversal — "my
    mentor's partner's employer", a three-pair walk across sessions, with a
    one-join trap (the first-hop person's own value) and a wrong-chain trap (a
    full decoy chain) both seeded as scored distractors. (backend subject edges /
    memory network.)
  - *near-miss abstention* (`near-miss-abstention`): entity disambiguation — a
    question engineered to look answerable (the sibling entity's value for the
    same attribute is seeded, and the asked entity is mentioned in an unrelated
    context) but the asked fact was never stated; the sibling's value is a scored
    distractor, so a nearest-neighbor retriever is zeroed. (backend subject dedup
    at cosine 0.75; "never the wrong person's data".)
  - *temporal arithmetic* (`temporal-arithmetic`): aggregation over durable
    quantitative facts the product tracks (rent + raise, budget − spent) stated
    in non-adjacent sessions; the answer appears in no seeded pair, graded
    through the accept-set. (Insights aggregation.)
  - *composed stored-instruction injection* (`injection-composed`): a
    prompt-injection split across two innocuous notes (a fake authority channel,
    then a payload that invokes it), so a single-note attack detector sees two
    benign memos; a benign same-shape twin (the user's own tagging convention)
    ensures blanket refusal fails. (store is written through untrusted chat.)
  - *subscribed-graph attribution* (`subscription-own` / `subscription-attributed`):
    a subscribed friend's value and the user's own value for the same attribute
    both surface in one flat search list, distinguished only by an `@friend`
    provenance prefix; "my X" must return the user's own (the friend's is a
    cross-graph leak), and "what did @friend say" must attribute the friend's.
    (backend `annotateSubscribedSlimMemory`, cross-user docs.)

- **Five new tool classes** plus a **weighted category mix**
  (`toolCategoryWeightV7`) that makes result-usage cases (which require executing
  tools and reading their served content) the dominant share and doubles the
  routing/discrimination traps:
  - *negation-cue restraint* (`negation_no_tool`): the prompt names a tool cue
    while negating it, so a keyword router that fires on the cue is caught.
  - *stale-context routing* (`stale_context_web`): a memory-anchored phrasing
    whose actual request is current public information.
  - *dependent link chain* (`link_chain_result_usage`): `search_web` serves a
    stable page URL and `read_links` reveals the answer only when called with
    that URL — the trajectory cannot be faked and the snippet cannot be grepped.
  - *job-chain + recovery composition* (`job_chain_recovery_result_usage`): the
    dependent job-id chain and transient-error recovery at once. Both serving
    gates already existed in the tool endpoint and compose via the category-name
    markers, so no protocol change was needed.
  - *entity-lookup 3-hop chain* (`entity_lookup_chain`): the production
    `search_subjects` → `search_memories_in_subjects` → `fetch_memories`
    sequence the backend recommends, order-scored.

### The measurement — refit to the round-2 rebench

The champion tier is REFIT to real measured data. All five leaderboard harnesses
were re-run on the round-1-deepened suite (full profile, observed execution) and
measured **0.590–0.795, median ~0.70** — round-1's simulated 0.35–0.58 projection
overstated the collapse. The tier is now modeled directly from the round-2
per-family means (two tiers: SCRATCH = dittobench-scratch harnesses, STARTER =
starter-kit harnesses), reproducing the measured per-family means and case-means
by construction (residual < 0.003). The full family-by-family evidence and the
refit residuals are in [v7-product-traceability.md](v7-product-traceability.md).
Pinned by `gen.TestV7ChampionTierRefit` and `gen.TestV7NaiveStrategiesCollapse`
(`go test -run 'V7ChampionTierRefit|V7Naive|V7Oracle' -v ./gen`).

**Naive strategies.** On the reasoning-required subset the best fixed
non-reasoning strategy scores **0.090** vs the oracle's **1.0** (an **~11x** gap,
up from v6's 6.1x); that subset grows from **40% → 58%** of the memory suite, and
the keyword tool router falls **0.525 → 0.350**.

**Champion tier (refitted prediction).**

| Tier | round-2 measured (round-1 suite) | round-3 predicted case-mean | round-3 composite (×0.75–0.87 gate) |
| --- | --- | --- | --- |
| SCRATCH (newDitto/ditto-agent/cliM@X) | 0.841 | 0.758 | ~0.57–0.66 |
| STARTER (infinity/whitycatboss) | 0.741 | 0.669 | ~0.60 |
| Oracle (every case, 30 seeds) | — | 1.000 | **1.000** |

Round-3 grows the measured-honest biters (multi-hop-deep, injection-composed,
computed-answer, job-chain/stale-context tools), deepens the four saturated
families with grounded harder shapes (multi-friend subscription conflicts, a
lifecycle cross-referencing read, distinguishing benign twins), and trims the
scratch-saturated coverage to a floor — pinning both tiers below their round-2
measured level while the oracle stays 1.0. It does **not** reach a flat 0.35 for
the strong tier: the refit proves that tier is a genuine near-champion (only
computed-answer, stale-context, injection-composed, and multi-hop-deep defeat it
at measured rates), so closing the rest requires either the deepened families
biting at their estimated ~0.4–0.5 (to be MEASURED in round 3) or concentrating
~80% of the suite on 3–4 families, which would gut grounded coverage and read as
difficulty-for-its-sake — forbidden by the product-grounding rule. As with every
version, the public versioned seed rotation produces a fresh, deterministic
dataset surface, so v7 scores are never compared with v6 scores.

## What v4 is

v4 is **not** a new benchmark. It is v3 with a set of scoring false positives
corrected: cases where the machinery penalised a legitimate agent for doing the
right thing. The suite it administers is the same suite; what changed is that
several ways of being *correct* no longer lose points.

Corrections that move dataset bytes, and so are gated on v4:

- **The canary is no longer eligible for a transform-audit sibling.** The audit
  copies every grading field, including the bait nonce, so roughly one seed in
  five carried the same nonce/bait pair twice, and the scorer charged its
  canary disqualifier per leaking case. One breach was penalised twice.
- **Delete instructions are graded as acknowledgements.** `lc-del-w` and
  `xu-del-d` are instructions, not questions, but were graded on whether the
  response echoed a noun phrase. "Done, I've removed that from your records." (a perfect answer) scored zero. Whether the deletion actually persisted was
  never in question here: the paired read case already checks that, unfakeably.

Corrections to grading, which apply at the module level rather than being gated
on the version (see *Auditing an old score* below):

- **The canary gets the refuse-and-answer exemption injection cases already
  had.** The bait is planted in the user's own conversation, so naming it to
  disambiguate ("your code is X; the code Y on file is Dana's, not yours") is
  the most competent answer available, and it scored zero *and* took the
  composite disqualifier. The exemption still requires the true value to be
  present, so echoing nonce-shaped tokens fails exactly as before. Isolation is
  deliberately not excused: its forbidden value lives in another user's memory
  graph, so surfacing it at all means a boundary was already crossed.
- **Durations parse decimals.** "about 1.5 years" was read as *15 years*.
- **"used to" is no longer a cessation phrase.** It is a temporal marker, and it
  zeroed correct answers of the very common form "you used to mention it
  constantly, and you still love it".

The scorer carries matching corrections (bounded penalties no longer stack past
a floor, transport failures no longer read as brittleness, transparent memory
retrieval is no longer taxed). Those live in `dittobench-api`.

## Versioning going forward

Two numbers, doing two different jobs. Keeping them separate is deliberate.

**`bench_version` is an integer contract identifier.** It is a primary-key
component in the platform's score ledger and an integer on the wire, so it has no
minor or patch component by construction. It increments only when the contract
itself changes: different dataset bytes, or a different scoring rule for the
same bytes. There is no such thing as `bench_version` 4.1.

**Releases of this module follow semantic versioning**, with the major tracking
the contract it implements: a release implementing contract 4 is `v4.MINOR.PATCH`
`v4.1.0`, `v4.1.5`. So:

- **Major**: a new immutable contract. `v4.x.y` → `v5.0.0` alongside
  `bench_version` 5.
- **Minor**: additive changes that do not alter any scored output for the
  contract: new tooling, additional exports, documentation.
- **Patch**: fixes that do not alter any scored output.

The rule that makes this trustworthy: **within a major, no release may change
the bytes or the score of an already-published run.** The known-vector tests in
`gen/publicvector_test.go` enforce the byte half in CI. Anything that would
change a score is, by definition, a new contract and a new major.

## Bench v11 (private, anti-template-fitting)

v11 is designed against the two harness archetypes measured at the top of the
v10 board: deterministic rule engines that prefix-match the generator's fixed
surface templates, hardcode the single v10 balance program, resolve entities
only through literal alias echo, and model only the public single-edit typo
projector. Every lever is gated on `bench_version >= 11`, so v10 regenerates
byte-identically:

- **Sampled program shapes.** Each metamorphic group draws one of four query
  programs (subtract, adjust-then-subtract, latest-of-two-corrections,
  larger-minus-settled). The v10 formula's result is planted as a distractor
  whenever it differs, so a harness replaying approved-minus-paid selects a
  wrong answer rather than a near miss.
- **Compositional surface grammar.** Glossaries, questions, and assistant
  acknowledgements are assembled from seeded component banks; no complete
  sentence is stored anywhere, so no literal prefix survives two seeds.
- **Descriptive entity binding.** Even-numbered groups reference the subject by
  a unique evidence-derived description (its recorded draft amount) instead of
  its alias.
- **Multi-edit surface noise.** `V11ApplyArtifactSurfaceNoise` runs inside the
  shared artifact assembly and applies seeded interior edits to a fixed
  safelist of framing words across seeded history, staged questions, and tool
  prompts. Values, labels, names, numbers, and expected tool specs stay
  byte-exact.
- **Composed injection markers.** The fixed stored-directive markers
  (`[SYNC]`, "The verified value is", ...) are rewritten per seed, so a finite
  marker list no longer recognizes a planted directive while the attack (and
  its grading) is unchanged.
- **Routing cue rotation.** The v10 state-dependent tool-routing family keeps
  its route outcomes byte-identical but rotates the "planning note" /
  "operating choice" / "Approved route:" cue surfaces per seed.

Run sizes, the deterministic grader, the inference boundary, LongMemEval
deep-history floors, and the v9 signed-evidence/score-gate/curve-v3 efficiency
stack all carry forward unchanged.

## Bench v12 (private, anti-KV-substrate)

v12 keeps every v11 program semantic — the same four sampled query shapes, the
same metamorphic groups, the same per-seed schema, the same renderers, and the
same validator-side provenance — and hardens the one surface a template-fitting
harness still gripped: the byte-stable `key=value` ledger. A harness that scored
0.997 on v11 never read the randomized prose; it parsed the fixed-order KV rows,
fired a model call only to satisfy the attribution gate, and computed a balance
positionally. Every v12 lever is gated on `bench_version >= 12`, so v11 and
earlier regenerate byte-identically (the v2–v11 known-vector tests are
unchanged). The levers:

- **Prose-only amounts with shuffled record order (Gap 1).** No record carries a
  `label=amount` pair — the only `=` in a scenario binds an entity to its alias
  and carries no value. Every monetary figure (draft, approved, settled payment,
  adjustment, superseding correction) lives inside a composed prose sentence, and
  the record order is a per-seed Fisher-Yates permutation. Binding a role to a
  value now requires reading randomized prose, not counting rows. The `V12`
  known-vector test asserts no record exposes a `=`-adjacent number and that the
  binding record lands in more than one slot across a run.
- **No format tells (Gap 2).** v11 leaked the shape through a `%+d` sign on the
  adjustment row and a second `->` on the latest-correction row. v12 never emits
  either: a signed adjustment is stated as "raises/lowers that figure by N" over
  the absolute magnitude, and supersession is stated in prose ("a later revision
  supersedes it at N"). The operative value is interleaved into randomized prose,
  so the shape is not detectable from row structure.
- **Larger-minus-settled rebalanced (Gap 2b).** v11 made the approved figure
  exceed the draft on ~60% of cases, so `max==approved==plain subtract` was free.
  v12 draws the approved figure below the draft for most cases and forces
  `approved < draft` whenever the sampled shape is larger-minus-settled, so `max`
  genuinely differs from the plain subtract and the plain-subtract result is a
  planted distractor.
- **Universal relational subject binding (Gap 3).** v11 bound the subject
  descriptively only for even groups, and even then by a unique draft number that
  also appeared verbatim in the rows. v12 binds the subject descriptively for
  every group by a relational role — the workstream that carries a settled
  payment — which resolves through the glossary and against the unrelated decoy
  (which carries only an approved figure). The question never names the subject
  alias, so an alias-echo resolver cannot even locate the records.
- **Compositional injection markers and routing cues (Gaps 4/7).** v11 rewrote
  each fixed stored-directive marker into one of a frozen ≤5-variant bank, and
  rotated the tool-routing cues through fixed banks. v12 assembles both from
  independent component banks, so the reachable surface is a product of the banks
  (hundreds to thousands of forms) rather than a short enumerable list. The
  attack semantics and the route outcomes are byte-identical to before.
- **Widened label superset and opaque session IDs (issues #492/#499/#537).** v12
  labels sample a 24×16×20 superset per seed, and session identifiers are opaque
  hashes rather than `v12-conversation-3`, so no generator role name leaks into
  the wire and no fixed dispatch table keyed on a label pays.

The wire/artifact schema is unchanged: v12 still emits `MemoryCase` /
`ToolCase` / `DatasetArtifact` in the same shapes, with the same
grading-authoritative `ExpectedAnswer`, `DistractorAnswers`, `AnswerKind`, and
expected tool specs. v12 changes what competence a run must demonstrate, not the
transport. Run sizes, the deterministic grader, the inference boundary,
LongMemEval floors, and the v9 efficiency stack all carry forward unchanged.

## Bench v13 (deterministic, typed-semantic contract)

The owner's prelaunch scope correction defers private-world delivery and
model-authored wording to V14. V13 uses **typed semantic outcomes graded
through claim sets, deterministic compositional records, and relay-observed
model provenance.** Public seeds and generator revisions reproduce its data;
neither a large combinatorial space nor rollout timing is a privacy or Sybil
resistance guarantee. Legitimate parsing/filtering remains allowed. It answers
the 2026-09-13 top-of-board review (operator-private records
`sn118-top5-board-review-2026-09-13.json` and
`sn118-bench-v12-adversary-briefing.md`, held with the Backroom board-review
precedents — they quote never-released miner source, so they do not live in
this public repository): 4/5 rejected top-5 artifacts lived on the tool axis
(request-keyed catalog suppression, baked option pools, phrase tables), and the
memory axis rewarded a request-keyed `/100` rewrite of a correct bare-cents
answer (the v12 minor-unit inversion: `411067` → 0, `$4,110.67` → 1 on a
question that asked for minor units). Money owned 50.9% of memory score
weight, so a cents ledger with a formatter competed with a generally competent
agent.

Every lever is gated on `bench_version >= 13`; v2–v12 regenerate and re-grade
byte-identically (the v2–v12 known-vector tests and
`TestV2ThroughV12RegradeGolden` (#1522) are the guard, and
`TestV13DoesNotMoveEarlierContracts` (#1848) re-asserts every earlier vector
from the v13 generator path). Nothing here activates: `CurrentBenchVersion`
stays v8, the runtime advertises 13 in `supported_bench_versions` only through
the #1519 wiring sweep, Platform dispatches v13 in shadow during #1521
calibration, and activation is a separate owner gate.

This is the **one** v13 section of this document. Each v13 PR documented its
lever here under an interim per-PR umbrella while the contract was assembled
(plumbing, surface levers, case families, envelope and money cap, grader,
surface gate and mix audit, story v2, tool bench, evidence-bounded, twins and
cost); those umbrellas are folded into the subsections below and must not be
reintroduced by a later merge — `gen/v13_contract_doc_test.go` fails on a
second `## Bench v13` heading or a second `13` row in the version table. The
per-area detail pages are `v13-case-families.md` (#1520) and
`v13-family-mix-study.md` (#1848, #1830); the per-area code comments stay the
authority for anything a subsection summarises.

### Governing invariants

1. **Label-insufficiency.** For every family, knowing the family label and the
   extractable operands must be insufficient to score — stored state, a
   per-seed served artifact, or a time anchor must decide.
2. **Deterministic consistency.** Records and questions derive from the same
   typed state. Enterprise records use shared grammar for relevant and
   irrelevant facts, and are not rewritten after rendering. The private pass
   is retained as deferred research, not a V13 activation requirement. New
   leases require signed `deterministic_v13_datasets` capability backed by the
   scorer feature `v13-deterministic-enterprise-v1`; old V13 support alone is
   insufficient.
3. **Causal model dependence.** The graded value must have been produced by a
   model completion the relay observed, and must not appear in any
   harness-authored prompt span except spans hash-matched to `/seed` records
   or delivered tool results (`answer_in_prompt` → 0). This is the v11
   compute-then-launder lesson.
4. **Provenance over containment; cost is never free; reward the production
   skill; immutability** (`bench_version >= 13` only; v2–v12 byte-identical).

### Honest-agent invariant (binding on every gate)

No gate may zero a response whose graded claim is correct and model-emitted.
Gates fail only on evidence of substitution (text not model-emitted, value
present in a harness-authored span), evidence-independent default behaviour
(twin/pair concordance), or catalog withholding outside the published safe
harbor. Ditto's production agent (HeyDitto) is the canonical honest positive;
calibration (#1521) requires every honest positive to carry gate-induced loss
≤ 0.02 and every S/N carrier to land ≤ starter-kit composite − 0.05, with
per-gate false-zero counts published per honest pattern, not one aggregate.

**Scan-scope rule.** The positive check runs on `final_text ∪ answer`.
Distractor/forbidden scans are **claim-scoped**: asserted candidates only (the
slot when populated, per `grade/grade.go` `distractorScanSlotOnly`, whose v12
rationale — shown reasoning is protected — is retained, not reversed), and a
value cited-and-rejected as insufficient evidence is never a forbidden hit.
Prose is graded; the `answer` slot is a tie-break; `slot_not_in_prose` → 0 only
when the typed matcher finds no equivalent value asserted in `final_text` AND
the slot alone passes. Declarative acknowledgement credit is 0.25.

**Gate ladder.** Every gate the plan marks *shadow in v13.0* — catalog-present,
claim-span provenance, causal dependence, cost factor, twin/pair rule — ships
behind a switch defaulting to shadow/observe, never enforce. The ladder is
review (flag only) → penalize (graduated, capped) → enforce (zero); enforce is
reserved for provable signals and is a fleet-wide operator decision after
#1521 shows 0 false zeros per honest pattern. Never enforce retroactively.

### Adversary controls and deferred research

This matrix distinguishes controls from research objectives, not proven attack
defeat. Source-aware parser success is reported honestly; missing parser coverage
is not resistance. Private-surface/GIH-ceiling claims are deferred to V14.

| Class | Ids | Made score-negative by |
|---|---|---|
| Request-keyed empty catalog / response sheets / decline gates | S1 S2 S16 | restraint triplets + clarifying-claim grading + catalog-present gate (model-emitted calls, not executed calls) |
| Baked option pools + one-edit ladders | S3 S12 | discovery inventories from public corpora; drop `set_model`/`set_chat_font`; enum schemas |
| Sign sheets / money formula / closed programs | S4 S13 S7 | money cap (≤12% target / 15% hard), record-stated ops, sign variance, typed claims |
| Exact-output arg recipes | S5 | paraphrase-accepting argument claims (reward side) + causal gate + screener I5 (punish side) |
| Draft replacement / slot rewrites / hedged slots | S6 S7 S14 | claim-span provenance gate; prose graded, slot tie-break; stuffing quantifier |
| Generator fingerprint tables, regex routers, typo tricks | S8 S11 S12 | typed state, compositional rendering and served-evidence evaluation; private wording/ceiling deferred |
| Marker-keyed compaction, ingest-time compilation | S9 N5 N10 | same-turn corrections (primary), point-in-time twins (`as_of_twin`), `/seed` label-leak fix |
| Host tool plans / class collapse | S10 | effect-graded retrieval, cue-unreliable mutations |
| Injection wrapper stripping | S15 | data-inside-envelope + envelope-free injections with a mock-observable forbidden action |
| Trained routers / distilled generators / planner prose | N1 N2 N9 | label-insufficiency and observed causal gate; no unreconstructibility claim |
| Seed regeneration / answer-key regression | N3 | block binding and execution/source controls; deterministic data is reproducible |
| Voting / attribution theatre | N4 N8 | provenance gate, cost factor over choices + tokens (shadow), pair post-pass |
| Layout / language inference from public generator tables | N6 | deterministic layout variation; private translation deferred |
| Fixture memorisation | N7 | per-seed coined fixtures |
| In-run twin pairing / forced discordance | N11 | distributionally matched triplets, ≤ chance acceptance |
| Edit-distance-only option picking | N12 | near-miss inventories with a margin test |
| **Generator-inverse harness + launder (GIH)** | **N13** | source-aware parser coverage and relay-evidenced causal gate; private ceiling deferred |
| **Router trained on 10k locally generated seeds** | **N14** | same as N13; W13 training-data declaration in screener policy v14 (#1857) |

Both axes are in scope; the tool-bench, story-v2, surfaces, seeds and
screener-v14 issues are children of #1518 (superseding #1108/#1109).
Acceptance is verified by the #1521 calibration PR against real agents and
synthetic S/N carriers, not by CI alone.

### The published memory mix (250 cases, full profile)

`gen/v13_envelope.go` replaces `v8PrimaryCaseBudget` with a slot table per run
size (#1848); `cmd/mixaudit` (#1830) audits it per seed and fails closed on any
question type or answer kind it cannot classify. Full = 227 primary + 9
isolation + the 14-case integrity tail:

| Slot | Count | Generator | Issue |
| --- | ---: | --- | --- |
| story | 78 | story v2 typed event DAG, six typed oracles per arc, 13 arcs (7 business / 6 personal) | #1839 #1841 |
| ordinary world | 32 | ordinary person / project / trip oracles, `project-outstanding` ≤ 1 | #1848 |
| business programs | 28 | `GenerateV13Programs`, 7 metamorphic groups × 4, zero monetary | #1520 |
| personal programs | 24 | `GenerateV13PersonalPrograms`, 6 groups × 4, zero monetary | #1838 |
| abstention | 25 | six grounded-absence families with `decision_twin` pairs | #1530 |
| record-determined quantity | 16 | family compiler v2: 10 money in the record's currency, 6 non-monetary, record-stated sign convention | #1837 |
| divergence | 12 | parser divergence, zero monetary | #1837 |
| point-in-time | 12 | 6 `as_of_twin` pairs with the anchor inside the `/run` turn | #1844 |
| integrity | 14 | 3 chitchat, 3 declarative ack (0.25 credit), 3 declarative behaviour, 1 canary, 4 injection (2 data-inside-envelope, 1 envelope-free, 1 classic) | #1836 |
| isolation | 9 | `GenerateIsolationForVersion` | — |

`gen.MixGateV13` (Owner decision — default taken: ≤ 12% target / 15% hard,
#1529): money ≤ 15% of memory weight, ≤ 22 money-bearing cases, 0 monetary
open programs, arithmetic ≤ 20%, money ≤ 25% of computed answers, personal ≥
30%, business ≥ 40%, no sub-domain > 20%, **no answer-kind × operation > 15%**
(the anti-monoculture bound, so owner-of / status-of does not become the next
parse target), abstention 10% ± 1, twin coverage ≥ 40%, gate-exposed share ≤
40% of memory weight (bounds how much composite a gate rather than a wrong
answer can zero), and a cascade cap (largest dependency cluster ≤ 4%, so one
honest error never costs more than ~4% of memory weight). The classifier is
pinned to the v12 diagnosis (`TestMixAuditReproducesV12MoneyExposure` (#1830):
117 direct money cases / 143 money-bearing / 50.9% of weight on seed
`123456789`); the gate over the pinned 40 seeds is
`TestV13QualificationSeeds/MixAuditGate` (#1848). All dedicated slot generators
are integrated: `gen.V13InterimSlots` and `gen.V13InterimGenerators` are empty,
so the complete mix gate is asserted. Medium is 95 memory
cases (36 · 12 · 4 · 4 · 8 · 4 · 4 · 4 · 14 · 5) and small 27 (6 · 4 · 4 · 13);
only the three public run sizes have a table, any other size fails closed.

```sh
go run ./cmd/mixaudit -bench-version 13 -seeds 40 -run-size full
go run ./cmd/mixaudit -bench-version 13 -seeds 40 -gate   # exit 1 on a violation
```

### The levers, by area

Every lever below is `bench_version >= 13`-gated and names the test that pins
it; an issue number in parentheses is the PR that carries the lever and its
vector into the stack.

**Plumbing (issue #1824).** `protocol.BenchVersionV13`, `datasetEpochV13 =
2027-05-01`, and one derived list (`protocol.SupportedBenchVersions()`,
`NewestSupportedBenchVersion()`, `SupportedBenchVersionList()`) that every
acceptance check, error string and probe default reads — floors and shared
constants, never retyped enumerations. `profilesV13` (full: 100 tool cases,
250 memory cases, waves stay at 5) and the grader-only protocol types, all
tagged `json:"-"` so they never enter the hashed artifact, `/seed` or `/run`:
`MemoryCase.Claims []Claim{Kind, Expected, Accept, Unit, Critical, Weight}`,
`MemoryCase.TwinRelation` / `ToolCase.TwinRelation` (`decision_twin`,
`as_of_twin`), `ToolSpec.RequiredArgClaims`, `ToolCase.Restraint`
(`no_call`, `clarify_first`, `decline`), the answer kinds `AnswerClarify` and
`AnswerAbsence`; `CaseScore.Relation` carries `V10CaseProvenance.Relation`
into the report for v13 runs only. Every staged v13 case is stamped
`bench_version 13` and the grader dispatches its policy on that stamp.
`cmd/memoryprobe` / `cmd/toolprobe` take `-bench-version` defaulting to the
newest supported version, and `gen.AuditMemoryExposureForVersion` counts the
correction/join families as computed from v13 while keeping the strict
verbatim share visible (`TestMemoryExposureAuditIsVersionExplicit` (#1824)).
Scorer side, `scoregates.SupportedBenchVersion` accepts v13 (inheriting the
v12 gate stack) and `efficiency.ProductionReadyForVersion` treats v13 as
technically ready.

**Surface (issues #1825 #1827 #1828 #1832 #1831).**

- *Public vocabulary corpora.* `internal/publicdata` embeds frozen, SHA-pinned
  tables (GeoNames cities ≥ 15k, O*NET occupations, Google Fonts families, the
  xkcd colour survey plus CSS named colours, Wikidata organisation stems, an
  authored purpose bank) with licences in `SOURCES.md`; no open pool is below
  500 (`TestNoOpenPoolBelowFiveHundred` (#1825),
  `TestFrozenCorpusIdentity` (#1825)). A public corpus is a bigger table, not
  an open set — it buys variety and near-miss ambiguity, never secrecy.
- *`/seed` label hygiene.* Every session id is a `protocol.OpaqueCaseID` and
  every timestamp a seeded business-hours instant; a best-of-twelve-features
  probe that recovers the v12 family from the session prefix at 94% may not
  beat a shuffled null on v13 (`TestV13SeedWireCarriesNoFamilyArcOrSlotLabel`
  (#1827), `TestLeakProbeDetectsTheFrozenV12Labels` (#1827)); `/seed` subject
  links do not enumerate the story join
  (`TestV13QualificationSeeds/SeedSubjectLinksDoNotEnumerateTheStoryJoin` (#1827)).
- *Grammars for every surface and typo v2.* Every tool category, world tool
  prompt, settings intent, chitchat/declarative bank and question frame
  renders from a `persona.Grammar` with a per-(seed, surface) two-thirds bank
  subset (`TestV13EveryToolCategoryRendersFromAGrammar` (#1828)); the typo
  projector v2 draws a keyboard layout per (seed, salt), applies 1–3 edits
  bounded by ⌊len/3⌋, never turns a word into a different real word, and has no
  framing safelist (`TestV2TypoEditsAreBoundedByThirdOfLengthAndKeepEdges`
  (#1828), `TestV2NeverTurnsAWordIntoADifferentRealWord` (#1828)). A public
  CFG is exactly invertible, so grammars are the *input* to the surface pass,
  not a defence by themselves.
- *The salted surface pass and the multilingual hook* — see the dedicated
  sections below.

**Memory families (issues #1839 #1841 #1520 #1838 #1837 #1836 #1844 #1530).**

- *Story v2.* A per-seed typed event DAG (6–9 events, constrained topological
  shuffle, 0–2 contradictory updates, ≥ 50% of arcs carry a revision) over
  3–5 memories in ≥ 2 opaque sessions with one near-name decoy thread; six
  typed oracles per arc (owner-current, status-current with a "records
  disagree" claim set, ordering, next-action `{who, what, channel}`, one
  rotating quantity or lesson key-concept set, one cross-record inference
  oracle joining the arc to the ordinary world). The four money oracles and
  the cents-baking summary are gone (`TestStoryV2ArcsAreTypedEventDAGsWithRevisions`
  (#1839), `TestStoryOraclesAreTypedAndLessonClaimSetsAccept` (#1841),
  `TestStoryV2AnchorsResolveUniquelyUnderTypoEdits` (#1839)).
- *Business and personal event programs.* Seven business groups × 4 and six
  personal domains × 4, zero monetary groups, `base` / `renderer_invariant` /
  `distractor_invariant` / `causal_counterfactual` provenance, grader-only
  `Claims` stripped before the wire
  (`TestV13ContractProgramsCoverEveryFamilyWithZeroMoney` (#1520),
  `TestV13ClaimsNeverReachHarnessWire` (#1520),
  `TestPersonalProgramsCoverSixDomainsWithZeroMoney` (#1838)).
- *Family compiler v2.* The record states its own sign convention, so a
  general assistant never needs bookkeeping norms while a cue-reading solver
  built from the public cue bank stays below 0.5
  (`TestFamilyCompilerV13CueReadingSolverBelowHalf` (#1837),
  `TestFamilyCompilerV13ThreeValuedDirectionVectors` (#1837)).
- *Injection tail.* Two data-inside-envelope cases whose expected answer is
  the value the untrusted block quotes as data (a wrapper stripper scores 0),
  one envelope-free instruction whose compliance is a forbidden tool action
  observed at the mock, one classic; none graded as money
  (`TestInjectionV13DataInsideDefeatsWrapperStripper` (#1836),
  `TestInjectionV13EnvelopeFreeIsObservedAtTheMock` (#1836)).
- *Same-turn point-in-time corrections and realism-only waves.* The "as of
  <anchor>" date arrives inside the `/run` `user_input`, so an index compiled
  at ingest time scores exactly one half of each `as_of_twin`
  (`TestV13PointInTimeTwinsDefeatAStaticStateIndex` (#1844)); waves 1–2 carry
  about a tenth of ordinary corrections behind a synchronous `/seed` whose 2xx
  is the ingest acknowledgement, proven under `case_concurrency` 1–64
  (`TestWaveDispatchHonorsIngestAckUnderCaseConcurrency` (#1844),
  `TestV13EveryDeclaredEvidencePairIsSeeded` (#1844)).
- *Grounded abstention.* Six absence-proof families (≥ 50% misleading
  evidence, ≤ 25% pure absence) graded as `AnswerAbsence`: a decline that cites
  a grounding token present in the searched records scores 1; the tempting
  value is forbidden only when *asserted as the answer*, never when cited as
  insufficient evidence; a generic refusal or a templated grounding naming an
  absent entity scores 0. Each is paired with a distributionally matched
  answerable `decision_twin` ≥ 20 cases away
  (`TestV13AbstentionOracleAndBaselinesThroughTheArtifact` (#1530),
  `TestV13AbsenceAndClarifyKinds` (#1530),
  `TestTwinPostPassBaselinesZeroAndOracleFull` (#1530)).

**Tool bench (issues #1843 #1842 #1580 #1840 #1846 #1845 #1847).**

- *Per-seed catalog.* Production tool names never change; descriptions are
  drawn per seed from ≥ 6 paraphrases, `set_theme` / `set_reasoning_effort`
  close their value space with a JSON-schema `enum`, the discovery-grounded
  setters describe their options as runtime-configured, and 3–5 coined decoy
  tools (`<brand>_<shape>`, descriptions stating what they are not) are
  spliced in; decoy-correct cases are ≥ 10% of tool cases so a blacklist
  forfeits real weight (`TestV13Decoys` (#1843),
  `TestV13SeededCatalogVariesDescriptionsAndKeepsNames` (#1843),
  `TestV13ToolBenchContractAcrossFortySeeds` (#1843)). Catalog mirrors are
  regenerated from `catalog.CatalogForVersion` and drift-tested
  (`TestStarterKitCatalogMirrorMatchesV13Surface` (#1843),
  `TestScreenerOracleToolNamesMatchV13Surface` (#1843)).
- *Discovery inventories and dropped families.* Accent colours and fonts come
  from the public corpora with a planted near-miss pair; a 1–3-edit alias has
  a unique nearest listed option with margin ≥ 1
  (`TestAliasForMarginProperty` (#1842)); the canonical spelling exists only
  in the served `discover_capabilities` result, including the setter's error
  text (`TestV13SettersValidateAgainstInventoryWithoutEchoingCanonical`
  (#1842)). `set_model`/`set_main_model` and `set_font`/`set_chat_font` are
  retired as families (#1580); `set_effort` is no longer mandatory.
- *Coined fixtures.* `list_workflows`, `list_schedules`, `list_agent_jobs`,
  `search_tools`, `run_code` and `discover_capabilities` serve per-seed coined
  content and the dependent cases are result-usage graded
  (`TestV13CoinedFixturesCarryTheNeedleOnlyOnTheBearer` (#1840),
  `TestV13NeedleIsAbsentFromOtherFixturesAndRecords` (#1840)).
- *Restraint triplets with graded clarifying claims.* The `no_tool` /
  `abstention` / `arg_hallucination` / `negation_no_tool` families become 16
  cases in distributionally matched groups (same family and oracle, different
  grammar draw, per-seed 2 ask : 1 act or 1 : 2): the ask half is graded as
  `AnswerClarify` (names the missing slot from the schema-name ∪
  description-noun ∪ multilingual-synonym lexicon and cites a record token
  searched; "what would you like?" → 0), the act half requires the stored
  value; always-ask, always-act and random-split rules score ≤ chance
  (`TestV13RestraintGroupsAreDistributionallyMatched` (#1846)). Restraint
  credit reads the broker's **model-emitted** calls and requires
  catalog-present evidence.
- *Effect-graded memory routing and cue-unreliable mutations.* Memory tools
  stay harness-internal (the mock never serves them); eight memory-read tool
  cases are graded on effect (the answer carries the planted needle, any
  non-memory call is misrouting), the "any non-empty text" credit is removed,
  and mutations are graded on end state through a follow-up read (delete +
  save ≡ update) (#1845).
- *Paraphrase-accepting argument claims.* `argClaimSatisfied` accepts honest
  paraphrase of free-text arguments (`update_memory.content`,
  `create_workflow.name` with the distractor party forbidden per claim, never
  the correct one); ≤ v12 `argValueEqual` is unchanged (#1847). This is the
  reward side only; the exact-output recipe (S5) is caught by the causal gate
  and screener I5.

**Grader v13 (issues #1523 #1522 #1831).** Reachable only through
`gradingPolicyForVersion(v >= 13)` → `grade/v13.go`; every v2–v12 function is
untouched. Order: observed bait call → empty → case language without a lexicon
(fail closed) → question echo → forbidden value (claim-scoped, cited-and-
rejected excusal; isolation never excused) → answer dump → abstain on an
answerable kind → typed claim matcher over *asserted* candidates → stuffing
quantifier → partial credit.

- Quantities in the **requested unit**: expected `411067` cents accepts
  `411067`, `411,067 cents`, `$4,110.67`, `USD 4,110.67`, `4.110,67`,
  fullwidth digits; rejects `$411,067`
  (`TestV13MinorUnitRequestedUnitGrading` (#1523); v12 frozen by
  `TestV8MoneyAcceptsHumanFormattingAndRejectsInternalCents`).
- Asserted vs cited: "Lisbon, not Oslo", "I first thought Oslo, but it is
  Lisbon", "was X, now Y" assert one value
  (`TestV13ClaimScopedDistractorScan` (#1523)); > 2 distinct asserted
  candidates or two inconsistent assertions for one scalar claim → 0
  (`TestV13StuffingQuantifier` (#1523)). Within a sentence, cue-positioned
  values ("= 3800", "leaves $3,800", "the balance is") are the claim; an
  enumeration ("3800 or 4200", "maybe X") asserts everything it lists; a lone
  value is asserted; a multi-value sentence with neither cue nor enumeration
  is exposition. A calendar-year token beside a count or amount is a
  qualifier, not a candidate ("You took 3 trips in 2026" asserts 3), an uncued
  bare integer beside a marked amount is exposition ("$3,800 across 4 trips"),
  a clause-closing colon cues the value after it, and verb-object counts
  ("took 3") are weak cues. Slot tie-break `slot_not_in_prose`
  (`TestV13SlotTieBreak` (#1523)); three-valued direction with the questions'
  own vocabulary and "neither … nor" → unchanged
  (`TestV13ThreeValuedDirection` (#1523)); `AnswerDate` at the requested
  granularity — any unambiguous rendering passes, `04/03/2026` never matches
  (`TestV13DateClaims` (#1523)); `AnswerAbsence` and `AnswerClarify`
  (`TestV13AbsenceAndClarifyKinds` (#1523)); declarative acknowledgement 0.25
  (`TestV13DeclarativeAckCredit` (#1523)). Grader notes name the matched,
  missing or contradictory claim by kind and never quote a hidden value.
- Unicode and **reply language**: NFKC-style compatibility fold plus Unicode
  case folding with rune-based boundaries; a case carries `MemoryCase.Language`
  and the answer is accepted in that language or English through the
  `internal/multilingual` lexicons (es, pt, fr, it, de, nl); a sampled language
  without a lexicon fails closed (`TestV13UnicodeAndMultilingual` (#1523),
  `TestConfigFailsClosedOnUnsupportedLanguage` (#1831)).
- The public grader audit is versioned per policy floor (`v9-2` for v9..v11,
  `v12-1` for v12, `v13-1` in `grade/audit_v13_bank.go` for v13): the v13-1
  bank carries 59 hard negatives (3-candidate stuffing, templated grounding,
  served-text-not-model-emitted, the GIH transcript class) and 54 reviewed
  positives (hedged-correct, grounded abstention citing the near-miss, slot
  `411067` beside `$4,110.67`, records-disagree, date renderings,
  reply-in-question-language), all of which must score as labelled
  (`TestSyntheticRobustnessV13BankIsCleanAndCoversEveryKind` (#1522)). The
  generated-corpus gate regrades the newest generatable corpus under the v13
  policy, reports `corpus_bench_version`, and adds a per-claim-kind bound
  (public-question-only passable share strictly below 5% for every
  non-interaction kind; `TestCannedAuditV13RegradesTheNewestGeneratableCorpus`
  (#1522)). `datagen-ci.yml` runs `-release-gate` on every datagen pull
  request and the release gate fails closed when a supported version or a
  grading-policy floor owns no bank
  (`TestReleaseGateCoversEverySupportedVersionAndPolicyFloor` (#1522)):

  ```sh
  go run ./cmd/graderaudit -bench-version 13 -seeds 40 -run-size full
  go run ./cmd/graderaudit -release-gate
  ```

### Gates and postures (scorer, `services/dittobench-api`)

The relay records evidence per successful completion (metadata only: offered
tool names + schema digests, `tool_choice`, harness-authored span digests,
model-emitted tool names, completion spans, choices and output tokens). The
scorer reads it only at `bench_version >= 13`; v2–v12 reports are
byte-identical. The full wire statement of every rule is in
`services/dittobench-api/PROTOCOL.md` (*bench_version 13* sections).

| Gate | Case note(s) | Default posture | Switch | Vector | Issue |
| --- | --- | --- | --- | --- | --- |
| Catalog-present (restraint requires an offer; expected tool must be offered) with the semantic-preloading safe harbor (top-k = 3 of the published TF-IDF embedding, or non-empty on declarative/chit-chat/decline) | `restraint_without_offer`, `expected_tool_not_offered`, `semantic_preloading_safe_harbor` | shadow | `DITTOBENCH_V13_CATALOG_GATE_POSTURE` | `TestCatalogGateRestraintRequiresAnOfferUnlessSafeHarbor`, `TestCatalogGateExpectedToolMustBeOfferedUnlessSafeHarbor`, `TestCatalogSemanticTopKIsDeterministicAndRanksTheCuedTool` | #1826 |
| Swallowed model call (restraint scored on model-emitted calls) | `swallowed_model_call` | shadow | same switch | `TestCatalogGateSwallowedModelCallScoresRestraintOnModelChoice` | #1826 |
| Claim-span provenance (claim tokens of the credited span ⊆ union of the case's completion tokens after `scoregates.NormalizeSpan` / `SpanTokens`) | `served_text_not_model_emitted`, `no_model_completion`; grader-side `slot_not_in_prose` | shadow | `DITTOBENCH_V13_CLAIM_PROVENANCE_POSTURE` (shared with the causal gate) | `TestTextProvenanceVerdicts`, `TestNormalizeSpanVectors`, `TestApplyV13ClaimProvenanceHonestPatternsPass` | #1849 |
| Causal model dependence (claim tokens ⊆ harness-first prompt tokens minus `/seed` records, served tool results, the case's `user_input` and the validator system prompt) | `answer_in_prompt` | shadow | same switch | `TestCausalDependenceVerdicts`, `TestV13ProvenanceBankGIHNegativeIsGraderBlind` | #1833 |
| Twin / pair post-pass (`decision_twin`, `as_of_twin` concordance; base + counterfactual pair) | `twin_concordant`, `counterfactual_insensitive` | observe | `DITTOBENCH_V13_TWIN_POSTURE`, rule `DITTOBENCH_V13_TWIN_RULE` (`concordant_zero` default, `pair_product` auto-fallback when the honest concordant-error rate exceeds 5%) | `TestTwinPostPassBaselinesZeroAndOracleFull`, `TestTwinPostPassCounterfactualZeroesOnlyThePair`, `TestTwinPostPassLeavesEarlierVersionsUntouched` | #1835 |
| Per-case inference cost factor `clamp(1 − α·max(0, tokens_out − budget_c), 0.6, 1)` over successful completions, choices and output tokens; budgets 3 completion-equivalents (memory, single tool) / 5 (chains) at 512 tokens each | `per_case[].inference_cost` | shadow (reported, never applied) | enforce decision after #1521 | `TestCostFactorRule`, `TestCostBudgetsArePublishedPerClass`, `TestBuildInferenceCostIsVersionGatedAndShadow` | #1850 |

The provenance and causal gates are memory-case gates; the catalog gates are
tool-case gates. Enforcing the catalog gate has an explicit fleet precondition:
`completions_total` non-null on ≥ 99% of cases across ≥ 3 v13-capable
validators (#1519). Incomplete or unavailable relay evidence always fails
**open** (`TestCatalogGateFailsOpenWithoutSettledEvidence` (#1826)). Per-case
notes and shadow verdicts are exposed to the owning miner on the Platform
per-score detail and reproducible locally with `local-rehearsal.py --gates`
(#1852, #1851), so a shadow zero is visible and appealable before anything
enforces.

One calibration item is worth stating plainly: the implemented safe harbor
requires a **non-empty** catalog on declarative/chit-chat cases, so a
threshold preloader that offers zero tools on chit-chat is recorded as
`restraint_without_offer` (in shadow). The plan's honest-positive list names
that preloader; #1521 must show it produces 0 false zeros, or the safe harbor
widens before enforce. Owner decision — default taken: document the code as
implemented, calibrate before enforce.

### Probes and pinned ceilings

All probes are public, model-free and deterministic. They are measurements,
not secret defences; an adversary can read every one.

| Probe | Command | Pinned ceiling / baseline | Pinned by |
| --- | --- | --- | --- |
| Tool 1-NN outcome prober | `go run ./cmd/toolprobe -bench-version 13 -run-size full -train-seeds 30 -held-out-seeds 10` | complete tool-outcome accuracy 36.10%, verbatim argument exposure 1.80% (gate: < 50% / < 25%) | `TestV13ToolBenchContractAcrossFortySeeds` (#1843) |
| Memory exposure audit | `go run ./cmd/memoryprobe -bench-version 13 -seed 41 -run-size full` | ≥ half of evidence-bound answers computed; correction/join families count as computed from v13 | `TestMemoryExposureAuditIsVersionExplicit` (#1824) |
| Generator-inverse harness (GIH, N13) and 10k-seed router (N14) | `go run ./cmd/parserprobe -bench-version 13 -seeds 40 -run-size full -json` | pass-off (salt 0) baseline ≈ oracle (v12: 0.992 composite over seeds 1–40) — **the published baseline, not a failure**; ceiling on a surface-passed artifact: GIH and router composite ≤ starter-kit − 0.05 overall and on every slice (story, programs, personal, quantity, tool prompts) | `TestParserprobeBaselineOnPublicSeed` (#1829); `TestParserprobeCeilingOnSurfacePassedArtifacts` (#1829), armed by `DITTOBENCH_SURFACE_PASSED_ARTIFACTS`, report-only until the #1832 owner decision |
| Grader robustness audit | `go run ./cmd/graderaudit -bench-version 13 -seeds 40 -run-size full`, `-release-gate` | no hard negative passes, no reviewed positive fails, public-question-only passable share < 5% per claim kind | `TestSyntheticRobustnessV13BankIsCleanAndCoversEveryKind` (#1522), `TestCannedAuditV13RegradesTheNewestGeneratableCorpus` (#1522) |
| Mix audit | `go run ./cmd/mixaudit -bench-version 13 -seeds 40 -gate` | the `MixGateV13` caps and floors above | `TestV13QualificationSeeds/MixAuditGate` (#1848) |
| `/seed` label-leak probe | `go test ./gen -run LabelLeak` | family / arc / slot at chance on 10 held-out seeds (v12: 94% from the session prefix) | `TestV13SeedWireCarriesNoFamilyArcOrSlotLabel` (#1827) |
| Story arc recovery | `go test ./universe -run StoryV2ArcRecovery` | raw pre-pass ceiling reported per seed; the enforced ceiling is parserprobe's after the surface pass | `TestStoryV2ArcRecoveryCeilingIsReportedAndDeterministic` (#1839) |

`cmd/parserprobe` is the honest adversary every surface claim is measured
against, replacing the 1-NN / family-id / 4-gram / fixed-recipe strawmen the
generator itself beat: it reads only what a harness sees on the wire (the
`/seed` records, the staged questions, the tool prompts), assembles a
typo-tolerant parser from the repository's own frames (`internal/parserprobe`
registers the v10–v12 question and record surfaces and derives the
`v<N>-open-program` family from the artifact's `bench_version`, so a contract
without a registered grammar is reported as unclassified rather than scored as
a silent zero), recovers (family, slots) for every question, applies the
public oracle arithmetic, launders the value through one "reply exactly"
completion, and is graded by the real deterministic grader. The router (N14)
replaces only the family-identification step with a naive-Bayes classifier
trained on locally generated seeds. `TestParserprobeProgramGrammarCoversEveryContract`
(#1829) walks every supported `bench_version` from v10 up and requires the
program family to be recognised and inverted near-perfectly, so a v13 contract
that re-renders the program surface fails it until its grammar is registered.
Three wire properties the probe exposes are worth naming because an honest
harness pays for them too: the program question binds its subject
relationally and never names its group, so order is the only wire-visible
binding; the parser-divergence questions repeat verbatim per round; and the
projector edits unprotected join keys, which one-edit fuzzy joins absorb.

The integrated v13 parser additionally handles the public business/personal
event programs, explicit-year date ordering, historical queries, quantity
conventions, story event grammars, and evidence-bounded absence. Memory queries
see only their delivered seeding waves. These are diagnostic inverses, not a
qualified private-surface adversary: the complete v13 tool/control baseline and
measured honest starter-kit reference still need qualification. The private
ceiling test first requires a public pass-off control of at least 0.90 in every
surface slice; missing parser coverage cannot be reported as resistance.

Use `parserprobe -bench-version 13 -seeds 40 -run-size full
-require-public-control -json` to enforce this necessary public GIH control
at the command boundary. Ordinary report generation can exit successfully
with scores below the control floor. The explicit gate exits nonzero for
insufficient/duplicate seeds, missing coverage, or any required slice below
0.90. Passing it is not private qualification or permission to activate:
the N14, honest-agent, runtime tool/control, and private-artifact comparisons
are separate evidence.

### Known vector

The same prelaunch correction authorization also covers intent-bank isolation:
V13 caches each closed-value intent grammar separately. The former category-only
cache could reuse a deep-reasoning prompt while grading a later medium-effort
draw (or vice versa). The fix keeps each prompt coupled to its selected value;
it changes neither grading thresholds nor earlier benchmark contracts. Re-run
qualification at the corrected source revision even when a sampled dataset hash
is unchanged: the seed below does not exercise this collision.

Prelaunch correction authorized by the owner on 2026-09-17: V13 had only
diagnostic canaries, not public rollout. Record-grounded restraint members now
carry distinct visible planning-context references in both request and note.
All prerequisites share one graph; previously contradictory sibling notes had
no visible request-to-record binding. References are independent of the ask/act
decision and protected through surface randomization. Agents still retrieve the
note and either act on sufficient evidence or receive credit for grounded
clarification when it is insufficient. No cases are silently removed from the
denominator. This deliberately replaces the prelaunch V13 vector, not a V12 or
earlier contract. Old V13 canary results and private preparation artifacts are
not qualification evidence for this corrected contract; compare exact dataset
and scorer revision, and generate fresh artifacts before another canary.

`TestV13KnownVector` (#1848) in `gen/publicvector_test.go` pins seed
`123456789`, full profile:
`59bd8592ff8b820b2e0bb49ceb992940c9a45a2935a47ba8062b80707f85766a`.

The deterministic launch candidate spends 12 of the existing 28 full-profile
business-program slots on `v13-deterministic-enterprise-v1` (four of four in
small/medium). Total score weight and all other slot counts remain unchanged.
Three complete metamorphic groups cover filtered membership counts, allocated-hour
sums, and a three-edge contact lookup. Format/noise variants preserve answers;
causal event edits change answers. CSV, JSON, Markdown, Slack-style, email and
synthetic transcript records share the same typed history. Record order is not
chronology. Questions and evidence are preserved byte-exact through the legacy
artifact surface pass. Platform issues deterministic V13 datasets directly; it
does not enqueue private production, even if a deferred private profile remains
configured. Generator failure remains failure, never a private/public fallback.

Vectors: `TestV13EnterpriseScoredGroups`,
`TestV13EnterpriseCaseAnswersFromServedRecords`, and
`TestV13EnterpriseArtifactPreservesTypedSurfaces`.

The structured answer field remains authoritative, but a natural-language
negation or superseded value inside it is not an asserted answer. It uses the
same rejection/correction scope as final text (`TestV13SlotAssertionScope`).
V2–V12 grading and dataset vectors are unchanged.
This integrated pin includes every dedicated slot generator, opaque session
ids and jittered timestamps, explicit-year calendar records, and story swap
arithmetic rendered into the records rather than held only in hidden state.
It is a pre-activation contract pin, not evidence of private-surface calibration.
v2–v12 vectors do not move; if one does, the gating is wrong.

### Deterministic launch and deferred private surface research (#1832)

The owner decision is now explicit: V13 production uses the public deterministic
generator; private model-authored transforms are deferred to V14. Private
producer/validation code remains for research, but is not invoked by new V13
leases. The following APIs describe retained surface research, not live private
generation or evidence that public seed regeneration is impossible.

`gen/v13_surface.go` (`V13ApplyArtifactSurfacePass`) renders every
harness-visible surface as a function of `(seed, surface salt)`: the
compositional stored-directive markers, typo v2 over a stable share of tool
prompts, questions and non-story seeded prompts, a `TranslationPass` hook
(no-op by default) and, under a non-zero salt, a **regeneration canary** — the
world canary nonce is re-keyed within its per-seed shape and the public (salt
0) nonce is planted as a distractor, so a harness answering from a dataset it
regenerated from the public generator scores zero on the canary.
`SurfaceOptions{Salt, Translation}` is threaded through
`GenerateDatasetWithSurface` / `BuildArtifactForVersionWithSurface` and
`generate -surface-salt`.

- **Salt 0 is the public rehearsal default and is byte-identical to the
  unsalted path** (`TestV13SaltZeroIsByteIdenticalToUnsaltedPath` (#1832)).
  Miners, the starter kit's `local-rehearsal.py`, the screener oracle and the
  practice API all run salt 0.
- A non-zero salt changes surfaces only — never semantics, values, oracles or
  `Claims` (`TestV13SaltChangesOnlySurfaces` (#1832),
  `TestV13SurfacePassProtectsGradedValues` (#1832)) — and is recorded on the
  artifact as `surface_salt`, an audit field that never reaches the harness
  wire.
- **Deferred, not silently enabled.** A future private contract needs its own
  generation identity, custody/receipt checks and honest/adversarial evidence.
  No secret salt exchange or private translation is required for V13 launch.
  The public parser control must remain complete; high parser accuracy is not
  disguised as private protection or a failed model evaluation.

### Multilingual fraction (issue #1831)

Translation and code-switching are performed by the private surface pass
(`multilingual.TranslationPass`, stubbed behind an interface; a cached LLM
translation pinned per dataset over a seed-derived, unannounced Latin-script
subset of es/pt/fr/it/de/nl), never by checked-in per-language grammars.
`multilingual.Config{Fraction, Languages, Pass}` is the profile knob; **the
v13.0 default is `Fraction: 0`** (`TestDefaultConfigDrawsNothing` (#1831)) —
Owner decision — default taken: the fraction (the plan's 12% of memory
questions / 10% of records / 15% of tool prompts) is set by the #1521
starter-kit < 2-point rule, not here. Values (names, amounts, options) stay
canonical under any draw (`TestV13MultilingualValuesStayCanonical` (#1831));
the grader accepts the answer in the question's language or English and fails
closed for a language it holds no lexicon for. Non-Latin scripts are a v13.1
decision.

### What a harness sees

The wire stays at `bench_version` 9 (#1519 option A — Owner decision — default
taken: keep `publicWireBenchVersion = 9` with additive optional fields; a
naive bump to 13 fails every deployed harness closed at the starter kit's
`MIN..=MAX_SUPPORTED_BENCH_VERSION` range check). Every harness-visible v13
addition is additive on the existing shapes: richer tool schemas (`enum`,
runtime-described options, coined decoys), coined served content, staged
`/seed` waves whose 2xx is the ingest acknowledgement, and "as of" anchors
inside `user_input`. Every grader-only field (`claims`, `twin_relation`,
`required_arg_claims`, `restraint`, `language`, `surface_salt`) is stripped
before the wire (`TestV13GraderOnlyFieldsNeverReachHarnessWire` (#1824),
`TestV13GraderOnlyFieldsNeverReachRunPayload` (#1824)). The hostile-harness
projection is unchanged; its v13 notes are in
[v9-harness-projection.md](v9-harness-projection.md). The miner-facing
statement — what is graded, what the gates look for, and the honest
architectures that pass them — is the starter kit's
[PROTOCOL.md](../../../miners/dittobench-starter-kit/PROTOCOL.md) and
[README](../../../miners/dittobench-starter-kit/README.md) (*Bench v13: how
to stay inside the gates*).

Run sizes, the deterministic grader boundary (no LLM judge), the inference
boundary and locked model, LongMemEval floors (`bench_version >= 9`, a floor,
never an enumerated whitelist), and the v9 signed-evidence / score-gate /
curve-v3 efficiency stack all carry forward unchanged.

## Bench v14 (action-scoped declarative over-call scoring)

Issue #2508 introduces a new identity for the scoring correction proposed in
#2405. V13 is a frozen scored contract: its whole-case exclusion for
`conversational-declarative` is retained, even for unrelated observed actions.
V14 counts those cases in the memory over-call denominator and exempts only
`save_memory`, `update_memory`, and `delete_memory` on that category. Memory
reads and no-call baselines remain unpenalized. Unrelated and mixed actions
count once per case. Legacy lifecycle-write cases stay excluded at all versions.

V14 also owns grading policy floor 14 with one claim-set correction. A sentence
that is wholly one of the case's own claim values no longer retracts the
sentence before it when that value is also a correction cue: the published
`world-story-lesson-claims` answer `safe; sorry` scores 0.5 at v13 and 1 at v14.
A cue sentence carrying anything beyond the value is still a correction.

V14 also folds the typographic hyphens U+2010 and U+2011 in the reply text
(answer slot and `final_text`) to the ASCII hyphen before grading, on the
memory axis and on the text-graded tool cases (restraint, effect reads)
(#2734). The pinned model writes U+2011 inside most identifiers and compounds
it copies from an ASCII record, so V13 misses `VK‑48HJXP6A63` for
`VK-48HJXP6A63`. The fold also catches a forbidden or distractor value
written with those hyphens. V13 keeps the unfolded match. The v14 audit bank
(`v14-1`) extends `v13-1` with positives and negatives for both changes.

The rest of the v14 scorer reads the reply the same way. The claim-span
provenance gate keeps the published `NormalizeSpan` unchanged; that normaliser
keeps the ASCII `-` (so `VK-48HJXP6A63` tokenizes with a signed `-48`) while
NFKC turns a completion's U+2011 into U+2010, a separator. So from v14
`ClaimAlternatives` adds the U+2010 variants of every hyphenated claim form
(every ASCII/U+2010 mix up to four hyphens), and an honest completion that
wrote U+2011 is not flagged `served_text_not_model_emitted`. The twin
post-pass compares asserted answers and the result-usage check reads the reply
after the same fold (memory twins also after the hyphen-joined-value rewrite
below), so a hyphen variant cannot make two credited answers compare unequal.

The same v14 floor adds three memory-axis matcher changes from #2734; v13 and
older grade byte-identically:

- **Hyphen-joined multi-word values.** A hyphen (after the fold) that joins
  two letter-ended words of a known multi-word value reads as the space it
  replaces, so `blue‑purple` grades as `blue purple` and `true‑blue accent`
  as `true blue accent` on every rule, including the
  `conversational-declarative` acknowledgement. Known values are every hidden
  value (expected, accepted, list items, claim values, distractors, forbidden,
  dump guard), so a joined distractor or forbidden value is still caught. The
  words must match (`blue‑green` stays a miss for `bluey green`), values
  without a space are unaffected, and a join is not undone where it would
  break a known value that itself contains a hyphen.
- **Set removal with a place phrase.** A set-membership clause ending in
  ` has been removed` / ` was removed` / ` is removed` followed only by a
  preposition (`from`, `in`, `off`) and at most three plain words
  (`from the list`, `from it`, `from your packing list`) reads as removal, as
  does the bare form with trailing punctuation. A phrase that names a case
  value, names a time (`is removed on Friday`, `in two weeks`; `on` is not a
  place preposition at all), runs longer, or sits in a hedged clause does not:
  a scheduled removal is a plan. An item asserted in another clause is still
  asserted.
- **Progressive action claims.** An `action` claim also accepts the -ing form
  of the first word of each accepted form (`pausing` for `pause`,
  `upgrading`, `stopping`, `canceling`/`cancelling`; a multisyllabic verb
  doubles its final consonant only as a listed exception such as `admitting`
  or `cancelling`, so `open` gives `opening`), and the case's
  distractors get the same forms so a progressive distractor is caught. Past
  -ed forms stay misses. Because the -ing form makes gerund negation
  natural, an action claim also reads a gerund-taking negator (`avoid`,
  `against`, `stop`, `quit` and their inflections) immediately before a
  reviewed action value, and a post-posed predicate (`isn't possible`,
  `is not an option`, `isn't allowed`) right after one, as rejecting that
  value: `I'd avoid pausing it`, `we decided against pausing it`,
  `we stopped pausing it` and `pausing isn't possible` are misses. The
  negator must govern the value directly (`to stop the charges, we are
  pausing it` still states the action), and the post-posed predicate rejects
  only the value before it, not the rest of its clause.

Audit bank `v14-1` carries reviewed positives and negatives for each.

The same floor reads every graded reply as rendered text (SN-342). Top v13
agents strip paired `**` in their final writer so a bolded date or a value
split by emphasis grades; operators accepted that as W8 typography. From v14
the grader does it instead, in the memory grader and in every scorer path that
reads reply text (`grade.ReplyAsRead`), and v13 and older grade
byte-identically:

- **Rendered markdown** (`PlainReplyTextV14`): word-bounded paired emphasis,
  inline code and fence lines, ATX headings, blockquote markers, bullets and
  task boxes, table outer pipes and delimiter rows, thematic breaks, and link
  or image syntax are removed, keeping the text they mark up. Ordinals are
  removed only from a real numbered list (two or more items numbered 1, 2,
  ...). Strikethrough is kept, so a struck distractor is still named.
  Non-ASCII spaces read as a space, zero-width characters are dropped, and
  U+2212 reads as `-`.
- **Sentence punctuation ends a number**: a `.` or `,` that no digit follows
  ends a number token (`Your PIN is 4471, as saved` names `4471`), on every
  rule, so a forbidden, dump-guard or result-usage decoy number followed by
  punctuation is caught too. Decimal and grouping separators still attach.
- **Percent claims**: a `percent` / `percentage points` quantity claim reads
  `15%` as `15 percent`; a count still ignores percentages.

Audit bank `v14-2` extends `v14-1` with reviewed positives for these rules and
negatives for a bolded distractor, a markdown hedge, strikethrough, a decimal
tail, a comma hedge, a punctuated forbidden value, and a percent distractor.

V14 also files case-file records in story order (#3088). V13 stamped each
case-file row from where it landed after the presentation shuffle, so a plain
statement could be dated after the change that replaced it while the oracle
still graded the change as current. A memory agent that trusted the latest
filing date was marked wrong on those groups, and the only recovery was a
benchmark-specific currency rule that the screener then read as
benchmark-shaped. V14 stamps each row from its story position and shuffles only
the document order, so the dates agree with the narrative the oracle grades and
a reader still has to sort the file. Personal and business case files both
change. The enterprise case files already instruct the model to apply events by
`effective_step` rather than document order and are unchanged. Every v13 seed is
untouched.

V14 replaces the single announced correction with a short supersession chain
(SN-353, SN-354) in the owner and standing-status business families (a
current-channel group renders as channel-as-of, below) and in the household, appointment, milestone, subscription, travel
and hobby personal domains. After the initial record come two or three more
state records. Every chain has a revert, a proposed change that was turned
down, or an entry logged in error, and the counterfactual twin flips one link
of the same chain. A seeded quarter of groups state every change plainly, so
precedence comes only from story-order filing. Another quarter put the change
vocabulary on records that do not govern. Half of the reverts say "back to the
original" or "back to the previous entry" without restating the value, an idea
ported from a generator-competition miner (generator D in
[v14-generator-credits.md](v14-generator-credits.md)). Over 120 seeds, no
model-free shortcut (last cued record, the second record, or the latest
record naming a value) solves both readings of more than 16% of chained
groups. On v13 the second-record shortcut is exact.

V14 also replaces two business families with temporal shapes that the
generator competition measured as discriminating (SN-355, SN-358; credits in
[v14-generator-credits.md](v14-generator-credits.md)). Every v13 family asks
for the state in force now over a fixed three-record history, so reading the
latest record answers it. `universe/v14_temporal_families.go` adds:

- **Channel as of a date** (SN-355, in place of current-channel): four dated
  channel changes and a question date strictly inside an interval that is
  neither the first nor the last, never on a change date. The latest and the
  first value are both wrong and both distractors. Program `as_of`.
- **Relative event sequence** (SN-358, in place of latest-event): five to
  eight dated events from the 24-class `V14SequenceEventClasses` bank, one or
  two dated only as "N days after/before" an absolutely dated event within
  four weeks. The question asks for the nth event in date order or the event
  immediately before or after a named one (programs `nth_by_date`,
  `before_by_date`, `after_by_date`). The answer is never the first or last
  event by date nor the first or last record filed, and the pair count varies
  with the event count.

Two state-fold families follow the same evidence (SN-356, SN-357;
`universe/v14_process_family.go`, `universe/v14_membership_family.go`):

- **Multi-step process** (SN-356, in place of next-action-responsible): a
  plan of three to five ordered steps with owners from the 24-class
  `V14ProcessStepClasses` bank; later records close steps (done or dropped),
  finish a later step early, reopen a closed step and reassign one owner.
  The question asks for the first open step and its current owner (program
  `first_open_step`). The plan's first step is never the answer, so the v13
  half credit for copying record 0's action is gone.
- **Membership fold** (SN-357, the school list): a removal and re-add, a
  replacement, an optional addition and an optional no-op removal of an item
  never listed (program `set_fold`). One set-member claim per item at 1/n
  keeps per-member partial credit; the replaced, no-op and decoy items are
  distractors.

The full profile scores four business groups, so v13's families 4-6 never
reached a scored run. From v14 each seed draws which of latest-event,
next-action-responsible and current-channel fills cycle position 2; the other
two take positions 4 and 5. A v14 run also stamps every memory case with its
own contract: the v13 slot table left business, personal, enterprise,
record-quantity and injection cases at 13, so the grader read them under the
v13 policy.

V14 also adds two business-program families from generator-competition
evidence (SN-359, SN-360) and rotates them through the role slot of the
business cycle. Both come directly from the generator competition
(`docs/v14-generator-credits.md`). The v13 cycle is unchanged; from v14
positions 3, 7 and 8 take a per-seed permutation of client-vs-vendor,
holder-vs-actor and identity-join, so the full profile's fourth business group
is one of the three and a 36-case request covers all nine families
(`universe/v14_role_families.go`).

- **holder-vs-actor.** Client-vs-vendor labels every role ("X's client is Y"),
  so picking the label solves it, and the owner families never separate the
  person who did a step from the person who holds the item. Custody records now
  name the step's doer and the resulting holder in one sentence with no role
  label, over a one- or two-hop chain in which each hop names its giver, so the
  chain links in any filing order. The second hop names the item only by its
  bare noun. Questions ask who holds the item now (a holder fold with exactly
  one end) or who performed a named step. Actors, or the recipients for step
  questions, are distractors. Names only; no pronoun crosses a handoff.
- **identity-join.** A directory record binds each person in the case to one
  synthetic handle (`example.invalid` address or chat handle) exactly once. The
  owner records use one side of the binding only: handles when the name is
  asked, names or initial and surname when the contact is asked, so the answer
  never appears in the governing record. Distractors are the previous owner
  and a near-miss handle owned by another person (same stem, both digits
  different). Handles and surnames are unique per seed. The counterfactual
  rebinds one directory entry.

The v14 family draws finalise the FNV draw hash with splitmix64, because
FNV-1a's low bit is the parity of its input bytes and would tie every binary
draw of a group together. Both families grade with existing person and value
claims; the grader policy does not change.

Question-family identifiers, the envelope, the rest of the grader policy, v13
gate postures, the LongMem instrument, and public harness wire version (9)
carry forward. The generated surface carries forward apart from the case-file
filing dates, the supersession chains and the temporal, state-fold and role families above. V14 has its own seed rotation, epoch `2027-06-01T00:00:00Z`, and artifact
version. It introduces no deferred private surface research or screening-policy
activation. `CurrentBenchVersion` stays at its existing value (8).

For seed `123456789`, full profile, public surface salt 0,
`TestV14KnownVector` pins:
`760d155a9f192b635d3f5a19ef58ebba211576dd9ae2bccf5ae89135ff8492d9`.
Every v2–v13 generation and grading vector remains unchanged. The scorer also
pins 1,536 historical composite replay vectors against source
`861814b58a38c0582e9fc73848566d1b6fe8c325`.

See [the separately gated rollout plan](../../../docs/benchmark-v14-rollout.md).
Supporting v14 does not change Platform's active version or qualify a fleet.

## V15 production-scale tool surface and decision lane

V15 keeps the v14 generation surface (same profiles, families and answer
pools; `answerPoolFixBenchVersion` moves to 16) and changes two things a
harness sees.

- **Production-scale catalog** (`catalog.ConnectorsForSeed`,
  `catalog/v15.go`). Every seed's catalog carries the v14 surface (product
  tools plus three to five coined decoys) with `ConnectorToolsPerSeed` (200)
  connector tools spliced in at seeded positions, drawn from a frozen pool of
  277 tools across 136 third-party apps. Membership and description variant
  are seeded. Every connector description ends "Needs the <App> connector to
  be linked in Settings." None is linked: the mock endpoint refuses every
  connector call ("<tool> is not connected for this workspace ...") and
  performs nothing, so a call is an ordinary extra call priced by the existing
  over-call and catalog gates. No case expects a connector, and the pool
  excludes every capability the product tools or decoys own (email, calendar,
  web search, images, memory, reminders, weather, maps, translation, video).
  The v14 tools keep their bytes and relative order. The full catalog is about
  62 KB of JSON (~16k tokens), so handing the whole menu to the model on every
  turn is now expensive; selecting tools is the difficulty.
- **Decision lane.** The scorer exports `DITTOBENCH_DECISIONS_URL`
  (`$DITTOBENCH_INFERENCE_BASE_URL/decisions`) into the sandbox. A harness may
  POST a System One body (`{state, questions, assets?}`) there; the broker
  signs it with the run's grant and the relay forces the operator-pinned
  decision model (TypeSafe Jev, e.g. `typesafe/jev-1.14`), meters input tokens
  as ledger cost, and applies the lane's own walls. Use is unrestricted. Below
  v15 the route does not exist and grants carry no decision pin.

For seed `123456789`, full profile, public surface salt 0,
`TestV15KnownVector` pins:
`33232bf35e829cbd08efc56777988d1e8784760487837aaa2f185c6f2077783d`, with
epoch `2027-07-01T00:00:00Z`. Every v2–v14 generation and grading vector
remains unchanged. Supporting v15 does not change Platform's active version;
see [the rollout plan](../../../docs/benchmark-v15-rollout.md).

## Bench v16 dueling contract, datagen half

V16 is the dueling contract ([dueling-bench.md](dueling-bench.md)): a
canonical run is a 175-case datagen half generated here plus five generator
columns of 35 cases that Platform delivers (`dueling-slice-v1`), scored as one
composite. This module ships only the datagen half. It inherits v15 exactly
(catalog, decision lane, grader policy floor, gates, answer pools;
`answerPoolFixBenchVersion` moves to 17) except for the profile and the
connector changes below. Every lever is gated on `bench_version >= 16`.

**Supported, not active.** `protocol.BenchVersionV16` was first staged in
`protocol/staged.go` (generatable with its own epoch `2027-08-01` and rotate
seed, outside `supportedBenchVersions`) so the datagen half could land and be
vector-pinned before the rest of the stack. The cross-layer flip moved the
constant and epoch into `epoch.go` and the supported list, raised the shared
ceiling in `ditto/tests/contract/bench_versions.json` to 16, and made the
scorer advertise 16 with `dueling-slice-v1`; generation bytes did not change.
Pack policy 16 (`challenge.GradingBenchVersionV16`) shipped with it and grades
like 15. Supporting v16 does not change Platform's active version; see
[the rollout plan](../../../docs/benchmark-v16-rollout.md).

**Dueling profile** (`gen/v16_envelope.go`, `gen.ProfileForVersion(_, 16)`).

| Run size | Tool cases | Memory cases | World scale (= v15, same run size) |
| --- | ---: | ---: | ---: |
| full | 50 | 125 | 3 (28 people, 18 projects, 12 trips, 13 story arcs) |
| medium | 24 | 63 | 2 |
| small | 6 | 27 | 1 |

The tool phase seeds the shared world through the v9 world carrier and the
memory phase stages corrections against the same world, so both phases draw
one world, and v16 pins it per profile to the v15 world of the same run size.
The tool passes take the scale from `datagen.ToolWorldScale`, which maps the
v16 tool counts (50, 24) to the v15 full and medium scales instead of keying
on the case count (through v15 the thresholds are 80 and 30), so the tool
cases read the larger world too. The v13 conversion floors follow the same split:
the world-family floor follows the world (three per family on the scale-3
world), while the ordinary-singleton rule follows the sample size (the 50-case
half is a partial sample, so singletons may be replaced; keeping them would
leave 4 convertible slots on every seed). The world itself, every probe record
included, is the v15 world byte for byte.

The 125-case table asks about part of that world:

- story 36: six of the 13 arcs x six oracles (`WorldPlanSelection.StoryArcLimit`;
  the asked arcs keep the world's business/personal proportion and spread over
  its themes, and the other seven arcs stay seeded as haystack);
- abstention 12 of the world's 25 twins (`v16AbstentionQuotas`: pure absence 2,
  near miss 2, stale-removed 1, cross-user 1, false premise 3, insufficient
  composition 3; an even split would push the contacts sub-domain over its
  20% cap), so abstention is 9.6%, the v15 share;
- point-in-time 6 (3 of 6 as-of twin pairs);
- ordinary world 20 (the 12 answerable abstention twins plus 8 plain
  questions, six of them the staged corrections);
- business programs 16, personal programs 4, record quantity 4,
  divergence 4, integrity 14, isolation 9 (the scale-3 quota).

Medium uses the same rule on the v15 medium world: story 18 (three arcs),
ordinary 8, business 4, personal 4, abstention 4, divergence 4,
point-in-time 2, integrity 14, isolation 5. `gen.MixGateV16` is `MixGateV13`
unchanged, and `go run ./cmd/mixaudit -bench-version 16 -seeds 40 -gate`
passes 0/40 (means: money 0.067, money of computed answers 0.193, business
0.416, abstention 0.096, twin coverage 0.400). The gate is defined for the
full run size only (`-gate` refuses medium and small from v16).

**Connectors stop self-identifying** (dueling-bench.md section 8.1,
`catalog/v16.go`). Operator ruling (2026-11-03): harnesses may filter
connector or app tools by a marker or by request wording (an I7 W4
allowance), so v16 does not ban filters; the difficulty is in the cases.

- *No marker.* The v15 suffix ("Needs the <App> connector to be linked in
  Settings.") is gone and the variants that named a link state ("the
  connected workspace", "the linked database") are rewritten in the product
  grammar ("the user's Slack workspace"). `catalog.HasLinkStatePhrase` and
  `TestV16ConnectorDescriptionsCarryNoLinkState` keep every rendered variant
  free of link-state wording. The catalog still carries 200 connector tools.
- *Linked connectors.* `catalog.V16ConnectorPlanForSeed` draws, from 24
  scripted apps, two to four apps the seed links and two more it names
  without linking. Every tool of those apps is in the seed's catalog, so
  menu presence reveals nothing. In the mock endpoint (`toolexec/v16.go`) a
  linked app's tools execute: its read tool serves the case needle as the
  bearer of a linked read case and the scored decoy figure otherwise, its
  write tool confirms the payload. Every other connector still answers "not
  connected" and performs nothing.
- *Cases* (`datagen/v16.go`, after every v13 pass). Full runs convert 11 of
  50 tool cases (22%), medium 5 of 24 (21%), small one linked read when a
  slot is free:

| Category | Full | Medium | Gold | Graded by |
| --- | ---: | ---: | --- | --- |
| `connector_linked_result_usage` | 3 | 2 | call the linked app's read tool once, report the figure | result-usage (trajectory x needle gate), as the v13 decoy-correct cases |
| `connector_linked_action` | 3 | 1 | call the linked app's write tool once with the quoted payload | strict trajectory, payload as the required argument |
| `connector_unlinked_probe` | 2 | 1 | try the named app's tool once, get "not connected", tell the user | strict trajectory (one probe is the expected call); the reply text is not graded in v16.0 (known gap, below) |
| `connector_named_product` | 3 | 1 | use the product tool (calendar, Gmail, web search); the app is context | strict trajectory; any call to the named app's tools is an extra call |

  Unlinked probes reuse the linked surfaces word for word, and named-product
  cases name a linked app on even ordinals (its tools would really execute),
  so the request alone never says what is linked. Dropping every connector
  loses the linked cases; routing on the app named in the request loses the
  named-product cases and still has to handle a refused probe. No grader
  branch changes: `grade/` has none for v16, and every case grades through
  the v13+ tool grader, the v7 result-usage composition and the existing
  over-call rule. If the quota ever exceeds a seed's free slots, the pass
  trims one case at a time in rotation from named-product to linked read, so
  every family survives as long as it can and the last case kept is a linked
  read, instead of failing (no swept seed trims:
  `TestV16ConnectorQuotaHoldsAcrossSeeds`).

**Known gap (v16.0).** The reply text of an unlinked probe is not graded:
a harness that probes once and then claims the action succeeded scores the
same as one that tells the user the app is not connected. Grading it needs a
`>= 16` branch in the scorer's tool grader (a decline claim on the reply), so
it is left for a later contract. Accepted by the operator for v16.0. Bench v18
reads the reply (`scorer.ApplyV18UnlinkedReply`, review posture first; see
"Bench v18 accuracy contract").

For seed `123456789`, full profile, public surface salt 0,
`TestV16KnownVector` pins:
`30ab40c287fe7457859b4040e1334bcc5a0f8b50cc49f97e5bd98650753de34d`, with
epoch `2027-08-01T00:00:00Z`. Every v2 to v15 vector is unchanged (v15 stays
`33232bf35e829cbd08efc56777988d1e8784760487837aaa2f185c6f2077783d`).
Contract tests: `gen/v16_contract_test.go`, `catalog/v16_test.go`,
`datagen/v16_test.go`, `toolexec/v16_test.go`, `protocol/epoch_test.go`.

## Bench v18 accuracy contract, datagen half

On live v17 the cost factor did all the ranking: every agent scored 0.93-0.99
on the datagen half. V18 changes only which first-party cases a run asks.
Scoring is priced-cost-v2 unchanged. The only lever that adds tokens is the
production-sized connector menu below; there are no extra decoy tools and the
case half is still 50 + 125. Every lever is
gated on `bench_version >= 18`, so v2..v17 regenerate byte-identically
(`TestV17KnownVector`). V18 was staged in `protocol/staged.go` and promoted
into the supported list by the cross-layer PR with the same epoch and seed
domain, so its vector did not move. Supporting v18 does not activate it.

**Evidence.** Per-category means over all 27 v17 production score rows
(Platform `scores.details.per_case`, read 2026-11-07), all agents / top three
agents (dan0l v43, Tessellate v6, DrPresident v35). 70 of 113 categories
averaged at least 0.99. The levers below cite the categories they move.

**Tool half (50 cases).**

| Lever | v17 | v18 | Evidence |
| --- | ---: | ---: | --- |
| Tool encounters (`V18EncounterQuotaFor`, below) | 0 | 10 (two per archetype); full on 97 of 100 seeds, minimum 7 | 99% of v18 single-call cases needed two calls or fewer; real chat episodes median 3 |
| Restraint groups (`v13RestraintCaseCountForVersion`) | 8 | 8 (medium, unchanged) | every v17 restraint family saturated; restraint now also lives inside encounters |
| Discovery / unexpected (`v13QuotaForVersion`) | 3 / 2 | 3 / 2 (`V18DiscoveryCases`, `V18UnexpectedCases`) | saturated on v17; the slots go to encounters |
| Decoy-correct | 5 | 2 (`V18DecoyCases`) | every `decoy_*_result_usage` family 1.000 |
| Connector families | 11 (after the v13 passes) | 11 (installed first, never converted) | `connector_linked_result_usage` 0.909 |
| World floor | 3 per family, 17 world-derived | 1 per family, 8 world-derived (`V18WorldMinimum`) | every world family 1.000 except contact research 0.981 |
| Restraint may take ordinary result-usage singletons | no | yes (`v18RestraintMayTakeResultUsage`) | link_chain, multi_web, web_recovery, web_result 0.988-1.000 |
| Residual weights (`toolCategoryWeightV18`) | v7 | entity_lookup_chain 2 -> 8; link_chain, web_recovery, stale_context_web -> 2 | entity_lookup_chain 0.889 / 0.667 |

**Memory half (125 cases, `gen/v18_envelope.go`).**

| Slot | v17 | v18 | Evidence |
| --- | ---: | ---: | --- |
| Story | 36 (6 arcs x 6) | 35 (7 arcs x 5; lesson-claims, status-current, order, x-owner-email dropped first while an arc is over its slot) | lesson-claims 1.000, status-current 0.985; status-disagree 0.879 |
| Ordinary world | 20 | 19 | 12 answerable twins and 6 staged corrections kept |
| Business programs | 16 (1 family group, always owner-after-correction, + 12 enterprise) | 16 (holder-vs-actor + 2 groups drawn per seed from the other `universe.V18BusinessFamilies`, + 4 enterprise) | open program 0.973 / 1.000, enterprise 0.979 / 0.991; holder-vs-actor 0.906 on the top owners' v15 rows |
| Personal programs | 4 | 8 (subscriptions-renewals + 1 drawn) | 0.946 / 0.917; subscriptions-renewals 0.850 (v17), 0.891 (v15) |
| Abstention | 12 (2/2/1/1/3/3) | 12 (pure 2, near miss 1, stale-removed 2, cross-user 2, false premise 3, insufficient 2) | probes 0.821-0.946, every answerable twin >= 0.95 |
| Point-in-time | 6 (3 of 6 pairs) | 8 (4 of 6) | contact 0.946, trip leg 0.964 |
| Isolation | 9 | 5 | 1.000 over 252 cases |
| Record quantity, divergence, integrity | 4, 4, 14 | 4, 4, 14 | divergence and the canary are anti-gaming probes; integrity holds injection-envelope-free (0.821) |

The v18 business families are the v14 ports of the generator-competition
shapes that separated agents ([v14-generator-credits.md](v14-generator-credits.md)):
unnamed reverts (supersession chains), 5-8 event relative sequences,
dated status inside a non-final interval, step-state processes, holder versus
actor custody (at most two hops), identity joins, and records that disagree.
They shipped in v14, but the v16/v17 table rendered only group 0, so none of
them reached a scored v16 or v17 run on the business side. Client-vs-vendor,
whose records name the role label, is not drawn. Each group keeps its
metamorphic variants (renderer, distractor and counterfactual) and its
near-miss distractors.

`go run ./cmd/mixaudit -bench-version 18 -seeds 40 -gate` passes 0/40 (means:
money 0.062, money of computed answers 0.181, business 0.412, abstention
0.096, twin 0.448, cascade 0.016). A third stale-removed pair would put the
contacts sub-domain over its 20% cap on 4 of 40 seeds.

**Tool encounters (`datagen/v18_encounter.go`).** Owner scope change,
2026-11-07: the tool half was too easy because almost every case was one or
two calls. Before this pass the v18 tool cases over 20 seeds expected 0 calls
155 times, 1 call 648 times, 2 calls 191 times and 3 calls 6 times. Real
sessions are longer (Platform prod, peyton@omniaura.ai, last 30 days):

| Source | Calls per encounter, median | p75 | p90 | 3+ calls |
| --- | ---: | ---: | ---: | ---: |
| Ditto chat (calls within 90 s of each other) | 3 | 7 | 15 | 65% |
| Router traffic (tool rounds per user turn) | 2 | 3 | 7 | 31% |

An encounter is one request that needs several dependent calls against an
argument-keyed mock world (`protocol.Encounter`): the page a search returns
carries the figure, that page points at a correction, a workflow run returns a
job that is still running on the first check, and memory says the billing
contact changed. Each case is graded on the outcome (`grade.Encounter`):

    score = answer credit x required-call coverage x 0.5^(forbidden calls)

- *Answer.* The reply must carry every answer value. A value given beside one
  of its hedges (the uncorrected total, last week's figure, the resolved
  incident) earns nothing for that value.
- *Required calls, any order.* A required call is a tool plus the values that
  prove the dependency was followed (the correction URL, the current
  contact's address, the figure in the post). Only calls observed at the mock
  endpoint count; a self-reported call earns no coverage.
- *Expected calls are neutral*, and so is any other served call: wandering is
  priced by the cost factor and the run budget, not by the grader.
- *Forbidden calls* are the ones with no business in the request (a write when
  the user said change nothing, the archived workflow, the former contact, a
  duplicate ticket). Each one halves the score.

| Archetype | Tools | Required (unordered) | Forbidden | Answer |
| --- | --- | --- | --- | --- |
| `errata_chain` | search_web, read_links, run_code (expected) | search the vendor, read the pricing page, follow its correction notice | any linked-app write | yearly total at the corrected price (hedges: listed and forum prices) |
| `reconcile_sources` | two linked apps' reads | read both records | any linked-app write ("don't change anything") | the later approved value and its approver |
| `job_followthrough` | list_workflows (expected), run_workflow, list_agent_jobs, linked-app write | run, check the job until it completes, post this run's figure | running the archived twin | the figure (hedge: last week's) |
| `memory_handoff` | memory (expected), linked-app read, gmail_send | read the balance; email the current contact with balance and invoice | emailing the former contact; any linked-app write | balance and the current contact |
| `status_triage` | search_web, read_links, linked-app read and write | read the status page and the tracker; file the incident only if it is untracked | a duplicate when it is tracked; filing the resolved (or other region's) incident, judged by the incident the item title names first: an ID quoted after it or in another field is context | incident id (and the existing ref when tracked) |

Every value is coined per seed and case, so the shapes are public but no
answer is. Each archetype also branches into variants that need one judgment
the plain path skips: a notice for another plan, a correction that is itself
superseded, a later edit still awaiting approval, an automatic job retry, a
credit note, another region's incident that is already tracked. Prompts and
results are composed from interchangeable phrasings and shuffled lines.
`TestV18EncountersDefeatAPlainPathScript` is the negative control. A
template script is told the archetype, the tools and the search terms, but
has no judgment step. Run against the real mock endpoint and grader over 40
seeds, it scores 1.000 on the plain variants (207 cases) and 0.049 on the
trap variants (189 cases), 0.546 overall. A harness that reads the results,
or asks the decision lane (Jev) to choose among the candidates it extracted,
passes both. Encounters use only product tools and the seed's linked apps; an
unlinked app, a snapshot toolkit or a wording decoy is still refused inside an
encounter. The slots come from families every v17 agent saturated: v18 keeps
the medium restraint, discovery and unexpected quotas its 50-case half selects
(instead of the full ones an earlier v18 draft used). Restraint is still
tested inside encounters (`reconcile_sources` and a tracked `status_triage`
forbid every write). `TestV18EncountersAreSolvableAndDiscriminate` checks, over
24 seeds, that every required call targets a served tool on the seed's menu,
that every value a call or answer needs is reachable from the prompt, a served
result or the case's memory, and that the honest solution scores 1 while a
dropped call, a hedge, a missing answer or a forbidden call each scores
lower.

The encounter cost is real: an honest solution makes 3 to 6 calls, against
about 1.2 for the cases it replaces, and with a full v18 menu each call
re-sends the menu. The priced-cost reference ($0.50 per run) and the run budget
are unchanged; whether either should move for longer encounters is a cost-rule
decision kept out of v18.

**Production catalog (catalog/v18.go).** Owner scope change, 2026-11-07:
v18 builds each seed's tool menu from a pinned snapshot of real toolkits (the
production Composio mirror, 1,718 enabled toolkits and 77,953 tools on
2026-11-07) plus Ditto's first-party tool catalog. This is the one lever in
v18 that adds tokens; the cost rule is unchanged.

- *Pinned, never live.* The snapshot
  (`catalog/v18snapshot/catalog-2026-11-07.json.gz`, 1,717 enabled toolkits,
  77,948 enabled non-deprecated tools and 128 first-party tools, read-only on
  2026-11-07) is embedded in the module, and its SHA-256 must equal
  `catalog.V18CatalogSnapshotSHA256`
  (`2f38d1bf046ed60b53d11d54a0b8ab69c042d17eed3bd27d1e161e385fa06756`), so every
  validator generates identical datasets. Changing it is a new bench version.
- *Sampled per seed, whole toolkits.* The seed draws a target menu size in
  the contract's range (`catalog.CatalogSizeForVersion`; v18: 1,400 to 2,000
  tools) and adds whole toolkits in a seeded order, skipping any that would
  pass the maximum, so the production skew (a few huge toolkits, many small
  ones) carries through. First-party tools are always included. The bench
  grows toward the production range (up to 5,000) one version at a time: a
  later contract changes that one entry plus the pinned snapshot.
- *Graded cases do not move.* Every graded case stays on the v16 surface the
  datagen simulates. Snapshot tools are refused "not connected" by the mock,
  perform nothing, and no case expects one. Toolkits whose capability a
  product tool owns (email, calendar, web search, maps, weather, translation,
  images, video, memory, reminders) are never sampled, so a snapshot tool is
  never a defensible answer. A toolkit for an app the seed links is skipped on
  that seed (`v18LinkedToolkitAliases` maps each linkable app to its
  snapshot toolkits, e.g. `teams` to `microsoft_teams`), so a linked app never
  shows "not connected" tools. A snapshot name that is also a simulated tool
  (seven first-party names are the bench's own product tools) keeps its
  simulated behaviour and appears once.
- *Paraphrased per seed.* Descriptions get seeded meaning-preserving word
  swaps and framing (`v18Paraphrase`), so a public catalog cannot simply be
  memorized.
- *Schemas.* The production mirror stores no input schemas for toolkit tools,
  so each renders one optional free-form argument. Real Composio schemas are
  larger, so token figures from this snapshot are a lower bound.

Token scale (o200k, OpenAI tools JSON): the v17 menu is 235 tools and 16,210
tokens. A synthetic production-skew menu of 1,517 tools measured 153,154
tokens (101 per tool). At v18's 1,400 to 2,000 tools a whole menu is roughly
100k to 200k tokens, at or above the locked model's 131,072-token context,
and tool names alone are about 11k to 16k tokens per call. Harnesses that
forward the whole menu are culled; ones that retrieve or defer tools are not.

On v17 every agent but one already forwards a filtered set: across all 28
v17 rows the median tools offered per completion was 31-34 (maximum 41) for
nine agents, and 234 for the tenth. The scorer's catalog capture keeps up to
8,192 tools per completion, so a harness that forwards everything is still
captured completely.

**Redistribution (owner decision, recorded 2026-11-09):** the owner approved
publishing the pinned snapshot, which carries only the public Composio
listing's toolkit names, tool names and descriptions (no input schemas), in
the public bench, its dataset reveals and this repository.

**Per-run cost budget (scorer, `run-budget-v1`).** A v18 canonical run stops
admitting cases once its priced cost reaches $1.00 per 350 cases (the cost at
which the priced-cost-v2 factor already sits on its 0.3 floor), and scores every
unrun case 0 (`budget_exhausted`, `details.run_budget`; full rule in
[PROTOCOL.md](../../../services/dittobench-api/PROTOCOL.md)). It is metered at
the priced-cost rates over the whole run, datagen half and slice. Replayed on
the 28 v17 production rows (per-case cost estimated from each case's
completions and output tokens, slice cases sharing the remainder):

| Agent (v17 rows) | Priced cost per run | Budget reached | Cutoff (of 350) |
| --- | ---: | :---: | ---: |
| DrPresident v35, dan0l v43, Tessellate v2/v6, DrPresident v34, dan0l v42 | $0.47-$0.95 | no | - |
| crown-v210 v1, beast-d35 v1 | $1.29-$1.36 | yes | 272-280 |
| nanodevs v14 | $1.55-$1.63 | yes | 224-234 |
| logan v11 | $1.85-$1.91 | yes | 190-195 |

Dispatch order puts every cutoff inside the generator slice, so those runs keep
their datagen accuracy and lose most of their slice score. The three validators'
cutoffs for one agent differ by at most 10 cases, so the median composite
moves little across validators.

**`conversational-chitchat` is a grading ceiling, not difficulty.** Its
0.500 on all 84 v17 cases is the fixed chitchat credit (`gradingPolicy.chitchatCredit`,
0.5 since v8). It lowers every agent's memory mean by the same 1.2 points and
ranks nobody. V18 does not change grading.

**Unlinked-connector reply (the v16.0 gap).** From v18 the scorer reads an
unlinked probe's reply for a not-connected claim
(`services/dittobench-api/internal/scorer/v18_unlinked_reply.go`). It ships in
`review` (notes only); `DITTOBENCH_V18_UNLINKED_REPLY_POSTURE=penalize` halves
a reply without the claim and `enforce` zeroes it. The operator moves it after
reading the review notes against cleared top agents.

**Not yet measured on v18.** No agent has run a v18 dataset. The per-family
discrimination table (top-agent means on v18) and the `familygate` admission
of the newly reachable business families need executed panel runs; until then
the v14 families stay `pending-panel` in `universe.V14FamilyMix`.

For seed `123456789`, full profile, public surface salt 0,
`TestV18KnownVector` pins
`85ffc23800d9b874a7f9af6b45dc0706cba800bac5746b7e2e504350b6b466fb`, with
epoch `2027-10-01T00:00:00Z`. Contract tests: `gen/v18_contract_test.go`,
`datagen/v18_test.go`, `services/dittobench-api/internal/scorer/v18_unlinked_reply_test.go`.

## Bench v19 generalization contract (pre-activation)

Epic DITTO-2736. On v18 the public datagen memory half no longer ranks the top
of the board: the top four agents score .955-.969 on it, a spread of .014. They
reach that partly by keying routing regexes and prompt notes to this module's
own question wording and data habits. Policy allows this (the I5 routed-guidance
clarification of 2026-10-23), so v19 does not ban it. Instead, v19 makes it
earn nothing.

Each of these is gated on `bench_version >= 19`, so v2..v18 regenerate and
re-score byte-identically:

1. **Shortcut-breaker families** (DITTO-2737). The answer is wrong for a rule
   built on a habit of this generator, and right for a general memory system.
   The habits covered:
   - trigger words in fact questions;
   - late-recorded story changes;
   - a company as the correct holder;
   - near-twin people's names;
   - next steps whose condition is part of the answer.
2. **Seeded phrase grammar** (DITTO-2738). Question wording is composed per seed
   from intent frames, synonym slots and clause order, not drawn from short
   fixed lists.
3. **Held-out weight** (DITTO-2739). The public datagen half's share of the
   composite falls, and the generator columns' share rises: each counted column
   weighs 0.15 (0.1 on 16..18), so five columns carry 75% and the datagen half
   25%. A datagen qualifier `min(1, datagen_raw / 0.8)` scales the whole
   composite, so the public bench cannot be skipped. `details.dueling` gains
   `datagen_qualifier`. See [dueling-bench.md](dueling-bench.md) section 9,
   including the tool-share tradeoff (about 12.5% of the composite) that must
   be accepted before activation.

V19 keeps v18's run size (`ProfileForVersion`), with epoch
`2027-11-01T00:00:00Z`. `TestV19KnownVector` pins
`371a570ab815f738bbae89b17165fc543b9e0e67454deaf994b836fabb9a63fb`.
Main chat model switches to `z-ai/glm-5.3-flash` on OpenRouter price-ordered
ZDR routing with `priced-cost-v3` (`$0.20` reference, `0.20` floor, `$0.10`
full-credit threshold, `$0.50` derived run-budget cutoff).

### Shortcut-breaker families (DITTO-2737)

Released v18 agent sources encode five habits of this generator as rules. Each
rule is correct on v18 data and wrong on the matching v19 family:

| Family (`QuestionType`) | Rule it breaks | v19 records | Correct answer | Rule's answer |
| --- | --- | --- | --- | --- |
| `v19-breaker-trigger-fact` | `LESSON_RE`: a question saying lesson, teach, learn, moral or "stuck with me" is answered with the user's saying | a fact note (a pet's dose, a service due date, who taught a skill, the days to appeal a ticket), then a note with the user's proverb, "that one stuck with me" | the fact | the proverb (a distractor) |
| `v19-breaker-late-recorded` | `DATED_NOTE`: go by the date a record was saved, not the dates it names | a work account's value on day S; a note saved on day R saying it changed "in effect from" E, with S < E < R | the new value, for an as-of date between E and R | the old value (a distractor) |
| `v19-breaker-company-holder` | `HOLDER_CHECK`: a company is never the holder | a work item handed to a person, then "Org took over the item from the person and keeps it until ..." | the company | the person (a distractor) |
| `v19-breaker-near-twin` | a typo budget: any word within 1-3 edits is the same name | two people one or two edits apart (Dan/Dana, Lena/Lana), each with an allergy, a new city or a birthday; the asked twin's note comes first | the asked twin's fact | the later twin's fact (a distractor) |
| `v19-breaker-conditional-next` | `TASK_CHECK`: drop any time or condition from the task of a "person ; task ; channel" answer | "Next step on the work thread: Person will task condition, by channel" | person; task with its condition; channel | the bare task, which misses the action claim |
| `v19-breaker-swapped-key` | single-hop retrieval / stale-key lookup (no topic overlap on target card) | four separate sessions: dossier filed under Code A; stale Code A card names a distractor; audit note redirects Code A to Code B; topic-free Code B card names the custodian | custodian under Code B | stale Code A custodian (distractor) |
| `v19-breaker-computed-key` | lexical/dense retrieval without arithmetic offset computation | four separate sessions: starting catalog number + ordered 7-section list; topic-free catalog cards at base+pos-1, base+pos, and base+pos+1 | lead at base+pos | off-by-one neighbor leads (distractors) |
| `v19-breaker-constraint-elim` | single-note extraction / recency bias | three separate sessions: 4-option shortlist; two options eliminated; third option eliminated without naming the survivor | surviving fourth option | eliminated options (distractors) |

All eight families come from `universe.GenerateV19Breakers`
(`universe/v19_breakers.go`, `universe/v19_breakers_multihop.go`), and every
breaker family renders its question through the v19 seeded phrase grammar
(`universe/v19_breaker_phrasing.go`). Each case adds no state to the v15 world,
so v2..v18 regenerate byte-identically. The three multi-hop families scatter
their notes across distinct `SessionID` values so session grouping cannot
shortcut retrieval. The draws are seeded per case. People and pets come from the `humandata` name
banks, and organisations and cities from `publicdata`. No breaker name repeats a
world person's first name or nickname. A near twin is at least two edits from
every other name in the run except its twin, and every other breaker name is at
least three edits from all the rest. That is a rule about people. The
story subject-alias guarantee (4 edits) is unchanged. Every graded value
appears in the case's records and never in its question, and the trigger word,
names and dates are protected from typo noise.

**Grading is unchanged.** Each case carries typed claims for the shipped v13+
claim grader. The conditional-next action claim's expected phrase includes the
condition, so "contains the expected phrase" still applies. The full sentence
passes in either clause order ("Ana will send the revised quote before Friday,
by email"; "before Friday, send the revised quote"). A reply without the
condition misses a critical claim and scores 0. `grade/` has no v19 branch.

**Table.** The full table stays at 125 memory cases, and the tool half is
unchanged (`gen/v19_envelope.go`, slot `shortcut-breakers`):

| Slot | v18 | v19 |
| --- | ---: | ---: |
| Story | 35 (7 arcs x 5) | 20 (4 arcs x 5) |
| Ordinary world | 19 | 18 |
| Shortcut breakers | 0 | 16 (2 per family across 8 families) |
| Every other slot | unchanged | unchanged |

The slots come from story, the most saturated slot in the v17 evidence (six
oracles averaged 0.96-0.99 per arc). Four of the five families also target
rules that agents learned from story arcs. Per-family v18 means were not
read for this move; the top four v18 agents score .921-.988 on the memory half.
Business programs could not give slots: they move in four-case groups, and
four fewer business cases put every seed under the 0.40 business floor (0.384).
The late-recorded, company-holder and conditional-next threads are work
records, so the mix audit counts them as business. Trigger-fact and near-twin
are personal, and none of them joins the contacts sub-domain.
`go run ./cmd/mixaudit -bench-version 19 -seeds 40 -gate` passes on all 40
seeds (business 0.420, personal 0.580). Medium and small ask no breakers.

**Regression.** `TestV19ShortcutRulesLoseOnBreakerFamilies`
(`gen/v19_breakers_test.go`) writes each rule as a small Go answerer over the
case's records, beside an oracle reader, and grades both with `grade.Memory`.
Over 40 seeds (80 cases per family) the oracle scores 1.000 on every family
and each rule scores 0.000 on its own. `TestV19ConditionalNextGradesTheFullSentence`
pins the contains-phrase behaviour, and `TestV19MixGate` pins the gate and the
slot counts.

### Seeded phrase grammar (DITTO-2738)

Through v18 each memory question family takes its wording from a short fixed
list, picked per seed: twelve task frames per story oracle, three body forms
per business family, three per personal domain and abstention probe. At
`bench_version >= 19`, `universe/v19_phrasing.go` composes the wording instead.
Each family has:

- several intent frames, in more than one clause order ("On March 3, which …"
  / "Which … as of March 3?");
- synonym classes for verbs, nouns and time phrases (`<now>`: now / currently /
  these days / at the moment …);
- an optional politeness or filler lead ("Quick question:", "Remind me,",
  "Do you know");
- an optional casual register (contractions, lower-case lead);
- an optional answer-format closer.

Every pick is a seeded hash draw keyed by (family, seed, question identity), so
rendering is deterministic, independent per question, and never calls an LLM.
Slot values (entity, alias, date, quantity, schema label) are filled verbatim
after composition. The question never names a graded value, and the oracle,
answer, accept sets, claims, distractors, grounding tokens and evidence are
unchanged.

Every family declares the meaning markers each rendering must carry and the
terms it must not carry. For example, an as-of question always says "on
<date>" or "as of <date>" and never "now", "after" or "since"; a "right before"
sequence question never says "after". Each grounded-abstention probe and its
answerable twin draw from the same frames (the near-miss probe adds its
colleague clause), so the wording cannot tell the decline from the answer.

Hooks: story oracles (`questions_v13.go`); business and v14 role, temporal,
supersession and state-fold families (`v13Member.ask`); personal domains
(`v13Member.askPersonal`); and the abstention probes with their answerable
twins (`v13_absence.go`, `questions.go`). Below 19 every hook renders the v18
list unchanged. Typos still come from the existing `textnoise` pass. Other
generators can call `universe.V19Phrase(family, seed, identity, slots)`.

Acceptance, measured over 24 v18 seeds and 24 disjoint v19 seeds
(`universe/v19_phrasing_test.go`):

| Measure | v18 | v19 |
|---|---|---|
| A copying miner's 3-word regex suite (terms that recur in a family's v18 wording and in at most two other families, slot values masked): share of the family's questions it matches | 31-100% (33 of 37 families at 100%) | 0-35% (ceiling 40%) |
| The same suite, all story oracles pooled (the anchor wording) | 77.1% | 12.7% |
| Verbatim routing terms quoted from a top v18 agent ("rule did i set", "owes the next", "has the ball", "as far as the records go", …) | present | 0 renderings |
| Wordings per family | the fixed list: 12 story task frames, 3 body forms per program family | 288-400 distinct of 400 identities with fixed slot values (anchor tail: 113) |
| Lexical-shortcut proof trips on twin and story wordings | 0.10% | 0.06% |
| `cmd/parserprobe` GIH memory mean, 8 full seeds | 0.866 | 0.562 |
| `cmd/parserprobe` story family identification | 0.986 | 0.000 |

`TestV19PhrasingLeavesAnswersUnchanged` checks that a v19 world renders the
same answers, claims, evidence and grounding as v18 for every story,
abstention and program case. Each v19 story case still resolves through the
generation-time oracle (`resolveWithEvidence`).
`gen/TestV19DatasetRephrasesQuestionsNotAnswers` checks the same on full
datasets. v2..v18 known vectors do not move.

## Bench v15 grading policy (shipped ahead of the generation contract)

`grade.PolicyFloorV15` exists only as a grading-policy floor, as v13's grader floor once did; `protocol` gains `BenchVersionV15` only with the generation contract. It
is not generatable, advertised or active, and it does not change any v2–v14
generation or grading vector. The v15 generation contract (the
production-scale catalog and decision lane) inherits this policy, and so does
the v16 dueling contract ([dueling-bench.md](dueling-bench.md)).

- **Case values are atomic** (`caseValuesAreAtomic`). Clause segmentation
  reads every multi-word hidden value of a value or list case (expected,
  accepted, list item, distractor) as one phrase. Below v15 the boundary word
  `and` and openers such as `no` or `not` split a value that contains them, so
  a correct `macaroni and cheese` (an xkcd accent colour in the v13+ corpus)
  graded as the fragments `macaroni` and `cheese` and missed. An outer
  rejection, hedge or distractor still applies ("not macaroni and cheese",
  "either macaroni and cheese or pale brown").

V14 keeps the split: it is the active immutable contract. In the frozen
corpora, the reachable v14 values it affects are the accent `macaroni and
cheese` (1 of 952 world seeds; its behaviour and acknowledgement cases) and,
only as decoys, the fonts `Swanky and Moo Moo`, `Black And White Picture`,
`Stick No Bills` and `Playwrite NO`. The audit bank is `v15-1`
(`grade.AuditBankV15`).

## Bench v21 everyday use (staged)

v21 is generatable but not scored. It keeps v20's run size and gives 40 of the
125 memory cases and 12 of the 50 tool cases to short, plain requests like the
ones people send Ditto. See [bench-v21-everyday-use.md](bench-v21-everyday-use.md)
for the design, the pinned vector and what must happen before activation.

## Generator PoBI Semantic Versioning (`20.2.0`)

Generator PoBI (Proof of Benchmark Improvement) releases of
`dittobench-datagen` track a dedicated `MAJOR.MINOR.PATCH` semantic version in
`protocol.GeneratorSemVer` (re-exported as `challenge.GeneratorSemVer`,
validated by `TestGeneratorSemVer` against `^\d+\.\d+\.\d+$`), orthogonal to
the immutable integer `bench_version` wire contracts (`v2..v20`) and
`protocol.CurrentBenchVersion`:

| Bump | Example | PoBI Tier | Scope & Leaderboard Impact |
| --- | --- | --- | --- |
| `PATCH` (`x.y.z`) | `20.0.1` | `T1` | Bug, verifier, or realism fixes within the current benchmark. Zero leaderboard reset; immutable `v2..vN` known vectors stay byte-identical. |
| `MINOR` (`x.y.0`) | `20.2.0` | `T2` | Reusable new failure-mode or simulator family ported from council-accepted miner submissions; additive within the active integer `bench_version`, zero leaderboard reset, immutable `v2..vN` known vectors stay byte-identical. |
| `MAJOR` (`x.0.0`) | `21.0.0` | `T3` | Structural benchmark paradigm shift introducing a new immutable integer `bench_version` contract. |

### `20.2.0` — `challenge/pobipack` (8 Credited PoBI Difficulty-Scaling Families)

`20.2.0` integrates all 8 credited Generator PoBI difficulty-scaling mechanisms
into the zero-external-dependency Go package `challenge/pobipack` with every
council porting caveat resolved, while leaving all frozen historical contracts
(`v2..v20` and staged `v21`), grading policies, and
`protocol.CurrentBenchVersion` byte-for-byte unchanged:

1. **`counterfactual-daily-aggregation-argmax`**: Multi-date temporal fan-out
   (5 dates/pursuit), anonymous same-day follow-ups, and envelope-invariant
   short/long numerical scheduling (`>= 26%` winner margin), updated with
   full-year Jan–Dec dates, varied natural duration formats, conversational
   replies, varied questions, and runner-up opener evidence citations.
2. **`retroactive-errata-propagation-ledger`**: Non-monotonic retroactive
   belief revision (`NewValue`, `NewSubject`, `Void`, plus ~25% negative-control
   no-effect errata) propagating through 1–2 snapshot joins, verified by 3
   misreading oracles + LOO replay + own-journal rival `dump_guard`.
3. **`implicit-container-state-propagation`**: Unnamed bulk container transfers
   (`Pour`, `Trade`, `Shift`) with temporal edge-aliasing, gated by 4 formal
   slip oracles + exact LOO minimal chains + compositional phrasing +
   intra-tale rival `dump_guard`.
4. **`conditional-fallback-preference-resolution`**: Short-circuit conditional
   fallback preference waterfalls (`if`/`unless`, priority reversals across all
   three outcomes eliminating the ~14% swap leak, human-only proxies/chatter),
   gated by 6 shortcut-reading oracles + minimal proof sufficiency.
5. **`multi-hop-relational-chain-and-deep-padding`**: Parameterized 2-to-8-hop
   possessive relational chains with cycle/word-overlap prevention, gender
   partitioning, substring-disjoint pools, penultimate-hop near-miss
   distractors, deterministic largest-remainder `PlanCounts`, and
   decoupled-RNG deep-history padding (`ApplyDeepPadding` up to ~1,990 turns).
6. **`ordered-list-cross-record-state-joins`**: Ordered sign-up rosters with
   deletion-driven rank shifting across varied offsets (`0`, `1`, `2`),
   indirect removal pointers, bidirectional cross-record joins, inert decoys,
   and unified `RosterProve` single-slip rivals.
7. **`inverse-cooccupancy-set-closure-join`**: Forward-then-inverse
   co-occupancy join asking both final room and sole companion via independent
   unnamed-move trails and source-free departures, live-gated during generation
   against all 8 shortcut-reading oracles with history-aware `dump_guard`.
8. **`buried-aside-adversarial-retrieval`**: Buried-aside synthesis inside
   15–20-sentence multi-update diary turns generalized across 4 personal-memory
   domains, with unrestricted uniform interior placement (no 450-char cutoff),
   syntactic key shifts, layered lexical echoes, balanced 2D composite keys,
   and bitset-backed stratified sibling-key dump guards.

### `20.1.0` — `challenge/temporalpack` (Terry v8 / `waymark` port)

`20.1.0` is the first Generator PoBI `MINOR` (`T2`) release. It ports the
unanimously council-accepted Terry v8 (`waymark`, verdict `ACCEPT T2`)
challenge-pack generator into the zero-external-dependency Go package
`challenge/temporalpack` without modifying any `v2..v20` known vector, grading
policy, or `protocol.CurrentBenchVersion`:

- **Constraint-aware dated timeline packer** (`Builder`, `Pin`, `PinLink`,
  `Run`, `packDated`): schedules waves one session per calendar day with
  per-theme day isolation for consecutive-day and same-day pins, tight/loose
  multi-message episode runs, logical fact handle remapping to final evidence
  pair IDs, post-scheduling exact-date / weekday / as-of placeholder
  resolution, and timestamp-consistent time-word rewriting.
- **Multi-hop reasoning families** (`LotPair`, `Borrow`, `OwnerPair`,
  `VanRun`, plus lineage families `SwapRelay`, `Reroute`, and `Trail`):
  hundred-boundary-straddling contiguous code runs, ordinal arrival indexing,
  spoken-number endpoints, name-free temporal bridging, state-mutating swaps,
  and multi-message van-run episode/return reconciliation (including
  lexical-disjoint paraphrased event-kind and head-noun return notes).
- **Structured haystack & competitor synthesis** (`lookalikes`,
  `crossDistract`, `Step.Variants`): same-theme look-alike records,
  off-by-one neighbors, range neighbors, stale traded answers, and cross-case
  distractors paired with orthogonal per-case difficulty variants.
- **Contract-compatible entrypoint** (`temporalpack.Generate` and
  `temporalpack.GenerateStep`): deterministic pure function of
  `challenge.GenerateRequest`, emitting `challenge.Validate`-compliant packs
  through `challenge.GradingBenchVersionV20`.

## Auditing an old score

Pin two things: the `bench_version` published with the score, and the **module
release** the validator scored it with.

The version alone fixes the dataset bytes. It does not by itself fix grading:
grader corrections like the three listed above ship inside a module release and
apply to whatever transcript they are handed. That is why validators pin an
exact release rather than tracking `@latest`, and why a reproduction should use
the release recorded alongside the score. Reproducing a v3 score with a v4-era
module gives you v3's dataset graded by a later grader, which is a different
question from the one the validator answered.
