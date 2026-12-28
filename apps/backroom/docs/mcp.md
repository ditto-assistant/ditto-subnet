# SN118 Backroom MCP

`get_agent_source_release_evidence` reads exact-artifact publication evidence
without downloading source. With `candidateAgentId`, its reference time is
that submission's upload, and its policy revision is the one effective then.
`derived_eligibility_at` is when the source first became downloadable under any
policy revision, so it stands after a longer embargo or `disclosure = never`.
It is separate from actual exact-SHA anonymous public handoffs. Missing fetch
rows do not prove that source was private: the audit is fail-open. Private operator/validator reads never count. Only `backroom:read`
is needed; no URL, IP, requester identity or source bytes are returned.

`get_first_seen_proof` (`backroom:read`, SN-521) reads Platform's append-only
signed first-seen commitment log (`GET /api/v1/admin/first-seen/proof`) for
exactly one of `artifactId`, `sourceSha256`, or `treeSha256` (optional `lane`
and `checkpointId`). It returns the signed leaf commitment, RFC-6962 Merkle
`audit_path`, covering signed checkpoint (`merkle_root`, `signature`),
`signer_public_keys`, and `first_seen` earliest match so anyone can verify
upload inclusion and strict upload order offline against the public checkpoint
feed (`GET /api/v1/public/first-seen/checkpoints`) without trusting Backroom.
Only hashes and a keyed `owner_commitment` are returned — never source bytes,
raw coldkeys, or raw hotkeys.

`get_ditto_account_links` (`backroom:read`) reads
`GET /api/v1/admin/ditto-account-links` to inspect live `DITTO_LINK_*`
activation/config flags (`enabled`, `issuer`, `redirect_url`, `return_url`,
`allow_spend_scope`, `client_id_configured`, `client_secret_configured`,
`callback_challenge_configured` — never secrets or challenge tokens), aggregate
active link counts (`miner_hotkey_links_active`, `coldkey_links_active`,
`credits_spend_enabled_count`, `pending_attempts`), and optional exact-filtered
active `miner_ditto_links` and `coldkey_ditto_links` rows (by `hotkey`,
`coldkey`, or `dittoUserId`; bounded `limit` 1–100, default 25; no email PII).

`get_screening_verification_readiness` also reports the existing source-review
job for that exact agent and attempt, when present. It checks the current
artifact binding, completion state, canonical finding digest, policy suffix and
assessment schema before returning a retained finding. `not_recorded` means
the row has no observation; `finding_not_recorded` means a valid stored
observation has no finding; `invalid` means its finding or bindings did not
validate. These states do not establish misconduct or prove a review never ran.
The stored `clearance_certified` flag remains a reviewer assertion;
`source_admission_accepted` stays false. This read does not verify health,
authorize CLEAR or make private challenges universal admission requirements.

`get_validator_weight_diagnostics` reads revealed weights, last Yuma vTrust,
consensus, epoch counters, and pending timelock rounds at one chain block/hash.
It requires `backroom:read`, accepts an optional `validatorUid`, and never submits
weights or returns ciphertext. Current revealed rows can postdate the last Yuma
calculation; historical clipping and sustained recovery require multiple
epoch-bound observations. Chain read failures are errors, not healthy empty rows.
Stored weights are max-scaled u16 values; divide by each row's sum when comparing
allocation shares, rather than dividing each weight by 65535.

`next_epoch_block` is simulated from `LastEpochBlock`, `PendingEpochAt`, `Tempo`,
and `BlocksSinceLastStep` with the same `should_run_epoch` port drand 2.0 and the
Pylon image use. Each pending commit carries `implied_reveal_block`, recovered
from its drand round and the commit block's `Timestamp.Now` to about one block,
and `implied_reveal_offset_blocks` relative to the boundary that ends the
commit's epoch. About `+3` is the stateful schedule; a large negative offset is
the legacy `tempo+1` same-epoch lane. This is how the reveal schedule of every
validator, including those not on our stack, is compared, and the post-rollout
check that each managed validator lands at boundary `+3` rather than at the
boundary itself. A null implied block means the commit block's timestamp state
was unreadable on the node, not a healthy result.

`get_validator_capacity` reads `GET /api/v1/admin/validator-capacity`, a
bounded roll-up of the same heartbeat, slot-policy, and lease reconciliation
`get_validator_fleet` serves, limited to validators inside its online window.
When Platform enforces `DITTO_VALIDATOR_REQUIRE_SOURCE_FREE_SCREENED_IMAGES=true`,
a validator that does not advertise `fresh_verified`
`source_free_screened_images=true` reports `serviceable_slots = 0` with slot
reason `source_free_required` here, and `health = "critical"` with an explicit
`health_reasons` entry in `get_validator_fleet`.

Each `get_validator_capacity` row also carries `run_health` (#2921): the
validator's canonical runs on the active benchmark over the last
`run_health_window_hours` (48), compared with the other validators that ran the
same agents. `median_peer_run_ratio` is its run divided by the peers' median
run on the same agent, published only from five shared runs. `dropped_leases`
counts expired leases on agents a peer scored, excluding fleet causes the
platform names and agent-owned verdicts, and `seed_deadline_expiries` the ones
stopped in `starting_harness` at the scorer's `/seed` deadline. `reasons`
(`slow_runs` at a 1.75x ratio, `peer_scored_expiries` at three drops and 20%,
`seed_deadline_expiries` at two) flag a host that heartbeats healthy and
serving while running slowly or dropping leases. It is telemetry only.

`get_validator_fleet` exposes per-validator `source_free_screened_images` and
`scorer_benchmarks_status` (alongside `scorer.status` and
`scorer.source_free_screened_images`), plus whole-fleet
`require_source_free_screened_images`, `source_free_serving_count`,
`online_source_free_serving_count`, `source_free_summary` ("N of M serving
validators advertise source-free"), and `rollout.source_free_screened_images`.

`get_validator_artifact_fetch_summary` reads
`GET /api/v1/admin/artifact-fetch-audit/validator-summary` for a bounded window
(`windowDays` 1–90, default 30; optional `before` timestamp, default now). It
summarizes `requester_kind=validator` fetches grouped by endpoint,
`served_source`, and `served_screened_image`, plus per-validator counts
identified only by a short hotkey prefix and 12-character keyed hash (never full
hotkeys). Like `get_artifact_fetch_audit`, it carries
`absence_proves_no_fetch: false` because the underlying audit is fail-open.
Requires `backroom:read` and changes nothing.
It reports serviceable against claimed ordinary slots, each live lease's age and
check progress, the oldest active-era submission that passes the fleet-wide
queue filter and holds no lease, and live chat and embedding load against the
global concurrency limit. `checks_per_minute` and
`estimated_remaining_slot_minutes` are estimates measured from ticket issue to
the latest heartbeat, and they are null, never zero, until a check completes.
Each lease also carries its live hosted-inference grant's
`inference_chat_requests`, `inference_embedding_requests`,
`inference_last_activity_at` and `inference_idle_seconds`. A lease whose grant
served a request inside the 15-minute stall grace is executing cases, whatever
`stage` says, and is never flagged `stalled`; a grant idle past the grace lets
the clock rules decide again. This is how to tell a prepare-stage wedge (no
requests, or idle) from a generator-round run on a validator that does not yet
forward scorer progress (a steady request count with `stage: preparing`). The
tool is read-only and schedules nothing.

`list_validator_assignments` reads live leases from
`GET /api/v1/admin/validator-assignments`. Each lease carries `seed`, the exact
decimal dataset seed the validator runs, as a string. A JSON number would round
a 64-bit seed above 2^53, so two different seeds could compare equal. Two
`continual_retest` leases on one agent with equal `seed` values are the same
paired shared-seed run. That lets an operator confirm two simultaneous runs
match before either is accepted, without copying the seed into a manual run.
`seed` is null for a ticket with no seed yet, and for a Platform that predates
the field. It is a seed id only. Dataset contents never leave Platform, and the
confirmation plan's pending seeds stay server-side
(`get_continual_retest_diagnostic` reports only `pending_seed_count`).

`get_screening_review_budget` reads one screening attempt's review spend from
`GET /api/v1/admin/screening-attempts/{attempt_id}/review-budget`: tokens, cost
and wall time per (stage, model), the budgets of the review settings revision
pinned on the attempt, which limit tripped (worker-reported `budget_stop` and
the re-derived `exceeded_limits`), and the lineage parent, scope, full-review
reasons and diff size. Use it for an `l3-adjudicator-model-total-budget` or any
other `*budget*` stop; `list_screening_adjudication_attempts` covers only L4
`adjudicated-source-review-*` outcomes, so it is empty for those. A gateway
`reported_cost_usd` of 0.0 is what the gateway said, not proof of no spend:
compare `estimated_cost_usd`. Requires `backroom:read`.

`get_outlier_escalation` reads the anomalous-score escalation that can open ATH
holds (`review_kind` `anomalous_score`) through
`GET /api/v1/admin/outlier-escalation`. The escalation is configured only by
`DITTO_OUTLIER_ESCALATION_*` variables that each Platform process reads once at
startup, so this is where to check the effective mode (`off`, `observe` or
`enforce`) and thresholds. `sources` marks each value `env`, `default`, or
`default_invalid_env`: the variable was set, rejected, and replaced by the
shipped default. The rejected text is never returned. Activity comes from the
append-only score audit chain. It gives exact observe and enforce counts over
all time and over the last 168 hours, the 20 newest entries (`recent_truncated`
flags older ones), and the count of pending outlier ATH reviews. The tool is
read-only. It is not `/admin/score-outliers`, which covers validator
disagreement inside one quorum.

`get_claim_provenance_cases` explains the bench v13+ claim-provenance
aggregate on one accepted score, case by case, through
`GET /api/v1/admin/agents/{agent_id}/claim-provenance`. Every key is exact: the
agent, its artifact SHA-256 (a different artifact returns 409), and the run id
from `get_agent_scores`. `caseId` narrows the read to one case and `finding` to
one closed-vocabulary gate. The default set is the stored flagged set, so
`matched_cases` equals the public `flagged_case_count`. Each case returns the
persisted `claim_provenance` record (verdicts and counts), the catalog record
with per-completion relay metadata (digests, no text), the relation, twin group
and cost factor, the scorer's own notes (a note that quotes a case value, such
as a forbidden argument or bait tool, is withheld), and gate notes whose
`note_id` is what an owner dispute cites. `not_persisted` names the fields the
scorer computes but does not store: the credited response field, the per-token
claim comparison, completion ids and the normalization trace. Their absence is not
evidence either way. The tool never returns the answer key, prompts, user
records, tool results or completion text.

`get_outlier_escalation_dry_run` replays the same escalation decision through
`GET /api/v1/admin/outlier-escalation/dry-run` over the current scored ledger
for one benchmark version, active by default. It uses the ledger that scoring
reads at finalization, one scored row per owner, and judges each row against
all the others. The mode is ignored. Settings are the effective ones, and
`minCohortSize`, `modifiedZThreshold` and `minCompositeFloor` can override them
for the replay only. It returns the cohort size, ledger median and MAD, the
exact would-trigger count, and up to 20 rows (100 at most) with each agent's
composite, modified z-score and evidence. Held agents are not replayed. Each
row is judged against today's ledger, not the ledger at its own finalization.
The tool opens no hold and changes no setting.

`get_transform_audit` reads reproduce-under-transform audit posture and
append-only `score_audit_log` telemetry through
`GET /api/v1/admin/transform-audit` with `backroom:read`. It reports the public
derivation rate (`audit_bps = 2500`), Platform's binomial-test thresholds
(`audit_alpha = 0.01`, `min_discordant = 6`), `platform_hold_enforced = false`
(observational only; automatic score holds are retired), and the Go scorer's
unconditional v7+ enforcement metadata (`scorer_enforced_min_bench_version = 7`,
`scorer_max_penalty = 0.40`). It returns exact `total_events`, `failed_count`,
and `enforced_count` for the optional `benchVersion` scope, plus up to `limit`
(default 20, max 100) newest-first events (optionally filtered with
`failedOnly = true`) carrying `agent_id`, `bench_version`, `created_at`,
`base_only`, `transform_only`, `discordant`, `pvalue`, `failed`, and
`enforced`. Read-only; changes no setting, score, or hold.

`get_quorum_integrity` reads within-quorum spread, tight-pair agreement
collusion signals, per-validator deviation summaries, and transcript-digest
coverage for finalized (`scored`/`live`) quorums on one benchmark version
(active by default) through `GET /api/v1/admin/quorum-integrity`. Unlike
`list_score_outliers`, it captures both single-outlier quorums and three-way
`broad_spread` splits (`max - min >= minSpread`, default `0.15`), and ranks
validator pairs sharing at least `minSharedQuorums` (default `3`) quorums by
how often they form a tight pair (`|a - b| <= tightPairGap`, default `0.03`)
far from the third validator (`|third - median(a, b, third)| >= minSpread`),
split into `pair_higher_count` and `pair_lower_count`. Read-only; requires
`backroom:read`.

`list_score_outliers` reads active-era three-score quorums with one unambiguous
validator extreme (`deviation >= 0.15` and `>= 2x` peer spread) through
`GET /api/v1/admin/score-outliers`, along with replacement/queue readiness
flags and the exact snapshot needed for `replace_validator_score`. Read-only;
requires `backroom:read`.

`get_transcript_mirror_settings` reads the audited public transcript mirror
toggle (current revision and history) through
`GET /api/v1/admin/transcript-mirror-settings`. Read-only; requires
`backroom:read`.

`get_continual_retest_diagnostic` explains, for one exact agent UUID, what
`get_leaderboard` and `get_agent_scores` cannot: why a scored generation is or
is not its owner's emission representative, and why it is or is not earning
shared-seed retests. It reads
`GET /api/v1/admin/agents/{agent_id}/continual-retest-diagnostic` with
`backroom:read`. The response carries the canonical and official continual
composites with their sample counts and completed-wave depth, the same-owner
family with the representative, its margin and the `owner_family_key` term that
selected it (`representative_selection`), membership in the raw wave, folded
emission set and resolved retest cohort, and the cohort and emission cutoffs as
`{composite, gap, tie_band, within_tie_band}`. `admission_reason` is the
exclusion reason. A negative `cohort_cutoff.gap` on an agent still outside the
cohort is owner suppression, not a score it failed to reach;
`same_owner_challenger` is the bounded catch-up admission, not a second
emission slot. `claim` runs the issuance lane's own gates for an empty validator
hotkey, so no lease, event or slot is attributed. It gives the scheduled round,
catch-up set, spare-capacity window, idle-retest gate, route priority and
`decision`, the first gate a polling validator would hit now. With
tempo-aligned waves on (`wave_cadence_tempos` > 0 on the continual retest
settings) it also gives the pacing window: `wave_window_epoch`,
`wave_next_window_epoch`, `wave_window_start`, the fresh seeds already opened
in it (`wave_window_opened_seed_count`, a count) and `wave_growth_paused`, true
when the window's `wave_seeds_per_window` budget is spent. A paused window
withholds only fresh shared seeds; catch-up and open waves still lease. Null
window fields at a positive cadence mean no ledger pin anchors a window, and
pacing fails open. `retest_mode` names the lane's mode. Under `season_duel`
(bench v16+, `docs/title-duels.md`) `season_duel_seed_count` is the season's
K, `season_duel_anchor_champion_id` the champion the season's family is
anchored on (the season opener, which a mid-season crown change does not
move) and `season_duel_held_seed_count` how many of the K duel seeds this
agent already ran; all three are null under `continual` or below the dueling
floor. A
`chain_unavailable` decision means the block read failed, not that the lane is
idle. The tool also returns ticket counts and the latest ticket and accepted
result. Outstanding work is only a count, `pending_seed_count`. Pending seed
values, confirmation datasets, prompts and answer keys never leave Platform, and
unknown upstream fields are stripped. The raw and folded seed IDs it returns
are already-scored confirmation seeds, as exact decimal strings. The snapshot
grants no work and changes nothing.

`retest_samples` pairs each of the newest (at most 30) accepted confirmation
samples with the inference grant that served it (the newest grant for that
validator created at or before acceptance) and counts its chat requests:
`chat_requests`, `failed_requests` and `failure_codes` by relay
`terminal_error_code`. It is counts only. A low sample whose grant failed many
calls (for example `upstream_http_402`, gateway credit exhaustion) measured the
inference path rather than the agent; this is the first read for a "my retest
looks like an infra failure" report.

`void_infra_scores` (`backroom:write`) sets aside continual-retest samples
that measured an inference outage. Each item names the exact sample from
`retest_samples` (validator, seed, `expectedRunId`, `expectedComposite`) and is
gated on its grant's outage-class failures (`upstream_http_402`,
`upstream_http_429`, `upstream_http_503`: at least 5, and at least 20 or 5% of
chat calls). `dryRun` defaults to true. A real write needs `VOID INFRA SCORES`
and is all-or-nothing. The append-only void (`confirmation_score_voids`) keeps
the score row unchanged. Every fold read skips the voided row from the next
epoch pin, and the seed re-runs at the next `void_generation`. Validators fold
the served `confirmation_history`, so no protocol change is involved.
`list_infra_voids` reads them back with the re-run composite once it lands.

The same tool voids a canonical quorum score (SN-489). Copy the validator,
seed, `run_id` and composite from `get_agent_scores` or a `canonical_flagged`
row; `sampleKind: auto` resolves a key's canonical run by its run id. The
guards and evidence gate are the same, read off the score's own serving grant.
A canonical score is one signed, upserted row per validator, so it cannot be
set aside in place: `applied` queues a same-validator replacement re-test
(basis `provider_outage_void`, `retest_request_id` derived from the voided
run) on the same seed. It is leased ahead of ordinary quorum work on any free
slot and does not spend the miner's retry budget. The score stays canonical
until the replacement lands; then the score path appends `score_invalidated`
(with the contaminated score) and swaps the row, and every median read
recomputes. An agent still accumulating its quorum cannot finalize on the
outage run, because its ticket is live again. A replacement that fails or
expires closes (`retest_closed` on a repeat) and leaves the score as it was;
retry with `replace_validator_score`. `get_validator_score_replacement` shows
the pending request.

`get_provider_outages` (`backroom:read`) reads the relay-owned
`provider_outage_circuits` rows and the post-outage sweep. The circuit closes
on any successful call, so in a low-balance flap a retest can still finish with
many refused calls. Every 5 minutes the platform role examines up to 200
un-voided continual-retest samples of the active version accepted after the
last run's watermark (the first run reads the active bench version's whole
confirmation history as a backfill, or 6 hours when it has none; rows from the last
2 minutes wait for the next run). It voids each sample whose grant meets the
same evidence gate as `void_infra_scores`, with source `outage_sweep` and the
grant's first and last outage-class failure as the outage window. Each
append-only run (`outage_sweep_runs`) records its watermark range, counts,
voids, outage windows, per-row errors, and `canonical_flagged`. Those are
canonical scores accepted in the same range whose grant shows the same
evidence. The sweep voids each one through the canonical path above (source
`outage_sweep`, at most 2 automatic re-tests per agent, version and validator)
and records `void_disposition`, `void_request_id` and `void_detail` on the flag.
Anything other than `applied` or `already_queued` needs operator review. A row
that errors is listed and skipped, not retried. `withFindings` keeps only runs that voided, flagged or errored.

The shadow DittoBench generator competition has its own operator surface.
Miners submit CPU-only Go generator source. The scorer qualifies each upload:
it builds the source, checks that every pack on fresh secret seeds is valid,
re-runs to check determinism, and runs the probe copy check. Qualified
generators then compete in rounds keyed on the chain epoch counter: each
round opens at a recorded subnet epoch and spans `epochs_per_round` epochs,
and indexes keep increasing across a cadence change.

Each round runs these steps:

1. Platform commits the round's secret one round ahead, on Platform and
   on-chain.
2. When the round opens, Platform derives the seed from that secret and the
   block the round opened at.
3. Platform freezes the round's generator columns and agent panel.
4. The scorer generates the round dataset.
5. Validators run every panel agent on the dataset.
6. The scorer scores the matrix: generators get column scores, agents get
   pairwise-neutral standings.

Each round's secret is revealed `privacy_window_rounds` subnet epochs after it
opens, once it is scored or void.

- **Reads (`backroom:read`):**
  - `get_generator_competition_settings` returns the policy, including the
    round knobs (`epochs_per_round`, columns, reference agents, privacy
    window, on-chain commitment and `validator_rounds_enabled`) and
    `upload_fee_required` and `uploads_paused`. A Platform that predates
    either field reads it as `false`.
  - `list_generator_submissions` and `get_generator_submission` return
    identity, status, qualification and latest round score, never source.
  - `list_generator_source_files`, `search_generator_source` and
    `read_generator_source_file` (`backroom:artifact:read`) read one
    generator's stored source archive, the exact upload the miner signed:
    the manifest, a regex or literal search, and a bounded excerpt. They work
    for any status, so a hand-built case file (for example `data/world1.json`)
    can be audited before a round runs it. Platform re-checks the archive
    against `source_sha256` and records every read in the artifact fetch
    audit under the operator's actor, keyed on the generator submission id
    (`get_artifact_fetch_audit`). See "Reading miner source".
  - `get_generator_run` returns a qualification run's evaluation. Seeds appear
    only after the run finished, so an operator can regenerate its packs.
  - `get_generator_probe` returns probe epochs. The probe seed is never served.
  - `list_generator_prescreens` pages pre-screen batches, newest first, with
    counts by status. A pre-screen runs up to `prescreen_columns`
    never-scored generators from the head of the challenger queue (one per
    owner, each never pre-screened), `prescreen_cases` cases each on a fresh
    secret seed, on the top `prescreen_panel_size` runnable ledger owners. It
    opens only while no round and no other batch is in flight and the next
    round opens more than an hour later, and a batch not scored within an hour
    is void with its generators re-queued, so a batch always closes before the
    next round opens. A panel agent banned or held mid-batch is dropped
    (`dropped_reason` on its slot) and its results are not scored; with fewer
    eligible agents than the batch's scoring `min_panel` left, the batch is
    void at once. Its index
    is at or above 2**40, apart from round indexes. A pre-screen is never paid
    and never on the ledger: it only orders the challenger queue. The lane
    ships off (`prescreen_enabled`) because it spends inference; enable it only
    with explicit approval.
  - `get_generator_single_pass` reads the single-pass scorer, which gives a
    never-scored generator its first `round_score` while
    `popi_settings.single_pass_generator_gate` pauses rounds: mode, blockers,
    the queue in scoring order (paid first, then oldest), its batches, and
    `checks`: every recorded score not applied yet, with the step it still
    needs (`rerun`, `oracle`, `second_pass`, or `final`), the independent
    agents behind it, which oracle answered (`oracle`, with earlier ones whose
    answers no longer count in `retired_oracles`), and why an oracle check is
    held. `oracle_validators` counts the online validators that can run the
    current one.
    With `batchIndex` it returns one batch's evidence: panel, runs, seed once
    closed, scores, the families each generator emitted, and metered panel and
    oracle cost. The
    scorer ships off (`single_pass_mode`) because it spends inference, and it
    does not read `mode`. Do not set `mode=off` for it: that also stops dueling
    seasons, and with them agent scoring. `uploads_paused` closes uploads
    without stopping it. See `docs/popi-migration.md`, Step 4.3.1.
  - `rule_generator_oracle` (`RULE ORACLE {batch} {column} ACCEPT|RERUN`,
    audited reason) rules on the oracle's answers for one single pass. An
    oracle that solved none of 8 or more cases (`oracle_unbelieved`) fails
    nobody until `accept`; `rerun` drops the stored answers, keeps their
    receipts and asks again. It writes no score.
  - `get_generator_scorer` returns what each generator scorer advertised on
    its last work poll (version, min/max cases, grading versions, build
    revision, last seen) and whether the live one accepts the governing
    `cases_per_seed` and grades the active round contract
    (`supports_round_contract`). A scorer that advertises no grading versions
    is matched as v13-only. Platform refuses a settings write outside the case
    bounds unless `overrideScorerCapability` is set.
  - `preview_generator_round` `bench_contract` also reports `previous_version`,
    `min_round_validators` (the switch quorum, default 3) and the live
    scorer's `scorer_grading_versions`; `reason` names a quorum or scorer
    shortfall that keeps rounds on the previous version.
  - `preview_generator_round` `challenger_queue` lists every never-scored
    qualified miner generator in pick order, with its template `family`,
    `family_position` and `status` (what a round opened now would do with
    it: `challenger` or `counted` column, `in_flight`, `owner_has_column`
    or `waiting`). A family is one owner key, joined with builds of one
    template under other owners (same Go module and file count, archive size
    within 1%). Families are interleaved: a family's next unmeasured build
    waits until every other family has been measured as often, so one
    coldkey's batch of near-identical builds no longer holds a challenger
    column every round. Within a family position a pre-screen result comes
    first (`prescreen_score`: a positive score, best first, then generators
    not pre-screened yet, then a zero), which is how pre-screens promote the
    best mini-scorers into challenger columns. Then the queue takes the
    highest `novelty`: the share of a generator's probe cases (its case
    fingerprints on the epoch's shared probe seed) that no measured generator
    and no generator ahead of it emitted. A partial or mosaic copy of measured
    cases, or a twin of a build already ahead, waits behind new cases.
    Novelty is computed on emitted cases, not source, so padding an archive
    cannot raise it. A generator whose column in an earlier round is
    still in flight is skipped as a challenger. While `challenger_columns` is
    above zero, every family with a build waiting gets one challenger column,
    past `challenger_columns` up to the round's 8 columns, so a generator
    qualified before a round opens is measured in that round unless the round
    is full; queue order decides who waits then. Spare challenger columns go
    on down the queue, then re-measure scored generators. The grouping only orders the
    queue; it never rejects a generator. The public default generator is
    never in the queue.
  - `list_generator_rounds`, `get_generator_round`, `preview_generator_round`
    and `get_generator_round_loop` expose the following:
    - the schedule;
    - each round's commitment and which elected validators published it
      on chain (claim, status, block);
    - columns, panel and per-column generation;
    - every validator lease and result;
    - pending agents;
    - the scored matrix;
    - what a round opened now would freeze, and every blocker;
    - the round driver's last tick.
  - `get_generator_round_dataset` (`backroom:artifact:read`) pages a closed
    round's exact dataset bytes to reproduce it. A whole dataset (5.4 MB for
    an 8-column round) exceeds one MCP tool result (1 MiB), so each call
    returns at most 512 KiB from `offset` with `next_offset`; concatenate the
    decoded chunks until `next_offset` is null and check `dataset_sha256`.
  - `get_dueling_season` reads the dueling bench (bench v16+) seasons: the
    target version (shadow while only rolling out) and why no season can
    open; the open, committed and recent seasons; or one season by id with
    its commitment, anchor, frozen columns, battery results, per-column means
    across in-season scores (below the 0.15 floor is flagged) and slice
    counts. The secret and season seed appear only once a season is revealed.
  - `list_dueling_slices` lists slice preparations (one per season and run
    seed) with status, attempts, latency and digests, never the bytes.
  - `get_dueling_slice_archive` shows old slice bytes moving from Postgres to
    private object storage (settings, bytes in the database and archived,
    failures, growth) and the database host's disk with the estimated days
    until full. `verifyPreparationId` checks one archived object's digest.
  - `list_generator_source_releases` lists one row per paid or pinned miner
    generator (neither: no row, the source stays private) with
    `release_reason` (`pinned`, `paid`, `pinned_and_paid`), `first_paid_at`,
    both clocks (`pinned_release_at`, `paid_release_at`), the notice clock
    (`notice_release_at` = `created_at` + embargo), `release_at` (the earlier
    of pinned and paid, never before the notice clock: no source goes public
    less than the embargo after its countdown first appeared) and its
    `release_basis` (`pinned`, `paid` or `notice`), and status (`held` = paid
    but rejected or copy-held, so no paid clock runs; `withheld` = unreleased
    while the policy is `disclosure = never`, when no clock leads to a
    release). Miners read the same clocks, or `withheld`, at public
    `GET /public/dueling/generator-sources`. `payment_replay` shows the
    `first_paid_at` replay watermark: each season tick replays only the ledger
    epoch pins after `processed_through`; `full_replays` counts whole-history
    replays (`initial` once, then `history_changed` when a late pin or round,
    a backdated qualification or a cleared copy hold changes data before it).
  - `list_generator_promotion_candidates` returns discriminating round cases.
  - `get_generator_board` returns the ledger validators fold.
- **Writes (`backroom:write`, actor recorded):**
  - `set_generator_competition_settings` stores a whole-object revision with
    `expectedRevision` and the confirmation `APPLY GENERATOR COMPETITION {MODE}`.
    `upload_fee_required=true` charges every generator upload the generator
    competition's fee (`get_submission_cooldown`
    `effective_competition_fees`), which inherits the default `feeAmountRao`
    until `set_submission_cooldown` `competitionFees` gives generator its own
    price; one payment funds one upload across both lanes. It ships `false`.
    To close uploads, set `uploads_paused=true` and leave `mode` alone: new
    uploads are refused with no fee, and seasons, slices, qualification,
    rounds and pay keep running. `mode=off` also stops dueling seasons, and
    every bench v16+ agent run needs a dueling slice, so it stops agent
    scoring. Platform refuses `mode=off` or `dueling_enabled=false` while such
    a bench is active or rolling out unless `overrideDuelingStop` is set.
  - `register_default_generator` (`REGISTER DEFAULT GENERATOR`) registers the
    public generator that fills empty counted columns.
  - `tick_generator_rounds` runs one idempotent round-driver tick now.
  - `void_generator_round` (`VOID GENERATOR ROUND {n}`) voids a round.
    `close_generator_round` (`CLOSE GENERATOR ROUND {n}`) scores a running
    round with the results it already has.
  - `republish_generator_round_commitment`
    (`REPUBLISH GENERATOR ROUND COMMITMENT`) re-elects validators to
    publish the on-chain commitment of a round that has not opened.
  - `release_generator_round_lease` (`RELEASE GENERATOR ROUND LEASE`) frees a
    quiet validator's round lease.
  - Frontier cases. A round case no two independent panel owners solved is
    `unsolved`, but every agent failing a case does not prove it broken.
    With `frontier_weight > 0` and `frontier_oracle` set to `builtin`, a scored
    round's unsolved miner-column cases go to the oracle built into the scorer,
    seeded with the column's whole memory exactly as the panel was, on a
    validator whose scorer has the version Platform counts
    (`generator_frontier_oracle_builtin`). With none online the round waits. No
    uploaded agent can be the oracle. Cases it passes are attested, and each
    column's secret-seed audit sample waits for a ruling.
    `list_generator_frontier_audits` is the queue and
    `get_generator_round_frontier` the round's lane (candidates, oracle
    results, attestations, audits, applied credit, pre-frontier scores).
    `oracle_name` says which oracle answered; an open lane whose oracle is not
    `oracle_current` is held until it is re-run.
    `get_generator_frontier_audit` (`backroom:artifact:read`, private case
    content) shows each sampled case's question, gold, declared competitors,
    cited evidence, panel and oracle scores, and the user's visible memory
    with a `q` search for a contradicting fact. `rule_generator_frontier_audit`
    (`RULE FRONTIER AUDIT {round} {column} VALID|INVALID`) keeps the
    column's attestations or, naming the invalid sampled cases, voids all of
    its frontier credit for the round; the round settles once every audit is
    ruled, after `frontier_audit_grace_hours`, and is held when the oracle times out or solves none of a
    column's 8 or more cases.
    `settle_generator_round_frontier` (`SETTLE GENERATOR FRONTIER {round}`)
    settles it now. `rerun_generator_round_frontier`
    (`RERUN GENERATOR FRONTIER {round}`) re-runs a held or zero-credit settled
    round's oracle through the full oracle -> audit -> settle lifecycle, or
    with `replaceSettled: true` (`REPLACE SETTLED GENERATOR FRONTIER {round}`)
    reverts a settled nonzero-credit round to its pre-frontier `base_columns`
    snapshot and re-runs it. `preview_generator_frontier_affected_datasets`
    (`backroom:read`) produces a dry-run report of active qualified non-top-N
    datasets whose latest scored round had unsolved cases in a broken-oracle
    window (held, zero-credit settled, or settled by a retired oracle; pair `includeNoFrontierLane: true`
    with an explicit `minRoundIndex`/`maxRoundIndex` window);
    `reselect_generator_frontier_affected_datasets` (`dryRun: true` by default;
    `RESELECT FRONTIER AFFECTED DATASETS` when `dryRun: false`) records an
    audited priority re-selection request for a bounded batch (`maxDatasets`
    1..20, default 5) so they run first in the exploration slot without
    clearing `round_score`, overtaking genuinely new waiting miners, or
    altering live ledger verdicts or top-N counted columns. Until a round
    settles it pays its unattested score.
  - `rotate_dueling_season` (`ROTATE DUELING SEASON`, audited reason) closes
    the open dueling season at the next round boundary, or on the next
    round-driver tick with `immediate: true`; the next season opens at the
    following boundary on a fresh battery. Columns are never swapped in place.
  - `set_dueling_slice_archive` (`APPLY DUELING SLICE ARCHIVE SETTINGS`)
    appends one archive settings revision: `off` (default), `dry_run`, `copy`
    or `archive`. `restore_dueling_slice` (`RESTORE DUELING SLICE {id}`) puts
    one archived slice's verified bytes back in Postgres. Runbook:
    `apps/platform/docs/dueling-slice-archive.md`.
  - `retry_dueling_slice_preparation` (`RETRY DUELING SLICE {id}`, audited
    reason, `expectedStatus: failed` plus the exact `expectedError`) re-queues
    one failed slice preparation of an open season (attempts kept, error
    cleared). A scorer-refused request (`infra: unsupported_request`, such as
    a digest mismatch on the pinned source) needs a rotation instead unless
    `force: true`. `list_dueling_slices` shows `retryable`, `retry_refusal`
    and the last retry.
  - `set_generator_competition_settings` also carries `dueling_enabled`
    (ships `false`) and `rounds_per_season` (default 1); Platform refuses to
    enable dueling with `rounds_per_season x epochs_per_round < 2`.
  - `rotate_generator_probe_seed` needs the confirmation
    `ROTATE GENERATOR PROBE SEED`. Every active generator re-qualifies.
  - `rescore_generator_submission` re-qualifies an active generator now.
  - `hold_generator_submission` needs the confirmation
    `HOLD GENERATOR FOR REVIEW`. The generator takes no round or new dueling
    place and earns no generator pay until `clear_generator_hold`
    (`CLEAR GENERATOR COPY HOLD`) ends it, and keeps its place in line. The
    miner sees a fixed neutral notice; the reason stays in the operator audit.
  - `reject_generator_submission` needs the confirmation
    `REJECT GENERATOR SUBMISSION` and `expectedStatus`. It abandons an
    in-flight qualification run and drops the generator from the ledger at
    once.
  - `reinstate_generator_submission` needs the confirmation
    `REINSTATE GENERATOR SUBMISSION`, `expectedStatus: rejected`, and the
    exact `expectedStatusReason` from `get_generator_submission`. It returns
    a rejection that was not the generator's fault (for example a stale
    scorer) to `active` for a fresh qualification run. It refuses while the
    hotkey has another active or a newer submission, and it refuses an
    operator ruling unless `overrideOperatorRuling` is true.
    `get_generator_submission` lists the same guards as `reinstate_blockers`.

Activating the lane in shadow takes four steps:

1. Set `mode=shadow`.
2. Register the default generator, and wait for it to qualify.
3. Check `preview_generator_round`.
4. Set `validator_rounds_enabled=true`.

There is no enforcing mode: ledger entries stay `weight_eligible=false`.

The model_context (CPM) competition (contract
`docs/research/cpm/competition-v1.md`, section 8) has its own operator
surface. Miners submit small open-weight models pinned at a Hugging Face
revision; Platform screens them, opens seasons whose three seeds come from the
season-open block hash, and leases runs to the CPM scorer. Weights and season
seeds are public by contract, so every read is `backroom:read`.

- **Reads (`backroom:read`):**
  - `get_model_context_settings` returns the policy (`mode`, base allowlist,
    LoRA rank and size caps, cooldown, season length, `floor_margin`, the
    scorer task, `rank_shares`, `bench_version`, lease TTL and attempts).
  - `list_model_context_submissions` pages every hotkey's submissions with
    `counts_by_status`; `get_model_context_submission` adds the committed
    manifest, the screening detail, every run and the operator audit (each
    rescore and rejection with actor and reason).
  - `get_model_context_run` reads one submission or reference run (score,
    components, per-seed results with exact uint64 seeds, fault) with its
    season and base floor. The run lease id is never served.
  - `get_model_context_board` returns the public board and the open season it
    ranks (open block and hash, seeds, floors, close time).
  - `get_model_context_scorer` returns scorer heartbeats, the run and
    screening backlog, and this process's season loop with its last error.
- **Writes (`backroom:write`, audited under the operator's email):**
  - `set_model_context_settings` stores a whole-object revision with
    `expectedRevision` and `APPLY MODEL CONTEXT COMPETITION <MODE>`.
    `upload_fee_required` must stay `false` in v1.
  - `rescore_model_context_submission` (`RESCORE MODEL CONTEXT SUBMISSION`,
    `expectedStatus` queued or scored) queues one more run in the open
    season; the standing score stays until it lands.
  - `reject_model_context_submission` (`REJECT MODEL CONTEXT SUBMISSION`,
    `expectedStatus`) removes a submission from the board and ledger and
    abandons its open runs.
  - `rotate_model_context_season` (`ROTATE MODEL CONTEXT SEASON`) opens the
    next season on the finalized head now.

Platform appends every rescore, rejection and forced rotation to
`model_context_operator_actions`. The track is known but not payable: no mode
moves emission until a validator release pays model_context.

### Which Backroom is this connection?

There are two Backroom MCP servers, and an agent connected to the wrong one
sees no SN118 tools at all:

| Server | URL | What `get_backroom_access` shows |
|---|---|---|
| SN118 (this one) | `https://backroom.dittobench.ai/mcp` | `scopes` from `backroom:read`, `backroom:artifact:read` and `backroom:write`, plus `grant` and `grantedScopes` |
| Private Ditto product Backroom | `backroom.heyditto.ai`, which the Ditto Assistant router also proxies as `ditto-backroom` | `backroom:email:*`, `backroom:credits:write` and `backroom:rewards:write` scopes, and `toolGroups` such as `apps`, `campaigns`, `credits`, `email` and `flags` |

If `get_backroom_access` returns `toolGroups` or email and credit scopes, the
client is connected to the private product Backroom. That server has no
generator, screening, review or artifact tools, and no grant there can add
them. Add `https://backroom.dittobench.ai/mcp` as its own MCP server, for
example `claude mcp add --transport http ditto-sn118-backroom
https://backroom.dittobench.ai/mcp`. Then sign in with Google and choose the
artifact level on consent.

`https://backroom.dittobench.ai/mcp` is an OAuth-protected Streamable HTTP MCP
server exposing the same operations as the console: screening quarantines and
disputes, validator queue/slot/inference policy, the scoring lease TTL,
benchmark rollouts, scoring policy, scores and leaderboards, and the emission
burn.

`get_source_release_policy` reads the public source policy and completed-payout
gate diagnostics. `release_gate.archive_provider`, when present, reports the
running Platform's configured archive host, authentication mode (`none`,
`query`, or `path`), and credential presence. It never returns the
provider URL or key. This is configuration evidence, not a provider health or
authentication result; older responses without the field mean unknown.
`release_gate.collector_stalled` is true once the collector cursor has not
committed a block for `collector_stall_after_seconds` (one hour), whether or
not `collector_blocked_reason` says why; `collector_cursor_advanced_at` is when
it last did. A blocked sweep never moves that time, so a stall reads the same
on every call rather than flickering with the reason. It is an age signal and
reads no chain state, so a paused chain reads as a stall too. Null means
unknown, not current. Use the durable collector cursor and exact-agent payout receipts to
verify source release recovery. Requires `backroom:read` and changes nothing.

`get_scoring_lease_settings` / `set_scoring_lease_settings` (#1156) read and
revise the deadline stamped on new canonical and score-retest replacement
tickets (default 180 minutes, bounded 60-240 so it stays inside the validator
245-minute restart drain). A revision needs `expectedRevision`, a reason, and
`APPLY SCORING TICKET TTL <n> MINUTES`; live tickets keep their minted deadline.

It was ported from the private `ditto-assistant/backroom` repository, which
keeps only `backroom.heyditto.ai` and the Ditto app surface. Feature flags and
app reviews are deliberately **not** served here: they reach the private product
API this deployment holds no credentials for. `src/lib/subnet-surface.test.ts`
enforces both halves of that boundary — the MCP must be wired, those tools must
not be.

## Authorization

`get_treasury_ledger_readiness` includes bounded `chain_reads` diagnostics for
completed epoch-schedule and requester-activation reads in this Platform
process. Counts reset on process restart and include background schedule reads;
they are not an endpoint availability metric. The last failure retains its
request ID, elapsed time, fixed stage, step and category after a later success.
Provider messages and URLs are omitted. These observations grant no weight or
spending authority and do not replace fresh chain permission checks.

The MCP endpoint is a full OAuth 2.1 resource. `@cloudflare/workers-oauth-provider`
owns `/authorize`, `/token`, and `/register`; discovery lives at
`/.well-known/oauth-authorization-server/mcp` and `/.well-known/mcp/server.json`.
A client registers dynamically, then the operator approves the connection on
`/oauth/consent` while signed in to Backroom with Google.

Three scopes, in ascending sensitivity:

| Scope | Grants |
|---|---|
| `backroom:read` | Every read. Required for any connection. |
| `backroom:artifact:read` | Miner-submitted source and sensitive diagnostics: tarball URLs, whole-archive downloads (agent tarballs and generator source), file listings, source search, copy/lineage/baseline diffs, and sanitized private screening failure details. |
| `backroom:write` | Mutations, including `set_emission_allocation` and `set_burn_settings`, which move TAO, `queue_treasury_manual_transfer`, which moves SN118 alpha, and `execute_airdrop`, which records a run or verifies external alpha receipts. |

Two independent gates apply to every privileged call. The grant must carry the
scope, **and** the operator's account must still resolve to `write` through
`BACKROOM_ADMIN_EMAILS`. The level is re-derived from that binding at consent
time rather than read from the session cookie, so removing an address stops the
next authorization from minting a privileged grant even while a 7-day session
is still live. `mcp-scope.server.ts` additionally challenges the request with a
`WWW-Authenticate` scope hint before the tool runs, so an under-scoped client
gets a 403 naming the scope it needs rather than a tool-level refusal.

A grant is the intersection of the scopes the client requested, the level the
operator selected on consent, and the account's live level. Consent can narrow
a request but never widen it: a `scope=backroom:read` request yields a
read-only grant whatever is selected, and a client that needs more must
reconnect and request the broader scope (the step-up challenge above names it).
A client that ignores the step-up challenge gets a tool-level refusal instead.
That refusal says "Reauthorize with backroom:artifact:read" when the token
lacks the scope. When the token holds the scope but the account is not a
write-level administrator, the refusal says that reauthorizing will not help.
The unauthenticated `/mcp` 401 challenge advertises all three ordinary scopes, because
MCP clients request exactly the challenged scope: a first connection asks for
everything, and the operator narrows it on consent. The consent screen always
shows all four levels and disables any this request or account cannot receive,
with the reason.
Approving a client replaces every earlier grant that client id held, and a
token request can only downscope within its grant. `get_backroom_access`
reports the connection's exact `grant` id and client id, the token's
`grantedScopes`, and the effective `scopes` after the live-level cap. Operators
list and revoke their own grants (with every access and refresh token issued
under them) on the Agent access page, backed by `GET /oauth/grants` and
same-origin `POST /oauth/grants/revoke`.

Access tokens never outlive the operator session. `mcpTokenExchange` clamps the
token TTL to the session's exact remaining seconds (capped at 24 hours) and
answers `invalid_grant` when less than 60 seconds remain, because Workers KV
cannot express an expiry under a minute and rounding it up would outlive the
session. The MCP handler re-checks `session.expiresAt` on every request, exactly
as it re-derives the live email level, so an expired session ends read, artifact,
and write access at once. `get_backroom_access` reports that access-token
`expires_at`. Signed artifact download URLs stay on their own short lifetime
and are not extended with the session. There is no refresh path for the
identity itself — when the session ends, the operator authorizes again.

### Dedicated treasury receipt observer

An observer must explicitly request **only** `backroom:treasury:observe`. This
scope is excluded from both OAuth discovery metadata and the ordinary 401
scope bundle: general MCP clients may request every advertised scope, while
mixing observer access with read, source or write is refused. All root and
`/mcp` authorization-server and protected-resource metadata advertise only
the three ordinary scopes. The staff member
must explicitly select receipt observation and remain write-level at consent,
code exchange, refresh and each MCP request. The original seven-day staff
session and token TTL limits still apply; blocking, removing write entitlement
or revoking the grant prevents further observation. No grant is issued by
deploying this code.

The dedicated server exposes exactly two tools, without the general read floor:

- `get_treasury_settings` **requires** an exact positive `revision`. It returns
  a singleton `history` containing the immutable revision, checksum and raw
  settings JSON (at most 64 KiB), including future fields needed to verify the
  checksum. It omits actor, reason and unrelated history. Corrupt or oversized
  history is refused, never replaced by default settings. The ordinary read
  tool keeps its existing current/history response when revision is omitted.
- `record_treasury_receipt` verifies one finalized selection, requires the exact
  receipt confirmation, and attributes it to the authorizing staff email.
  Platform's chain, policy, replay and append-only checks are unchanged. Vendor
  payment is not proof of provider credits or authority to spend.

Only stateless POST initialize/initialized/ping/tools-list and calls to those
two tools are permitted. Direct requests for other tools, resource reads,
downloads, JSON-RPC batches and bodies over 64 KiB fail before Platform access.
The observer performs fresh tool discovery and refuses a broader catalog; its
local allowlist alone is not credential custody protection. An operator must
separately approve and obtain the dedicated grant through ordinary browser
consent. No desktop credential copying, mint/refresh helper, secret provisioning
or observer activation is included.

### Manual Gamma collector transfers

`preview_treasury_manual_transfer` and `queue_treasury_manual_transfer` are the
MCP form of the **Transfer once** panel under Emissions & treasury and call the
same Platform routes with the signed-in operator as the audit actor. Both need
`backroom:write`, because the panel's server functions need a write-level
session.

Preview takes `bucket_id`, exactly one of integer `amount_rao` or decimal
`amount_alpha`, `retained_alpha_rao`, an 8-240 character `reason` and an
optional `request_id` (generated when omitted). It returns Platform's envelope,
`confirmation_digest`, `spending_authority: "not_queued"` and `confirmation`,
the exact `TRANSFER <amount> ALPHA TO <BUCKET> <destination>` phrase the panel
asks the operator to type. Nothing is queued, signed or moved.

Queue is destructive: it queues a real on-chain transfer of SN118 alpha from the
Gamma collector to that bucket's holding coldkey. Pass the preview's envelope
and digest unchanged with that exact `confirmation`; any other text is refused
before Platform is called, and Backroom supplies Platform's own wire
confirmation. Custody re-verifies balances, reserve, destination and the
previous claim before signing. One unresolved claim blocks another, and an
unresolved request is never resent automatically.

### Airdrop runs (SN-490)

`preview_airdrop`, `execute_airdrop`, `get_airdrop_run` and `list_airdrop_runs`
drive Platform's airdrop run ledger (`/api/v1/admin/airdrops`). Preview and
execute need `backroom:write`; the reads need `backroom:read`. The signed-in
operator is the audit actor on every call.

A run pays one `asset` to 1-1000 recipients `{kind, address, amount}`.
Amounts are integers in the asset's base unit:

| Asset | Recipient kind | Unit | Payee |
|---|---|---|---|
| `alpha` | `wallet` (SS58 coldkey) | rao | the coldkey |
| `ditto_credits` | `account` (SN118 miner hotkey) | credit | the Ditto account bound by that hotkey's active Sign in with Ditto link |

Preview writes nothing. It refuses bad rows: the wrong kind for the asset, an
invalid SS58 address, a duplicate recipient, an unlinked hotkey, or two hotkeys
that resolve to one Ditto account. It also applies the per-run cap (200
recipients, plus a per-asset total pinned in Platform code) and reports the
funding balance check. Each row carries `prior_amount`, what that payee
already received or is being paid for this asset and mode under other keys,
and `warnings` names any such rows, so a retry under a new key is visible.
Preview returns `blockers`, `ready`,
`confirmation_digest` and the exact `confirmation` phrase, for example
`AIRDROP 1.5 ALPHA TO 2 RECIPIENTS AS REHEARSAL`.

`execute_airdrop` is a dry run unless `dry_run: false` is passed with the
preview's digest and phrase. Platform re-derives the preview and refuses any
difference. It then records the run and every recipient as `pending` before
settling anything, and claims each row (`dispatching`) before its executor
runs. The `idempotency_key` names the run forever:

- The same key with the same inputs resumes the run and only settles rows
  still `pending`.
- A row that has left `pending` is never sent again. A crash mid-send leaves
  it `dispatching`, and an executor error leaves it `uncertain`; both wait for
  reconciliation. A row still `dispatching` after ten minutes is counted in
  `stale_dispatching` and puts the run in `needs_attention`. Reconciling a row
  needs evidence from the asset's settlement system, so manual alpha uses the confirmed retry below.
- The same key with different inputs is refused.

After a timeout, retry with the same key, never a new one.

#### Manual alpha settlement

Default deployments offer rehearsals only. Credits remain simulated. Live
alpha never signs or broadcasts from Platform. Use dedicated approved custody
and keep private keys outside the service. This feature cannot redirect the
Gamma collector or grant a signer permission to spend.

1. After funding approval, configure DITTO_ALPHA_AIRDROP_POLICY as a JSON
   object with source (public Finney coldkey), reserve_rao and cap_rao.
   The hard ceiling is 20,000 alpha per live batch and 8,000 per row.
   The existing 10-alpha rehearsal limit stays in place.
2. Preview in live mode. Independently review the source, reserve, recipients,
   prior payments, amounts and digest. A separate deployment approver pins
   approved_digest to this exact preview. Re-preview after the rollout.
3. Confirm once. Inspect get_airdrop_run. An uncertain intent is unpaid
   until proven. Never infer that a missing receipt means a transfer failed.
   Before external signing, reconcile outstanding intents and check the
   approved balance, reserve and signing policy again. Use a dedicated
   source with no concurrent spending. Sign only once per recipient key.
4. Retry the identical confirmed execute_airdrop request with receipts,
   a map from recipient coldkey to a finalized "block:index" string.
   Submit small subsets as transfers finalize. A proof must be a successful,
   direct SN118 transfer_stake after the row was claimed. Proxy and batch
   calls are unsupported. Retries with receipts only reconcile existing rows.
   Resolve discrepancies against chain history before proceeding.
5. Verify settled totals and individual receipts. Remove the policy after
   reconciliation. Changing terms, prior amounts or the key requires a new
   approval. Never rotate to another batch while payments remain unresolved.

### SN117 gamma route (EveryFrame video reserve)

`get_gamma_route` (`backroom:read`) and `set_gamma_route_settings`
(`backroom:write`) drive Platform's gamma-route controller
(`/api/v1/admin/gamma-route`). It sizes the share of SN118 emission routed into
SN117 gamma, which pays EveryFrame for Ditto's video, so the reserve stays
between two USD watermarks without overpaying. Design and runbook:
`docs/design/sn117-gamma-route.md`.

The read returns the effective policy, `apply_path` (always `none`), the loop
state and the newest decisions (`decisionLimit`, default 5). Each decision
records the finalized block, the on-chain share (`current_bps`), `target_bps`,
`reasons`, the reserve (SN117 deposits plus EveryFrame `remaining_usd`), the
spend rate and the forecast. A `would_set` decision carries
`signing_request`: the exact unsigned
`AdminUtils.sudo_set_subnet_emission_weights_v2` call, its sha256 `digest` and
the preconditions a signer re-checks.

The write appends one policy revision. `settings` may be partial, and omitted
fields keep their effective values. `mode` is `off` (reads nothing) or
`dry_run` (records decisions). No mode signs or submits. `emergency_stop`
makes the next decision a request to 0%, which a human still signs. It needs
`expectedRevision`, a reason, and the confirmation
`APPLY GAMMA ROUTE SETTINGS`.

## Bindings

Beyond the console's own secrets (`docs/oauth.md`), the MCP needs:

- `OAUTH_KV` — registered clients, grants, and issued tokens. Terraform owns the
  namespace (`infra/terraform/stacks/cloudflare-dittobench`) and exports
  `backroom_oauth_kv_namespace_id`. That value belongs in the `prod` environment
  as the `BACKROOM_OAUTH_KV_ID` variable, **not** in `wrangler.jsonc`: this
  repository is public and the namespace holds live operator grants and tokens.
  `scripts/inject-oauth-kv.mjs` binds it immediately before `wrangler deploy`,
  and the committed placeholder is not a valid id, so a deploy that skips that
  step fails at Cloudflare rather than shipping a Worker that cannot persist a
  grant. `subnet-surface.test.ts` fails if a real id is ever committed.
  Deleting the namespace revokes every operator's MCP connection.
- The hourly cron trigger, which purges expired grants and tokens.

## Adding a tool

Tools wrap `admin.service.ts`, the same layer the console's server functions
call, so a new capability is one `registerTool` entry:

1. Add or reuse the service function and its zod schema in `admin.schemas.ts`.
2. Register the tool in `mcp.server.ts`. Writes go through `write(() => …)` and
   pass `props.session.email` so the platform records the real operator as the
   audit actor; artifact reads go through `artifact(() => …)`.
3. Add the name to `WRITE_TOOL_NAMES` (or `TOOL_SCOPE_REQUIREMENTS` for artifact
   scope) in `mcp-contract.server.ts` so the pre-flight scope challenge covers it.
   This lightweight contract keeps OAuth and rejected requests independent of
   the SDK and registry; authorized MCP calls load those modules on demand.
4. Add it to the expected catalog list in `mcp.server.test.ts`. That list is
   exhaustive on purpose: a tool that is not named there fails the suite.

Keep input schemas portable. A client that cannot parse one tool's JSON
Schema drops that tool from its imported catalog without an error, even after
a fresh connect, while the server's `tools/list` and `get_backroom_tool_help`
still show it. Do not use `z.tuple`: it serializes to draft-07 array-form
`items`, which is what kept `activate_v13_scorer_cohort` and
`rotate_v13_scorer_cohort` out of refreshed Codex catalogs (#2490, #2559). Use
a bounded array such as `z.array(z.string()).min(3).max(16)` instead. The catalog
test fails on any array-form `items`, `prefixItems`, or `additionalItems`.
The catalog itself does not depend on scope: a read-only connection lists the
write tools too, and the scope check refuses the call.

Keep the catalog description in `MCP_CATALOG_DESCRIPTIONS` short — the whole
catalog is loaded into model context before any call, and the test bounds both
the total and the per-description length. Long-form operational notes belong in
the `description` field, which `get_backroom_tool_help` serves on demand.

## Paging

A paged tool answers with `count` (the upstream total), `returned` (rows in this
response), `limit`, `offset`, and `has_more`. `has_more` is the only field that
reports MCP paging. An upstream `truncated` flag is a different fact: the
platform stopped short of a complete answer — paths it dropped before paging, or
a scan that hit its own match cap — so no later offset recovers what it covers,
and any total it accompanies is a lower bound. The two are not interchangeable,
and neither one substitutes for the other.

Where the window is resolved differs by tool. `search_screening_source` and
`search_generator_source` page on the platform, which holds the whole ordered
match list, so the Worker must not re-slice a window it never had. A collection
the platform returns whole is paged here by `paginateLocalCollection`, which is
what emits `returned` and `has_more`.

Default page sizes are bounded so one call cannot flood model context, but a
manifest an operator reads to decide *what exists* — today
`list_screening_source_files` and `list_generator_source_files` — defaults to
the platform's whole listing rather than a page, because a row silently missing
from page one is evidence the reviewer never learns to ask for.
`mcp.server.test.ts` pins each tool's bound.

## Subnet watcher support

An automated watcher (a Ditto workflow or Ditto Code job) watches SN118,
replies to miners, files GitHub issues, dispatches coding jobs, and asks
miners to review pull requests. Backroom never performs those external
actions. It gives the watcher read and prepare tools, and an audit log:

- `get_miner_status_brief` reads only public projections: the public miner
  profile and agent summaries. Everything it returns is safe to quote to that
  miner.
- `prepare_miner_reply`, `prepare_github_issue` and
  `prepare_pr_review_request` scan text bound for Discord or a public
  repository (`src/lib/public-text-guard.ts`). They build the body and the
  `gh` argv and return `ready`. They send, file and post nothing.
  `merge_policy` on a review request is fixed: the requester never merges,
  approves or enables auto-merge.
- `record_watcher_event` / `list_watcher_events` read and append Platform's
  append-only `watcher_events` log (`/api/v1/admin/watcher-events`). The
  append needs only `backroom:read`, which makes it the single entry in
  `TELEMETRY_APPEND_TOOL_NAMES`. It records self-reported telemetry with the
  operator as actor and changes no subnet state. `eventId` makes it
  idempotent (same content and actor). Before calling Platform, Backroom runs
  `scanPublicText(..., 'public_repo')` over `summary`, `details`, and
  `externalUrl` and refuses on blockers (credentials, bearer tokens, presigned
  URLs). Platform enforces a per-actor 24-hour event cap, and the table trigger
  permits only one-time redaction (`redacted_at`, nulling `summary`/`details`)
  and deletion of rows older than 90 days.
- `get_backroom_access` reports `session_expires_at`. An unattended client
  stops working at that time, because tokens never outlive the operator
  session.

How a Ditto Code job reaches this server (the job owner's personal
`sn118_backroom` connection through the Router, at read level), the 7-day
re-authorization, and the full gap list are in
[`docs/backroom-gaps.md`](../../../docs/backroom-gaps.md).

## Independent V13 replay process identity

`get_screener_replay_process_readiness` reads the exact node-2 public-key
fingerprint, signed worker-1 heartbeat, minimum runner release, and missing
admission checks from Platform. A healthy ordinary screener heartbeat is not a
signed replay-process heartbeat. This read does not prove physical host
isolation or activate replay.

`register_screener_replay_process_key` accepts only a host-generated Ed25519
**public** key for `subnet-screener-2-worker-1`. Platform requires the enrolled
node's expected hotkey, replay capacity zero, an audit reason, and the exact
confirmation containing the SHA-256 of the 32-byte public key. Never send the
private key to Backroom. `revoke_screener_replay_process_key` binds the active
key fingerprint and expected hotkey; it remains available during a live canary
so a compromised or stale process can be stopped. Both writes require
`backroom:write` and forward the signed-in operator email as `X-Admin-Actor`.
No key registration, capacity change, or live host enrollment is performed by
these tools merely becoming available.

## Report-only L2 canary preflight

`get_l2_report_canary_preflight` runs the same exact-source guard predicate that
`schedule_l2_report_canary` enforces (and that claim and completion recheck),
without a lock, queue write, or storage read. Pass the values you intend to
schedule with (`artifactSha256`, `expectedAgentStatus`, `expectedScoreCount`,
and for a legacy null-SHA attempt `historicalRulingKind` / `historicalRulingId`).
Each guard returns `passed`, `current`, `expected`, and the exact 409
`conflict_detail` the scheduler answers when it is the first failure; an omitted
expected value returns `passed=null` rather than a guess.

The preflight is advisory and non-authorizing (`authority: "none"`): it grants
nothing, and scheduling reruns the same predicate under row locks. The first
guard that is not known to pass is where scheduling would refuse, with that
guard's detail. With a historical ruling, scheduling checks the ruling first:
`ath_clear_action` (`ATH clear action missing`), `historical_ruling`
(`historical ruling changed`), then `source_object_verified`
(`current source object differs from ruling`, or 503 when storage is
unavailable). Only then does it check the exact-source guards and the arrival
benchmark. An unavailable arrival benchmark version returns
`arrival_bench_version: null` and a failed guard, which scheduling also refuses.

The score guard compares the raw `Score` row count for the agent, not a filtered
or accepted-score view. A legacy attempt with a null pinned artifact SHA always
fails `attempt_artifact_sha256` without a historical ruling, and a ruling cannot
schedule an attempt that has a pinned SHA. `source_object_verified` stays
`null` because only scheduling re-hashes the stored object. The response also
shows any active queued or leased canary for the attempt and whether the
report-only scored-runtime packet a claim needs is currently available; a
queued canary waits without a packet. The response carries no source text,
signed URL, credential, or private challenge material.

## Finding a submission

`search_submissions` resolves what an operator knows (an agent name or name
prefix, a miner hotkey or payment coldkey, an artifact SHA-256, statuses, reason
codes, a submitted window) to exact rows in one call. Platform applies the
AND-combined filters server-side on `GET /admin/screening-submissions`, and
`count` is the filtered total. The tool defaults to `generation=all`, because
the row being looked for often predates the active benchmark, and to
`detail=identity`, which returns only `agent_id`, name, version, status,
`submitted_at`, and `artifact_sha256`. Paging `list_screening_submissions` and
filtering client-side is the pattern it replaces: finding one name that way
once took eight 200-row pages and about 1.4 MB of JSON.

## The review queue

`get_screening_review_queue` is the ATH operator queue: unresolved
`ath_reviews` rows, oldest hold first. It is **not**
`list_screening_quarantines`, which is the separate pre-score hold queue.
Pointing this tool at the quarantine list made the ATH queue look empty.

`list_screening_quarantines status=active` lists real operator holds:
anti-cheat `quarantine` outcomes, the platform's `repeatedly-inconclusive`
park, and reviewer-inconclusive screenings held for operator review (public
reason "Screening was inconclusive; held for operator review"). Nothing
resolves them automatically; settle each with `resolve_screening_quarantine`
or `preview_screening_quarantine_batch` and
`execute_screening_quarantine_batch` (`release`, `rescreen`, or `reject`).
The evidence-only rows Platform writes next to an outcome that did not hold
are recorded already resolved by `platform:deferred-source-review` and never
appear as active. An inconclusive outcome whose reason code names a provider
or transport fault is not held; it parks in `screening_failed` for
`retry_failed_screening_now` (see `apps/platform/docs/screener-protocol.md`).

Two platform parameters are deliberately not exposed. `status`, because a queue
is unresolved work by definition. `generation`, because it filters on whether
the held agent has a score at a benchmark version — its `active` default hides
an upload-time copy hold and any hold that outlived a rollout, both of which are
still waiting. Both are pinned in `admin.service.ts`.

Read `agent_status` before acting on a row. A `pending` review whose agent is
not in `ath_pending_review` is a hold stranded by some other path, and
`resolve_ath_review` answers 409 for it; `apps/platform/docs/ath-review-queue.md`
lists the paths that produce it.

## Held V13 court clears

Platform does not admit a policy-v13 source-only court `clear` on a PASS
verdict, so the screener transports it as a quarantine carrying the evidence
code `source-review-awaiting-v13-verification`; `list_screening_quarantines`
shows it with `screening_reason_code` `adjudicated-source-review-clear`.
`release_verified_v13_court_clear` is the bounded release for exactly that
hold. Platform re-verifies the retained court evidence before and again under
the row locks: policy v13, the exact attempt and artifact SHA-256, an enforced
adjudicator posture bound to the claim, a `clear` adjudication matching its
signed digest, and the screener's completion-receipt signature over both. It
then moves the submission to `evaluating` like an ordinary release and records
the verified digests on the manual review event. Anything else answers 409 with
the precise reason, and the hold stays for `resolve_screening_quarantine`.
Nothing releases automatically.

## Hotkey-level upload bans

An ATH rejection bans one agent UUID. A withdrawn rejection is reversed
through the rulings court, not here: a `clear` ruling on that banned agent
previews `["open","clear"]`, reopening the rejected review and restoring its
pre-reject status with the reject kept in the history
(`apps/platform/docs/ath-review-queue.md`). The separate `banned_hotkeys` gate is a
rare miner-wide control that refuses every future upload from one hotkey. Use
`list_hotkey_bans` to enumerate the active rows and retain the exact `hotkey`,
stored `reason`, and `banned_at` timestamp.

`unban_hotkey` requires that timestamp as `expectedBannedAt`, a specific
operator reason, and the exact confirmation `UNBAN HOTKEY <hotkey>`. Platform
locks and rechecks the active row, removes only that upload gate, and appends
the signed-in operator identity plus the previous ban evidence to
`hotkey_ban_audit`. Existing agent UUID statuses are never changed. The tool
returns the post-write state so a successful call proves `banned=false` and
surfaces the new audit entry.

## Submission terms and per-competition fees

`get_competition_submission_terms` reads `GET /api/v1/public/submission-terms`:
for every competition with an upload lane (memory agent uploads, generator
uploads) it returns the deliverable (artifact kind, format, contract version,
required files, each upload-time limit with its source), the cooldown and its
scope, and the competition's own fee. `competitions=null` means the Platform
predates the endpoint. The miner CLI prints the same terms before upload.
This is the miner submission contract only; build bounties are separate.

Fees live in the submission settings. `get_submission_cooldown` returns the
default fee (`fee_amount_rao`, what agent uploads pay and what every other
competition inherits), the overrides as written (`competition_fees`), and
every lane's resolved fee (`effective_competition_fees`). To give the
generator competition its own price, read `get_submission_cooldown` and call
`set_submission_cooldown` with the current cooldown and default fee plus the
whole override map:

```json
{
  "expectedRevision": 7,
  "cooldownSeconds": 3600,
  "feeAmountRao": 200000000,
  "competitionFees": { "generator": { "fee_amount_rao": 500000000, "fee_required": null } },
  "reason": "price generator uploads separately from agent uploads",
  "confirmation": "SET SUBMISSION COOLDOWN 3600 SECONDS FEE 200000000 RAO; GENERATOR FEE 500000000 RAO REQUIRED INHERIT"
}
```

A null `fee_amount_rao` inherits `feeAmountRao`; `fee_required` true charges,
false makes uploads free, null leaves it to the generator
`upload_fee_required` switch. `{}` clears every override, and omitting
`competitionFees` carries the current map forward with the original phrase
(the Backroom panel does this). An upload must pay its competition's fee
exactly, and one transfer funds one upload across both lanes.

### Readmission activation (SN-485, read-only)

A readmission is the owner re-entering an existing agent lineage: opting it
into a new benchmark era, or re-running it unchanged after one of its
evaluations completed. `get_submission_cooldown` reports each revision's
`readmission_announced_at` (null by default) and `readmission`, the computed
activation state. It is `active` only when the announcement is set, the active
benchmark is at least `min_bench_version` (19), and `effective_at` (the
announcement plus a seven-day `notice_period_seconds`) has passed.
`inactive_reasons` names every unmet condition: `announcement_unset`,
`bench_version_below_minimum`, `notice_period`. The price is always the upload
default fee (`fee_source: upload_default`). The memory entry of
`get_competition_submission_terms` carries the same state plus the rules
miners read.

Backroom cannot write the announcement. It is an operator write through the
Platform admin API (`POST /api/v1/admin/submission-settings` with
`readmission_announced_at`, which appends `; READMISSION ANNOUNCED
<UTC>Z` to the phrase). Omitting it or sending `null` carries it forward, so
`set_submission_cooldown` never changes it. Clearing it
(`clear_readmission_announcement: true`, `; READMISSION ANNOUNCEMENT CLEARED`)
is the kill switch.

### Readmission records (`list_readmissions`)

`list_readmissions` reads every SN-485 readmission, newest first:

- `paid`: the readmission payment lane. `outcome: admitted` is a paid
  readmission of one stranded agent into the active era (`funding` `fresh`,
  or `credit` with the spent credit's history in `credit_audit`).
  `outcome: credited` is a readmission refused after payment and banked as a
  30-day upload credit (`refusal_reason`, `credit_spent`,
  `credit_expires_at`). Ditto never refunds on chain.
- `uploads`: accepted uploads classified as readmissions of the owner's own
  lineage: `identical_rescore` or `near_duplicate`, with `lineage_agent_id`.
  They paid the ordinary upload fee.
- `totals`, `free_admissions_by_category` (the active era's stranded
  admissions by audited category: free `ditto_fault`, `owner_policy`,
  `unspecified`, against `paid`), `activation` and `cost_basis`.

Platform-caused re-tests (`dueling_season_rotation`: rotation, catch-up, ATH
clear) never pass through `/upload` or a payment, so they are never
readmissions and never appear here. `get_stranded_admissions` shows each
admission's `origin` (`operator_stranded_admission` or `paid_readmission`),
`category` and `payment_ref`; `admit_stranded_submission` takes an optional
`category`. The miner-fee panel and `/admin/miner-fees` report the readmission
lane beside the upload totals, counting each proof once.

`get_miner_fee_summary` returns the same totals plus `address_history`: one row
per collection address (current, earlier, and configured but never paid) with
its upload fees, readmission fees and first and last payment. They are payment
records, not wallet balances. The Miner submission fees page also exports the
upload and readmission ledger as CSV, one row per payment proof, with exact rao,
UTC times and the captured TAO/USD rate (blank when none was captured).
Generator upload fees are in neither.

## Upload credits

`grant_upload_credit` gives the owner of one earlier upload one free upload. Use
it for an upload that paid a fee and never got a fair try. No TAO moves, and the
credit covers the full fee of the new upload even when the old fee was lower.

1. Call `get_upload_credits` with the `agentId`. It shows the fee paid, the
   status, the score count, whether a credit is allowed, and the values the
   grant needs.
2. Call `grant_upload_credit` with that `expectedSha256`, a `reason`, and the
   confirmation `CREDIT <agentId>`.
3. Tell the miner to run `ditto upload` as usual. The CLI finds the credit and
   offers it before any payment, and `ditto credits` lists it. Do not send the
   returned `upload_flags`: they are only for a CLI that is too old to find
   credits and cannot be updated.

An older CLI without those flags is refused with 1107 and told to update, so it
cannot charge an owner who has a credit. A refused upload does not use the credit.
An accepted one does, also when the agent then fails to build.

The credit belongs to the owner coldkey of the original upload and expires after
90 days. Any hotkey that coldkey owns and has registered on SN118 can use it.
Platform reads the owner from the chain when the credit is used and refuses a
hotkey of another owner. An upload can get one credit, ever: the database refuses a second one, and a grant cannot
be undone. Platform keeps an append-only record of the original upload, its
owner and fee, the reason, who granted the credit, and whether Backroom proved
that operator. `get_upload_credits` without an `agentId` lists every credit and
whether it was used. Fee totals and the fee export do not count credits.

## Upload payment proofs

When a miner reports a 3201, 3207 or 3208 after paying, call
`get_upload_payment_proof` with the block hash and extrinsic index the CLI
printed. It reads Platform's payment records only and answers in one `state`:
`funded_agent` (the upload it paid for), `reusable_credit` (left by a
byte-identical upload, by a readmission refused after payment, or by an
operator grant with `amount_rao` 0; spendable by the same hotkey until
`recovery_expires_at`: 24 hours, 30 days for a readmission credit, 90 days for a
grant), `funded_generator`, `funded_readmission` (it paid the
SN-485 readmission in `readmission`), or `unrecorded` (no upload consumed
it). `readmission` carries the readmission lane's record (outcome, funding,
refusal reason, and `credit_audit` when a credit paid). A funded proof is spent: do not grant a second credit for it. The tool
never re-reads the chain, so check an unrecorded proof's block, signer,
destination, amount and `ExtrinsicSuccess` on chain before advising a retry.

## Per-owner submission cooldown overrides

The global cooldown (`get_submission_cooldown`) is one interval per payment
coldkey for every miner. An operator override requires a longer minimum
interval for one owner identity until it expires or is revoked:
`scope` `coldkey` names a payment coldkey and `hotkey` names an uploading
hotkey. Revisions are append-only per identity, so the history is the audit
trail (reason, actor, created_at, expiry).

`get_owner_submission_cooldowns(scope?, ownerKey?, includeInactive?)` lists
the current revision of every overridden identity (active only unless
`includeInactive`). With `scope` and `ownerKey` it adds `lookup`: the
identity's history, the global cooldown, its newest submission (under this
identity or any identity a payment record links to it: the coldkeys that paid
for the hotkey, or the hotkeys the coldkey paid for) and `next_allowed_at`
under the override.
`lookup.current=null` means never overridden.

`set_owner_submission_cooldown` installs or replaces one identity's override.
`expectedRevision` is `lookup.current.revision`, or 0 when `current` is null.
A 24-hour interval for 14 days on one hotkey:

```json
{
  "scope": "hotkey",
  "ownerKey": "<SS58 hotkey>",
  "cooldownSeconds": 86400,
  "expiresInDays": 14,
  "expectedRevision": 0,
  "reason": "repeated copy rejects",
  "confirmation": "SET OWNER SUBMISSION COOLDOWN HOTKEY <SS58 hotkey> 86400 SECONDS FOR 14 DAYS"
}
```

`cooldownSeconds` is 60..2592000 and `expiresInDays` 1..90 from the write.
`revoke_owner_submission_cooldown(scope, ownerKey, expectedRevision, reason,
confirmation)` ends an active override early with the phrase
`REVOKE OWNER SUBMISSION COOLDOWN <SCOPE> <ownerKey>`.

Upload check, slot reservation and legacy uploads enforce the longer of the
global cooldown and every active override naming the uploading hotkey or the
payment coldkey. The interval is measured from the owner's newest submission
under either identity, so a hotkey override still holds an owner who pays from
a fresh coldkey, and a coldkey override holds an owner who rotates hotkeys.
While a hotkey override is active, a live admission another coldkey reserved
for that hotkey counts as a submission, and admissions under one hotkey are
serialized, so two coldkeys reserving in parallel cannot both pass it. An
override never shortens the global cooldown and never holds past its own
expiry. An admission already reserved before the write is honored. The miner
gets the existing cooldown error (1105, HTTP 429 on upload) with the interval
and expiry; the operator's reason is never shown. To cover an owner who pays
from several coldkeys, set the hotkey and each coldkey separately.

## Reading miner source

Three tools, used in this order. Skipping the middle one is the expensive
mistake:

1. `list_screening_source_files` — the manifest: which paths exist and which
   are opaque blobs the text reader cannot show.
2. `search_screening_source` — **where**. One regex or literal scan of the whole
   artifact returning `{path, line, text}`. A miner `baseline.rs` routinely runs
   past 10,000 lines, so without this, locating the `protocol::RunResponse`
   construction that a `deferred_source_review` turns on means bisecting with
   400-line windows: six to eight reads per agent, repeatedly.
3. `read_screening_source_file` — the excerpt, once you have a line number.

Both reads page under the rules above: the search `truncated` is the scan
hitting its own match cap, and the manifest returns whole by default so no path
hides behind an offset. `opaque_skipped` counts the members no search can
reach — a `.onnx` or `.bin` weights file is never searched, and a search that
never opened one cannot clear it.

Generator source has the same three tools, keyed on a generator submission id:
`list_generator_source_files`, `search_generator_source` (a case id, a
question phrase, or where the generator builds its pack) and
`read_generator_source_file`. They follow the same order and paging rules.

### Downloading a whole archive

When the audit has to cover the whole tree (a generator judged end to end, a
copy case, a miner dispute), download the exact stored bytes instead of
stitching 400-line windows together. Both tools need `backroom:artifact:read`
and work for every status and version:

| Tool | Archive | Digest |
|---|---|---|
| `download_generator_source_archive(submissionId)` | the generator `.tar.gz` the miner signed, released or not | `sha256` (= `source_sha256`), plus `tree_sha256` and `tree_sha256_verified` |
| `download_screening_artifact(agentId)` | the stored agent tarball, any status (screening, quarantined, rejected, scored, superseded) | `sha256` (= the agent's recorded digest) |

Each call returns one byte range: `data_base64`, `offset`, `chunk_bytes`,
`chunk_sha256` and `next_offset`. `maxBytes` defaults to 1 MiB and caps at
4 MiB. A generator archive is at most 4 MiB, so one call usually returns the
whole of it. To reassemble, decode each chunk in order from offset 0, follow
`next_offset` until it is null, write the result to `filename`, and check that
`sha256sum` equals `sha256`.

Every chunk is cut from the whole stored archive after it matched its
recorded digest. A mismatch is a 502 and nothing is served, so
`digest_verified` is always true on a response. A generator archive is
re-hashed on every call. An agent tarball is verified on its first read and
then held for up to ten minutes in a bounded in-process cache keyed on that
digest, so paging does not re-download the object for each chunk. For generators it also
re-derives the tree digest. `tree_sha256_verified` is null only when today's
upload inspector no longer accepts the archive; the bytes are still
digest-verified. Every chunk served writes one `artifact_fetch_audit` row under
the operator's actor, with endpoint `admin.download_generator_source_archive`
or `admin.download_screening_artifact` and the byte range in `detail`. Read the
rows back with `get_artifact_fetch_audit`. No route bypasses that audit, and
no one needs production database access to obtain source.

`get_screening_artifact` remains as an alternative for agent tarballs. It
issues a five-minute signed object-store URL (also audited) and suits large
tarballs, up to 64 MiB, when the client has network egress. Each inline
chunk is one tool result, so a large tarball takes many calls.

The public `/api/v1/public/dueling/generator-sources/{id}/archive` route is not
an operator path. It serves only sources that a revealed dueling season
released.

## Unreleased-copy signal (shadow)

`list_unreleased_copy_signals` pages the Platform sentinel's recorded scores,
highest first, with index coverage (`indexed`, `unreadable`,
`oldest_unindexed_at`, `evaluated`, `flagged`) and the sentinel runtime. It
names no source text and needs `backroom:read`.

`get_unreleased_copy_signal(agentId, live?)` returns one agent's evaluation:
the shared distinctive items (normalized literal, prompt, cue-list and long
identifier text, in any language) as `candidate` and `matched` `path:line`
pairs, and each matched agent's identity, status, upload time and release
state. Same-owner history, the public corpus, every agent released before the
upload, and items four or more other owners hold are excluded before scoring.
`live=true` recomputes read-only. The evidence quotes source text from two
submissions, so it needs `backroom:artifact:read`.

`get_unreleased_copy_settings` and `apply_unreleased_copy_settings` read and
write the audited mode (`off` | `shadow` | `enforce`) and threshold
(confirmation `APPLY UNRELEASED COPY {MODE}`). In enforce mode a flag on an
agent uploaded after enforcement began opens a copy-kind ATH hold that the
copy court always escalates to an operator; nothing rejects automatically,
and earlier flags stay on the review list. `get_copy_court_settings` also
returns the posture, coverage and top flags under `unreleased_copy`. Design and calibration live in
`apps/platform/docs/unreleased-copy-signal.md`.

For the generator competition (SN-520 / SN-479), `list_generator_unreleased_copy_signals` (`backroom:read`)
pages recorded generator unreleased-copy signals with coverage and effective mode/threshold without returning
source text, and `get_generator_unreleased_copy_signal(submissionId, live?)` (`backroom:artifact:read`)
returns one submission's recorded or live read-only evaluation with `path:line` evidence on both sides.
In `enforce` mode (configured via `unreleased_copy_mode` on generator competition settings, default `off`),
flagged cross-owner copies of earlier unreleased generators are placed on an operator review hold and never
auto-rejected.

## Ditto Edge shadow lane (SN-481)

Opt-in Mac nodes hold content-addressed public objects and answer Platform's
challenges, measured into a ledger that pays nothing. Four tools read it; all
need `backroom:read` and none writes:

- `get_edge_lane_settings` returns the policy (`mode` is `off` or `shadow`),
  the governing revision and the default, with opt-in history. Opening the lane
  is a Platform settings write that Backroom does not offer.
- `get_edge_lane_overview` returns node and object counts, assignments and the
  recently scored windows.
- `list_edge_lane_nodes` pages Platform's capped read of up to 1000 nodes,
  most recent poll first. `may_be_truncated` is true when that read came back
  full, so more nodes may exist beyond it.
- `get_edge_lane_ledger(windowIndex?, nodeId?)` returns one row per node and
  window. Platform first scores any window that has closed since the last poll,
  the same insert-once scoring a node poll runs; `closed_now` lists them.

Every response pins `weight_eligible` to `false`. A row claiming otherwise is
a tool error, never data.

## Competition improvement metrics

`get_competition_improvement_metrics(benchVersion?, since?)` reads the hourly
Platform job's measurement tables (bench v13 onward): one row per UTC day with
the frontier, epoch-pinned champion and owner-deduplicated top 5; every new
high with its delta, gap and driver (`released_fork`, `same_owner_iteration`
or `original`); each exact-SHA source release with its detected forks (lag,
containment, novel fraction, thin flag, delta and shared-seed delta); the same
facts grouped by release-policy window; and a live noise floor for each
bench's top 10. Closed days are frozen as recorded. It changes nothing and
needs `backroom:read`. Definitions and thresholds come back in the payload;
the design lives in `apps/platform/docs/competition-improvement-metrics.md`.

## Stranded previous-era submissions

`list_stranded_previous_era_submissions(limit?, offset?, ownerBestOnly?)`
lists every `scored` or `live` submission that has accepted scores on the
previous benchmark (the admission rollout's `from_version`), no active-version
score, and no admission path into the active era: it is not a frozen cohort
member, not adopted carryover, not first queued after the rollout opened, and
has no audited contract refresh. This is the designed era boundary. The
active era pins no dataset and issues no ticket for these rows, so they are
missing from the active leaderboard. For one agent,
`get_benchmark_contract_refresh` reports `benchmark dataset is missing` and
`agent_scoring_readiness` reports `historical submission is not admitted`.

Each row carries the previous-era score count and median, `previous_finalized`,
`has_active_dataset`, `queue_withdrawn`, `cohort_sibling_agent_id`, and
`owner_best_stranded`, the owner's highest-median stranded row. The `reason`
field is `owner_in_cohort` when a frozen sibling already represents the owner
on the active board, and `owner_outside_cohort` otherwise. `ownerBestOnly`
keeps one row per owner. The payload also names the admission rollout and
whether `prev_gen_carryover` is enabled. The tool changes nothing and needs
`backroom:read`.

### Waiting uploads at a bench switch (`get_bench_switch_carryover`)

When a rollout activates, Platform settles every upload that was still waiting
for scores on the closed bench. It does this once, after the last lease on that
bench is done, and without an operator action or a setting:

- `carried`: the upload never got a fair try, so it moves to the new bench for
  free and gets a new quorum of three runs. At most 25 per switch, the most
  scores first, then the oldest. Fees and existing scores do not change.
- `closed`: its own run failed (`agent_failure`), or its owner sent a newer
  upload (`replaced_by_newer_upload`).
- `needs_credit`: it had a right to move, but all places were used
  (`carryover_full`) or it cannot run on the new bench
  (`cannot_run_on_new_bench`). Decide about each one with `get_upload_credits`
  and `grant_upload_credit`.

A failure closes an upload only when its named cause is the agent's own. Relay
and provider failures, timeouts and failures without a cause do not. The miner
sees the reason in `era_change.reason`; a `needs_credit` row has
`next_step: "wait_for_review"` until the credit is granted. Before activation
the tool returns a `preview`. Switches that activated before this feature are
`not_tracked` and never settled.

Miners see every row from `list_stranded_previous_era_submissions` as `era_changed` with
`era_change.next_step: "resubmit"` and `scored_bench_version` naming the
previous era, whose scores stay visible (SN-485). The same status covers
earlier-era work still waiting for scores that the active bench never
admitted. `list_stuck_submissions(generation=all)` and
`agent_scoring_readiness` return the same `era_change` object, and their
blocking reason quotes the miner's label (`Era changed · resubmit for vN`)
rather than "not enough expired tickets" or "operator-authorized validator
retry is queued". A stuck row whose retry era is older than the active bench
also reads `serves_active_bench: false` and a blocking reason that starts with
`bench vN is no longer served`. The status is computed when it is read, so
admitting the row clears it.

### Admitting one stranded submission

`admit_stranded_submission(agentId, expectedActiveVersion, expectedSha256,
expectedPreviousScoreCount, reason, confirmation)` is the guarded operator
backfill for one row of that list, after activation. It renders and pins the
agent's active-version dataset, appends the agent to the activated rollout
after the frozen cohort, and writes a `stranded_admitted` rollout audit event
with the actor, reason, artifact SHA and previous-era evidence, all in one
transaction under the rollout row lock. The cohort size and activation gates
do not move. The agent stays `scored` or `live`, and its previous-era scores
and status history are not changed. Membership is an existing admission
disjunct, and the post-activation top-up lane (`issue_rollout_topup_ticket`)
leases activated-rollout members below the active-version quorum straight out
of `scored`. That lane keeps its rails: distinct validators, retry budget,
queue withdrawal and retirement.

Each guard is checked before the dataset is rendered and again before
commit:

- `expectedActiveVersion` is the active bench, and no rollout is open;
- `expectedSha256` is the agent's exact artifact SHA;
- the agent is in the stranded list. That means `scored` or `live`, with
  previous-era scores, no active-version score and no admission path. Banned
  and rejected agents are never in it;
- `expectedPreviousScoreCount` equals its previous-era score count;
- it is not withdrawn from the active queue;
- its screened image and screening policy satisfy the active contract.

The confirmation is `ADMIT STRANDED {agentId} TO BENCHMARK
V{expectedActiveVersion}`, with the lowercase UUID. Each call admits one
agent. A second call for the same agent returns 409 because the agent is no
longer stranded. The tool needs `backroom:write`.

`get_stranded_admissions(agentId?)` reads each audited admission and its live
effect:

- `admitted` is the live admission predicate. It turns false if the agent is
  later withdrawn;
- `is_member`, actor, reason, the previous-era score count and median, and the
  pinned dataset SHA;
- active-version score count and median;
- `first_lease_at`, the earliest active-version lease, and `live_lease_count`;
- `ticket_state`: `awaiting_first_lease`, `leased`, `awaiting_next_lease` or
  `quorum_complete`;
- every active-version ticket.

It changes nothing and needs `backroom:read`. `agent_scoring_readiness` also
reports an admitted agent as a cohort-lane member.

## Diffing two submissions

`get_copy_review_source_diff` pairs a held agent only with the reference its
copy review names, and `get_screening_baseline_diff` only with the starter kit.
To check whether a resubmission really removed a rejected mechanism, diff it
against the rejected ancestor directly with
`get_lineage_source_diff(agentId, referenceAgentId, path?)`. It works for any
two stored agents, reference -> agent, with no hold on either:

- Without `path` it returns the per-file manifest in the copy-review shape:
  `added` / `removed` / `modified` / `identical` / `renamed` (with `from_path` /
  `to_path`), line counts, `normalized_identical`, and `omitted_paths` the
  bounded read skipped (not compared, so never read as a removal).
- With `path` (taken from that manifest) it returns that one file's bounded
  unified diff instead.

One tool covers both modes to keep the catalog inside its byte budget. It needs
`backroom:artifact:read`, and the two ids must differ. Platform writes one
artifact-fetch audit row per agent read (`admin.get_lineage_source_diff` or
`admin.get_lineage_source_diff_file`, each tagged candidate or reference), so
"who read this source" answers for the ancestor too.

## Lineage-scoped review packets

A same-hotkey resubmission (same agent name, a higher version) is screened
against its prior version. At claim Platform names that prior version as the
attempt's lineage parent; the worker then fetches one bound packet carrying the
parent and earlier versions, every operator ruling on them, the parent's
automated findings, and the bounded source diff from the parent. The model
review always runs: `scope: diff` focuses it on the changed files and the open
leads in the history, and `scope: full` names why the prior review could not
carry (`build-surface-changed`, `diff-too-large`, `too-many-files-changed`,
`opaque-file-changed`, `source-not-compared`, `parent-policy-differs`,
`no-review-history`). History is context, never a verdict.

`get_screening_submission` attempts carry `lineage_parent_agent_id`,
`lineage_scope`, `lineage_packet_sha256`, `lineage_reference_kind`
(`same_owner_version`, `same_owner` or `released_base`) and
`lineage_full_review_reasons` (why a bound packet went full; empty for diff).
A parent with a null scope means the worker never fetched the packet and
reviewed in full. The queue policy's `lineage_reference_mode` decides whether
same-coldkey uploads and declared released bases may be references
(`set_queue_policy_settings` help has the rules; default off).
`get_screening_review_lineage(attemptId)` rebuilds the exact packet (artifact
scope, audited as `admin.get_screening_review_lineage` for both agents) and
answers 409 when the history has moved since the packet was bound.

The source readers publish their agent ids as plain `format: uuid` rather than
zod's long uuid regex, also for the byte budget. Each service function still
parses its input with the strict uuid schema before calling Platform.


## Build bounties

The build-bounty tools (#2942) operate the v1 workflow: signed revisions, paid
slots, exact-commit review, appeals, and settlement records. v1 runs in
rehearsal funding only: fees and transfers are simulated, and no funds move.

**Reads** (`backroom:read`, change nothing):

- `get_bounty_board`: each bounty's current terms, effective slot counts, claims
  pause, overdue reviews and recorded awards. Filter by `repo` and `issue`.
- `get_bounty`: one bounty with everything public views hide: the reviewer in
  force, each revision's operator and reason, every claim, appeal statements,
  every `evaluation` record with its operator, and a chronological `audit` of
  every operator record with its actor and reason. Its `report` is a
  source-safe account of the bounty's fees, awards, transfers, reviews,
  appeals, each accepted claim's delivery, integration and receipts, and the
  current evaluation, with settlement checks that should all pass; the
  [operator runbook](../../../docs/bounty-operations.md#read-the-report)
  explains each field. Read it before a write and to verify one after.
- `get_bounty_claim`: one claim's hold, receipts, submissions and decisions,
  appeals, obligations (with derived settlement state and transfers) and facts.
- `get_bounty_queue`: `queue=reviews` lists submissions awaiting a decision,
  most overdue first; `queue=settlement` lists obligations still needing an
  operator, with who approved the current round; `queue=appeals` lists
  undecided appeals, the longest waiting first, each with its bounty, claim,
  the event it appeals and the appellant's private statement.
- `get_bounty_payout_policy`: the approval thresholds in force, or `null`. Pass
  `revision` to read that exact revision; a write's read-back uses it to find
  its own revision however many followed it.
- `preview_bounty_revision`: the exact digest, the confirmation phrase and every
  refusal for proposed terms. It is a POST but writes nothing.

**Writes** (`backroom:write`, each with its exact confirmation phrase):

| Tool | What it records |
|---|---|
| `publish_bounty_revision` | revision `expectedRevision + 1`; revision 1 opens three slots |
| `set_bounty_claims_paused` | pause or resume new holds; paid holds still complete |
| `review_bounty_submission` | the reviewer in force decides one exact submission |
| `reassign_bounty_reviewer` | a new reviewer; overdue reviews get one more window |
| `control_bounty_slot` | cancel (refunds a paid fee) or reopen (retains a final one; a rejected or expired slot after its 3-day appeal window) |
| `decide_bounty_appeal` | uphold (fresh delivery window) or deny; never by its reviewer |
| `award_bounty_claim` | an award on accepted work (`amountAlphaRao` or `amountCredits`), within the pool its claim signed |
| `set_bounty_payout_policy` | a new revision of the approval thresholds (alpha rao + optional Ditto credits limits) |
| `approve_bounty_obligation` | one approval binding payee, amount (`amountAlphaRao` or `amountCredits`), and policy revision |
| `dispatch_bounty_obligation` | one dispatch of an approved round (holds cleanly on `payee_ditto_account_unlinked` for `ditto_credits`) |
| `reconcile_bounty_transfer` | the settled outcome of a dispatched or uncertain transfer (chain receipt, Ditto credit lookup, or different-operator abandon) |
| `record_bounty_fact` | a public merge, deployment or adoption fact |
| `record_bounty_evaluation` | an estimate or actual of one evaluation metric, superseding the entry `expectedEntryId` names |
| `decide_bounty_evaluation` | expand, revise or stop the pilot, with integration status and reasons, superseding `expectedDecisionId` |

Every write follows the outcome rule below (`src/server/platform-write.ts`).
Each read-back recognises the exact record its write creates (your revision,
review, award, approval, transfer round, fact, the evaluation record after the
one you named, or your audit entry), so an unknown outcome is safe to retry
with the same input. Never resend a dispatch
whose transfer is recorded: reconcile it. Money moves only through approved,
dispatched transfers; awards, refunds and facts record facts and move nothing.
An award's approval and dispatch are refused with `payout held` while the claim
hotkey's finalized owner is not the payee of record; the refusal names both
coldkeys. Fee refunds return to the coldkey that paid and are never held. An
amount above the payout policy's limit reads `over_policy_limit` until a policy
revision raises it. Dispatch and reconcile require an explicit
`rehearsalOutcome` in rehearsal, and every reconciliation is recorded in the
audit (`transfer_reconciled`) with its operator.

The catalog publishes compact input schemas (ids as `format: uuid`, terms as an
object) for its byte budget; each service function parses its input strictly.

## Contributor identity and CLA

`get_miner_github_link` reads an active OAuth-verified numeric GitHub id and its
signed hotkey link. `get_github_contributor_status` resolves a numeric PR author
id to its linked hotkey and current CLA status; logins alone are not identity.
If only the CLA read fails, it still returns the identity with `cla: null` and
a `cla_error` naming the failure, which never means unsigned.
`get_miner_cla_status` reads the effective version and exact consent receipt.
These are identity/consent evidence, never payment routing or bounty awards.

`get_cla_policy` reads the audited off/shadow/enforce mode, paged history,
effective version and signed/unsigned adoption. Its active-hotkey basis is
non-rejected, non-banned, non-retired submissions, not chain registrations. All reads use
`backroom:read`. `set_cla_policy` and `publish_cla_version` require
`backroom:write`, the account's live write level, exact confirmation and the
signed-in operator's audit identity. Publication preserves exact UTF-8 text and
SHA-256 and never activates enforcement. Maintain approved versioned text in
`docs/legal`; never publish a test fixture or draft legal wording.
### Write outcomes

`set_cla_policy`, `publish_cla_version` and `revoke_miner_github_link` share
one outcome rule (`src/server/platform-write.ts`), so none of them reports a
possible commit as a failure or a definite refusal as a possible commit:

- **Applied:** Platform answered 2xx, or the write was found by reading its
  target back. The tool returns the committed result.
- **Nothing applied:** the request never reached Platform (configuration,
  invalid URL or header, or no connection), Platform refused it (auth or
  4xx), Platform refused it before
  writing (the 503 "CLA policy is busy with in-flight uploads"), or the read-
  back shows a different write already holds the target (another operator's
  revision `expectedRevision + 1`, a different text for the version, or a link
  revoked by someone else). The error says so.
- **Unknown:** a timeout, 5xx, lost connection or redirect after sending
  (writes never follow one), and the write is not visible yet (Platform may still commit it) or could not be read
  back. `set_cla_policy` returns `applied: null`, the observed `policy` and a
  `refresh_error`; the other two fail with "may have committed".

In every unknown case, retry with the same input. Each write is recognisable
on read-back (the revision that follows `expectedRevision` with your actor,
mode and reason; the version with your digest and effective date; your
revocation audit), so a retry that meets its own earlier commit returns it
instead of failing, including when Platform answers that retry with 409.

When enforcement is on, new versions require at least 24 hours notice.
`get_cla_policy` returns `minimum_enforced_notice_seconds` and
`earliest_enforced_effective_at`; the publication transaction rechecks that
deadline under the policy lock. Turning enforcement on requires the same notice:
the current version must have been published at least 24 hours earlier, and
each scheduled version at least 24 hours before its effective date.
`earliest_enforcement_at` reports the earliest allowed switch (null while
enforcing or before an effective version exists), and `set_cla_policy` rechecks
it under the policy lock.

For a hostile or compromised identity link, read
`get_github_link_revocation_preflight` with the exact `linkId`. It returns the
original proof, current blocker, confirmation and any operator recovery audit.
`revoke_miner_github_link` requires `backroom:write`, an operator reason and
`REVOKE GITHUB LINK {linkId}`. It records the signed-in operator in append-only
history, preserves the miner's original signature, and frees the account for a
fresh OAuth-verified link. Stale targets cannot revoke a replacement link.
Revocation does not change payments or previously accepted submissions.

Manual source approval of a parked `screening_failed` submission uses the existing
`preview_screening_quarantine_batch` / `execute_screening_quarantine_batch` flow:
select its latest resolved `rescreen` quarantine, `resolution: release`, and supply
`expectedAttemptId` and `expectedScoreCount` from its current quarantine context
(`agent.score_count`). Agent UUID and artifact SHA guards remain mandatory. Preview
and the locked write share the same checks: the quarantine belongs to the latest
failed/expired attempt for the artifact, its start time is unambiguous, counts
match, and no pending retry grant, screening, source
review or image/runtime build is active. The actor-bound preview signs both new
guards. Approval appends a manual release ruling and preserves failed attempts,
prior resolutions, scores and dataset pins. It enters ordinary build, health and
validation gates without rerunning deep source review or granting a paid retry.
The review console exposes this release action on the resolved quarantine when its
submission is still `screening_failed`; older Platform contexts without score
counts fail closed. Inconclusive reviews alone do not establish a policy violation.

## Decision lane (dark)

`get_decision_lane` reads the decision-model lane: TypeSafe Jev through
OpenRouter System One, served by the relay at
`POST /api/v1/inference/decisions`. It is backed by
`GET /api/v1/admin/inference-concurrency-settings/decision-lane`. The read
returns:

- whether the lane is enabled;
- the one pinned model version;
- the stamped price, the per-run walls and the live rails;
- 1h/24h/7d ledger usage: calls, receipted input tokens, ledger cost in
  micro-USD, served-model mismatches, provider failures and provider
  rejections;
- the top terminal error codes.

The lane ships disabled and carries no score. To enable it, send
`set_inference_concurrency_settings` with `settings.decision_lane` set to
`{enabled: true, model: "typesafe/jev-1.14", ...}`, always an exact version.
Omitting `decision_lane` keeps the current value. The lane authenticates with
the relay's existing OpenRouter key, and it needs no other credential.

## Per-run cost ceiling (#3271)

`set_inference_concurrency_settings` carries three optional cost fields:

- `run_cost_ceiling_microusd`: ledger micro-USD one run's grant may settle,
  1 to 1,000,000,000, or `null` for none;
- `cost_ceiling_mode`: `off` (default), `shadow` or `enforce`;
- `case_cost_report_microusd`: a report-only per-case threshold, at most the
  ceiling, or `null`.

Ledger cost is receipted units times the list prices stamped on the grant at
mint, summed over every lane. It is never the provider bill. The ceiling and
mode are stamped on each new grant, so a revision governs the next lease. A
write that omits all three keeps them; `null` clears one. Shadow and enforce
need a ceiling. `get_inference_concurrency_settings` returns them, and a
Platform that predates them reads as no ceiling, mode `off`. The Inference
concurrency page edits them and sends them only when changed.

Roll out in order: ship the 4110-aware scorer, run `shadow`, and switch to
`enforce` only once the validator fleet runs that scorer. An older broker
reads 4110 as a platform fault and re-leases the run.

`get_inference_ledger_cost_distribution` sizes the ceiling. It is backed by
`GET /api/v1/admin/inference-ledger-cost-distribution?hours=168` (1–744) and
reads leases that **ended** in the window, per bench version:

- p50/p95/p99/max and total ledger cost per run;
- `shadow_grants`, `enforce_grants`, `would_decline` (shadow admissions
  enforce would have refused) and `grants_with_would_decline`;
- `cost_wall_grants`: enforced grants that reached their ceiling;
- `unbooked_grants`: leases that receipted usage but booked no ledger cost
  (settled before the ledger existed, or minted without list prices). A grant
  minted with list prices that books 0 is a genuine zero-cost run and counts.
  Unbooked grants are left out of every figure.

The ceiling, mode and case threshold in force are returned for comparison.

`get_inference_failure_taxonomy` adds `allowance_walls` over
`allowance_window_seconds` (1 hour, 1 day, 7 days). It counts the scoring
grants that reached a run wall, split into `request`, `token` and `cost`
(an enforced ceiling), in admission's order: cost, then token, then request.
That is the Platform-side record behind a run that ends as
`inference_allowance_exhausted`; it reads the grant meters the Platform bills
from, because the scorer's `diagnostics.wall` never reaches the Platform.
`unknown` is a grant marked exhausted whose meters prove no wall, such as a v1
grant. It is reported, never folded into a named wall.

`peek_inference_trace` summaries carry `ledger_cost_microusd` (what the call
booked) and `ledger_cost_after` (the grant's settled total) when the relay
settled the call. Older records leave both null.

## Inference cost attribution

`get_inference_runtime_metrics` accepts optional `costWindowHours` (1–744).
Ordinary calls retain their existing response and do not scan the cost ledger.
An explicit window adds `grant_costs`, backed by the admin-only
`GET /api/v1/admin/inference-grant-costs?hours=24` endpoint.

This groups **full recorded lifetime counters of grants created in the window**.
It is not request-time spend, settled provider billing, account-wide usage or a
complete screening/review cost report. Active grants continue accumulating cost.
`aggregation_basis` and `provider_bill_reconciled=false` make that distinction
machine-readable. Costs are integer micro-USD; chat and embeddings are separate.

Historical ticket rows are reused. A current ticket purpose is admissible only
for the exact agent/version/validator/deadline and a purpose-aware revision.
Immutable round attempts, canary leases and accepted score receipts can also
identify their exact leases. Everything else remains `historical_unclassified`;
the result includes unknown grants and dollars explicitly. Accepted score
receipts do not distinguish initial quorum from every repair/rollout path.
Historical timestamp encodings not matching the canonical signed representation
remain unknown. No prompt, answer, API key or actor credential is returned.

`get_benchmark_canary` also returns the v18 `run_budget` aggregate when the
signed diagnostic report contains a valid budget block. It distinguishes an
exhausted budget from a lost meter and reports admitted and unrun case counts
by phase. It never returns the raw case report or prompt content.

Reconcile this operational view to provider key/model exports with matching
service periods before claiming realized savings. Do not reduce seeds, panel
coverage or independent executions solely because a grant's purpose is unknown.
Immutable purpose capture at issuance is still needed for complete future
attribution after ticket reuse; this read does not reconstruct missing history.
