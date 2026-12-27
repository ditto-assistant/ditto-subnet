# Reference-aware anti-copy comparison

The platform compares only the submission-specific residue left after removing a
canonical public starter-kit corpus. The packaged corpus contains every unique blob
reachable from the official starter-kit `main` history. The committed
`reference_manifest_v2.json` is the authoritative immutable revision and commit-set
identity; `scripts/build_reference_fingerprints.py` regenerates the deterministic
bundles and that manifest together.

## Stock-kit file exclusion (whole-file side)

Shingle subtraction removes kit *windows*. That is the right instrument for a
file a miner edited — the kit lines inside it wash out and the edit survives —
and the wrong one for a file the miner never touched, because it only removes
windows from the revisions the bundles were built from. Those bundles are built
from the in-monorepo kit path, so they know nothing about the upstream revisions
miners forked before the kit moved in here. An untouched July `README.md` then
survives subtraction whole and reads as shared authored text between every miner
who forked at that revision. Production consequence, 2026-07-20: two
independently written agents (`bf57c7ea` / `6334962e`, different coldkeys) were
held at containment `0.954` on 21 byte-identical kit files while the one file
carrying miner work was 0.9062 similar and their prompt overlap was 0.320.

`ditto/anticopy/kit_file_digests_v1.json` answers the file-level question
instead: *is this exact content published kit content at any revision we know
of?* A member matching it is dropped **before** shingling, in the lexical,
normalized-source, and prompt channels alike. Matching is by content — exact
bytes, then the anti-copy canonicalization — never by path or extension, because
miners do edit `src/catalog.rs` and that edit is authored work that must still
count. A renamed but untouched kit file gains nothing; an edited kit file stays
in the sketch in full.

Generated dependency lockfiles are excluded by name, and deliberately so: their
content is a deterministic function of a manifest the miner did write, they are
identical between miners who declare the same dependencies, and the kit's
`Cargo.lock` is 5,439 lines — an order of magnitude more text than the file that
carries the miner's work. `Cargo.toml` is fingerprinted normally, so a real
dependency change is still evidence.

`scripts/build_kit_file_digests.py` unions four sources and records each in the
bundle's `sources`: every blob ever committed under the monorepo kit path
(binary included), the upstream mainline digests already committed in the
operator baseline bundle, any `--extra-tree` directory (**the documented way to
add a revision** — check out the published revision and point the script at it),
and hand-curated entries in `kit_revisions_extra.json` for a revision that can no
longer be checked out. The daily refresh workflow regenerates it beside the
shingle bundles.

An artifact whose every member is excluded is an unmodified kit fork. It stores a
versioned *empty* sketch rather than no sketch, so it reads as "nothing custom
here" and cannot fall through to the legacy archive-size fallback.

The exclusion set's identity is folded into the corpus identity stored on every
fingerprint, so refreshing it behaves exactly like refreshing the shingle
bundles: older rows become same-version / different-corpus, which every
comparison first converts to the deployed corpus (see "Comparing across a
reference refresh"). This is deliberately **not** a
`_FP_VERSION` bump — the sketch format is unchanged, only what is subtracted from
it — and a version bump would instead route every score-close cross-version pair
into an inconclusive operator hold for the length of the backfill.

The code-embedding input (`compute_embedding_input`) is intentionally left
unfiltered: nothing holds an agent on that channel yet, and the stored vectors
carry no version to make a mixed ledger comparable.

## Operator baseline bundle (text side)

The corpus above is one-way: it answers "was this window ever in the kit?" and
cannot yield a file, a path, or a line. Operator review needs the opposite, so
`scripts/build_starter_kit_baseline.py` packages the kit's *text* as
`ditto/anticopy/starter_kit_baseline_v1.json.gz`, read through
`ditto.api_server.starter_kit`. Like the shingle bundles it is committed, so
request handling never needs network access.

It carries the tip tree's `path -> text` (the readable diff baseline) plus
content digests — exact and normalized — of every text blob across mainline
history. The historical set is what makes the subtraction honest: miners fork at
different commits, so a file can be untouched kit code while still differing
from the tip. Matching the whole lineage keeps those files marked `stock_kit`
instead of inflating the reviewer's delta.

`GET /admin/screening-submissions/{agent_id}/baseline-diff` and
`.../baseline-diff/file` serve this, reusing the copy-review diff engine. The
headline `custom_added_lines` counts only lines that are neither baseline nor
kit code at any revision.

Note the two bundles are versioned and regenerated independently, so their
pinned revisions can drift apart. The corpus identity is load-bearing for stored
fingerprints (`nsh2:{corpus_id}:…`) and must not be regenerated casually; the
baseline bundle is review-only and safe to refresh whenever the kit moves.

## Active comparison policy

- Exact-byte routing remains a separate defense-in-depth path.
- Normalized-source equality, lexical similarity, and size fallback compare a
  candidate only with chronologically earlier submissions from another miner.
  Submission time is authoritative; UUID order breaks equal-time ties.
- Lexical v2 drops stock-kit files and generated lockfiles, then subtracts the
  canonical corpus from what remains, before sketching. The public Jaccard and
  containment thresholds remain `0.75` and `0.95`: after whole-file exclusion the
  residual is miner-authored surface, so the thresholds now mean what they say.
- The lexical fingerprint also carries a `lines` sub-sketch (`l1`): one
  shingle per source line of at least 30 non-whitespace characters, with
  comment-only lines dropped, qualifier chains collapsed to their final name
  (`_contracts.message(` reads as `message(`), and its own reference bundle
  (`reference_line_v2.bin`) subtracted. A set of lines does not change when a
  file is split into modules, reordered, or has imports inserted, and that is
  the refactor the 4-line windows miss. On 2026-10-03, ira-1 `4d44841b` was
  lets_638 `8d3208ad` split from one file into ~30 modules. The windows
  measured 0.55 / 0.73, so it was never held, but its exact line Jaccard was
  0.908. The cross-miner copy rule fires on either channel. The line channel
  uses the same `0.75` / `0.95` bars and padding direction as the windows. The
  closest independent-owner pair on the 27-agent calibration board measured
  0.661. Ranking, withdrawal, and earliest-source attribution take the stronger
  of the two channels. The same-owner resubmission rule never reads `lines`.
- Lexical similarity carries no score-proximity precondition. A matching
  fingerprint holds on its own, in either score direction and at any distance.
  The former `0.03` composite window assumed between-seed noise of `σ ≤ 0.01`;
  production measurement on bench_version 7 put two normalized-identical
  artifacts `0.0768` apart with per-agent standard errors of `0.016`–`0.020`, so
  the window made detection *less* likely the luckier a copy's re-roll was. The
  composite delta is still recorded in the hold reason as reviewer context.
- Score proximity remains on two rules where it is a co-signal rather than a gate
  on evidence: the inconclusive result for an uncomparable fingerprint pair, and
  the legacy archive-size fallback. Neither has fingerprint evidence to stand on,
  so proximity there selects which pairs justify operator attention. A copy that
  reaches only those paths can still escape on a lucky seed; closing that is
  tracked with the KOTH-parameter validation work.
- The lexical residual floor is eight shingles. Measured calibration showed that a
  floor of 16 missed a copied 12-shingle custom block, while eight retained exact
  containment for that copy. Residues below eight remain versioned empty sketches
  and cannot fall through to structural or size evidence.
- Normalized-source v2 values include the algorithm and corpus identity before the
  digest. Prompt p2 and lexical v2 sketches also carry the corpus identity.
- Structural AST overlap remains advisory. The current whole-crate structural
  sketch is not reference-aware; aggregate review evidence found threshold-level
  saturation among starter-kit derivatives. Demoting it avoids re-holding an
  independent fork after lexical reference subtraction while preserving the
  measured structural value in operator evidence. Prompt overlap is advisory for
  the same convergence reason.
- An algorithm-version mismatch is an explicit inconclusive review result. A
  same-version corpus mismatch is compared after conversion to the deployed
  corpus. The mismatch itself is not evidence of copying.
- Size similarity is a legacy fallback only when both rows lack lexical and
  structural fingerprints. A valid negative, empty, or incompatible fingerprint
  is not overridden by similar size.
- Existing holds and their original attribution are never changed by this policy.

## Comparing across a reference refresh

A refresh changes the corpus identity, and recomputing every stored row takes
over an hour. The reference is the kit's whole public history, so it only grows:
the residue under the new corpus is the old residue minus the hashes that have
since become public. `to_current_corpus` drops those hashes from a stored
bottom-`k` sketch. What remains is the exact bottom of the recomputed sketch, only
shorter, so Jaccard and containment stay valid estimates. The gate converts every
row on entry: suspects, history, the owner's own lineage and released kings. An
alibi on an older corpus therefore excuses a match just as a suspect on an older
corpus can trigger one.

Until 2026-12-27 such a pair was skipped without a record. From 2026-11-11 to
that day 23 finalized agents were compared with nothing and 302 with part of the
pool, and at least 8 agents were held because the released source that explained
their match was on the other corpus.

Two things still need the backfill:

- `normalized_source_hash` binds its corpus and cannot be converted. The copy rule
  is covered by the line sketch; the other readers need the recomputed row.
- A sketch that was almost entirely kit code can keep fewer than eight hashes and
  is then not compared until it is recomputed.

## Partial fingerprints

When a work guard stops the fingerprint of an archive, the platform stores what it
could read under a separate `partial` key. A partial sketch says what an archive
contains, never what it lacks, so it may only raise a suspicion. It never excuses
a match, never clears an agent and never makes one bulk-eligible: the comparisons
read top-level fields, which a partial result does not have.

Comparing them is switched off (`PARTIAL_HOLDS_ENABLED`). Before switching it on,
run `Backfill Platform anti-copy fingerprints` with `partial-replay`, which counts
the holds it would cause among past agents and saves nothing. The backfill saves
partial results for old rows only with `--partial`.

## No-copy-opportunity withdrawal

Every rule above answers whether a submission arrived carrying another owner's
custom surface. None answers whether the miner had to copy to get it, and on
SN118 the subnet itself has been a lawful source: it published kings' source
after an embargo until 2026-12-23, and the subnet owner has confirmed that
building on a released miner agent is permitted. A fired signal is
therefore *withdrawn* — recorded, not held — in two cases.

**Already published.** Release is **king-only** and the window runs from
completed winner earnings, not from upload or revealed weights: an artifact is
downloadable only once the exact submission has held the crown, earned winner
emissions in a completed tempo, reached the score quorum, and waited out the
embargo from `emission_confirmed_at`. Missing payout proof fails closed; legacy
`weight_confirmed_at` is not an alternative release anchor. Of
roughly 1600 submissions, 30 have ever been served. `list_public_source_releases`
computes that set and is pinned to the public route's own projection by test.

Release is a fact about the past, so it is read from the whole append-only
policy history. A release opened at the first moment when, under some public
revision while that revision was in force, the embargo had passed, the emission
proof had been *recorded*, and the quorum was complete. A later longer embargo
or `disclosure = never` does not undo it, and a clock that was still running at
such a change never opened. The recording time matters because the collector can
attribute a payout days after its block: until then the route served nothing.
An exact-SHA public fetch on record also proves publication. Generators use
`generator_source_releases.released_at`, which is set only when the archive is
actually released and never cleared.

**Own lineage.** When a published codebase spreads, the nearest earlier match is
often the newest recipient rather than the originator. An owner row that
predates the reference and accounts for the shared content is proof the surface
was already in that owner's hands, which no copy of the reference could produce.
This reads both the same-era generation history (`list_anti_copy_history`) and
the finalizing owner's own clean lineage across benchmark eras and statuses
(`list_owner_anti_copy_history`, covering `screening_passed`, `evaluating`,
`scored`, and `live` — never rejected, banned, quarantined, or held rows), not
only the single representative row that survives owner reduction in the eligible
ledger. When pairwise strength ordering fails only because the lineage evolved
past its predating generation, the gate also checks whether that predating
generation already carried the observable shared lexical surface without leaving
the matched reference's novel shingles present in the candidate.

**Own origin.** The pairwise test above requires the owner's earlier row to
resemble the candidate at least as much as the reference does. An owner whose
codebase has since moved on can fail that bar against a nearer reference while
still holding the earliest artifact in the whole matching cluster. Being earlier
than everything that matches is the stronger argument — it rules out every
member of the cluster at once rather than one pair — so that case withdraws as
`self_origin`.

Owner linkage for both is the same three facts the copy rules use to drop a row
from the *suspect* set: identical hotkey, identical payment-time coldkey, or a
cryptographically attested key rotation. Payment coldkeys are evidence of common
control and not proof of it (`ditto.db.queries.ownership`), and this path uses
them anyway: it is the same evidence already used to exclude a same-coldkey row
from being accused, and here linkage can only ever *withdraw* a hold, which is
still written to the audit chain rather than discarded. Over-linking costs a
recorded non-accusation; under-linking costs a public false accusation against
the miner who shipped first. Linkage is one hop and is never chained through a
third party's coldkey.

Both are gated on a threshold-normalized strength scalar (`max(jaccard/0.75,
containment/0.95)`, so `>= 1.0` means "would trigger"), and a candidate row
withdraws a hold only when it beats the reference in *both* directions: it must
account for the candidate at least as well as the reference does, and cover the
reference's own surface at least as well as the candidate does. The second test
is what stops a published near-relative from laundering a closer private match —
a candidate that absorbed two codebases resembles each of them completely, so
the first test alone would tie.

What still fires, unchanged: a copy of an artifact still inside its embargo
window, or never released because the policy became `disclosure = never` first; a match closer to an embargoed artifact than to any published one; and
the rule-2 inconclusive branch, which fires on the *absence* of a comparison and
so has no match for a published artifact to account for.

## Earliest-source attribution

A signal that survives every withdrawal is a real finding that still has to name
the right party. The eligible ledger holds one representative row per attested
payment owner, so the reference a rule fires on is the nearest *visible* earlier
artifact — on a spreading codebase, routinely an intermediate recipient. Naming
it converts a true finding into a false accusation against whoever is merely
closest in the ledger: red-dragon v18 was held as a duplicate of astrion-v9 v1,
an owner with two submissions total, while red-dragon's own v17 had carried the
complete shared module set two days before astrion existed.

Before a surviving hold is returned, `duplicate_of` is therefore re-pointed at
the **earliest** artifact in the matching cluster, and the reason records the
nearest earlier match it replaced. If that earliest member belongs to the
candidate's own owner, no member of the cluster can be the source and the signal
withdraws as `self_origin` instead of opening a hold.

Cluster membership is about one shared surface, not about resembling the
candidate: a member must match the candidate *and* cover the reference's own
surface at least as well as the candidate does — the same second test the
withdrawal ranking applies, for the same reason. Without it, a candidate that
absorbed both a published and an embargoed codebase would have its embargoed
finding re-pointed at the earlier published artifact, which shares nothing with
it, laundering the finding into a lawful one.

The unreduced history is an attribution and alibi surface only. No copy rule
triggers on it, so widening what the gate can see never widens what it accuses;
a caller that passes only the eligible ledger gets exactly the previous
behaviour.

Withdrawal never writes `duplicate_of` or `review_reason` — those are the hold
record and the public board renders them as an accusation. The match is appended
to the hash-chained public audit log as `anti_copy_no_opportunity`, carrying the
matched agent, the accounting artifact, its publication time, the disclosure
policy and the same aggregate similarity scalars a hold reason already
publishes.

The read-only pair adapter applies neither the withdrawal nor earliest-source
attribution: both need the published set and the full generation history, which
a two-row comparison cannot see without a database dependency. A withdrawn pair
therefore still reports `triggered` there and stays bulk-ineligible, and the
adapter's answer remains the narrow one it is built for — do these two artifacts
match — rather than who originated the surface. That is the safe direction.

## Read-only comparison adapter

`compare_anti_copy_pair(candidate=..., reference=...)` delegates its decision to
the authoritative score-path gate and returns aggregate metrics and public
provenance only. It has no database or storage dependency and returns no hashes,
sketch members, source, paths, artifact locations, or credentials.

The durable review endpoint constructs both ledger values from canonical agent and
median finalized-score data. It always passes the held agent as the candidate and
the review row's immutable `original_duplicate_of` agent as the reference, using
each agent's upload time as `first_seen`. A successful read returns only
`comparison.to_wire()`. Missing score/reference data is unavailable and fails
closed.

The wire marks bulk eligibility only when the corrected decision is clear, the
reference is chronologically eligible and from another miner, and both lexical
fingerprints are canonical v2 values from this exact corpus. Missing or incompatible
fingerprints, reversed chronology, same-miner pairs, and every hold or inconclusive
decision remain bulk-ineligible. The platform still exposes no bulk mutation.

## Metadata transition order

The metadata backfill tool ships with the algorithm but must not be applied as part
of a code change. Rollout order for each reference refresh is:

1. Land and deploy the durable ATH review migration/API so existing holds are
   snapshotted with legacy/original evidence (`d84b3a91f620`).
2. Deploy the refreshed reference bundle with the backfill tool present but unused.
   Newly uploaded artifacts carry the new corpus identity; a mixed-corpus pair is
   compared after conversion and is not held for the mismatch itself.
3. Run the fingerprint backfill without `--apply` (a database count, no
   downloads), review the aggregate counts, then separately authorize the
   metadata-only apply and a catch-up pass. The tool recomputes in-flight agents,
   the newest bench and released kings first, saves each row on its own so a
   stopped run resumes, computes in a few lowest-priority processes, is idempotent
   on algorithm plus corpus identity (including the `lines` sub-sketch version, so
   a pre-`l1` fingerprint is stale), and updates only lexical, normalized-source,
   and prompt fingerprint metadata. Do not leave this step out:
   see the two limits under "Comparing across a reference refresh".
4. Verify provenance-bearing current comparison output before enabling downstream
   bulk-eligibility presentation.

The backfill never changes agent status, duplicate attribution, review reason,
scores, public mirrors, or verdicts. This repository provides no bulk re-review,
release, rejection, or ban operation for this transition.

## Keeping the public reference current

`.github/workflows/platform-refresh-anti-copy.yml` regenerates the bundles from the
in-tree starter kit every day, on every kit change, and on demand. When the kit
content changed, it updates the single `automation/starter-kit-reference` branch
and opens or refreshes a reviewable platform PR, whose body lists what merging it
requires. The manifest also records the commit list, which changes with every
commit to `main`; when only that moved, the workflow leaves the corpus identity
alone, because changing it makes every stored fingerprint stale for nothing. It
does not merge or deploy automatically. This keeps ordinary starter-kit evolution
visible before stale public scaffolding can dominate a miner-to-miner comparison
again.
