# Cathedral (SN94) x HeyDitto (SN118): Next-Wave Expansion Proposal

**Status:** Draft proposal for `@Peyton-Spencer` review (docs-only, zero runtime or contract changes)  
**Date:** 2026-12-30  
**Builds on:** `CATHEDRAL.md`, `PROOF.md`, `docs/design/cathedral-eval-offload.md`, `#3708`, `#3709`, `#3710`, `#3817`–`#3828`, `#3864`, `#3918`

---

## Summary

HeyDitto already runs sealed image builds (`CATHEDRAL.md`) and has the `cathedral-eval` offload pipeline merged through `#3918`. With **SN94 Gamma credits already wired**, there is zero new cash outlay needed to unlock four high-leverage wins immediately:

1. **Clear the 21-generator evaluation queue** (`8` places/round, `8–10` day wait) using Cathedral's **new live 100x sealed batch fork API** (shipped Dec 30) plus raising `CATHEDRAL_EVAL_MAX_ROOMS` from `32` toward Platform's `64` ceiling.
2. **Close the three §11 open items in `docs/design/cathedral-eval-offload.md`** (TCB floor alignment, larger disk template to eliminate `9/31` build disk retries, and dedicated-hotel room-hour pricing).
3. **Fix one small config default** spotted during review: `workers/cathedral-eval/ditto_cathedral_eval/config.py` still defaults `CATHEDRAL_API_URL` to the legacy alias `https://api.polaris.computer` instead of canonical `https://cathedral.computer`.
4. **Optional product expansion for `ditto-app` cloud computers:** AMD SEV-SNP Linux desktops at `$0.02/hr` (`4x8`, `16.6x` cheaper than E2B/Daytona `4x8` at `$0.3312/hr`) with live screenshot/input APIs and `wait_for_desktop_s` shipped Dec 30.

---

## 1. Clear the Generator & Stage-1 Queue (Using Existing Credits)

In `#118` (Dec 29–30), generator uploads reopened with **21 generators queued** at **8 places per daily round** (`8–10+` day wait) and several-day lags on T1 on/off checks.

**What just went live on Cathedral (Wave 1, Dec 30, 08:39 UTC, ON for every account):**

- **Sealed batch fork (up to `100` copies of one snapshot in a single API call):** Snapshot a pinned `dittobench-api` room once and fork concurrent evaluation rooms in one call instead of booting cold rooms sequentially (same-host snapshot placement today; cross-machine snapshot forks are in active build).
- **Desktop create-ready wait (`?wait_for_desktop_s=1..30`):** Eliminates client polling loops where desktop environments are used.
- **Desktop screenshot + mouse/keyboard API (all accounts):** Programmatic visual checks and computer-use loops without extra per-account flags.
- **`desktop_starting_status=true`:** Honest boot progress instead of ambiguous startup states.

**Suggested next step for SN118 (zero contract breakage):**

- Keep `workers/cathedral-eval/ditto_cathedral_eval/cathedral.py`'s strict receipt sequence (`create -> file_put -> exec -> file_get x2 -> delete`) completely unchanged for weight-eligible agent scoring.
- Add an **optional parallel generator-scoring lane** (shadow-first, default-off) that forks from a single pinned generator-scorer snapshot via batch fork and raises `CATHEDRAL_EVAL_MAX_ROOMS` from `32` toward Platform's `64` cap once shadow checks stay green.
- Because SN94 Gamma routing and credits are already in place (`#3710`, `#3918`), you can run a full 21-generator burst trial on existing credits before committing any new budget.

---

## 2. Close §11 Open Risks in `docs/design/cathedral-eval-offload.md`

Reading `docs/design/cathedral-eval-offload.md` §11 and `PROOF.md` against our current fleet:

| §11 Item | Current Observation in Repo | Proposed Joint Action |
|---|---|---|
| **TCB floor mismatch** | `c46-sealed-2` reported SNP SVN `28` (`LAUNCH_TCB 0x0f`) while `#3709` checked `snp >= 30` | Pull exact live attestation reports from our updated hotel fleet, agree the AMD SEV-SNP bulletin floor together, and record the approved measurement + TCB tuple in Backroom before `cutover`. |
| **Disk exhaustion (`9/31` builds)** | `PROOF.md` hit disk limits on `sealed-4x8` during `docker:27-dind` builds | Offer a larger-disk dedicated template for `dittobench-api` and `docker:27-dind` builds so disk-related retryable failures drop to zero. |
| **Dedicated hotel pricing** | Price per room-hour noted as unknown in §11 | Dedicated hotel billing is currently in active review on our side (draft, not yet live). Share a concrete dedicated-hotel monthly/room-hour quote alongside Gamma credit burn rate once you confirm desired room count and disk size. |
| **Private datasets / operator visibility** | §11 keeps private datasets out until sealed secrets protect the dataset key | Pair with our sealed-secrets path and `X-Cathedral-Team` isolation (`#3864`) for private-dataset evaluation rounds; keep non-private/public suites on the fast path today. |

*Note on `keep_programs` (in rollout, not live yet):* Our upcoming default-ON `keep_programs` change applies only to non-root, non-Docker sandboxes. Docker/DinD rooms used by `cathedral-eval` and the screener remain untouched.

---

## 3. Small Code Cleanups Spotted in Review

1. `workers/cathedral-eval/ditto_cathedral_eval/config.py` defaults `CATHEDRAL_API_URL` to the legacy alias `https://api.polaris.computer`. Worth updating to the canonical `https://cathedral.computer` in a tiny follow-up PR (happy to send that separately once you prefer).
2. `workers/cathedral-eval/ditto_cathedral_eval/config.py` caps `CATHEDRAL_EVAL_MAX_ROOMS` at `32` while `#3918` notes Platform already supports up to `64`. Raising this ceiling is optional and only needed once parallel generator scoring or peak PoPI queues exceed 32 concurrent rooms.

---

## 4. Bonus Option: Cloud Computers for `ditto-app`

`ditto-app` already positions cloud computers alongside local-first chat and long-term memory. If you want an attested, low-cost Linux desktop backend for user agents:

| Spec | Cathedral List Rate | E2B / Daytona List Rate | Gap |
|---|---:|---:|---:|
| `2 vCPU / 4 GiB` sandbox | **`$0.01/hr`** | `$0.1656/hr` | **`16.6x` lower** |
| `4 vCPU / 8 GiB` desktop | **`$0.02/hr`** | `$0.3312/hr` | **`16.6x` lower** |

- **Hardware isolation:** AMD SEV-SNP confidential VMs with signed execution receipts (neither E2B nor Daytona offers SEV-SNP attestation).
- **Wave 1 live now:** `?wait_for_desktop_s=1..30`, screenshot API, and mouse/keyboard control API enabled for every account.
- **Next site release (in review, not live yet):** H.264 + Opus desktop viewer upgrade.

---

## Verified Cathedral Production Numbers (as of Dec 30, 2026)

- **Warm pool start speed:** `1.4s` median / `3.5s` p95, `0.03%` failure rate across `3,389` orders (7-day window).
- **Sustained throughput proof:** One production workload ran **`3,447` sandboxes in 24 hours with `0` failures** (peak `27/min`).
- **Overall volume:** **`208,029` runs in the last 30 days** (`242,928` all-time, `8,017` last 24h; combined direct + legacy metering, includes internal tests).

---

## Suggested 3-Step Next Move

1. Confirm whether you want to test the **100x batch fork** lane on the `21`-generator backlog using existing SN94 Gamma credits.
2. Confirm target **disk size, room count, and TCB floor** for the dedicated hotel so we can send exact room-hour pricing and verify live attestation reports together.
3. Let us know if you want a separate 1-line PR updating `CATHEDRAL_API_URL` default from `api.polaris.computer` to `cathedral.computer` (and bumping `CATHEDRAL_EVAL_MAX_ROOMS` if helpful).

Nothing in this PR changes runtime behavior, validator contracts, or billing settings.
