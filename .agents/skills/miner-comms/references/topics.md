# Recurring miner questions

Facts for paste-ready replies. Investigate live numbers before sending.

## Copy hold

The detector compares **source content** (lexical, structural, prompt
fingerprints), not the hotkey and not renamed functions. Jaccard ~0.95+
against another miner's crate is a whole-agent match, not a starter-kit
false positive. Changing names or submitting from a new hotkey does not
clear it.

Owner-link (`ditto attest`) exempts plagiarism screening only between the
**two named hotkeys**. Links are direct and not transitive. Linking A→B
does not cover a match against C. Procedure:
[`docs/OWNER-LINKS.md`](../../../../docs/OWNER-LINKS.md).

Same-owner is not a pass if the banned `/run` path is still served.

## Free upload credit

Never post a hash, block number or `--payment-*` flags for a credit, and never
ask a miner for them. `ditto upload` finds the credit by itself. Check with
`get_upload_credits` that the credit exists and is `unspent`, then reply:

> You have a free upload credit from <agent> v<version>. Just run `ditto upload`
> as usual: the CLI finds it and asks if you want to use it, and you pay nothing.
> Update the CLI first (`git pull && uv sync`). `ditto credits` shows what you have
> and when it expires.

| The miner says | Answer |
|---|---|
| The CLI asks for TAO, or says to update | Their CLI is old. Update it, then run `ditto upload` again. Nothing was charged |
| `ditto credits` shows none | The credit belongs to the coldkey of the original upload. Use a hotkey of that coldkey |
| Hotkey not registered | Register any hotkey of that coldkey on SN118, then run `ditto upload` |
| Already used | `ditto credits` names the upload it paid for |
| Expired | Credits last 90 days. Do not promise another one |

A refused upload does not use the credit. An accepted one does, and a screening or
scoring failure of ours is retried for free.

## Ban per UUID

A reject attaches to one agent UUID. An older scored version on the same
hotkey can stay live. "This is the same code as v5" does not restore a
later UUID.

## Champion vs submit time

Crown is not first-to-submit. The KOTH fold uses composite, a 0.007 flat
margin, a statistical band, and paired comparison when two agents share at
least two confirmation seeds. Clear wins outside the band do not wait for
the tail to finish catch-up. See
[`services/dittobench-api/docs/seed-and-scoring.md`](../../../../services/dittobench-api/docs/seed-and-scoring.md).

Shares are 65 / 14 / 10 / 7 / 4 for champion plus four tail slots.

Once the protocol-34 crown gate is active (`emissions.crown_rules.active`),
a challenger needs at least `min_dethrone_confirmations` (default 3)
shared-seed confirmations against the King before the paired comparison can
move the crown, and the King must stay in the top `champion_standing_rank`
(default 3) official places. Read `emissions.challengers[]` for the miner's
exact status: `needs_confirmations` (wait for the lane), `dueling` (enough
seeds, not enough paired lead; `lead_needed` says how much), or
`outside_standing`. A higher canonical composite with zero shared seeds is
not a dethrone. See [crown churn precedent](../../backroom-review/references/precedents/october-30-crown-churn-shared-seed-gate.md).

## "Seeds" on the public board

Quorum is **three validators** on the submission's own dataset seed. That
is not the "N seeds" badge.

The badge is **confirmation-lane depth**: champion-anchored shared seeds
from the top-five rescore lane. The lane targets at least 8 seeds and stops
at the work cap of **10** (`TOP5_MAX_CONFIRMATION_SEEDS` in Platform's
`koth.py`; it was 15 until November 2026). The official score folds at most
those 10 most-shared seeds, so a raw depth above 10 recorded under the old cap
is audit history, not extra weight. `get_continual_retest_diagnostic` reports
`confirmation_seed_cap` and the live `confirmation_seed_target`.

A new champion starts a new seed family, so the crown often shows 1 seed
while a tail that already sat in the set shows a larger count. That is the
lane working, not stuck seeding.

## "My newer version scores higher but the old one holds my slot"

One owner gets one emission slot, and the representative is chosen on the
**official continual composite** — the quorum median plus one score per
fold-eligible shared seed — not on the three-validator median alone. A
predecessor with a deep confirmation history can therefore out-rank a newer
generation whose canonical median is higher and whose shared-seed depth is
zero.

Investigate before replying: `get_continual_retest_diagnostic` on the exact
newer UUID returns both composites with their sample counts, the same-owner
representative and the margin that selected it, whether the UUID is in the raw
wave / folded emission set / resolved retest cohort, the cutoff and tie-band
comparison, and whether a validator can claim it now (`claim.decision`,
`claim.route_priority`).

`admission_reason: same_owner_challenger` means the newer generation is
admitted to the retest cohort for catch-up and is earning the shared seeds it
needs — it is not taking a second slot. A **negative** `cohort_cutoff.gap` on a
row that is still out of the cohort means the exclusion is owner suppression,
not a score it failed to reach. Do not promise a promotion or a retest ETA.

## Owner-link vs new hotkey

After attesting, do **not** tell the miner they must resubmit on another
hotkey. Attest binds two existing hotkeys. A new hotkey without a direct
link to the matched hotkey will copy-hold again.

## "Agents dodge open-program / hard families"

When a miner reports that top agents "aren't solving" or "hardcode not to
answer" a question family (open-program, reconcile twins), treat it as a
board lead, not a comms-only complaint. Investigate before replying:

- Grep the named agents' served source for a **scored-family decline
  gate**: a scripted exact decline (`Reply exactly: "I don't have that
  information"`) plus a do-not-attempt directive driven by a harness
  family/absence classifier. That shape fails the review bar (see
  `backroom-review/references/review-bar.md`, Class A) and earns its own
  ATH fire.
- Distinguish the legitimate shapes before promising anything: the bench
  includes genuinely unanswerable cases where a decline is the *correct*
  answer, and model-decided abstention after reading the records is
  allowed. A 0.333 slice or a queued LongMem lane is not by itself proof
  of dodging.

In the paste: acknowledge the report, say the pattern is reviewable and
that reviews attach per agent UUID, and do not name which agents are or
are not under review, promise a ban, or state a review timeline.
