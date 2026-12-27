# Validator Source-Free Screened-Image Rollout (SN-522)

Platform can stop serving miner source tarball URLs to validators once the
serving fleet advertises verified source-free execution
(`capabilities.scorer_benchmarks.source_free_screened_images = true` with
`status = "fresh_verified"`).

## Configuration

| Environment variable | Default | Meaning |
| --- | --- | --- |
| `DITTO_VALIDATOR_REQUIRE_SOURCE_FREE_SCREENED_IMAGES` | `false` | When `true`, Platform refuses new scoring and confirmation tickets to validators that do not advertise `fresh_verified` `source_free_screened_images=true` and never mints or returns a source tarball `download_url` on validator artifact routes. |

With the flag **off** (`false`, the default):

- Ticket issuance, fleet health, capacity, and artifact routes behave identically
  to prior releases: validators advertising `fresh_verified`
  `source_free_screened_images=true` already receive image-only responses
  (`download_url=null`), while older validators continue receiving source URLs.
- Screener, admin, miner, and public artifact routes are never affected by this
  flag in either state.

With the flag **on** (`true`):

1. **Ticket issuance fails closed with HTTP `426 Upgrade Required`** (or `428`
   when a heartbeat is absent/stale) on `POST /api/v1/validator/job`,
   `POST /api/v1/validator/top5-confirmation-job`,
   `POST /api/v1/validator/generator-round/job`,
   `POST /api/v1/validator/v9-confirmation/job` (new leases only; an
   already-issued confirmation lease remains resumable), and
   `POST /api/v1/admin/benchmark-canary` for any validator that does not
   advertise `fresh_verified` `source_free_screened_images=true`.
   This prevents non-source-free validators from burning quorum slots, retry
   attempts, or inference grants on runs their scorer cannot execute, and makes
   every refusal immediately visible in `get_validator_request_outcomes`
   (`http_426` with `last_detail`).
2. **Validator artifact routes never serve source tarballs:**
   `GET /api/v1/validator/agent/{agent_id}/artifact` and
   `GET /api/v1/validator/v9-confirmation/bundle/{bundle_id}/artifact` never
   presign or return `download_url` (always `download_url=null` when a screened
   image is present, recording `served_source=false` in `artifact_fetch_audit`;
   HTTP `409 Conflict` if no screened image exists).
3. **Fleet health and capacity stay honest (no "green fleet, failing runs"):**
   - `GET /api/v1/public/validators` and Backroom `get_validator_fleet` expose
     `require_source_free_screened_images`, per-validator
     `source_free_screened_images` and `scorer_benchmarks_status`, plus
     `serving_count` / `source_free_serving_count`. When enforcement is on, any
     validator lacking verified source-free support rolls up to
     `health = "critical"` with an explicit `health_reasons` entry.
   - `GET /api/v1/admin/validator-capacity` and Backroom
     `get_validator_capacity` report `serviceable_slots = 0` and slot unusable
     reason `source_free_required` for those validators.

## Rollout Procedure

1. **Measure fleet capability adoption** via Backroom `get_validator_fleet`:
   - Check `source_free_summary`, `source_free_serving_count`,
     `online_source_free_serving_count`, and `rollout.source_free_screened_images`.
   - Confirm every serving validator reports
     `source_free_screened_images: true` with `scorer_benchmarks_status: "fresh_verified"`.
2. **Measure historical source-tarball fetches** via Backroom
   `get_validator_artifact_fetch_summary` (default 30-day window, max 90 days):
   - Inspect `served_source_true_count`, `by_endpoint`, and `by_validator`
     (truncated hotkey prefixes + keyed hashes).
   - Remember `absence_proves_no_fetch` is `false` because `artifact_fetch_audit`
     is fail-open.
3. **Flip the flag in production** (operator action only):
   - Set `DITTO_VALIDATOR_REQUIRE_SOURCE_FREE_SCREENED_IMAGES=true` on Platform
     API and restart.
4. **Post-flip verification**:
   - Confirm `get_validator_fleet` shows
     `require_source_free_screened_images: true` and no unexpected `critical`
     validators.
   - Confirm `get_validator_request_outcomes` shows no unexpected `http_426`
     spikes from active validators.
   - Confirm `get_validator_artifact_fetch_summary` records zero new
     `served_source=true` validator fetches after the flip timestamp.

## Security Limit

Disabling validator source tarball URLs removes only the raw `.tar.gz` archive
from validator artifact fetches. The screened container image still carries the
miner's built code (including plain source files for interpreted harnesses).
Preventing unreleased miner code from reaching external validator hosts
completely requires the central-scorer architecture (tracked under SN-523
through SN-526).
