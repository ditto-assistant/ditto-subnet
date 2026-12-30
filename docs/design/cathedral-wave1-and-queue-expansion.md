# Cathedral (SN94) x HeyDitto (SN118): Deep Code Audit & Next-Wave Proposal

**Status:** Draft proposal for `@Peyton-Spencer` review (docs-only, zero runtime or contract changes)  
**Date:** 2026-12-30  
**Audited against:** `ditto-assistant/ditto-subnet` `main` @ `b0d5468` and Cathedral API `main` @ `6d23a3ab`  
**Builds on:** `CATHEDRAL.md`, `PROOF.md`, `docs/design/cathedral-eval-offload.md`, `#3708`, `#3709`, `#3710`, `#3817`–`#3828`, `#3864`, `#3918`

---

## Executive Summary

A line-by-line audit of `workers/cathedral-eval/`, `workers/screener/ditto_screener/cathedral_build.py`, `packages/ditto-cathedral-attestation/`, `ditto/validator/cathedral_trust.py`, and `apps/platform/ditto/api_server/cathedral_eval.py` against Cathedral's live API found:

- **1 guaranteed P0 runtime blocker** that rejects **100% of `cathedral-eval` leases** with HTTP `422` before `exec` runs (`?mode=600` > decimal `511`).
- **1 latent P0 protocol trap** that will reject **100% of bundles** if Cathedral flips `CATHEDRAL_BROKER_NATIVE_EXECS=true` (currently `false` by default).
- **2 cutover blockers** on `main` (empty `PINNED_RUNNER_IMAGES` / `PINNED_SCORER_IMAGES` allowlists + no admin requeue route for `infra_failed` leases).
- **Multiple P1/P2 fixes & speedups** (retryable `POST /execs`, `RESULT_MAX_BYTES` vs `PER_CASE_MAX_BYTES`, `cathedral_build.py` receipt guards, `7` legacy `api.polaris.computer` sites, Genoa-only `snp.py`, `50`/`100 GiB` disk already live, and generator queue root cause).

*Corrections vs. the initial draft of this doc:* PR `#3710` (SN94 Gamma routing) is still **open/unmerged** on `main` (only SN117 is merged today); Cathedral **already ships `50 GiB` default / `100 GiB` opt-in disk** since Nov 21 (the `9/31` `PROOF.md` failures were on the old `10 GiB` default); and `CATHEDRAL_EVAL_MAX_ROOMS` is capped at `32` in **both** `config.py` and Ansible.

---

## 1. P0 Bugs (Fix Before Enabling `cathedral-eval` / Cutover)

### P0-1: `?mode=600` fails HTTP 422 on 100% of `cathedral-eval` leases
- `workers/cathedral-eval/ditto_cathedral_eval/cathedral.py:323-328` sends `?mode=600` (octal intent).
- Cathedral FastAPI (`polaris/api/routers/cathedral_sandbox_execution.py:542`) defines `mode: int = Query(default=0o644, ge=0, le=0o777)` — decimal `511` max! Decimal `600 > 511` returns **HTTP 422** every time.
- Cathedral's hotel bridge (`cathedral_rooms.py:1269`) converts decimal back to octal (`f"{mode:o}"`). Sending decimal **`"384"`** (`str(0o600)`) passes FastAPI and writes octal `600` into the hotel URL and guest receipt.
- `workers/cathedral-eval/tests/test_worker.py:145` currently asserts `query["mode"] == ["600"]`, masking the bug. Screener builds omit `mode=` and default to `0o644`.
- **Fix:** Change `mode: str = "600"` -> `mode: str = "384"` (`str(0o600)`) and update `test_worker.py:145`. (Cathedral will also document decimal `mode` explicitly in OpenAPI.)

### P0-2 (latent): `verify.py` rejects `exec_start` if Cathedral enables native broker execs
- `packages/ditto-cathedral-attestation/ditto_cathedral_attestation/verify.py:156-161` requires exact actions `["create", "file_put", "exec", "file_get", "file_get", ...delete]`.
- Cathedral's `room-kit/room_receipts.py:18-20` emits an extra `exec_start` receipt for background execs when `CATHEDRAL_BROKER_NATIVE_EXECS=true` (currently **`false`** by default).
- **Fix:** Allow optional `exec_start` immediately before `exec` (bound to the same `exec` receipt), and coordinate before Cathedral enables that flag.

### P0-3 (cutover blocker): Empty image allowlists & 1 of 3 proof measurements pinned
- `ditto/validator/cathedral_trust.py:61-65` ships `PINNED_RUNNER_IMAGES = frozenset()` and `PINNED_SCORER_IMAGES = frozenset()`, rejecting 100% of bundles in `enforce` mode.
- `PINNED_MEASUREMENTS` (`cathedral_trust.py:51-56`) pins only 1 measurement (receipt #16), while `PROOF.md:20` observed 3 distinct measurements. `PINNED_TCB_FLOOR` (`:41`) remains at the shadow floor `(12, 0, 28, 88)`.
- **Fix:** Populate all approved fleet measurements, agree the AMD SEV-SNP bulletin TCB floor together, and pin runner/scorer digests before `enforce`.

### P0-4 (operational trap): `infra_failed` leases permanently burn `replicates_needed`
- `apps/platform/ditto/api_server/cathedral_eval.py:591` counts ALL `canary`/`cutover` leases regardless of status (`used_leases < replicates_needed`), and `endpoints/admin_cathedral_eval.py` has no operator requeue/reset endpoint.
- Under `replicates_per_agent=1`, one transient 502 (or P0-1) permanently parks an agent in `evaluating`.
- **Fix:** Add an explicit operator-audited `POST /admin/cathedral-eval/leases/{lease_id}/requeue` route (still manual, never automatic).

---

## 2. P1 Mismatches & Silent Failure Paths

| # | Location | Issue | Fix |
|---|---|---|---|
| **P1-1** | `workers/cathedral-eval/ditto_cathedral_eval/cathedral.py:223-227` | Refuses to retry `POST /v1/sandboxes/{id}/execs` on `502/503/504`, even though Cathedral guarantees idempotency by `Idempotency-Key` (`at most once`). | Retry `POST /v1/sandboxes/[^/]+/execs` using the existing `keys["exec"]`. |
| **P1-2** | `runner.py:60` vs `api_models/cathedral_eval.py:38` | Worker allows `PER_CASE_MAX_BYTES = 64 MiB` while Platform caps `RESULT_MAX_BYTES = 8 MiB` (base64 overhead hits HTTP `413` above ~5.8 MiB raw, wasting hours of compute). | Align `PER_CASE_MAX_BYTES` with `RESULT_MAX_BYTES` (or raise `RESULT_MAX_BYTES`). |
| **P1-3** | `workers/screener/ditto_screener/cathedral_build.py:93-112, 591-606` | `evidence_has_terminal_delete` checks `any(...)` instead of `entries[-1]` and omits `guest["capture"] == "full"`; `finally:` saves a receipt even when `_fetch_archive` raised. | Match `cathedral.py`'s strict tail + `capture == "full"` check; gate `_save_receipt` on `archive_path is not None`. |
| **P1-4** | `verify.py:160, 185` | Rejects `>2` `delete` guest receipts (receipt `#16` already hit `2`!); skips `create` status at index 0; never inspects `cathedral_receipts` despite doc language. | Allow bounded `delete` retries (`<= 5`), check `200 <= create.status < 300`, and clarify/verify `cathedral_receipts`. |
| **P1-5** | `apps/platform/ditto/api_server/cathedral_eval.py:519-526` | `mode=canary` silently skips newly uploaded `EVALUATING` agents with no prior validator `Score` row. | Confirm/document whether canary requires a prior validator score. |

---

## 3. P2 Cleanups, Disk Facts & Clearing the 21-Generator Queue

- **7 legacy `https://api.polaris.computer` sites** (canonical is `https://cathedral.computer`, as in `scripts/cathedral-egress-probe.py:43`): `workers/cathedral-eval/ditto_cathedral_eval/config.py:128`, `workers/cathedral-eval/tests/test_worker.py:387`, `workers/cathedral-eval/README.md:85`, `infra/ansible/roles/cathedral_eval_worker/defaults/main.yml:20`, `workers/screener/ditto_screener/config.py:268,642`, `workers/screener/tests/test_cathedral_build.py:431`, `workers/screener/README.md:325`.
- **Disk headroom already live:** `PROOF.md`'s `9/31` disk errors happened on the old `10 GiB` default. Cathedral now defaults to **`50 GiB`** (`DEFAULT_DISK_GIB = 50`, Nov 21) and supports **`100 GiB`** opt-in (`resources.disk_gib: 100`). Expose `SCREENER_CATHEDRAL_DISK_GIB` if builds ever need 100 GiB.
- **Root cause of the 21-generator / 8–10 day queue:** `MAX_ROUND_COLUMNS = 8` (`generator_round_validator.py:78`) with `5` counted columns + `1` exploration slot (`generator_rounds.py:588`) leaves **`<= 2` slots/round** for never-scored waiting generators. Raising `CATHEDRAL_EVAL_MAX_ROOMS` (capped at `32` in **both** `config.py:134` and `infra/ansible/roles/cathedral_eval_worker/tasks/main.yml:9`) helps agent evals, **not** generator rounds.
- **Wave 1 live `100x` sealed batch fork (Dec 30, 08:39 UTC):** Forks get no snapshot/fork guest receipt and `image_digest` is `null` on the create receipt (same-host placement today), so keep `cathedral-eval`'s strict receipt chain untouched and use batch fork in a **separate parallel generator-scoring lane** (merging `#3710` or using existing SN94 credits).
- **Forward-compat (`snp.py:30-56, 227-238`):** Verifier is Genoa-only; Cathedral already supports Milan & Turin TCB layouts.
- **Minor worker polish:** `cathedral.py:385-400` (`delete_room` loops `180s` on `404` instead of treating expired room as deleted like `cathedral-egress-probe.py:309-313`), `runner.py:139` (sleeps after final failed attempt), `config.py:42` (`lifetime_slack_seconds` not env-configurable), `platform.py:66` (`str(None)` -> `"None"` valid base64).
- **Bonus for `ditto-app` cloud computers:** AMD SEV-SNP Linux desktops at `$0.02/hr` (`4x8`, `16.6x` cheaper than E2B/Daytona `$0.3312/hr`) with live `?wait_for_desktop_s=1..30` and screenshot/input APIs (Dec 30 Wave 1).
- *Note on `keep_programs` (in rollout, not live yet):* Applies only to non-root, non-Docker sandboxes; `docker:27-dind` eval/screener rooms remain unaffected.

---

## Verified Production Numbers (Dec 30, 2026)

- **Warm pool:** `1.4s` median / `3.5s` p95 start (`0.03%` failure rate across `3,389` orders, 7d).
- **Sustained proof:** One production workload ran `3,447` sandboxes in 24h with `0` failures (peak `27/min`).
- **Volume:** `208,029` runs in 30d (`242,928` all-time, `8,017` last 24h; combined direct + legacy metering, includes internal tests).

---

## Suggested Split PRs

1. **Tiny P0 PR:** `mode="384"` (`cathedral.py:324`) + `POST /execs` `502/503/504` retry (`cathedral.py:223`) + `404` exit in `delete_room`.
2. **Tiny verifier/cutover PR:** `RESULT_MAX_BYTES` vs `PER_CASE_MAX_BYTES` alignment, optional `exec_start` handling, bounded `delete` retries, operator `requeue` route, and fleet measurement/TCB/image pins.
3. **Tiny cleanup PR:** Replace all 7 `api.polaris.computer` sites with `cathedral.computer` + align `max_rooms` cap in both `config.py` and Ansible if moving toward `64`.
4. **Tiny screener PR (optional):** `cathedral_build.py` `capture == "full"` + `entries[-1]` + `archive_path` receipt guard + optional `SCREENER_CATHEDRAL_DISK_GIB`.
