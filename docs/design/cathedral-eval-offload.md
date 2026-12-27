# Cathedral eval offload: attested scoring, validators verify

Status: **design, accepted for build**, 2026-12-15. Builds on
[`docs/verifiable-bench-execution.md`](../verifiable-bench-execution.md)
(DITTO-2543) and settles its **Gate A** (attestation platform) in favour of
Cathedral (SN94) AMD SEV-SNP hotels. Everything here lands **default-off and
shadow-first**. Merge, deploy, shadow, canary and cutover are separate facts
and are reported separately.

Related PRs: #3708 (Cathedral sealed builds, screener), #3709 (AMD SEV-SNP
report verifier), and this stack.

## 1. Decision in six lines

1. **Cathedral runs the scored evals.** Each scored replicate runs in one
   sealed Cathedral room on a Dedicated SEV-SNP hotel, from a pinned room image
   and a canonical command that anyone can recompute from the lease.
2. **Platform schedules them.** Platform issues a *Cathedral eval lease*
   (agent, image, bench version, seed, dataset pin, single-use 32-byte nonce,
   deadline) and ingests the result bundle. It stores the bundle verbatim and
   verifies it on ingest.
3. **Validators verify.** A validator checks the bundle offline (AMD root →
   VCEK → SNP report → approved measurement → room receipt key → gapless guest
   receipt chain → canonical command → statement) and folds **only** ledger
   entries whose bundles verify locally. No weights from unverified results.
4. **What is bound:** agent id, screened image digest, bench version, dataset
   and dueling-slice hashes, seed, scorer (dittobench-api image digest and
   revision), per-case results digest, composite/means/stderr in integer
   micros, cost and latency meters, relay receipt-set digest, lease id and
   lease nonce.
5. **zk is optional, not on the critical path.** A zk proof of scorer
   aggregation over the attested per-case results is practical later; a proof of
   execution is not (§6). Attestations are the default and the only path that
   can carry weights at cutover.
6. **Fail closed.** Cathedral down → no new scores, the existing ledger keeps
   weights; an attestation that fails → the replicate is quarantined, never
   folded. Rollback is one Platform setting that returns leases to validators.

## 2. Target architecture

```
 miner upload ──► screener (Cathedral sealed build, #3708) ──► screened image I + build receipt
                                                                  │
 Platform ─ schedule ─► CathedralEvalLease{lease_id, nonce, agent, I, v, seed,
     ▲                   dataset pin, season, deadline, runner_policy_digest}
     │                                   │
     │                   cathedral-eval worker (workers/cathedral-eval)
     │                     1. POST /v1/sandboxes  (dedicated hotel, room image R@digest)
     │                     2. file_put  /work/in/lease.json   (+ I archive, sealed relay grant)
     │                     3. exec      canonical command C(lease)   — no other exec/terminal
     │                     4. file_get  /work/out/statement.json  (+ per-case results)
     │                     5. delete room, fetch /evidence (must end in delete)
     │                                   │
     └──── POST /cathedral-eval/results  {statement, per_case, evidence} ◄──┘
              verify on ingest (same library) → cathedral_eval_attestations row
              shadow: compare with validator median; cutover: ledger entry with bundle ref
                                   │
 validators ── GET bundle ── verify offline (packages/ditto-cathedral-attestation)
              ── fold only entries whose bundle verifies ── set_weights (commit-reveal, unchanged)
```

Inside the room, the canonical command does what a validator's compose stack
does today: start the pinned `dittobench-api` image (pulled **by digest**),
load the screened image archive, verify its digest, run the bench with the
same sandbox egress policy (`services/dittobench-api/docs/sandbox-egress.md`),
and write `statement.json` plus `per_case.jsonl`. Inference goes through the
Platform relay with a lease-scoped grant, exactly as on validators.

### Why Cathedral and not AWS/GCP (Gate A)

| Question (DITTO-2543 Gate A) | Cathedral answer | Evidence |
| --- | --- | --- |
| Can our runtime run inside it? | Yes: rooms run `docker:27-dind`, so nested Docker works. A full Rust build ran in a sealed-4x8 room | `PROOF.md` on #3708: 21 sealed builds, 20 receipts PASS offline |
| Attestation path validators can run | AMD ARK→ASK→VCEK chain, SNP report, Cathedral's signed approved-measurements list, Ed25519 guest receipts. All offline, Python `cryptography` | #3709 verifier; `ctcli build verify` |
| Who builds and measures the image | Cathedral builds the guest; it publishes a signed measurement list. We pin the room image and command by digest | `cathedral_sealed_hotels_v1` list |
| Cost per hosted run | **Not yet measured for an eval.** Builds: ≤ $0.50 cap per ~9 min sealed-4x8 room. Shadow measures it per run (§9) | — |

## 3. What exactly is attested

### 3.1 Trust chain

1. **AMD.** ARK (pinned SHA-256) signs ASK signs VCEK; VCEK signs the SNP
   report. Posture: `policy` has debug off, `VMPL = 0`, reported TCB ≥ the
   Genoa floor (`bl ≥ 12, tee ≥ 0, snp ≥ 30, ucode ≥ 88`).
2. **Measurement.** The report's `MEASUREMENT` is on Cathedral's approved list
   (`cathedral_sealed_hotels_v1`, Ed25519-signed by Cathedral's pinned
   measurements key) **and** on our epoch-pinned allowlist in the runner policy.
   Both must hold.
3. **Binding.** `REPORT_DATA[0:32] = SHA-256(binding)`, where `binding` is the
   hotel's `cathedral_sealed_hotel_binding_v1` JSON. It names the hotel, the
   boot id, the tenancy (`dedicated` required for weight-eligible runs), and
   the guest's Ed25519 **receipt key**.
4. **Guest receipts.** Every action on the room is signed by that receipt key,
   numbered `1..n` with no gaps, and captured `full`. Each carries hashes (of
   the room image, the file bytes put, the command, the output got), never
   content.
5. **Shape.** The receipts must be exactly:
   `create(image = R@digest, template, hotel)` → `file_put(lease bundle)` →
   `exec(sha256(C(lease)))` with exit 0 → one or more `file_get` whose hashes
   match `statement.json` and `per_case.jsonl` → `delete`. **Any other event**
   (a second exec, a terminal, a network change, a second file_put) rejects the
   bundle.
6. **Statement.** `statement.json` is produced by the pinned code inside the
   room; its SHA-256 is in a `file_get` receipt. So its contents are as
   trustworthy as the pinned image and command.

> **Why not "commitment in REPORT_DATA via the API".** #3709 asked the
> Cathedral API for a fresh report with a caller-chosen `REPORT_DATA`. Whoever
> holds the API key can request any `REPORT_DATA`, so a report alone does not
> show that the room computed the commitment. In this design REPORT_DATA binds
> only the boot's receipt key, and the run is bound through the guest-signed
> receipt chain, whose content the verifier checks. #3709's AMD/report/posture
> code is kept; its verbatim-REPORT_DATA path is not used for weights.

### 3.2 The statement (`ditto.sn118.cathedral_eval_statement.v1`)

Canonical JSON (sorted keys, no floats: scores are integer micros, cost is
integer nano-USD, times are integer milliseconds):

| Field | Meaning |
| --- | --- |
| `lease_id`, `lease_nonce_hex` | From the Platform lease; nonce is 32 random bytes, single-use |
| `runner_policy_digest` | Digest of the pinned policy the worker ran under |
| `agent_id`, `miner_hotkey`, `screened_image_sha256` | The agent and the exact image scored (digest checked inside the room before load) |
| `bench_version`, `seed`, `seed_scope` | Contract and seed |
| `dataset_sha256`, `dueling_slice_sha256`, `dueling_season_id` | Dataset pin; v16+ slice and season |
| `generator_round_id` | When the run belongs to a generator round, else null |
| `scorer_image_digest`, `scorer_revision` | `dittobench-api` image digest pulled inside the room and its build revision |
| `per_case_sha256`, `n_cases` | SHA-256 of `per_case.jsonl` (one canonical line per case: case id, kind, score micros, gate factors bps, tokens, cost, latency) |
| `composite_micros`, `composite_stderr_micros`, `tool_mean_micros`, `memory_mean_micros` | Result |
| `cost_nano_usd`, `prompt_tokens`, `completion_tokens`, `requests` | Cost meters (v16 priced cost) |
| `wall_ms`, `p50_case_ms`, `p95_case_ms` | Latency |
| `relay_receipt_set_sha256`, `egress_policy_sha256` | Inference receipts and sandbox egress policy |
| `score_report_sha256`, `transcript_sha256`, `base_evidence_sha256` | Existing report digests, for parity with validator scores |
| `started_at_ms`, `finished_at_ms` | Inside-room clock (advisory; freshness uses the lease) |

### 3.3 The bundle

`{statement, per_case_jsonl_b64, evidence}`, where `evidence` is Cathedral's
`/evidence` document for the room (AMD certs, report, binding, guest and
Cathedral receipts). Platform stores it verbatim (content-addressed by
`bundle_sha256`) and serves it to validators.

## 4. How validators verify

`packages/ditto-cathedral-attestation` is the single verifier, used by
Platform on ingest, by validators before folding, and by the worker as a
self-check. Steps, each with a stable rejection code:

| # | Check | Code on failure |
| --- | --- | --- |
| 1 | AMD chain: ARK SHA-256 pinned, ASK and VCEK signatures, report signature (ECDSA P-384) | `amd_chain_invalid`, `report_signature_invalid` |
| 2 | Posture: debug off, VMPL 0, TCB ≥ floor | `snp_posture_rejected` |
| 3 | Measurement on Cathedral's signed list **and** our allowlist | `measurement_not_allowed` |
| 4 | `REPORT_DATA[0:32] == SHA-256(binding)`; binding tenancy `dedicated` when weight-eligible | `binding_mismatch`, `tenancy_not_dedicated` |
| 5 | Guest receipts: capture `full`, sequence `1..n` gapless, every signature valid under the binding's receipt key, all name this room | `guest_receipts_incomplete`, `guest_receipt_gap`, `guest_receipt_signature_invalid` |
| 6 | Receipt shape and content: create with `R@digest` from policy; file_put hash = lease bundle hash in statement; exec hash = `sha256(C(lease))` recomputed locally, exit 0; file_get hashes = statement and per-case bytes; terminal delete; nothing else | `receipt_shape_rejected`, `room_image_not_allowed`, `command_mismatch`, `output_hash_mismatch` |
| 7 | Statement ↔ lease: lease id, nonce, agent, image, bench version, seed, dataset/slice hash, season, scorer digest all equal the Platform lease (validators read the lease record, not the statement's copy) | `lease_mismatch`, `dataset_hash_mismatch`, `scorer_not_allowed` |
| 8 | Freshness and replay: nonce unused (Platform enforces unique on ingest; validators check uniqueness within the pinned ledger), receipt timestamps inside `[lease.issued_at, lease.deadline + grace]` | `nonce_replayed`, `stale_attestation` |
| 9 | Per-case results: `per_case.jsonl` is canonical, case ids unique, `per_case_sha256` and `n_cases` match. Recomputing the composite from per-case rows is **not** done yet: the composite applies gates and priced-cost factors that live only in the Go scorer, and a second implementation would be an alternate scoring path. It becomes possible with DITTO-2543 Phase 0 (`scorecore`) | `per_case_mismatch` |

Verification is deterministic and offline: no network calls, pinned roots and
keys ship with the validator release. Cost: a few ms of signature checks plus
the per-case recompute, and about 0.3–2 MB of download per replicate.

## 5. Trust and failure model

**What changes for trust.** Today the score is trusted because 3 validators
ran it. After cutover it is trusted because AMD + Cathedral's measured guest
show the pinned code ran the pinned command on the pinned inputs, with nothing
else touching the room. Residual trust, stated plainly:

- **AMD** (hardware root) and **Cathedral's approved measurement list**.
- **Inference** stays where it is today: the Platform relay and the provider.
  No attestation proves what the model served.
- **Rooms on one hotel share a guest, separated by gVisor.** Weight-eligible
  runs require `tenancy = dedicated`.
- **Cathedral could refuse or delay** runs. That is liveness, not integrity,
  and it is visible in Backroom.
- **Room egress.** Rooms have internet. The sandbox inside keeps the validator
  egress policy, and the dedicated-hotel egress probe (#3708) must pass before
  shadow. The runner itself only talks to the relay.

**Failure handling.**

| Event | Handling |
| --- | --- |
| Cathedral API down / room create fails | Lease returns to the queue as infra (`cathedral_unavailable`), no score. In `shadow` validators keep scoring. In `cutover`, after `fallback_after_minutes` the lease is re-issued to validators **only if** the operator knob `validator_fallback` is on; otherwise it waits. Never a miner fault |
| Room runs but evidence incomplete (no terminal delete, partial capture) | Bundle rejected `guest_receipts_incomplete`; retried once as infra, then quarantined |
| Any verifier rejection (steps 1–9) | Replicate **quarantined**, never folded, visible in Backroom with the code; retry needs an operator action (existing no-automatic-retry policy) |
| Validator verify disagrees with Platform ingest | The validator folds without the entry (deterministic: all honest validators exclude it). Platform alerts; the validator reports the verdict in its heartbeat |
| AMD KDS / cert rotation | Certs travel inside evidence; validators pin only the ARK. A new TCB below the floor is rejected until the floor is raised in a release |
| Measurement list rotation by Cathedral | New measurement must be added to our allowlist in a release; until then new hotels' bundles are rejected (fail closed) |

**No weights from unverified results:** in `cutover` the ledger entry for an
agent counts only if every replicate it references carries a bundle that the
validator verified locally. No bundle, no fold.

## 6. Where zk fits

| Option | Feasible now? | Notes |
| --- | --- | --- |
| zk proof of the whole run (agent + LLM) | **No** | Arbitrary containers, networking and LLM inference cannot be expressed in a zkVM; zkML is ~60 H100-hours per run for a different model (DITTO-2543 §4.1, §4.4) |
| zk proof of scorer aggregation over the attested per-case results | **Yes, later** | Small program (sum, mean, stderr, gate factors over ≤ 400 lines). Adds nothing a validator cannot recompute natively in milliseconds (§4 step 9), unless per-case results become private. Useful when per-case results are hidden from validators |
| zk proof of grading over the full witness (`scorecore` in Ziren) | Not yet | Blocked on DITTO-2543 Phase 0 (`scorecore` purity, witness v1). Unchanged |
| zk-wrapping the SNP attestation | Not needed | Validators verify P-384 natively |

So: **attestation is the default and the only path that can carry weights.**
The bundle reserves an optional `zk` field (`{scheme, program_id, proof_b64}`)
that validators ignore unless a later policy names an accepted program. The
attestation already binds the composite to the pinned scorer, so a zk proof of
aggregation adds value only once (a) `scorecore` is a pure package and (b)
per-case results must be hidden from validators. Neither holds today.

## 7. Dueling seasons and generator rounds

- **Seasons (v16+).** The lease carries `dueling_season_id` and the slice
  hash; the statement echoes them, and step 7 checks both. A bundle from a
  closed or voided season is never folded (same rule as `_dueling_fold_ready`).
  Under legacy KotH, no-open-season stalls behave as today (no leases are
  issued). Under PoPI `enforce` with `disable_dueling_seasons = true`, when no
  open season exists Cathedral leases cleanly with `dueling_season_id = null`
  and `dueling_slice_sha256 = null`.
- **Generator rounds.** Generator-scorer batteries and round commitments stay
  on validators for now (`round_commitments.py`). Agent scores that a round
  consumes carry `generator_round_id`, so the round sees which bundles it used.
  Moving generator batteries into Cathedral is a later phase.
- **Confirmation seeds / CRN.** Confirmation runs become Cathedral leases with
  the same block-anchored seed; the paired CRN statistic is unchanged.
- **Replicates.** "Median of three" keeps its meaning under legacy KotH: three
  Cathedral replicates with distinct seeds and fresh rooms, not three
  verifications of one run. Under PoPI `enforce` mode (where Stage 1 is a
  qualification floor before the Multi-Model Council), `replicates_per_agent`
  may be lowered to `1` (default `3`, range `1..3`) so submissions clear
  Stage 1 in a single attested pass.

## 8. Platform, validator, Backroom, dashboard

- **Platform**: tables `cathedral_eval_leases` (one row per lease, unique
  nonce) and `cathedral_eval_attestations` (bundle, verdict, codes, verifier
  version, shadow comparison). Operator settings row `cathedral_eval_settings`
  with an audit trail: `mode ∈ {off, shadow, canary, cutover}`,
  `canary_agent_ids`, `max_concurrent_rooms` (Platform up to 64; worker/Ansible
  up to 32), `replicates_per_agent` (1..3, default 3; <3 only under PoPI
  `enforce`), `dedicated_hotel_id`, `validator_fallback`,
  `fallback_after_minutes`, `score_diff_z`. Every change is written to the
  audit table. In `cutover`, Platform drains all eligible active-bench
  `evaluating` agents in FIFO order without requiring `canary_agent_ids`, and
  records verified weight-eligible bundles as attested `Score` rows that
  finalize `evaluating → scored` once `replicates_per_agent` verified bundles
  land.
- **Validator**: `VALIDATOR_CATHEDRAL_VERIFY_MODE ∈ {off, shadow, enforce}`
  (default `off`, release switches to `shadow`). In `shadow` the validator
  verifies and reports verdicts in its heartbeat but folds as today. In
  `enforce` (Platform `mode = cutover`) it folds only verified entries. New
  heartbeat protocol 38 advertises the verifier; cutover is gated on
  `fleet_ready` for protocol 38, no force.
- **Backroom MCP** (read): `get_cathedral_eval_settings` (knob + audit trail),
  `list_cathedral_eval_attestations` (status, codes, hotel, cost), `get_cathedral_eval_attestation`
  (full verdict), `get_cathedral_shadow_diffs` (per-agent table),
  `get_cathedral_verifier_fleet` (validator verdicts and protocol adoption).
  Write: `set_cathedral_eval_settings` (owner-gated, audited).
- **Dashboard**: a Cathedral panel on the agent page (attested / pending /
  quarantined, link to the bundle) and a public `/cathedral` status card
  (mode, last verified run, verified-run count, shadow agreement rate).

## 9. Migration plan

| Phase | What runs | Exit criteria | Rollback |
| --- | --- | --- | --- |
| **0. Merge, default off** | Nothing new runs | CI green; every negative vector rejected (§10) | — |
| **1. Egress + hotel** | Dedicated hotel provisioned; egress probe (#3708) passes against it | Probe all-PASS recorded in Backroom; cost per room-hour known | Release the hotel |
| **2. Shadow** (`mode = shadow`) | Platform issues one Cathedral replicate per agent that validators also score; validators verify in shadow | ≥ 50 agents compared and ≥ 2 weeks; for ≥ 95% of agents `|c − v| ≤ z·√(se_c² + se_v²)` with `z = KOTH_DETHRONE_Z (1.64)`; mean paired diff CI contains 0; **zero** verifier disagreements between Platform and validators; every negative canary rejected fleet-wide; cost per run measured | Set `mode = off` |
| **3. Canary** (`mode = canary`) | Named canary agents score **only** in Cathedral (3 replicates); their ledger entries require verified bundles | 1 week, no quarantine without root cause, fleet protocol 38 at 100% (`fleet_ready`) | Set `mode = shadow`; canary agents return to validator leases |
| **4. Cutover** (`mode = cutover`) at an announced epoch | All scored leases go to Cathedral; validators verify and fold only verified entries; validators stop leasing scored runs | Announced ≥ 72 h ahead in #118 with upgrade instructions | Set `mode = shadow` (validator leases resume next lease cycle; no release needed) |

Cutover is an owner decision recorded in Backroom with the shadow report
attached. It is blocked, not attempted, when any exit criterion is missing.

## 10. Tests that gate merge

Negative vectors (each must be rejected with its code): tampered statement
byte; tampered per-case line; report signature flipped; wrong ARK; debug
policy; VMPL ≠ 0; TCB below floor; measurement not allowed; binding hash
mismatch; shared tenancy for a weight-eligible lease; guest receipt gap;
guest receipt signed by another key; extra `exec`; terminal event; wrong room
image digest; command hash mismatch; stale receipt timestamps; reused nonce;
statement nonce ≠ lease nonce; dataset hash ≠ lease pin; scorer digest not in
policy; aggregation mismatch. Positive vectors: a synthetic chain (test ARK)
end to end, and the real AMD chain from the committed build receipts for steps
1–5.

## 11. Open risks

- **TCB floor (blocks cutover).** Cathedral's production hotel `c46-sealed-2`
  reports SNP SVN 28 (bl 12, ucode 88) and encodes `LAUNCH_TCB` as `0x0f`.
  #3709's floor (`snp ≥ 30`, also applied to `LAUNCH_TCB`) rejects every real
  report. Shadow runs at the observed floor. Before cutover, the owner sets the
  floor against AMD's current SEV-SNP security bulletins, and Cathedral's
  dedicated hotel must report at least that.

- **Hardware and cost.** A dedicated hotel must be provisioned through
  Cathedral; its price per room-hour is not yet known. A scored run takes up to
  180 minutes and 4–8 GiB; sealed-4x8 rooms ran out of disk in 9 of 31 build
  attempts (Cathedral-side), so shadow needs a larger disk template.
- **Single vendor.** Cathedral availability becomes scoring availability at
  cutover. `validator_fallback` keeps a manual escape hatch.
- **Inference trust is unchanged** (relay + provider).
- **Operator visibility of rooms.** Cathedral operators can read room memory on
  shared tenancy; private datasets stay out of Cathedral until sealed secrets
  are used for the dataset key.
