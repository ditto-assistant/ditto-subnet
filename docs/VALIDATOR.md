# Validator operations (SN118)

A validator leases miner submissions, scores them in an isolated local sandbox,
publishes signed results, and sets weights on Finney. Production runs the
validator from an immutable GHCR digest with the repository's cooperative
updater; building from source is a fallback when the release channel is
unavailable.

## Contents

- [What runs](#what-runs)
- [Requirements](#requirements)
- [First deployment](#first-deployment)
- [Verify health](#verify-health)
- [Upgrade and operate](#upgrade-and-operate)
- [Automatic full-stack updates (recommended)](#automatic-full-stack-updates-recommended)
- [How scoring and weights work](#how-scoring-and-weights-work)
- [Optional observability](#optional-observability)
- [Development](#development)

## What runs

The root Docker Compose stack starts four services:

| Service | Purpose |
| --- | --- |
| `ditto-subnet` | Leases work, signs scores, and computes weights. |
| `dittobench-api` | Scores submissions. |
| `sandbox-docker` | Isolated nested Docker daemon that runs miner containers. |
| `pylon` | Submits weights with the validator wallet. |

For v7 and v8, each ticket routes chat and the locked 768-dimensional embedding
operation through `dittobench-api` to the platform-owned inference profile. No
provider credential is installed on the validator or exposed to a miner
container.

The validator is stateless: the queue and score ledger live on the platform,
and Pylon keeps in-flight weight state in a named volume. The platform screens
every submission before it reaches validators and ships a verified pre-built
Docker image with it, so your host normally does not compile miner code.

Every miner container runs with strict CPU, memory, PID, capability, seccomp,
and egress limits. The stack advertises eight full-run slots — the protocol
maximum — and the platform decides how many of them actually receive tickets, so
the concurrency your host runs is an operator setting on the platform, not a
value you edit here. Advertising the maximum is what lets the platform's cap be
the single fleet-wide lever: it can narrow an advertised eight down to any value
in `[1, 8]` within seconds and with no release, but it can never widen past what
you advertise.

**Disk is the binding constraint, not memory.** Each concurrent run adds a miner
sandbox carrying its own image and writable layer, and those accumulate; the
3 GiB per-sandbox figure is a memory *cap*, not steady-state usage. Production
validators run 3-4 concurrent benchmarks at 15-20% memory while sitting at 80-90%
disk, so size the disk first:

| `VALIDATOR_BENCHMARK_CAPACITY` | Free disk | Host RAM |
| --- | --- | --- |
| 8 (default) | 160 GB | 32 GB |
| 6 | 120 GB | 24 GB |
| 4 | 80 GB | 16 GB |
| 2 | 40 GB | 8 GB |

The RAM column is headroom for the worst case where every sandbox reaches its cap
at once; a host that is comfortably under it in practice is normal and not a sign
you can skip the disk.

**A full disk costs far more than advertising fewer slots.** A validator whose
heartbeat reports disk at or above the platform's `disk_percent_ceiling` is held
to a *single* slot until it recovers — so a host that advertises eight and then
fills its disk ends up serving one, which is strictly worse than having
advertised four. If you cannot give the stack the disk in the table above, set
`VALIDATOR_BENCHMARK_CAPACITY` to match what you can.

If you need more throughput but are near a memory or disk ceiling, raise the
*within-run* parallelism instead (`VALIDATOR_V7_CASE_CONCURRENCY`,
`VALIDATOR_V7_EMBEDDING_CONCURRENCY`) — those add no sandbox.

The validator also gates itself. At or above `VALIDATOR_DISK_PERCENT_CEILING` or
`VALIDATOR_MEMORY_PERCENT_CEILING` (95% each by default) it stops claiming new
tickets and reports `admission=resource_constrained` in its heartbeat, so the
fleet view shows a validator that is healthy and deliberately idle rather than
one that has quietly gone missing. Benchmarks already running are unaffected --
they finish and report -- and claiming resumes on its own as soon as a later
sample reports headroom. The platform gates the same readings independently from
its side, so an overloaded host is refused work even if it asks.

## Requirements

- A dedicated **non-root** operator account that owns the repository checkout,
  wallet directory, updater state, and Docker access. Clone the repository under
  that account's home directory (for example, `/home/ditto-ops/ditto-subnet`),
  never under `/root`, and do not run the deployment or updater commands from a
  root login shell. Use `sudo` only for the explicitly documented host-level
  installation commands.
- Linux x86-64 with at least 4 vCPU, 160 GB free disk, and 32 GB RAM to serve
  the default eight slots. Disk is the constraint that binds in practice; see
  the sizing table above to run a smaller host.
- Docker Engine, Buildx, and the Docker Compose plugin v2 or newer, including
  v5. Docker must start at boot.
- Git and `flock` from util-linux.
- A local Bittensor wallet whose hotkey is registered on Finney SN118 and has a
  validator permit.
- Outbound access to Finney, the Ditto platform, and GHCR (anonymous pull of the public
  `ghcr.io/ditto-assistant/ditto-subnet-validator` package).

Python and `uv` are only required for development.

## First deployment

For the Terraform-owned production GCP host and its coldkey-isolated hotkey
swap, follow [the GCP production validator runbook](../infra/docs/validator-gcp-production.md).
That path provisions a private Shielded VM and bootstraps an authenticated
managed stack directly; it does not use the source-build steps below.

Log in as the dedicated non-root Docker operator. The preflight below must pass
before you clone the repository or create any validator files. Do not use
`sudo git clone`, `sudo -i`, `su -`, `/root/ditto-subnet`, or a root-owned
checkout: those layouts split ownership between the running validator and the
transactional updater, which can leave updater state unreadable and make future
releases fail or report misleading status.

Clone the repository under the operator's home directory and create the one
environment file used by Compose:

```sh
test "$(id -u)" -ne 0 || {
  printf '%s\n' 'error: run validator setup as a dedicated non-root Docker operator' >&2
  exit 1
}
docker info >/dev/null
cd "$HOME"
git clone https://github.com/ditto-assistant/ditto-subnet
cd ditto-subnet
test "$(id -u)" -eq "$(stat -c '%u' .)"
cp .env.example .env
openssl rand -base64 32
```

Put the generated value in `PYLON_TOKEN`, then fill these values in `.env`:

| Env | Value |
| --- | --- |
| `VALIDATOR_HOTKEY` | Public SS58 address of the permitted validator hotkey. |
| `VALIDATOR_WALLET_NAME` | Coldkey directory under `~/.bittensor/wallets`. |
| `VALIDATOR_WALLET_HOTKEY` | Hotkey file inside that wallet. |
| `PYLON_TOKEN` | Random token generated above. |
| `VALIDATOR_BENCHMARK_CAPACITY` | Full-run slots this host advertises, `1`-`8`. Leave unset to take the compose default of `8` (the protocol maximum) so the platform's cap is the only lever; the platform decides how many are actually used. Set `4` on a 16 GB host — see the sizing table. |
| `VALIDATOR_LONGMEM_CAPACITY` | LongMemEval confirmation slots, `0`-`4` and at most half of `VALIDATOR_BENCHMARK_CAPACITY` rounded up. Leave unset to derive it (`8` → `4`, `4` → `2`); `0` disables the lane. |
| `VALIDATOR_DISK_PERCENT_CEILING` | Stop claiming tickets at or above this disk usage (default `95`). `0` disables; otherwise a multiple of 5 in `[50, 100]`. |
| `VALIDATOR_MEMORY_PERCENT_CEILING` | Same, for memory (default `95`). |
| `VALIDATOR_CPU_PERCENT_CEILING` | Same, for CPU. Defaults to `0` (disabled) -- a pinned CPU is a working benchmark host, not a failing one. |
| `VALIDATOR_HOST_MEMORY_RESERVE_MIB` | Host memory held back from harness caps (default `1024`). The worker offers at most `(host RAM - reserve) // live harness cap` benchmark slots, and always at least one when the host has the cap plus 1 GiB. At the 2048 MiB cap, 8 slots (the per-validator maximum) need 17,408 MiB: a nominal 8 GiB host admits 3, 16 GiB admits 7, and 32 GiB or more admits all 8; the operator's per-validator slot cap still applies. The cap in force is `sandbox_memory_limit_mib` on `GET /api/v1/public/validators`. Platform never lets the generator-round reservation take a host's only healthy slot. See [RUNTIME-ENVELOPE.md](RUNTIME-ENVELOPE.md). |
| `DITTOBENCH_REQUIRE_TICKET_INFERENCE` | Keep `true`; v7/v8 scoring fails closed without a ticket session. |
| `VALIDATOR_INFERENCE_PROXY_REQUIRED` | Keep `true`; the validator must not claim work without the platform proxy. |

The example selects Finney, SN118, and the production platform. For local
testing, change both the platform and chain settings in a separate `.env`.

The wallet remains on the host and is mounted read-only. The loaded hotkey must
exactly match `VALIDATOR_HOTKEY`. Never put a mnemonic in `.env`, never commit
`.env`, and never run two validator stacks with the same hotkey.

Resolve the release channel to the exact digest that will run:

```sh
IMAGE=ghcr.io/ditto-assistant/ditto-subnet-validator
docker pull "$IMAGE:compat-2"
DIGEST="$(
  docker image inspect \
    --format '{{ range .RepoDigests }}{{ println . }}{{ end }}' \
    "$IMAGE:compat-2" |
    awk -v prefix="$IMAGE@" 'index($0, prefix) == 1 { print; exit }'
)"
test -n "$DIGEST"
printf '%s\n' "$DIGEST"
```

Stop if the pull or digest check fails. Do not substitute a mutable tag or an
unpromoted image; use the [source-build fallback](#development) until the
channel is available.

Start the three sidecars, then start only the digest-pinned validator:

```sh
./scripts/validator-compose.sh config --quiet
./scripts/validator-compose.sh up -d --build --wait --wait-timeout 180 \
  pylon sandbox-docker dittobench-api
DITTO_SUBNET_IMAGE="$DIGEST" \
  ./scripts/validator-compose.sh up -d --no-deps --no-build --pull never \
  ditto-subnet
./scripts/validator-compose.sh logs --since 10m ditto-subnet
```

After the validator reports a fresh platform-accepted heartbeat, enter managed
mode with the supervised stack migration in
[Automatic full-stack updates (recommended)](#automatic-full-stack-updates-recommended).
Perform it during a window with no live ticket; never interrupt a running
benchmark to enter managed mode.

## Verify health

```sh
./scripts/validator-compose.sh ps
./scripts/validator-compose.sh logs --since 10m ditto-subnet
curl -fsS https://platform-api.heyditto.ai/health
./scripts/validator-stack-auto-update.sh status
```

All four services should be `Up`; `sandbox-docker` and `dittobench-api` should
be healthy. An idle validator may log
`scoring sweep complete: 0 agent(s)`. That is normal when the queue is empty.

Production acceptance also requires:

- platform health reports `db: ok` and `chain: ok`;
- the hotkey has a validator permit on SN118;
- sweeps complete without recurring platform, scorer, or Pylon errors;
- the on-chain last-update block advances after a weight submission; and
- the public validators endpoint lists the hotkey online.

## Upgrade and operate

In managed mode, the stack updater performs every upgrade — the validator and
all three sidecars are replaced together as one transaction. Do not use direct
`docker compose`, a second supervisor, or manual restarts; those paths can
replace a reviewed digest or interrupt leased work. The host launcher scripts
are outside the signed bundle, so keep the repository checkout on the reviewed
release with `git pull --ff-only`.

Useful commands:

```sh
./scripts/validator-compose.sh ps
./scripts/validator-compose.sh logs -f ditto-subnet
./scripts/validator-compose.sh logs --since 10m sandbox-docker
./scripts/validator-compose.sh logs --since 10m dittobench-api
./scripts/validator-compose.sh logs --since 10m pylon
./scripts/validator-stack-auto-update.sh status
```

### Stale scorer image

`docker compose up` reuses an image whenever one already exists. On a
source-built stack, when the checked-out monorepo revision of in-tree
`services/dittobench-api` (or `research/dittobench-datagen`) moves, a plain `up`
therefore recreates the scorer container with the **new** revision's environment
on top of the **old** binary. The scorer then reports a source revision it was
never built from, the validator's identity check passes, and the validator
silently serves an outdated benchmark set — it stops advertising the active
benchmark version, so submissions needing k=3 quorum hang instead of failing.

Two things prevent that now.

1. `scripts/validator-compose.sh` records the in-tree component revision it last
   built (`git log -1 --format=%H -- services/dittobench-api
   research/dittobench-datagen`). When a command that can start containers runs
   against a **different** component revision, it forces
   `docker compose build --pull dittobench-api` and replaces that container
   before running your command. If the source-built stack is live, the wrapper
   first asks the validator to drain and waits for every active benchmark and
   weight update to finish; it resumes only after the rebuilt scorer is serving.
   An unchanged component revision does nothing, so
   restarts stay fast and work without network access. A failed rebuild stops
   the command instead of starting the previous image.
2. The validator refuses to call a scorer verified unless its identity is
   proven by the running binary. `dittobench-api` links its revision in at build
   time and reports where the value came from (`source_revision_origin`), plus
   whether the binary and the environment disagreed
   (`source_revision_mismatch`). With
   `VALIDATOR_SCORER_REQUIRE_BINARY_PROVENANCE=1` — set in `docker-compose.yml`
   alongside the build-time stamping args — a revision
   that is merely asserted by the environment is treated as an unrebuilt image.
   That is exactly the evidence that lied during the incident.

A validator in that state logs `scorer_image_stale`, reports
`capabilities.scorer_benchmarks.status = identity_mismatch` and
`stack_health.dittobench_api.health = identity_mismatch`, and advertises
no benchmark versions. It keeps heartbeating and never crash-loops, so the fault is
visible on the dashboard rather than hidden behind a green validator.

On a managed stack the next stack update replaces the scorer with the released
GHCR digest from the signed descriptor, so no manual rebuild is needed. On a
source-built install, rebuild in-tree `services/dittobench-api` from the
checked-out monorepo revision during a supervised window with no live lease. The
Compose wrapper detects the moved component revision and rebuilds before it runs
your command:

```sh
git pull --ff-only
./scripts/validator-compose.sh config --quiet
./scripts/validator-compose.sh up -d --build --no-deps --wait \
  --wait-timeout 180 dittobench-api
./scripts/validator-compose.sh logs --since 10m ditto-subnet
```

The validator logs `scorer identity verified` once the rebuilt scorer answers.

### Scorer liveness

A running scorer container is not a serving scorer. From heartbeat protocol 15
the validator reports what its `/v1/capabilities` probe actually did, alongside
the conclusion it drew, under `capabilities.scorer_benchmarks.probe`:

| Field | Meaning |
| --- | --- |
| `outcome` | `served` (a document read in full), `served_degraded` (readable, part rejected), `http_error`, `unreadable` (200 with an unusable body), `timeout`, `connect_error`, `not_probed` |
| `observed_at` | when this probe ran |
| `http_status` | the status the scorer answered with, when it answered |
| `reason` | why a readable reply was still not fully usable |
| `last_served_at` | when the scorer last answered with a fully readable document |
| `consecutive_failures` | probes since the last fully readable document |

`last_served_at` and `consecutive_failures` are counted by the running validator
process and reset when it restarts, so a fresh process reports no history rather
than a history it cannot support.

This exists because the status alone cannot distinguish two very different
scorers. A sidecar that 404s `/v1/capabilities` and a genuine pre-capabilities
scorer both produce `status: legacy_v2` with every identity field null; the
probe shows `http_error` / `404` for the first. A scorer whose capability
document is only partly readable still produces `status: fresh_verified`; the
probe shows `served_degraded` and names the field that was rejected.

On the platform's fleet view a validator whose probe reports no usable answer
reads `health: critical` with `scorer_liveness: not_serving`. Its `admission`
is unchanged: the validator keeps taking work, which is why the condition needs
to be visible.

### Troubleshooting

- **GHCR pull fails:** confirm outbound access to `ghcr.io` and that `compat-2`
  exists. Do not guess a digest or fall back to a mutable tag.
- **No work is scored:** zero queued agents is normal. Otherwise inspect the
  validator, sandbox, scorer, relay, and Ollama health before restarting
  anything.
- **Runs fail with `tool_endpoint advertised but unreachable`:** one failure
  can be a non-compliant miner harness; recurring failures across different
  agents mean your sandbox networking (`host.docker.internal` routing) is
  broken — fix it before the reopened tickets expire. No zeroed score is
  signed either way.
- **Logs show `transcript publication failed`:** the accepted score already
  stands. Check `dittobench-api` health and platform reachability so future
  runs publish their transcripts.
- **The fleet view shows `Scorer down` / `scorer_liveness: not_serving`:** the
  validator's `/v1/capabilities` probe got no usable answer. Read
  `capabilities.scorer_benchmarks.probe`: `connect_error` means nothing is
  listening, `timeout` means the scorer is wedged, and an `http_error` with
  `404` means the container is up but never mounted the route (check that the
  `dittobench-api` image matches the released GHCR digest or the checked-out
  in-tree `services/dittobench-api` revision rather than restarting the
  validator). See [Scorer liveness](#scorer-liveness).
- **Logs show `scorer_image_stale` or `scorer_revision_mismatch`:** the running
  scorer does not match the released GHCR digest (managed stack) or the
  checked-out in-tree `services/dittobench-api` revision (source build). See
  [Stale scorer image](#stale-scorer-image). Restarting the validator does not
  help — on a source-built stack the scorer image itself must be rebuilt from
  the checked-out monorepo revision, and on a managed stack the updater must
  deploy the released GHCR digest.
- **The fleet view shows `pylon: unreachable`:** scoring can continue, but
  weight requests cannot. Current releases healthcheck the Pylon listener and
  the managed updater drains active work before recreating only that sidecar
  from the installed immutable digest. Restarting only the validator does not
  repair a failed Pylon service.
- **v7 tickets fail immediately with `reason=infrastructure`, scorer logs show
  `inference control plane unavailable` (401), or scorer fails to start under
  `enforce`:** the scorer and the validator disagree about the control-plane
  bearer token, or the configured token does not meet the `enforce` policy.
  Every control-plane route (except `GET /health`) and every inference-broker
  control route requires `Authorization: Bearer <token>` with **no loopback
  bypass** under `DITTOBENCH_CONTROL_AUTH_MODE=enforce`.
  - Managed Ansible validator stacks generate a 64-hex-char host-local
    `DITTOBENCH_BROKER_CONTROL_TOKEN` and default to
    `DITTOBENCH_CONTROL_AUTH_MODE=enforce`.
  - Self-hosted Compose operators should generate a per-host secret of at least
    32 bytes (for example `openssl rand -hex 32`), set
    `DITTOBENCH_BROKER_CONTROL_TOKEN` in `.env`, recreate BOTH
    `dittobench-api` and `ditto-subnet`, confirm `(shadow, would reject)` logs
    have stopped, and then set `DITTOBENCH_CONTROL_AUTH_MODE=enforce` and
    recreate `dittobench-api`.
  - For zero-downtime token rotation, set `DITTOBENCH_CONTROL_TOKEN_PREVIOUS`
    to the retiring 32+ byte token while updating `DITTOBENCH_BROKER_CONTROL_TOKEN`
    and recreating both services, then unset `DITTOBENCH_CONTROL_TOKEN_PREVIOUS`.
  - Non-containerized / host-systemd scorer deployments should also set
    `DITTOBENCH_BIND_ADDR=127.0.0.1` (or `-bind 127.0.0.1`) so the control
    plane binds strictly to loopback or a private interface IP.
- **Updater reports a transaction:** keep the timer disabled, verify the
  validator and all sidecars, then use `recover`.
- **The validator is running but its heartbeat is stale or logs stopped:**
  capture a live dump before restarting anything:
  `docker kill --signal=QUIT src-ditto-subnet-1`. It logs every asyncio task's
  await chain and every thread's stack, and the worker keeps running. (`USR1`
  and `USR2` are the updater's drain and resume signals, so do not use them
  for this.) A worker that makes no heartbeat attempt for
  `VALIDATOR_LIVENESS_WATCHDOG_SECONDS` (default 600, `0` disables) logs the
  same dump and exits with code 70, and `restart: unless-stopped` brings it
  back. While a drain waits for in-flight work, logs show `drain requested;
  waiting for quiescence: ...` every five minutes and the heartbeat stays
  fresh.
- **Host rebooted:** verify Docker is enabled and active, then check Compose
  and updater status. Do not add PM2 or another systemd service for the stack.
- **Disk use grows:** inspect `sandbox-docker`. Its nested daemon prunes unused
  benchmark data every six hours. Managed updates also remove superseded
  Ditto-owned outer images after preserving both the current and rollback
  releases. Cleanup is exact-digest and best-effort: it never uses
  `docker system prune`, never removes containers, volumes, networks, or
  third-party images, and never forces removal of an image still referenced by
  a container. Do not run broad cleanup against the host Docker daemon.
- **Sandbox resource failure (`host_memory_pressure`, `harness_killed_137`,
  `sandbox_tmpfs_exhausted`, legacy `sandbox_oom`):** these are
  validator-infrastructure classifications, not miner verdicts; the worker
  blocks that slot, stops claiming work for the sweep, and the ticket is parked
  without charging the miner. Fix the resource issue (usually too many slots for
  the host's RAM; see `VALIDATOR_HOST_MEMORY_RESERVE_MIB`), then ask the Ditto
  team for the audited single-agent retry; never bulk retry or alter accepted
  scores. Only `harness_oom` is charged to the miner, as a failed agent run,
  and only on leases issued from 2026-11-25 12:00 America/Toronto (earlier
  ones are parked as no-fault `harness_oom_grace`).
  That is an OOM kill proven at the harness's own cgroup cap (`memory.events`
  `oom`), or a peak at its cap while the host kept headroom. The rules are in
  [RUNTIME-ENVELOPE.md](RUNTIME-ENVELOPE.md).

## Automatic full-stack updates (recommended)

Enable the managed stack updater unless you run your own update automation.
Patch releases ship often, and the platform routes work by advertised
compatibility, so a validator that lags the release channel falls out of
ticket routing; the updater keeps the complete immutable Compose stack current
as one transaction with automatic rollback. If
you maintain your own updater instead, that is fine — it must track the
`compat-2` channel promptly, pin exact digests, and drain the validator before
replacing services.

The migration preflight, transaction boundaries, rollback guarantees, and
trust policy are documented in
[FULL-STACK-UPDATES.md](FULL-STACK-UPDATES.md); read it before the first
cutover.

Update this checkout to the exact reviewed release, install Cosign from its
verified upstream release, and migrate. If this host ever ran the retired
validator-only updater, disable its timer first. `migrate` waits for the
validator to drain, installs all four exact services, and verifies a fresh
accepted heartbeat before recording the stack:

```sh
sudo systemctl disable --now ditto-validator-auto-update.timer 2>/dev/null || true
STACK=ghcr.io/ditto-assistant/ditto-subnet-stack
docker pull "$STACK:compat-2"
DIGEST="$(
  docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' \
    "$STACK:compat-2" |
  awk -v prefix="$STACK@" 'index($0, prefix) == 1 { print; exit }'
)"
test -n "$DIGEST"
./scripts/validator-stack-auto-update.sh migrate "$DIGEST"
./scripts/validator-stack-auto-update.sh status
```

If all four services already match the descriptor, `adopt "$DIGEST"` records
them without replacement. Both commands fail closed if the descriptor's
signature is not from this repository's release workflow.

`VALIDATOR_STACK_AUTO_UPDATE` defaults on. Confirm it, then enable the timer
only after migration or adoption succeeds. Run these commands from the
non-root account that owns the checkout and can run `docker info` without
`sudo`. Do not install the checkout below `/root` or run this section from a
root login shell. `sudo` is used only to install the systemd units; the updater
itself deliberately runs as the non-root Docker operator and must be able to
write both the checkout and its Git metadata:

```sh
test "$(id -u)" -ne 0
docker info >/dev/null
if grep -q '^VALIDATOR_STACK_AUTO_UPDATE=' .env; then
  sed -i 's/^VALIDATOR_STACK_AUTO_UPDATE=.*/VALIDATOR_STACK_AUTO_UPDATE=true/' .env
else
  printf '\nVALIDATOR_STACK_AUTO_UPDATE=true\n' >>.env
fi
sudo ./scripts/install-validator-stack-auto-update.sh
systemctl list-timers \
  ditto-validator-stack-prefetch.timer \
  ditto-validator-stack-auto-update.timer \
  ditto-validator-stack-updater-refresh.timer
./scripts/validator-stack-auto-update.sh status
```

The current compatibility stack does not require a host AppArmor profile or
unprivileged-user-namespace exception. Keep the host dedicated to validation;
the nested executor remains privileged while stronger rootless/AppArmor
isolation is redesigned as a separately migrated security boundary.

Compatible patch and minor releases then install automatically. A separate
timer authenticates and pre-pulls a signed candidate while release smoke tests
finish, without touching the running services. Once that exact descriptor
reaches `compat-2`, the updater drains the validator (an active benchmark
finishes first), replaces all four services as one transaction, and rolls the
complete previous stack back if the new one fails verification. Major or schema
changes require supervised migration.

Every 15 minutes, a third timer also fast-forwards a clean checkout on `main`
from the canonical `ditto-assistant/ditto-subnet` origin. The refresh shares the
stack transaction lock and never changes running services; the next updater
invocation uses the refreshed launcher. Detached, locally modified, divergent,
or noncanonical checkouts fail closed. Re-run the installer manually after a
reviewed change to its systemd units; the updater cannot grant itself root
authority to rewrite those units.

Heartbeat protocol v26 reports whether that one-time self-refresh bootstrap was
installed, plus the last successfully refreshed canonical revision and time.
Operators can therefore distinguish a current stack from a host whose updater
launcher will become stranded on its present checkout.

Existing managed validators need one manual bootstrap when this refresh timer
is first introduced. Do this only from the canonical checkout with no tracked
changes, while logged in as the non-root checkout owner and Docker operator;
it does not restart the running stack. A checkout owned by `root`, especially
one below `/root`, must be moved outside `/root` and deliberately transferred
to that operator before installing the refresh service:

```sh
test "$(id -u)" -ne 0
docker info >/dev/null
git status --short
git diff --quiet
git diff --cached --quiet
git checkout main
git pull --ff-only origin main
sudo ./scripts/install-validator-stack-auto-update.sh
sudo systemctl start ditto-validator-stack-updater-refresh.service
sudo systemctl start ditto-validator-stack-auto-update.service
systemctl list-timers \
  ditto-validator-stack-prefetch.timer \
  ditto-validator-stack-auto-update.timer \
  ditto-validator-stack-updater-refresh.timer
./scripts/validator-stack-auto-update.sh status
```

If the fleet view reported `pylon: unreachable`, confirm after the update that
`./scripts/validator-compose.sh ps` lists Pylon healthy and that the next
commit-reveal cycle produces an on-chain weight vector. Do not restart only the
validator process; it does not repair the Pylon listener.

To disable updates, inspect an interrupted run, or roll back manually:

```sh
sed -i 's/^VALIDATOR_STACK_AUTO_UPDATE=.*/VALIDATOR_STACK_AUTO_UPDATE=false/' .env
sudo systemctl disable --now \
  ditto-validator-stack-prefetch.timer \
  ditto-validator-stack-auto-update.timer \
  ditto-validator-stack-updater-refresh.timer
sudo systemctl stop \
  ditto-validator-stack-prefetch.service \
  ditto-validator-stack-auto-update.service \
  ditto-validator-stack-updater-refresh.service
./scripts/validator-stack-auto-update.sh status
./scripts/validator-stack-auto-update.sh rollback   # manual rollback only
```

If everything is healthy but `status` shows `transaction_phase`, run
`./scripts/validator-stack-auto-update.sh recover` only after verifying that
resuming lease intake is safe.

## How scoring and weights work

The platform leases each submission to independent validators and finalizes the
median signed score. Each ticket pins the workload and deadline; expired work
reopens automatically, and every benchmark run must originate from a live
platform ticket. Each scored run starts with a reachability preflight that
requires the miner harness to call the mock tool endpoint; if the probe is
never observed the run fails and the ticket reopens; a zeroed report is never
signed. After the platform accepts a score, the worker uploads the run's graded
transcript to the platform. By default (`transcript_mirror_enabled` is `false`,
so `public_transcript_url_template` is `null`), only signed scores, dataset
seeds, sanitized transcript telemetry at
`/api/v1/public/bench/transcript/{sha256}/telemetry`, and owner-visible per-case
gate notes are published; full transcripts are mirrored publicly only if an
operator enables transcript mirroring.

The validator computes the deterministic weight vector from the public
finalized ledger, and Pylon handles UID resolution, commit-reveal, retries, and
the on-chain extrinsic on an independent cadence that honors the chain rate
limit and subnet tempo.

Heartbeat protocol 19 declares support for the optional Bench-v9 bounded
`efficiency_factor` ledger field. A v19 validator applies that factor only after
verified full-confirmed v9 quality. A factor at or below `1.0` multiplies
quality; a factor above `1.0` closes `(factor - 1)` of quality's remaining
headroom to `1.0`. The factor remains bounded in `[0.85, 1.10]`; absent or
malformed factors are neutral. Imperfect quality cannot become `1.0` merely
through efficiency.
The platform withholds factors until every recently-live weight-setting
validator reports protocol 19 or newer, regardless of scorer capability. This
prevents an older validator that still consumes the ledger but ignores the
additive field from disagreeing on KOTH or weights.
Historical upside-only `efficiency_bonus` behavior is unchanged.

During a benchmark-version rollout, the platform selects one authoritative row
per agent: the desired-version median after 3/3, otherwise its active-version
fallback. The ledger can therefore intentionally contain both v2 and v3 rows.
Validators fold that full platform-selected pool; they must not apply a global
"maximum benchmark version" filter, because older validators ignore the
additive `bench_version` field and already fold the full pool. This preserves
identical weights across asynchronous validator upgrades.

## Optional observability

W&B telemetry is optional and defaults to `WANDB_MODE=disabled`. Enable it only
after obtaining a dedicated, independently revocable write credential for this
validator (for example, a dedicated W&B service account or per-validator API
key scoped to the target project). Never commit the key or reuse a team-wide
key across validators.

Preferred credential delivery uses a mode-`0600` host file mounted read-only
into the validator container so key material stays out of process environments:

1. Write the single-line W&B key to a host-local file owned by the validator
   user with mode `0600` (group and world permissions must be `0`).
2. In `.env`, set:
   - `WANDB_MODE=online`
   - `WANDB_API_KEY_HOST_PATH=/path/to/wandb-api-key`
   - `WANDB_API_KEY_FILE=/run/secrets/validator-wandb-key`
   - Leave `WANDB_API_KEY=` empty.
3. For standalone (non-Compose) processes, point `WANDB_API_KEY_FILE` directly
   at the mode-`0600` key file. `WANDB_API_KEY` remains supported as a rolling
   fallback when `WANDB_API_KEY_FILE` is unset.

The validator refuses overly permissive, empty, or multiline key files and
fails open (keeping telemetry disabled with a warning, without logging key
material). Scoring and weight setting never depend on W&B telemetry.

To rotate a validator's key, issue a new per-validator key in W&B, update that
validator's host file (or Secret Manager container) and restart the validator,
then revoke the superseded key in W&B. When a validator leaves the fleet,
revoke its dedicated W&B credential immediately and remove or disable its
Secret Manager version without affecting other validators.

The validator also sends a signed public heartbeat with its version, source
digest, phase, and coarse health; the platform uses it to route compatible
work. It does not send secrets, prompts, expected answers, model output, or
host identity.

Heartbeat protocol 23 adds managed-updater state to that signed report. Managed
releases mount the updater's state directory read-only into the trusted
validator, which parses only a closed set of tiny state files and publishes the
channel, bounded transaction state, immutable current/candidate descriptor and
version when known, failure count, retry/suppression timing, and allowlisted
success/failure reason codes. Source/self-managed validators report
`not_managed`; older validators omit the field; malformed or unreadable state
reports `unavailable`. The payload never includes host paths, logs, environment
values, credentials, container ids, or arbitrary error strings.

Systemd timer/service state is intentionally absent. The validator has no host
service-manager or Docker control access, and telemetry does not weaken that
isolation. A host whose validator process is offline still requires host-level
diagnosis; signed heartbeat telemetry can only describe state while that process
is running.

Heartbeat protocol 10 adds authoritative bounded capacity: configured and
healthy slot ids, admission state, and privacy-safe progress for every active
benchmark. Active heartbeats refresh every 10 seconds, with changed aggregate
question counts eligible every 5 seconds. The stack advertises eight slots by
default — the protocol maximum — and the platform's operator cap decides how many
receive tickets; draining or paused validators advertise no healthy slots and
receive no new work.

### Per-component stack health

Heartbeat protocol 18 adds a signed health entry for each of the four Compose
components. Three ideas are reported separately and must not be conflated:

- **Configured identity** — what Compose intends to run (the pinned image
  digest / source revision already reported under `stack`). It proves intent,
  not the running artifact.
- **Observed identity** — what a live probe could independently verify (for
  example the scorer's `/v1/capabilities` revision). When nothing can be
  observed safely the field stays unset; the validator never copies the
  configured pin into an observed field.
- **Functional readiness** — whether the component answered a real request
  just now (`ready`, plus `model_ready` for the embedding model / model
  route), with its own `observed_at`, so a stale probe is distinguishable from
  a stale heartbeat.

Each component reports `healthy`, `degraded`, `unreachable`,
`identity_mismatch`, or `unknown`. Probes run from the validator over the
private Compose network — no Docker socket is mounted for telemetry — and are
bounded so a wedged sidecar never stalls the heartbeat. Optional env:

- `VALIDATOR_SANDBOX_DOCKER_PROBE_URL` / `VALIDATOR_MODEL_RELAY_PROBE_URL` —
  internal readiness endpoints. The relay probe is removed with the v6 cleanup.
- `VALIDATOR_PYLON_PROBE_URL` — defaults to `PYLON_URL`.
- `VALIDATOR_STACK_PROBE_TIMEOUT_SECONDS` (default 2) and
  `VALIDATOR_STACK_HEALTH_CACHE_SECONDS` (default 60).

Probe URLs are configuration only; the public payload carries health states,
timestamps, booleans, and verified identities — never URLs, hostnames,
container ids, or paths.

## Development

The source-build path is a fallback when the reviewed GHCR compatibility
channel is unavailable. It does not enter managed updater mode:

```sh
./scripts/validator-compose.sh config --quiet
./scripts/validator-compose.sh up -d --build
./scripts/validator-compose.sh ps
```

Upgrade a source-built validator only during a supervised window with no live
lease: `git pull --ff-only`, then the same three commands.

The wrapper builds `services/dittobench-api` from the clean checkout and stamps
the latest monorepo commit that changed that service. When that component
revision has moved since the last build it rebuilds and replaces the scorer
first, so `up` can never start a cached image while claiming a newer revision —
see [Stale scorer image](#stale-scorer-image).

For local code work outside Compose:

```sh
uv sync
make lint typecheck test
```

The worker entry point is `uv run python -m ditto.validator`.

### One emission position per coldkey

The platform ledger contains at most one generation for each coldkey captured
at upload-payment time. Different agent names and hotkeys owned by that coldkey
compete for the same position; the best fully eligible canonical score wins,
with first submission time and agent UUID as deterministic ties. The winning
row's hotkey remains the chain weight destination.

Validators do not query current coldkey ownership or perform a second collapse.
They fold the platform's identical, payment-time snapshot so hotkey rotation or
a later ownership change cannot make validators disagree. A held, banned, or
otherwise ineligible newer generation cannot shadow an older eligible winner.

### Evidence-tied emission shares

Protocol 20 adds an operator-gated alternative to the configured KOTH shares
(frozen default `65% / 14% / 10% / 7% / 4%`; from protocol 31 the ledger may
serve an operator curve as `rank_shares`, withheld until every recently-live
weight setter reports v31). When the ledger carries
`tie_weighting_mode: pool`, validators group contiguous recipients that are
evidence-tied, pool only the rank shares those recipients occupy, and divide
that pool equally. Four tied tail recipients therefore receive `8.75%` each;
five tied recipients including the champion receive `20%` each. Untied slots
keep their configured shares, and the final vector is normalized as before.

There is one ceiling rule. If the score the best challenger must strictly beat
is at or above that challenger's attainable score ceiling, a single-winner
crown is mathematically unwinnable. When at least two leaders are evidence-tied,
the highest evidence-tied score cohort then
becomes a joint crown and splits the full miner pool equally. This cohort is not
capped at the four tail slots: five tied leaders above an older incumbent receive
`20%` each, and ten receive `10%` each. The historical first-seen incumbent
remains in the fold audit but receives no reserved share unless it is itself in
the best-score evidence-tie cohort.

An exact effective-composite tie is sufficient. A non-exact tie is admitted
only when the two recipients have shared-seed paired confirmation evidence and
their paired mean difference is inside the existing `KOTH_DETHRONE_Z` standard
error band. Missing standard errors, missing shared seeds, or unpaired evidence
cannot widen a group. Groups are anchored to their first recipient rather than
linked transitively, so a staircase of individually close scores cannot merge
distant endpoints. While the policy is active, duplicate hotkeys occupy only
one emission position; the Platform's payment-owner collapse remains the
primary linked-submission defense in every mode.

The shipped operator policy is `tie_weighting_mode: disabled`, which is also
the exact rollback to fixed shares. `fleet_ready` exposes the ledger marker only
after every recently live weight-setting validator advertises protocol 20;
there is no force override because a mixed fold would split consensus. A merge
or validator rollout alone therefore does not activate tie pooling.

### Statistical band cap (protocol 29)

The paired dethrone branch already caps its statistical term at twice the KOTH
margin. Protocol 29 extends that cap to paired tie/cohort membership and the
unpaired dethrone and contested-confirmation branches. This prevents noisy
scores from widening payout groups or making an incumbent unreachable. The
cap is applied before the existing version decay and optional ceiling clamp.

The shipped `statistical_band_mode: disabled` policy preserves the pre-29 fold
exactly. An operator may select `fleet_ready`; Platform serves the additive
`statistical_band_mode: capped` ledger marker only after every recently-live
weight-setting validator reports protocol 29. The epoch pin freezes the marker
for every reader until the next pin. A protocol-28 validator that rejoins while
a capped pin remains active receives HTTP 428 instead of folding that pin with
the older rule. There is no force override and no production setting change
from merging the code.

### Epoch-pinned ledger

`GET /scoring/scores` used to be a time-based read. Validators poll it once per
chain epoch at their own phase, so a ledger change at phase *p* split the
fleet into "read before *p*" and "read after *p*" for exactly one Yuma fold,
and whichever side lost the stake vote was clipped. Under the operator policy
`ledger_pin_mode: epoch` (the shipped default) the Platform instead freezes
the ledger once per chain epoch, keyed on Subtensor's `SubnetEpochIndex`:

- the first read after the epoch advances (or the Platform's own background
  loop, whichever comes first) materializes the ledger once and stores it
  immutably; every validator that reads during that epoch receives the
  identical entries and fold markers, and the response carries `epoch_index`,
  `pinned_block`, `pinned_at` and `ledger_digest` (SHA-256 of exactly what was
  served) so two validators can prove they folded the same input;
- a Backroom policy change (burn share, tie weighting, band clamp) lands at
  the next pin for the whole fleet, never mid-epoch for part of it;
- if the current epoch's pin cannot be produced (the chain read failed) the
  previous pin is served to everyone with `stale: true` -- the fleet is never
  split between a live read and a pin. Only a Platform that has never taken a
  pin falls through to the live read.

The fold itself is unchanged by pinning, which is why this switch needs no
fleet-protocol gate; `ledger_pin_mode: live` is the exact rollback. The pin
history is public at `GET /api/v1/public/ledger-epochs` and on the dashboard.

### Crown incumbency

The historical fold re-derives the champion on every read: the earliest
lineage anchor is the provisional champion and every later entry must clear
the dethrone band over it. That has no memory, so when a senior lineage sits
inside the band of the holder, the crown flips back and forth as continual
retest waves move the official composites by a score quantum -- and every
validator that read the ledger on the other side of a flip is clipped on the
65% slot.

Under the operator policy `crown_incumbent_mode: fleet_ready` each epoch pin
carries `crown_mode: incumbent` and `crown_incumbent_agent_id`: the previous
pin's champion, resolved into the current pool through its owner family (a
resubmission by the same owner keeps the crown; a lineage that left the pool
yields no incumbent and the classic walk runs). The fold then opens its
champion walk from that incumbent and visits every other entry in the same
`first_seen` order, dethroning only when the existing decision clears the
band. Nothing about the band, the ceiling cap or tie pooling changes.

Activation follows tie pooling exactly: the marker is served only after
every recently-live weight-setting validator reports protocol 27, there is
no force override, and `crown_incumbent_mode: disabled` is the exact
rollback. A pin taken while the marker is off records no incumbent, so a
flip lands at the next pin for the whole fleet.

### Crown gate (protocol 34)

Incumbency stops a senior lineage from retaking the crown, but it still let
any challenger that cleared the band take it on an **unpaired** comparison:
a newcomer's unretested three-seed canonical against the incumbent's
retest-folded official score. On 2026-10-29/30 that moved the crown five
times in a day, including to entries with zero shared-seed confirmations and
to one ranked eighth on the board.

Under the operator policy `crown_gate_mode: fleet_ready` each pin carries
`crown_gate: {min_dethrone_confirmations, champion_standing_rank}` (defaults
3 and 3, operator settings on the continual retest board). The fold then:

1. Ranks the pool exactly as the tail does (official quality first). If the
   opening champion is outside the top `champion_standing_rank`, the crown
   passes to the highest-ranked standing entry that shares at least
   `min_dethrone_confirmations` seeds with it, or to rank 1 when none does.
2. Walks only standing challengers in `first_seen` order. A challenger
   dethrones only through the paired shared-seed statistic, and only with at
   least `min_dethrone_confirmations` shared seeds. An unpaired or flat
   comparison never moves the crown.

The rule is symmetric and deterministic: both entries' seed maps and the
served ranking are on the pin, so every validator computes the same King.
Activation follows the earlier fold markers: served only after every
recently-live weight setter reports protocol 34, a sub-34 requester gets 428
while a pinned gate is served, the stale path refuses rather than replays it,
and `crown_gate_mode: disabled` is the exact rollback. The public board shows
the King, each challenger's shared seeds vs `min_dethrone_confirmations`, the
paired lead or deficit, and what it still needs, under `emissions.king` and
`emissions.challengers`.

### Title duel (protocol 35)

The gate above still decides each bench v16 crown on one season's three
shared seeds. It uses a fixed z = 1.64 band, capped at twice the margin and
decayed near the top. A challenger exactly as good as the King passes that
test about half the time, so the crown changed 2–3 times a day on noise
(`docs/title-duels.md`).

Under `crown_duel_mode: fleet_ready`, a served crown gate also carries
`duel_window_pairs` (15), and each entry carries `duel_history`: its
confirmation records, with their signed `details.dueling`, from the five
newest dueling seasons that hold any confirmation record. A season that ran no
duel (idle skip) is passed over, so evidence carries forward. For two bench v16
rows the fold then works as follows:

1. **Pairs.** A pair is a `(season, seed)` that both agents scored in that
   season. Each side is the median across validators, with both owners'
   columns masked. Pairs are kept across seasons: levels are not comparable
   across generator sets, but within-season differences are.
2. **Window.** It takes the newest 15 pairs, ordered by
   `(season_index desc, season_id, seed)`.
3. **Test.** A challenger dethrones only if it holds at least
   `min_dethrone_confirmations` pairs and its mean paired lead strictly
   exceeds `max(KOTH_MARGIN × decay, c(n) × se)`. `c(n)` is the frozen
   Student-t table in `ditto_screening_protocol.title_duel` (per-look level
   0.01, 6.965 at n = 3 down to 2.624 at n = 15). The statistical term is never
   capped. The served ceiling clamp still bounds the lead.
4. **Standing.** Standing replacement counts duel pairs instead of shared
   seeds. Ranking, tail order and tie pooling stay same-season.

Activation follows the gate. Platform serves the marker only together with
the gate, and only after every recently-live weight setter reports protocol
35. A requester below 35 gets 428 while it is served. `crown_duel_mode:
disabled` is the exact rollback. Both folds call the shared arithmetic and run
the shared `crown_gate_cases.json` duel cases.

### Unattested paid slots (protocol 36)

A paid slot is meant to pay reviewed work. Platform may serve
`unpaid_fractions`, a map of `agent_id -> f` with `0 < f <= 1` covering ledger
entries whose agent took a paid slot but has not passed operator board review
within its grace window (#2911). The fold picks the champion, tail, tie pools
and score-ceiling cohort exactly as without it. A named recipient then pays
`share × (1 − f)` to its hotkey. The other `share × f` burns to the owner hotkey
after the treasury service bucket is reserved, the same path the protocol-28
provisional incumbent's slot takes, so the collector's share never moves.

The map is all-or-nothing. A key that is not a ledger entry, or a value outside
`(0, 1]`, makes every validator ignore it and pay every slot in full. Platform
serves it only after every recently-live weight setter reports protocol 36, and
an empty map folds exactly as protocol 35.

### Score payout receipts (protocol 37)

A score signature binds the agent, lease, run, composite and seed, but not the
hotkey the score pays or the number of cases it scored; the ledger serves
`miner_hotkey` and `n` unsigned (#2661). From protocol 37 the validator signs a
second, domain-separated receipt with every score and sends it as
`SubmitScoreRequest.payout_signature`:

    ditto-score-payout:v1:{netuid}:{validator_hotkey}:{agent_id}:{lease}:{run_id}:{miner_hotkey}:{n}

`lease` is the ticket deadline formatted exactly as in the score signature. The
score signature and its bytes do not change, so every deployed reader keeps
verifying it. Platform verifies a receipt against the agent's miner hotkey, the
report's `n` and its own netuid, refuses a mismatch with a 401, and serves the
receipt on each ledger `score_proofs[]` entry together with that proof's `n`.
A submission without a receipt (an older validator) is accepted as before.

Readers enforce receipts only from `MIN_PAYOUT_RECEIPT_BENCH_VERSION` in
`ditto/validator/signing.py`, which ships unset. It is a code constant, not a
served marker, so Platform cannot switch it off. A later release sets it to the
first bench version whose canonical scores all carry receipts; from then on a
row verifies only when every quorum proof carries a valid receipt for the served
`miner_hotkey` and its own `n`, and the lower-median proof's `n` equals the
served `n`. Proofs are never compared with each other on `n`. Until then the
validator logs how many quorum proofs carry a valid receipt. Backroom's
`get_benchmark_rollout_control` reports `payout_receipt_coverage` for the active
bench version and whether every live scorer of it reports protocol 37.

### Cathedral eval attestations (protocol 38)

Platform is moving scored evals off validators into Cathedral (SN94) AMD
SEV-SNP rooms (`docs/design/cathedral-eval-offload.md`). Each room run returns
an attestation bundle: the AMD report and certificate chain, the hotel's
signed guest receipts for every room action, and the score statement. A
protocol-38 validator verifies every bundle itself, offline, and in `enforce`
folds a Cathedral-scored ledger entry only when every bundle it names verified
locally.

`VALIDATOR_CATHEDRAL_VERIFY_MODE`:

| Mode | Reads the feed | Reports verdicts | Changes the fold |
| --- | --- | --- | --- |
| `off` (code default) | no | no | no |
| `shadow` (Compose default) | yes | yes | no |
| `enforce` | yes | yes | an entry with `cathedral_bundle_sha256s` folds only if every named bundle verified here for that agent; otherwise it is dropped |

The validator pulls `GET /api/v1/validator/cathedral-eval/attestations`
incrementally (hotkey-signed like the ledger reads), verifies each bundle with
`ditto_cathedral_attestation.verify_bundle`, and posts its verdicts to
`POST /api/v1/validator/cathedral-eval/verdicts`. Platform's own verdict is
never trusted. The roots are pinned in the release, in
`ditto/validator/cathedral_trust.py`, and are never taken from Platform: the
AMD ARK, the TCB floor, the room image, the accepted guest measurements, and
the runner and scorer images. A served runner policy is used only if its ARK,
TCB floor and room image equal those pins, and a bundle counts only if its
reported measurement is pinned too. In `shadow` a runner or scorer image
outside the local allowlist still verifies and is counted under
`warned_by_code`; in `enforce` it is rejected. A Cathedral measurement
rotation, a raised TCB floor or a new scorer image therefore needs a validator
release before it can carry weight (fail closed).

Verdicts are cached in memory by bundle hash. The validator stays stateless: a
restart re-reads the feed from the start and re-verifies, at a few
milliseconds per bundle. In `enforce` the weight loop first reads the feed to
its head. If the feed cannot be read and the ledger names a bundle this
process has no verdict for, the validator keeps its last weight vector for
that epoch rather than dropping the entry on its own network luck. A bundle
that is missing from a readable feed, or that was rejected, drops the entry,
deterministically: every honest validator verifies the same bytes and drops
the same rows. Entries without `cathedral_bundle_sha256s` fold exactly as in
protocol 37 in every mode.

The heartbeat reports the verifier as `cathedral_verifier`
(`{mode, verified, rejected_by_code, warned_by_code, last_bundle_sha256}`),
outside the signed heartbeat bytes. Platform gates Cathedral canary and
cutover on every recently-live weight setter reporting protocol 38.

**Upgrading for the cutover.** Platform announces the cutover epoch in #118 at
least 72 hours ahead. Before it:

1. Run a release that reports heartbeat protocol 38 or later. The managed
   updater installs it; check with `./scripts/validator-stack-auto-update.sh
   status`.
2. Add `VALIDATOR_CATHEDRAL_VERIFY_MODE=enforce` to the stack's `.env`.
   Changing `.env` alone does not reach the running container. If you set it
   before the update in step 1, that update applies it. If the release is
   already current, apply it from the installed signed release:

   ```sh
   sudo systemctl disable --now \
     ditto-validator-stack-prefetch.timer \
     ditto-validator-stack-auto-update.timer \
     ditto-validator-stack-updater-refresh.timer
   ./scripts/validator-stack-auto-update.sh reconfigure
   sudo systemctl enable --now \
     ditto-validator-stack-prefetch.timer \
     ditto-validator-stack-auto-update.timer \
     ditto-validator-stack-updater-refresh.timer
   ```

   `reconfigure` drains, recreates every service with the new environment and
   resumes. A source (self-managed) Compose stack recreates the validator the
   way it applies any `.env` change. Before the cutover, `shadow` (the Compose
   default) is correct and changes no weight.
3. Check it works:
   `./scripts/validator-compose.sh logs --since 10m ditto-subnet | grep -i cathedral`
   shows `cathedral verifier running in enforce mode`, then per batch
   `cathedral verifier (enforce): N new bundle(s), V verified, R rejected`.
   Every local rejection logs `cathedral bundle <sha> REJECTED locally: <code>`,
   and an epoch that drops a row logs `weight fold dropped N Cathedral-scored
   ledger row(s) without locally verified bundles`. Platform's fleet view shows
   your heartbeat's `cathedral_verifier.mode` as `enforce` with a rising
   `verified` count. A lasting `cathedral attestation feed unavailable` warning
   means the validator cannot read the feed; in `enforce` it then keeps its
   last weight vector until the feed returns.

Rolling back is setting the mode back to `shadow` (Platform rolls back the
cutover itself by returning to `mode = shadow`, which stops serving
Cathedral-scored entries).

### Continual retest seed budget

Platform owns how many shared seeds the continual retest lane buys. Each round
targets the variance-sized count between `TOP5_MIN_CONFIRMATION_SEEDS` (8) and
the work cap `TOP5_MAX_CONFIRMATION_SEEDS` (10) in
`apps/platform/ditto/api_server/koth.py`, and the ledger serves each entry only
the active window of at most that many most-shared seeds. Accepted rows stay
append-only; a deeper window recorded under an older cap simply stops folding.

The validator's own `TOP5_MAX_CONFIRMATION_SEEDS` (15, `ditto/validator/config.py`)
is a separate, frozen fold ceiling: it truncates whatever a malformed Platform
might serve and bounds a served `min_dethrone_confirmations`. Platform mirrors
it as `CONFIRMATION_SEED_CEILING` for its pin projection, served-gate parsing
and seed binding, and the shared `crown_gate_cases.json` ceiling case fails if
either fold moves it. Lowering the work cap therefore needs no validator
release or fleet gate: every validator folds the bounded window it is served.
Lowering the ceiling itself would; a validator that truncated below a pin's
served window would crown a different King and fail `ledger_pin_mismatch`.

### Provisional incumbent (protocol 28)

Holding the crown and being paid are separate facts. When the operator's
terminal-review emission gate is enforcing
([`emission-eligibility.md`](../apps/platform/docs/emission-eligibility.md)), an
artifact whose own source review is unresolved leaves the payable `entries`.
If that artifact is the incumbent -- the previous pin's champion's owner has
no payable generation, only its best withheld one -- the pin serves it as
`provisional_incumbent`, with `crown_incumbent_agent_id` set to its id. It is
the only withheld entry that can reach the fold.

Being unpaid does not exempt it from score proofs. It still decides who holds
the crown and the tail, so the validator verifies it exactly like a payable
row: at least three signed quorum receipts from distinct validators, each
bound to this agent, its lease and its benchmark version, with the row equal
to the lower-median receipt, plus the same v9 confirmation checks. If any of
that fails, the validator rejects the whole ledger and leaves its weights
unchanged for the epoch, as it would for an unverifiable entry. It never drops
the field and folds the rest, because that would quietly crown and pay the
runner-up.

The fold adds it to the pool as the crown incumbent and derives the champion,
tail, tie pooling and score-ceiling cohort exactly as above. Every share it is
allocated then burns: a challenger that clears the band over it is crowned and
paid as usual, a provisional incumbent that keeps the crown leaves the 65%
slot unpaid, and one that lands in a tail slot leaves that slot unpaid. Nobody
else's share grows. A ledger without the field folds exactly as protocol 27.

Platform only filters a held incumbent out of `entries` after every
recently-live weight-setting validator reports protocol 28; until then
`enforce` behaves exactly like `shadow`, because a protocol-27 validator would
ignore the field and crown and pay the runner-up.

### Generator track (protocol 33)

The weight vector is folded per competition track and blended by basis-point
share. Protocol 33 ships the DittoBench generator competition's track as
`active` and weight-eligible, and reads the generator ledger
(`GET /scoring/generator-ledger`) by default. Setting
`VALIDATOR_GENERATOR_LEDGER_READ_ENABLED=false` now refuses to boot, because a
validator that skips the read would fold a different vector from the fleet.

Shipping the track active changes no emission by itself. Two Platform-owned
switches gate every payment:

- **A governed share.** The scoring ledger may serve `track_shares_bps`, for
  example `{"memory": 9000, "generator": 1000}`. Without it the compiled split
  gives memory the whole pool and the generator nothing. Platform withholds the
  field until every recently-live weight-setting validator reports protocol 33,
  because a protocol-32 validator folds the generator in shadow and would burn
  its share. Operators set the map, `burn_share` and the Gamma service bucket
  together through one Platform emission allocation (Backroom
  `set_emission_allocation`, SN-350): basis points of total emission for burn,
  each track and each Gamma bucket, summing to 10000. Platform derives
  `burn_share = burn / (10000 - Gamma)` and a map that claims the whole pool,
  so validators fold the same three fields as before and need no release.
- **Eligible entries.** The fold pays only generator ledger entries Platform
  marked `weight_eligible`, which it does only under generator settings
  `mode=enforce`, for qualified miner generators. The public default generator
  never appears on the ledger.

When the generator track holds a share but folds no payable entry, its share
moves to the memory track instead of burning. The served example above with no
eligible generator therefore folds exactly as memory alone. Other tracks keep
the original rule: an eligible track with no payable miner burns its share.
When the generator ledger cannot be read while the generator holds a share,
the validator leaves its weights unchanged for that epoch. Without a share, an
unreadable generator ledger changes nothing.

Generators split their share by the generator rank curve
(`40% / 25% / 15% / 12% / 8%` of the generator share), best latest round score
first, one slot per hotkey, and only currently registered hotkeys.

### Context-model track (shadow)

The `model_context` track (the CPM competition,
`docs/research/cpm/competition-v1.md`) ships in `shadow`, not
weight-eligible, at 0 bps. The validator reads
`GET /scoring/model-context-ledger` behind the same signed ledger proof as the
other ledgers, folds it, and logs the result. It changes no weight.

- The fold ranks eligible entries by score, then by commitment block (earlier
  first), then by submission id, one slot per registered hotkey. It applies the
  ledger's `rank_shares`, or `50% / 20% / 13% / 10% / 7%` when the ledger
  serves none.
- A missing or unreadable ledger folds to nothing, and the memory weight
  update goes ahead unchanged.
- `VALIDATOR_MODEL_CONTEXT_LEDGER_READ_ENABLED=false` turns the read off. That
  is safe while the track is in shadow.

Paying the track needs a later validator release with a protocol gate. It is
a separate owner decision.

## Treasury allocation and the miner reward denominator

KOTH and track shares divide the competitive miner pool. They do not promise
that pool receives the full subnet miner emission vector when a signed service
policy is enforcing.

The enforcing v2 fold reserves `S = service_bps / 10_000` for the verified
Gamma service collector first. With `B = burn_share` and `P` the paid fraction
of the competitive miner pool, eligible miners collectively receive
`(1 - S) * (1 - B) * P`; the rest of the miner remainder burns. An empty
eligible pool burns that remainder without increasing the service allocation.
For `S = 0.75`, `B = 0`, and `P = 1`, the split is 75% collector and 25%
eligible miners. With 25% burn instead, it is 75% collector, 18.75% miners,
and 6.25% burn. These are conditional examples, not observations of live state.

### PoPI hybrid mode

When Platform serves a PoPI weight envelope in `hybrid` mode, the competitive
miner pool is split before KOTH and the track shares apply. With
`p = hybrid_popi_share_bps / 10_000` (default 5000, so `p = 0.5`), PoPI
recipients take `p` of the pool, and KOTH and the track shares divide only the
other `1 - p`. PoPI recipients are the registered hotkeys with positive weight
in the envelope: receipt earners in the track buckets and gate-slice earners
in the gate bucket (`compute_popi_weights` in
`apps/platform/ditto/api_server/popi.py`). A gate-slice earner needs no
receipt. The blend is `apply_popi_weight_envelope` in
`ditto/validator/weights.py`, and [PoPI migration](popi-migration.md) covers
the rollout.

Unused PoPI capacity burns. It does not pass to KOTH. With `e` the envelope's
`burn_fraction`, which is the capacity of every PoPI bucket, gate bucket
included, that its recipients do not use, plus any `min_burn_bps` floor. The
PoPI part pays `p * (1 - e)` and `p * e` burns. When the envelope has no PoPI
recipient at all, neither a receipt earner nor a gate-slice earner, the whole
`p` burns. That burn lowers `P`:

```
P = a * u * (1 - popi_burn)
```

Here `a` is the share claimed by tracks that folded a miner
(`track_allocated_share`). `u` is the payable fraction left after a
provisional incumbent's unpaid share (`split_unpaid_share`). `popi_burn` is
`p * e`, or `p` when the envelope has no PoPI recipient. KOTH and track
miners then collectively receive `(1 - S) * (1 - B) * a * u * (1 - p)`, and
PoPI recipients `(1 - S) * (1 - B) * a * u * p * (1 - e)`.

`a` and `u` scale the whole blended pool, PoPI part included. A provisional
incumbent's unpaid share also lowers PoPI payouts. When no track folds a miner
(`a = 0`), the whole remainder burns even if PoPI recipients exist.

With `S = 0`, `B = 0`, `a = u = 1` and the default `p = 0.5`:

| PoPI state | KOTH and tracks | PoPI recipients | Burn |
|---|---:|---:|---:|
| `e = 0` | 50% | 50% | 0% |
| `e = 0.4` | 50% | 30% | 20% |
| No PoPI recipient | 50% | 0% | 50% |

Gate-only activity is not the empty case. With no receipt but the default
gate bucket (`gate_slice_share_bps` 1200, `min_burn_bps` 0) fully used,
`e = 0.88`, so the split is 50% KOTH and tracks, 6% gate-slice earners and
44% burn.

With the 75% service example above, multiply each miner and burn figure by
0.25. These are conditional examples, not observations of live state.

The other modes: `shadow` changes no weight, and `enforce` replaces the KOTH
and track vector with the PoPI vector, so `P = a * u * (1 - e)`, and with no
PoPI recipient the whole remainder burns. `off`, or no envelope, leaves the
vector unchanged.

The service fraction is configurable in the signed epoch policy, not a
hardcoded 75% default. `S` is the epoch pin's `service_bps`: the signed
allocation for a fixed policy, or the in-range value frozen when the epoch was
pinned for a ranged one. See [service treasury v2](sn118-service-treasury-v2.md)
and the [allocation-range change](https://github.com/ditto-assistant/ditto-subnet/pull/2845).
Gamma names the service allocation/collector here; it does not establish a
separate token denomination.

To investigate unexpected rewards, use authorized Backroom reads to identify
the epoch's signed policy and digest, activation epoch, burn setting, consumer
adoption, submitted vector, and finalized emission receipts. A shadow proposal
or a public forecast alone does not prove applied on-chain routing. Under a
ranged policy, an allocation-only change inside every bucket's signed range
needs no new signature or guard rollout. It is saved directly, and the next
epoch pin freezes it ([Gamma signed allocation range](sn118-gamma-signed-range.md)).
A value outside the signed range, any change under a fixed policy, or a
wallet or collector change requires a replacement signed policy and matching
validator/Pylon guards for a future epoch. Either way an epoch that is already
pinned keeps its value, and editing a compiled default cannot replace a pinned
policy. Collector journals and transfer controls are separate from emission
allocation.
