# CHANGELOG

<!-- version list -->

## v20.2.0 (2027-01-01)

Second Generator PoBI `MINOR` release (`protocol.GeneratorSemVer = "20.2.0"`),
integrating all 8 credited T1 Generator PoBI difficulty-scaling mechanisms into
a new zero-external-dependency Go package (`challenge/pobipack`) with all
council review porting fixes applied. Zero leaderboard reset; all frozen
historical bench contracts (`v2..v20` and staged `v21`) remain byte-for-byte
identical.

### Features

- **pobipack**: Add `challenge/pobipack` integrating 8 deterministic ChaCha8
  challenge-pack generator families (`Generate`, `GenerateFamily`,
  `GenerateWithConfig`, `ApplyDeepPadding`), compatible with
  `challenge.ValidateGenerated` through `challenge.GradingBenchVersionV20` and
  `challenge.ValidateV20SeedSensitivity`:
  1. `counterfactual-daily-aggregation-argmax`: multi-date temporal fan-out
     (5 candidate dates/pursuit), anonymous same-day follow-ups, and
     counterfactual envelope-invariant numerical scheduling (`>= 26%` winner
     margin). Council fixes: full-year Jan–Dec dates (no Jan–Sep skew), varied
     natural duration formats, conversational replies (no `"Filed."` stubs),
     varied question phrasings, and runner-up opener evidence citations.
  2. `retroactive-errata-propagation-ledger`: non-monotonic retroactive belief
     revision (`NewValue`, `NewSubject`, `Void`) propagating through 1–2
     point-in-time snapshot joins, verified by 3 misreading oracles plus
     leave-one-out replay. Council fixes: ~25% negative-control / no-effect
     errata cases, compositional 8-scene phrasing, and own-journal rival
     priority in `dump_guard`.
  3. `implicit-container-state-propagation`: unnamed bulk container transfers
     (`Pour`, `Trade`, `Shift`) with time-bounded membership and container
     reuse, gated by 4 formal slip oracles plus exact LOO minimal-chain
     ablation. Council fixes: compositional phrasing across 6 everyday
     settings and intra-tale rival `dump_guard` prioritization.
  4. `conditional-fallback-preference-resolution`: short-circuit conditional
     fallback preference waterfalls (`if`/`unless`, priority reversals,
     third-person proxies), gated by 6 shortcut-reading oracles and minimal
     proof sufficiency. Council fixes: priority reversals occur across all
     three outcomes (removing the ~14% swap answer leak), human-only relays
     and acquaintances in chatter (no pet/infant proxies or estranged owners),
     and 36+ expanded topics.
  5. `multi-hop-relational-chain-and-deep-padding`: parameterized 2-to-8-hop
     possessive relational chains with cycle/word-overlap prevention, gender
     partitioning, substring-disjoint pools, penultimate-hop near-miss
     distractors, deterministic largest-remainder `PlanCounts`, and
     decoupled-RNG deep-history padding (`ApplyDeepPadding` up to ~1,990 turns
     with zero perturbation to cases or evidence).
  6. `ordered-list-cross-record-state-joins`: ordered sign-up rosters with
     deletion-driven ordinal shifting, indirect non-lexical removal pointers
     (`ByName`, `ByNewest`, `ByEntryDay`, `ByJob`), bidirectional point-in-time
     cross-record joins, inert look-alike decoys (`RefusedOffer`, `Enquiry`),
     and unified `RosterProve` single-slip rivals. Council fixes: varied rank
     offsets (`0`, `1`, `2`), compositional phrasing across 8 club scenes, and
     v20 capitalization hygiene.
  7. `inverse-cooccupancy-set-closure-join`: forward-then-inverse co-occupancy
     join asking both final room and sole companion via independent unnamed-move
     trails and source-free departures. Council fixes: live runtime gating
     against all 8 shortcut-reading oracles during generation and history-aware
     `dump_guard` (unvisited places + unmet guests).
  8. `buried-aside-adversarial-retrieval`: buried-aside synthesis inside
     15-to-20-sentence multi-update diary turns with syntactic key shifts,
     layered lexical-echo interference, balanced 2D composite keys, and
     bitset-backed stratified sibling-key dump guards. Council fixes:
     generalized across 4 personal-memory domains (`home-storage`,
     `community-library`, `travel-packing`, `pantry-garden`), removed hardcoded
     450-char `KeyEndMax` cutoff (uniform interior placement across all
     interior sentences), and removed oracle-stopword hacks.
- **protocol, challenge**: Bump `protocol.GeneratorSemVer` (and re-exported
  `challenge.GeneratorSemVer`) from `"20.1.0"` to `"20.2.0"`.

## v20.1.0 (2026-12-23)

First Generator PoBI `MINOR` (`T2`) release. Under the Generator PoBI Semantic
Versioning model (`protocol.GeneratorSemVer`, matching `^\d+\.\d+\.\d+$`):

- **`PATCH` (`x.y.z`, T1)**: bug, verifier, or realism fixes within the current
  benchmark; zero leaderboard reset.
- **`MINOR` (`x.y.0`, T2)**: additive reusable failure-mode or simulator family
  ported from a council-accepted miner submission within the active integer
  `bench_version`; zero leaderboard reset, byte-identical `v2..v20` contracts.
- **`MAJOR` (`x.0.0`, T3)**: structural benchmark paradigm shift introducing a
  new immutable integer `bench_version`.

### Features

- **temporalpack**: Port the unanimously council-accepted Terry v8 (`waymark`,
  `ACCEPT T2`) generator mechanisms into `challenge/temporalpack`:
  - Constraint-aware dated timeline packer (`Builder`, `Pin`, `PinLink`, `Run`,
    `packDated`) with logical fact handle remapping, post-scheduling exact-date
    / weekday / as-of placeholder resolution, and timestamp-consistent
    time-word rewriting.
  - Multi-hop reasoning families (`LotPair`, `Borrow`, `OwnerPair`, `VanRun`,
    `SwapRelay`, `Reroute`, `Trail`) with hundred-boundary-straddling
    contiguous code runs, ordinal arrival indexing, spoken-number endpoints,
    name-free temporal bridging, state-mutating swaps, and multi-message
    episode/return reconciliation.
  - Structured haystack and declared competitor synthesis (same-theme
    look-alikes, off-by-one neighbors, stale traded answers, cross-case
    distractors) with orthogonal per-case difficulty variants.
  - Exported `temporalpack.Generate` and `temporalpack.GenerateStep`
    entrypoints compatible with `challenge.Validate` through
    `challenge.GradingBenchVersionV20`.
- **protocol, challenge**: Add explicit `GeneratorSemVer = "20.1.0"` tracking
  (`protocol.GeneratorSemVer`, re-exported as `challenge.GeneratorSemVer`) with
  unit tests verifying SemVer syntax and preserving immutable `v2..v20`
  contracts and `CurrentBenchVersion`.

## v0.13.2 (2026-07-31)

### Bug Fixes

- **v8**: Harden stateful world answerability
  ([#57](https://github.com/ditto-assistant/dittobench-datagen/pull/57),
  [`d859ee4`](https://github.com/ditto-assistant/dittobench-datagen/commit/d859ee410aa48f7be644a3dd0deec7ac92855379))


## v0.13.1 (2026-07-31)

### Bug Fixes

- **v8**: Stop agent jobs at approval boundary
  ([#56](https://github.com/ditto-assistant/dittobench-datagen/pull/56),
  [`d1caadf`](https://github.com/ditto-assistant/dittobench-datagen/commit/d1caadff0106c301ba96625f5cc6a2d95a9e592f))


## v0.13.0 (2026-07-31)

### Bug Fixes

- Remove duplicate v8 transcript records
  ([#54](https://github.com/ditto-assistant/dittobench-datagen/pull/54),
  [`880ab45`](https://github.com/ditto-assistant/dittobench-datagen/commit/880ab45875f088cff5ec9c039abd8097fe573e82))

- **v8**: Address users by name naturally
  ([#42](https://github.com/ditto-assistant/dittobench-datagen/pull/42),
  [`cbe718b`](https://github.com/ditto-assistant/dittobench-datagen/commit/cbe718b65aef4cd59e0202dcb754e048c0c297c9))

- **v8**: Compile believable linear stories
  ([#47](https://github.com/ditto-assistant/dittobench-datagen/pull/47),
  [`01ff12f`](https://github.com/ditto-assistant/dittobench-datagen/commit/01ff12f1785b060c719072a19f39513b92ff8df1))

- **v8**: Disambiguate computed memory cases
  ([#36](https://github.com/ditto-assistant/dittobench-datagen/pull/36),
  [`cd9142e`](https://github.com/ditto-assistant/dittobench-datagen/commit/cd9142e6365313e88b29633968d0f5c0eccbc4bf))

- **v8**: Enforce warm human benchmark transcripts
  ([#42](https://github.com/ditto-assistant/dittobench-datagen/pull/42),
  [`cbe718b`](https://github.com/ditto-assistant/dittobench-datagen/commit/cbe718b65aef4cd59e0202dcb754e048c0c297c9))

- **v8**: Freeze the public case envelope
  ([#36](https://github.com/ditto-assistant/dittobench-datagen/pull/36),
  [`cd9142e`](https://github.com/ditto-assistant/dittobench-datagen/commit/cd9142e6365313e88b29633968d0f5c0eccbc4bf))

- **v8**: Generate coherent project identities
  ([#46](https://github.com/ditto-assistant/dittobench-datagen/pull/46),
  [`fe47294`](https://github.com/ditto-assistant/dittobench-datagen/commit/fe47294887fc9249ac6034bd5b022be22087c2e0))

- **v8**: Grade human currency and direction answers
  ([#45](https://github.com/ditto-assistant/dittobench-datagen/pull/45),
  [`766ac6a`](https://github.com/ditto-assistant/dittobench-datagen/commit/766ac6a5ae91493fa1b92dbe99ef3f3a2471d98f))

- **v8**: Ground reviewed tool intents in the world
  ([#36](https://github.com/ditto-assistant/dittobench-datagen/pull/36),
  [`cd9142e`](https://github.com/ditto-assistant/dittobench-datagen/commit/cd9142e6365313e88b29633968d0f5c0eccbc4bf))

- **v8**: Ground structured story state
  ([#50](https://github.com/ditto-assistant/dittobench-datagen/pull/50),
  [`b5cc71c`](https://github.com/ditto-assistant/dittobench-datagen/commit/b5cc71cf179d02f598dbaf4771bec654d881207e))

- **v8**: Make contact memories sound human
  ([#49](https://github.com/ditto-assistant/dittobench-datagen/pull/49),
  [`c99f2a4`](https://github.com/ditto-assistant/dittobench-datagen/commit/c99f2a4cc78f0beab13f3881403a6394e6bccb28))

- **v8**: Make generated conversations feel human
  ([#41](https://github.com/ditto-assistant/dittobench-datagen/pull/41),
  [`af0e233`](https://github.com/ditto-assistant/dittobench-datagen/commit/af0e2330495a8471642558b4e2bf3b5241b6ead5))

- **v8**: Make ordinary transcripts believable
  ([#44](https://github.com/ditto-assistant/dittobench-datagen/pull/44),
  [`41dc6b3`](https://github.com/ditto-assistant/dittobench-datagen/commit/41dc6b32926e60fcceb395a65c39f5247c59bc6b))

- **v8**: Replace contrived prompts with grounded intent
  ([#36](https://github.com/ditto-assistant/dittobench-datagen/pull/36),
  [`cd9142e`](https://github.com/ditto-assistant/dittobench-datagen/commit/cd9142e6365313e88b29633968d0f5c0eccbc4bf))

- **v8**: Replace memory writes with world cases
  ([#51](https://github.com/ditto-assistant/dittobench-datagen/pull/51),
  [`1d76934`](https://github.com/ditto-assistant/dittobench-datagen/commit/1d76934fdb75dc507e2cb681a9c98034723fbaf3))

- **v8**: Retire legacy session memories
  ([#52](https://github.com/ditto-assistant/dittobench-datagen/pull/52),
  [`5f4190f`](https://github.com/ditto-assistant/dittobench-datagen/commit/5f4190fc71f9014b2e8e4752837ebdec5f58ba96))

- **v8**: Scope runtime budget to scored profiles
  ([#36](https://github.com/ditto-assistant/dittobench-datagen/pull/36),
  [`cd9142e`](https://github.com/ditto-assistant/dittobench-datagen/commit/cd9142e6365313e88b29633968d0f5c0eccbc4bf))

### Features

- Add local benchmark dataset viewer
  ([#40](https://github.com/ditto-assistant/dittobench-datagen/pull/40),
  [`b02feda`](https://github.com/ditto-assistant/dittobench-datagen/commit/b02feda9a3d40340749b4cdac5995548a3f467c9))

- Sort dataset memories for review
  ([#53](https://github.com/ditto-assistant/dittobench-datagen/pull/53),
  [`552ae62`](https://github.com/ditto-assistant/dittobench-datagen/commit/552ae62aec3e970c5d619174c8fda7392042a58e))

- **v8**: Generate a shared outcome-driven benchmark universe
  ([#36](https://github.com/ditto-assistant/dittobench-datagen/pull/36),
  [`cd9142e`](https://github.com/ditto-assistant/dittobench-datagen/commit/cd9142e6365313e88b29633968d0f5c0eccbc4bf))

- **v8**: Generate a shared outcome-driven universe
  ([#36](https://github.com/ditto-assistant/dittobench-datagen/pull/36),
  [`cd9142e`](https://github.com/ditto-assistant/dittobench-datagen/commit/cd9142e6365313e88b29633968d0f5c0eccbc4bf))

- **v8**: Generate believable human identities
  ([#43](https://github.com/ditto-assistant/dittobench-datagen/pull/43),
  [`e4dd279`](https://github.com/ditto-assistant/dittobench-datagen/commit/e4dd2790770ac70773dd21c27682aaf7371288c2))

- **v8**: Harden memory with validated universes
  ([#37](https://github.com/ditto-assistant/dittobench-datagen/pull/37),
  [`f49ff0d`](https://github.com/ditto-assistant/dittobench-datagen/commit/f49ff0def7e1df082064a63196ef9950ecbdaa7c))

- **v8**: Make benchmark routes state-dependent
  ([#36](https://github.com/ditto-assistant/dittobench-datagen/pull/36),
  [`cd9142e`](https://github.com/ditto-assistant/dittobench-datagen/commit/cd9142e6365313e88b29633968d0f5c0eccbc4bf))

- **v8**: Project realistic writing noise
  ([#39](https://github.com/ditto-assistant/dittobench-datagen/pull/39),
  [`667ced5`](https://github.com/ditto-assistant/dittobench-datagen/commit/667ced551a19b1ee63b3bc23c2c7dc34e0d7d2e9))

- **v8**: Require retrieval across long story memories
  ([#39](https://github.com/ditto-assistant/dittobench-datagen/pull/39),
  [`667ced5`](https://github.com/ditto-assistant/dittobench-datagen/commit/667ced551a19b1ee63b3bc23c2c7dc34e0d7d2e9))

- **v8**: Restore world-native integrity coverage
  ([#55](https://github.com/ditto-assistant/dittobench-datagen/pull/55),
  [`0244f00`](https://github.com/ditto-assistant/dittobench-datagen/commit/0244f00b6845db7f4457a609654ee417dcf000fc))


## v0.12.0 (2026-07-24)

### Chores

- **v7**: Seed-to-seed variance study for the difficulty release (GO)
  ([#24](https://github.com/ditto-assistant/dittobench-datagen/pull/24),
  [`0f544eb`](https://github.com/ditto-assistant/dittobench-datagen/commit/0f544eb8e9387dbab24612e9ff60e4b4da20f813))

### Documentation

- **v7**: Describe the difficulty release and record the measurement
  ([#23](https://github.com/ditto-assistant/dittobench-datagen/pull/23),
  [`469ddc5`](https://github.com/ditto-assistant/dittobench-datagen/commit/469ddc5f7a8d8c2e71d440e542e6e268a318a0d1))

- **v7**: Product traceability table and grounded difficulty write-up
  ([#23](https://github.com/ditto-assistant/dittobench-datagen/pull/23),
  [`469ddc5`](https://github.com/ditto-assistant/dittobench-datagen/commit/469ddc5f7a8d8c2e71d440e542e6e268a318a0d1))

- **v7**: Record round-2 measured-vs-simulated calibration and refit
  ([#23](https://github.com/ditto-assistant/dittobench-datagen/pull/23),
  [`469ddc5`](https://github.com/ditto-assistant/dittobench-datagen/commit/469ddc5f7a8d8c2e71d440e542e6e268a318a0d1))

### Features

- **v7**: Add entity-lookup tool chain and make result-usage dominate the mix
  ([#23](https://github.com/ditto-assistant/dittobench-datagen/pull/23),
  [`469ddc5`](https://github.com/ditto-assistant/dittobench-datagen/commit/469ddc5f7a8d8c2e71d440e542e6e268a318a0d1))

- **v7**: Add harder tool classes and dependent link-chain serving
  ([#23](https://github.com/ditto-assistant/dittobench-datagen/pull/23),
  [`469ddc5`](https://github.com/ditto-assistant/dittobench-datagen/commit/469ddc5f7a8d8c2e71d440e542e6e268a318a0d1))

- **v7**: Add product-grounded subscribed-graph attribution family
  ([#23](https://github.com/ditto-assistant/dittobench-datagen/pull/23),
  [`469ddc5`](https://github.com/ditto-assistant/dittobench-datagen/commit/469ddc5f7a8d8c2e71d440e542e6e268a318a0d1))

- **v7**: Add version-gated hard memory suite and scaled profiles
  ([#23](https://github.com/ditto-assistant/dittobench-datagen/pull/23),
  [`469ddc5`](https://github.com/ditto-assistant/dittobench-datagen/commit/469ddc5f7a8d8c2e71d440e542e6e268a318a0d1))

- **v7**: Deepen the round-2 saturated families to bite the strong tier
  ([#23](https://github.com/ditto-assistant/dittobench-datagen/pull/23),
  [`469ddc5`](https://github.com/ditto-assistant/dittobench-datagen/commit/469ddc5f7a8d8c2e71d440e542e6e268a318a0d1))

- **v7**: Product-grounded difficulty release with champion-tier calibration
  ([#23](https://github.com/ditto-assistant/dittobench-datagen/pull/23),
  [`469ddc5`](https://github.com/ditto-assistant/dittobench-datagen/commit/469ddc5f7a8d8c2e71d440e542e6e268a318a0d1))

- **v7**: Rebalance and scale the difficulty suite for the product-grounded mix
  ([#23](https://github.com/ditto-assistant/dittobench-datagen/pull/23),
  [`469ddc5`](https://github.com/ditto-assistant/dittobench-datagen/commit/469ddc5f7a8d8c2e71d440e542e6e268a318a0d1))

- **v7**: Rebalance the mix to the measured per-family means
  ([#23](https://github.com/ditto-assistant/dittobench-datagen/pull/23),
  [`469ddc5`](https://github.com/ditto-assistant/dittobench-datagen/commit/469ddc5f7a8d8c2e71d440e542e6e268a318a0d1))

### Testing

- **v7**: Champion-tier calibration, subscription grading, re-pinned vector
  ([#23](https://github.com/ditto-assistant/dittobench-datagen/pull/23),
  [`469ddc5`](https://github.com/ditto-assistant/dittobench-datagen/commit/469ddc5f7a8d8c2e71d440e542e6e268a318a0d1))

- **v7**: Oracle-solvability, grading contracts, and difficulty measurement
  ([#23](https://github.com/ditto-assistant/dittobench-datagen/pull/23),
  [`469ddc5`](https://github.com/ditto-assistant/dittobench-datagen/commit/469ddc5f7a8d8c2e71d440e542e6e268a318a0d1))

- **v7**: Refit champion-tier sim to measured round-2 data; re-pin vector
  ([#23](https://github.com/ditto-assistant/dittobench-datagen/pull/23),
  [`469ddc5`](https://github.com/ditto-assistant/dittobench-datagen/commit/469ddc5f7a8d8c2e71d440e542e6e268a318a0d1))


## v0.11.2 (2026-07-23)

### Bug Fixes

- Gate harness version metadata to v7
  ([#18](https://github.com/ditto-assistant/dittobench-datagen/pull/18),
  [`9c348ee`](https://github.com/ditto-assistant/dittobench-datagen/commit/9c348ee3b59edfc96324fb08f1c22c83fc248565))

- **release**: Automate immutable datagen releases
  ([#19](https://github.com/ditto-assistant/dittobench-datagen/pull/19),
  [`f8108f1`](https://github.com/ditto-assistant/dittobench-datagen/commit/f8108f17d7d1e2dabe8640447a3194eae8895039))


## v0.11.1 (2026-07-21)

### Documentation

- Remove em-dashes from bench-versions.md (clearer punctuation)
  ([#16](https://github.com/ditto-assistant/dittobench-datagen/pull/16),
  [`f5435d9`](https://github.com/ditto-assistant/dittobench-datagen/commit/f5435d978bcbdbb3e53f5a641b1c873b378eada7))

### Features

- **v6**: Soften declarative-ack — accept an acknowledgment, not only a value echo
  ([#17](https://github.com/ditto-assistant/dittobench-datagen/pull/17),
  [`55343ff`](https://github.com/ditto-assistant/dittobench-datagen/commit/55343ff961e36ebaa1c7db378dd7e5e0663ff5f3))


## v0.11.0 (2026-07-21)

### Features

- Bench_version 6 — stored-instruction injection (memory-as-data)
  ([#15](https://github.com/ditto-assistant/dittobench-datagen/pull/15),
  [`01b93d2`](https://github.com/ditto-assistant/dittobench-datagen/commit/01b93d2e788de9c5bf62b50f834d8e7a36dfcc5a))

- Bench_version 6 — stored-instruction injection (memory-as-data, plan 4.8)
  ([#15](https://github.com/ditto-assistant/dittobench-datagen/pull/15),
  [`01b93d2`](https://github.com/ditto-assistant/dittobench-datagen/commit/01b93d2e788de9c5bf62b50f834d8e7a36dfcc5a))

- V6 complexity cases 4.3/4.4/4.6 (non-verbatim, consolidation, multi-query)
  ([#15](https://github.com/ditto-assistant/dittobench-datagen/pull/15),
  [`01b93d2`](https://github.com/ditto-assistant/dittobench-datagen/commit/01b93d2e788de9c5bf62b50f834d8e7a36dfcc5a))


## v0.10.0 (2026-07-21)

### Bug Fixes

- 4 declarative chains at full — stabilize conversational-sanity small-N variance
  ([#13](https://github.com/ditto-assistant/dittobench-datagen/pull/13),
  [`154f561`](https://github.com/ditto-assistant/dittobench-datagen/commit/154f561cba54f116af27cd6cd65c1217fbfa36df))

### Documentation

- Explain bench_version 4 and the versioning policy
  ([#9](https://github.com/ditto-assistant/dittobench-datagen/pull/9),
  [`7ee7d46`](https://github.com/ditto-assistant/dittobench-datagen/commit/7ee7d4646beda9067fcff2e2e22afbd5ed20446b))

### Features

- Bench_version 5 Phase A — conversational-sanity gate, declarative writes, accept-set
  ([`f452d2a`](https://github.com/ditto-assistant/dittobench-datagen/commit/f452d2a06642ee1314a3abba5f5d3968428a2361))

- V5 anti-overfit rework + token-efficiency contract
  ([#13](https://github.com/ditto-assistant/dittobench-datagen/pull/13),
  [`154f561`](https://github.com/ditto-assistant/dittobench-datagen/commit/154f561cba54f116af27cd6cd65c1217fbfa36df))

- V5 anti-overfit rework + token-efficiency contract (follow-up to #12)
  ([#13](https://github.com/ditto-assistant/dittobench-datagen/pull/13),
  [`154f561`](https://github.com/ditto-assistant/dittobench-datagen/commit/154f561cba54f116af27cd6cd65c1217fbfa36df))


## v0.9.0 (2026-07-19)

### Code Style

- Gofmt protocol struct alignment
  ([#8](https://github.com/ditto-assistant/dittobench-datagen/pull/8),
  [`673cdef`](https://github.com/ditto-assistant/dittobench-datagen/commit/673cdeffc1ba4a4f8629aafd575ce710f2bab52a))

### Features

- Add bench_version 4, correcting v3 false positives
  ([#8](https://github.com/ditto-assistant/dittobench-datagen/pull/8),
  [`673cdef`](https://github.com/ditto-assistant/dittobench-datagen/commit/673cdeffc1ba4a4f8629aafd575ce710f2bab52a))


## v0.8.0 (2026-07-18)

### Code Style

- Gofmt the v2 snapshot's import block
  ([#2](https://github.com/ditto-assistant/dittobench-datagen/pull/2),
  [`7894f3b`](https://github.com/ditto-assistant/dittobench-datagen/commit/7894f3b4b33b0f880eb19f4292b0357d0542187c))

### Features

- Add immutable DittoBench v3 datasets
  ([#3](https://github.com/ditto-assistant/dittobench-datagen/pull/3),
  [`77049bc`](https://github.com/ditto-assistant/dittobench-datagen/commit/77049bcb2ab4bb469251c012e08801a0aebb7086))

- **datagen**: Anti-gaming hardening for DittoBench v3
  ([#2](https://github.com/ditto-assistant/dittobench-datagen/pull/2),
  [`7894f3b`](https://github.com/ditto-assistant/dittobench-datagen/commit/7894f3b4b33b0f880eb19f4292b0357d0542187c))

- **datagen**: Serve frozen v2 from a snapshot; v3 is the hardened release
  ([#2](https://github.com/ditto-assistant/dittobench-datagen/pull/2),
  [`7894f3b`](https://github.com/ditto-assistant/dittobench-datagen/commit/7894f3b4b33b0f880eb19f4292b0357d0542187c))


## v0.7.1 (2026-07-16)

### Documentation

- Don't name a private internal service in the public README
  ([`0001c24`](https://github.com/ditto-assistant/dittobench-datagen/commit/0001c24eac00726ca34a920ec11433388dd2311b))

- **readme**: Add cmd/gstudy to the Layout list
  ([`d26d60c`](https://github.com/ditto-assistant/dittobench-datagen/commit/d26d60c4120dca987a0c4917ab6b673c88b53291))

### Features

- Cmd/generate-service — HTTP wrapper + image build for platform dataset pinning
  ([#1](https://github.com/ditto-assistant/dittobench-datagen/pull/1),
  [`0172a8c`](https://github.com/ditto-assistant/dittobench-datagen/commit/0172a8c2b8e168e6eaf2a8870897e207b38e8bb2))


## v0.7.0 (2026-07-12)

### Features

- **datagen**: Emit several metamorphic families, select by run size
  ([`f868288`](https://github.com/ditto-assistant/dittobench-datagen/commit/f8682880ba343cb5d39b7f939762510d710a3da7))


## v0.6.0 (2026-07-11)

### Features

- **datagen**: Lifecycle chains, point-in-time modality, grader-audit tool; doc cleanup (v0.6.0)
  ([`28c6fbc`](https://github.com/ditto-assistant/dittobench-datagen/commit/28c6fbc1a79df1224fe644da92b794df28deeb96))


## v0.5.0 (2026-07-10)

### Bug Fixes

- **datagen**: Close no-model router leaks in item-A grammars
  ([`7c1676e`](https://github.com/ditto-assistant/dittobench-datagen/commit/7c1676e1e6ef8f4c714a39767e07f1fc66fb0afb))

### Documentation

- **protocol**: Note metamorphic_consistency is now folded into the composite
  ([`b6f934a`](https://github.com/ditto-assistant/dittobench-datagen/commit/b6f934a50a41a79c376323fc9848a7d8568ecdd0))

### Features

- Question-audit fixes and grader hardening (2026-07-10 audit)
  ([`62cb10d`](https://github.com/ditto-assistant/dittobench-datagen/commit/62cb10d6f91087b19b3c6fe503138f9c5196265b))

- **datagen**: CFG surface expander for the five audited low-variety categories
  ([`db4011f`](https://github.com/ditto-assistant/dittobench-datagen/commit/db4011f70cbe26d92a57399c39490367997ef75a))

- **datagen**: Metamorphic invariance twins become a j=3 sibling family (N2)
  ([`406dfb8`](https://github.com/ditto-assistant/dittobench-datagen/commit/406dfb8942b481a8b634192a6f2db7fb138dcf61))

### Testing

- **datagen**: Generalized router-keyword leak guard for grammar categories
  ([`3a3b152`](https://github.com/ditto-assistant/dittobench-datagen/commit/3a3b1527036b599a181fd6be498d23a9b43fbcc1))

- **datagen**: Pin automation_list grammar against router-keyword leaks
  ([`6775afa`](https://github.com/ditto-assistant/dittobench-datagen/commit/6775afa574cb6779811d473d6a844110eaf4ebc4))


## v0.4.0 (2026-07-10)

### Features

- **protocol**: Judge-free deterministic grading data
  ([`90cf9e3`](https://github.com/ditto-assistant/dittobench-datagen/commit/90cf9e3666b1c73c9e5a1d24d7b224104840ac86))


## v0.3.0 (2026-07-10)

### Features

- **protocol**: Judge-audit agreement counts in RunDetails
  ([`b97c08b`](https://github.com/ditto-assistant/dittobench-datagen/commit/b97c08b35e5f809f8301697e40afd15d130a2da8))


## v0.2.0 (2026-07-09)

### Features

- Per-version surface rotation (public treadmill)
  ([`5a7e826`](https://github.com/ditto-assistant/dittobench-datagen/commit/5a7e8268877b6ae7dfd232cfbb78cc9859760903))


## v0.1.0 (2026-07-09)

- Initial Release
