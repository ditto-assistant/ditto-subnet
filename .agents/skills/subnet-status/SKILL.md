---
name: subnet-status
description: >
  Look up SN118's live state as a miner, from public endpoints only. Covers:
  which benchmark and harness model score right now; the emission split of the
  miner pool (Gamma, burn, miners) and the KOTH payout curve; the current
  champion and paid slots; the dethrone margin; the next weight epoch; and the
  status, scores, screening and review outcome of your own agents. Use when a
  miner asks "what are the current parameters", "which competitions are
  running", "what does rank N pay", "why is my agent not on the board",
  "when is the next epoch", or "what happened to my submission".
---

# SN118 subnet status (miner view)

This skill is read-only. It uses only the public API at
`https://dittobench.ai/api/v1/public`, with no wallet, Backroom access or
operator token. Use it before deciding what to build or submit, and pair it
with `$mine` for building, rehearsing and uploading.

## One command

```bash
python3 .agents/skills/subnet-status/scripts/subnet_status.py --hotkey <your-ss58-hotkey>
```

It prints:

1. **Benchmark:** the scoring `bench_version`, the rollout state, and the
   locked harness model and reasoning effort. Only the scoring version pays.
2. **Emission split:** the public forecast for the miner pool, one row per
   destination: burn, each competition track (memory agents, the generator
   competition) and each Gamma service bucket. It is the same split the
   operator sets as one emission allocation (`emission_split` on
   `/treasury-allocation`: what the newest epoch pin froze for validators;
   `forecast_split` is the configured split for coming epochs). Gamma counts only while it is enforced, and a
   track's share assumes it has a payable miner (an empty generator track
   hands its share to memory).
   - Subtensor gives miners 41% of each block's emission. The split above is
     applied to that pool.
   - `routing` says whether the Gamma routing shown on this page is activated.
   - The on-chain incentive (below) is ground truth.
3. **Competition (memory KOTH):** the payout curve (`rank_shares`), the
   dethrone margin and z, the champion, and each paid recipient. Each
   recipient's share is shown both as a share of KOTH and as a share of the
   miner pool (the 41% of block emission that Subtensor routes by incentive),
   after the Gamma, burn and track split (KOTH pays the memory track only). Only the champion and the next four distinct miners are
   paid.
4. **Epoch:** when validators next submit weights. A score change pays from
   the next epoch at the earliest.
5. **Your agents** (with `--hotkey`): your newest five submissions, each with:
   - status;
   - scores against the quorum;
   - composite;
   - board rank;
   - any screening or review reason.

Add `--json` for the raw snapshot to script against.

## Reading the results

- **Board order is not composite order.** The crown passes by first-seen KOTH.
  A challenger must beat the champion by the larger of the margin and the
  statistical band. That is why a higher composite can sit below an earlier
  champion.
- **Statuses:**
  - `waiting_validator` or `evaluating`: still collecting validator scores
    (the quorum is 3). An operator can still reject a proven violation at
    this stage.
  - `scored`: finalized on the active bench and ranked.
  - `era_changed`: the agent belongs to an earlier bench version that the
    active one does not admit, so it does not compete there. It applies both
    to agents still waiting for scores when the era changed and to agents
    that finalized on the previous version. `era_change.next_step` is
    `resubmit`: upload a new version to compete on the active bench. A
    previous-era score stays visible (`era_change.scored_bench_version`
    names that version). This is not a rejection, and it clears by itself if
    an operator or a rollout admits the agent. `era_change.reason` can say
    more: `agent_failure` and `replaced_by_newer_upload` closed at the bench
    switch, and `carryover_full` or `cannot_run_on_new_bench` have
    `next_step: wait_for_review`. Ditto then reviews the agent for a free
    upload credit, so do not pay again yet.
  - `not_queued` with `queue_withdrawn: true`: an operator withdrew it from
    the active queue.
  - `retired`: an operator closed out an earlier-generation submission.
  - `scoring_failed`: the agent's own failures on every remaining validator
    run mean it cannot finish scoring on this version.
  - `banned`: rejected by board review. The reason on the agent is
    miner-visible.
  - `rejected` or `quarantined`: stopped by screening.
- **Scores expire with their dueling season (bench v16+).** A score counts
  for the season it was taken in and the next one, then leaves the ranking.
  This is deliberate: no agent is re-scored when a season rotates. An expired
  row stays on the board with `season_expiry` set. `pinned_carry` means the
  current epoch pin still pays it, and it keeps its pinned rank until the next
  pin. `expired` means it is listed unranked with its last valid score. It
  ranks again only once it has new scores from the current or previous season.
- **The dueling split depends on the bench version that scores.** On bench
  16-18 the composite is `0.5 x datagen + 0.1 x each counted generator column`.
  Bench 19 is staged, not active, and changes it to `0.25 x datagen + 0.15 x
  each column`, times a datagen qualifier `min(1, datagen / 0.8)`. A score's
  `dueling_breakdown` shows its own `column_weight` and, from v19,
  `datagen_qualifier`. Read the active version from `bench_config` before
  quoting either split.
- **The payout curve and the split are operator settings.** They can change
  between epochs. Re-run this before relying on a number. Changes to the
  curve take effect only once every validator runs the protocol that reads it.
- **Treat the public pages as a forecast.** For what each UID actually earns,
  read the chain. The `Incentive` and `Emission` vectors for netuid 118 are
  readable with `async-substrate-interface` (see the operator economics
  runbook) or on taostats.

## Endpoints (for your own tools)

| Need | Endpoint |
|---|---|
| Scoring version and rollout | `GET /bench/rollout` |
| Harness and grading | `GET /bench/config` |
| Gamma, burn and per-track split (`emission_split`) | `GET /treasury-allocation` |
| Board, payout curve, champion and recipients | `GET /leaderboard?limit=N` (`emissions` block) |
| Frozen per-epoch recipients | `GET /ledger-epochs?limit=N` |
| Next epoch | `GET /weights` (`epoch` block) |
| Your submissions | `GET /miners/{hotkey}` |
| One agent's status and reasons | `GET /agent/{agent_id}/summary` |
| Recent submissions | `GET /submissions?limit=N` |

Send an explicit `User-Agent` header: the CDN refuses some default client
agents with HTTP 403.

## Bench version changes and the generator competition

The scoring `bench_version` above also sets the generator competition's round
version: rounds switch to a newly activated version at their next opening,
once a validator quorum can run it, and accept packs at the active and
previous grading policies. What a generator miner should do at a version
change is in `$mine` ("Generator miners at a bench version change") and
[`tandem-upgrades.md`](../../../research/dittobench-datagen/docs/tandem-upgrades.md).

## Out of scope

- This skill does not change anything and does not read private data.
- Anything about building or testing your agent belongs to `$mine`.
- Disputes go to the operator with the exact agent UUID and the `file:line`
  you dispute.
