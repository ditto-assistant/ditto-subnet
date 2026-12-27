# Production deployment

Production runs as the `ditto-screener` systemd unit on isolated GCE VMs: the
long-lived `ditto-screener-prod` host plus any instances of the autoscaled
screener fleet (a managed instance group sized by screening-queue depth; see
the infra repository's `docs/screener-scaling.md`). GitHub Actions
authenticates to GCP with Workload Identity Federation, discovers every
production screener by label (`env=prod`, `role=screener` or
`role=screener-fleet`), copies the updater over IAP, and deploys the exact
tested commit to each. The updater keeps the old process running through fetch
and dependency sync, installs the repository-owned systemd unit, restarts only
after the checkout is ready, verifies three consecutive systemd plus
authenticated read-only policy preflight checks, and rolls back both the code
and unit if the new process is not healthy. Instances younger than 15 minutes
are skipped: they are still executing first-boot bootstrap and converge to
`origin/main` on their own, and the five-minute scheduled run then brings them
to the exact deployed commit.

## Fleet instance bootstrap

Autoscaled instances provision themselves with zero manual steps. The GCE
instance template's startup script (owned by the infra repository) fetches the
read-only repository deploy key from Secret Manager, clones this repository,
and executes `scripts/bootstrap-screener.sh`, which:

1. installs Docker, uv, and the `deploy` service user, mirroring the pet VM's
   layout exactly (`/opt/ditto/screener`, `deploy:ditto`, protected
   `screener.env`);
2. materializes the worker secrets from Secret Manager — writing the signing
   mnemonic to a mode-0600 file referenced by `SCREENER_MNEMONIC_FILE`
   (`/opt/ditto/secrets/screener.mnemonic`) rather than exporting
   `SCREENER_MNEMONIC` into the process environment, plus the platform bearer
   token (values never appear in logs or instance metadata);
3. hands off to `scripts/update-screener.sh` pinned to the checkout's HEAD, so
   first boot passes the same health verification as every subsequent deploy.

## Per-node enrollment and capability-scoped tokens

Federated screener nodes enroll once with a one-time bootstrap token via
`SCREENER_NODE_CREDENTIAL_FILE` (for example `/opt/ditto/screener/state/node.json`,
persisted atomically with mode `0600`). During enrollment
(`POST /api/v1/screener/nodes/register`) and rotation
(`POST /api/v1/screener/nodes/refresh`), Platform issues:

- a per-node master `api_token` (used to authenticate `/nodes/refresh` and as a
  rolling-upgrade fallback when a capability token is absent), and
- capability-scoped bearer tokens (`capability_tokens`) split across `queue`,
  `download`, `verdict`, `image_upload`, and `heartbeat`.

`PlatformClient` sends the exact capability token for each Platform route
(`queue` for polling/claims/review settings, `download` for artifacts and
lineage packets, `verdict` for signed verdicts/receipts/telemetry/canary
completions, `image_upload` for multipart screened-image uploads, and
`heartbeat` for fleet heartbeats), while continuing to authenticate
`/nodes/refresh` with the per-node master `api_token`. When Platform omits or
returns an empty `capability_tokens` map during a rolling rollout, the worker
falls back cleanly to `api_token`.

On `401` or `403` from `/nodes/refresh` (revoked or unauthorized node), the
worker raises `PlatformAuthUnavailable` immediately instead of retrying in a
loop.

Enrolled nodes keep their sr25519 signing mnemonic inside the mode-0600
`SCREENER_NODE_CREDENTIAL_FILE` and load it directly into memory in
`load_screener_keypair`; `apply_node_credential` never copies the mnemonic into
`os.environ` (and strips any inherited `SCREENER_MNEMONIC` variable).

Legacy GCE fleet instances that have not yet migrated to per-node enrollment
still share a single allowlisted screener identity. The platform's lease claims
are safe under concurrency (`SKIP LOCKED` row claims, one running attempt per
submission, 45-minute lease expiry), so a fleet drains the queue without
coordination.

Scale-in note: instance deletion grants only ~90 seconds of shutdown, so an
in-flight build on a scaled-in instance is killed rather than drained
(`TimeoutStopSec` applies to operator stops, not GCE deletions). The platform
re-queues the interrupted submission when its lease expires; the autoscaler is
configured to scale in at most one instance per 20 minutes to bound this.

## Required GitHub secrets

Repository or `prod` environment secrets:

- `GCP_WIF_PROVIDER`: Workload Identity Provider resource name. Trust only this
  private repository and its `prod` environment.
- `GCP_SCREENER_DEPLOY_SA`: dedicated deploy service-account email. Grant only
  IAP tunnel, instance listing/lookup, and SSH access to the production
  screener instances (the fleet's instances are ephemeral, so these are
  project-level `compute.viewer`, `iap.tunnelResourceAccessor`, and
  `compute.osAdminLogin` rather than per-instance grants).
- `RELEASE_TOKEN`: fine-grained token or GitHub App token scoped only to this
  repository's contents, used for semantic-release commits, tags, and releases.

The production host additionally needs a private half of a read-only deploy key
in the deploy user's SSH configuration. Register only its public half as the
read-only `DITTO_SCREENER_REPO_DEPLOY_KEY` deploy key on this repository.

Runtime secrets stay in `/opt/ditto/screener/screener.env` or protected files on
the VM:

- `SCREENER_NODE_CREDENTIAL_FILE`: preferred mode-0600 rotating credential store
  for enrolled nodes (holds the per-node `api_token`, `capability_tokens`, and
  signing `mnemonic` on disk without exporting the mnemonic into `os.environ`).
- `SCREENER_MNEMONIC_FILE`: preferred mode-0600 (or stricter, no group/other
  permissions) signing mnemonic file for non-enrolled/manual nodes (for example
  `/opt/ditto/secrets/screener.mnemonic`). The worker refuses files readable by
  group or others on POSIX.
- `SCREENER_API_TOKEN`: bearer token shared with the platform API (for
  non-enrolled nodes; enrolled nodes populate it from `node.json`).
- `SCREENER_WALLET_NAME` and `SCREENER_WALLET_HOTKEY`: optional host bittensor
  wallet signing source.
- `SCREENER_MNEMONIC`: deprecated legacy env-var fallback (logs a deprecation
  warning at startup; avoid in production so child processes cannot inherit the
  signing key).
- The file referenced by `SCREENER_GH_TOKEN_FILE`, when needed. Its token gets
  read-only contents access to only the private dependency repository.
- `SCREENER_AUDIT_SEED`, when the private random-control module is enabled.
- The protected files referenced by `SCREENER_POLICY_MANIFEST_FILE`, private
  module `feed_path`/`pack_path` values, and `SCREENER_REVIEW_JOURNAL_FILE`.
- `SCREENER_STATIC_PREFLIGHT_AUDIT_FILE`, when static preflight v2 runs in
  `shadow`; the service creates and repairs the journal and its parent to
  mode 0600 and 0700 respectively, and rejects symlink targets.
- `SCREENER_REVIEW_INFERENCE_PROVIDER`: `openrouter` (default) or `ditto`. Every
  private review layer (L1 Luna, L2 Sol, L3 Sol, L4 GLM) calls the same
  OpenAI-compatible gateway: `/chat/completions` for L1 and L4, `/responses`
  for L2 and L3. `ditto` is Ditto Inference
  (https://developer.heyditto.ai/endpoints): create one endpoint, add model
  routes for `openai/gpt-6-luna`, `openai/gpt-6-sol`, `openai/gpt-6.1-terra`,
  `openai/gpt-6.1-sol`, `z-ai/glm-5.2`, and `z-ai/glm-5.3-flash` (requested ids stay as the signed
  review evidence records them), and store its `ditto_inf_` key in the key
  file below. `SCREENER_SOURCE_REVIEW_BASE_URL` overrides the provider default
  (`https://inference.heyditto.ai/v1` for `ditto`, `https://openrouter.ai/api/v1` for
  `openrouter`). Under `ditto` the worker sends only the bearer token — no
  OpenRouter attribution or metadata headers, no `provider` routing block,
  and no `models` failover chain; the endpoint's model routes take that role,
  and reported cost falls back to the catalog estimate.
- `SCREENER_SOURCE_REVIEW_API_KEY_FILE`: mode-0400 review-gateway key file
  (OpenRouter or Ditto Inference, matching the provider above) readable
  only by the screener service user. On the Hetzner fleet the secret agent
  materializes it from Secret Manager `validator-openrouter-key`; a node moving
  its review layers to Ditto Inference points
  `screener_fleet_source_review_secret_id` at
  `screener-review-ditto-inference-key` (Terraform `screener.tf`) instead, so
  the validators' shared OpenRouter secret is never rotated for the screener. The default reviewer model is
  `openai/gpt-6-luna`; every request enforces ZDR and denies data collection.
  Optional escalation uses `openai/gpt-6-sol` for L2 and the independent L3
  clearance critic; Platform review-settings revisions may select
  `openai/gpt-6.1-terra` ($1/$5 per million tokens) or `openai/gpt-6.1-sol`
  ($2/$10, $4/$15 once one request reaches 272k prompt tokens) for either
  layer. Both support tools, `tool_choice`, reasoning effort and a 128k
  completion cap on OpenRouter (catalog as of 2026-11-03). There is no
  `openai/gpt-6.1-luna`; L1 stays on `openai/gpt-6-luna`. The L2/L3
  `timeout_seconds` stage budget accepts up to 3600 s; the attempt's hard
  lease lifetime grows with it (L1 + L2/L3 [+ court] budgets + 45 min). L2 retains a GLM model fallback for upstream routing failures and all
  layers allow OpenRouter provider failover, sorted for throughput. They reuse
  the same protected key file.

Never place any secret value, private challenge, private risk rule, or raw
artifact evidence in source, workflow arguments, logs, or PR text.

## Report-only v13 canaries

Backroom's `schedule_l2_report_canary` accepts an exact agent UUID, source
attempt UUID, artifact SHA, expected status and score count, and target Hetzner
node. `runMode: source_only` remains the default: it runs L1/L2/L3 on a
separate lease with L2 in shadow mode and intentionally skips runtime
challenges. Its top-level decision follows L1, so judge the paid review from
the persisted `l2` finding and clearance fields.

`runMode: full_runtime` additionally builds and serves the exact artifact in an
isolated Docker namespace and runs the private behavioral checks through the
same gate. It applies L2 in an isolated `enforce_preview`: the reported decision
now exercises the same source-clearance path as an authoritative attempt,
while the report retains the applied L2 result. Platform admits this mode only
after a capable worker release is reported on a fresh heartbeat. The report
records `challenge_status` as
`not_run`, `inconclusive`, or `completed`, plus bounded challenge evidence codes
and the gate's decision. The full-runtime report also includes the bounded L1
finding so an L1/L2 disagreement can be reviewed. Neither mode publishes an
image, posts a screening verdict, changes scores, or clears a quarantine. A
completed challenge is an
observation; inspect its codes and the source finding before concluding that
either labeled control passed. Keep adjudicator authority off until the paired
full-runtime controls and their exact identities are reviewed.

A canary runs under the claiming node's effective review settings unless it is
scheduled with `reviewSettingsRevision`. To test a different posture, write it
with `apply_screener_review_settings` to scope `l2-report-canary` or
`l2-report-canary-<name>` and pass that revision when scheduling. Platform
never resolves those scopes as a worker's posture, even for a node or worker
named inside the namespace, so the posture never reaches production screening.
Platform refuses a pin whose scope is `*`, `bootstrap`, a node, a worker, any
other name, or a live screener identity, and refuses `mode: inherit`. Backroom
sends a pinned schedule on its own route, so a Platform build that predates
pins refuses it and queues nothing rather than queueing it unpinned. It leases
a pinned canary only to a worker that declares pin support, sizes the lease
from the pinned timeouts, and stamps the pinned revision as the canary's
`settings_revision`. The worker fetches that exact revision and applies it to
the canary's own gate only; its primary gate and next production claim keep the
node posture. A revision that no longer matches its stamp ends the canary as
`incomplete` with `review-settings-pin-drift` at claim, or
`review-settings-override-mismatch` / `review-settings-override-unavailable`
on the worker. Never write a node or worker scope for a canary experiment:
production attempts on that node resolve it as soon as admission reopens.

## Policy v7 rollout

1. Merge and deploy the platform protocol pin first. Existing v6 workers stop
   claiming because the queue advertises required policy version 7. Existing
   submissions and accepted validator scores are preserved.
2. Deploy the v7 worker. The updater materializes `validator-openrouter-key`
   from Secret Manager into a mode-0400 file and verifies that the platform
   requires the installed worker policy before declaring deployment healthy.
3. Verify a baseline pass, a quarantine path, signed results, heartbeats, and
   cache maintenance. Let any old-worker lease finish or expire; late or
   conflicting results remain rejected.
4. A protected private manifest remains an optional, reversible operator
   override. Timing and random-control selectors never terminally reject.

At every step, late, expired, conflicting, wrong-policy, wrong-agent, and
wrong-signer verdicts remain rejected. Existing waiting-validator/evaluating
rows, prior score receipts, screening history, and active leases are untouched.

## Cache and disk maintenance

Disk is bounded by two cooperating layers:

1. **Docker daemon builder GC** (`deploy/daemon.json`, installed by the
   updater; Docker restarts only when the file changes): BuildKit enforces the
   40 GB cache budget continuously, per build, so a heavy screening burst (for
   example a policy-rescreen wave that rebuilds every submission in a day)
   cannot outrun the scheduled pass. The budget is sized so that identical
   resubmissions and requeued re-screens keep hitting the layer cache
   (sub-second rebuilds) across at least a day of throughput: at 12 GB the
   cache sat pinned at its cap and evicted layers faster than the platform's
   ~45-minute re-screen cycle brought the same source back.
2. **Updater backstop**: every scheduled run (five minutes) performs bounded
   garbage collection at most once per hour — `docker builder prune
   --keep-storage` with NO age filter (an age filter exempts exactly the
   burst-created cache that overruns the budget), dangling-image pruning after
   a week, and in-place truncation of the service log above 64 MB. Tunables
   are `SCREENER_CACHE_GC_INTERVAL_SECONDS` and `SCREENER_CACHE_KEEP_STORAGE`.
Running containers and referenced images are never pruned.
