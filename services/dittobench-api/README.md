# DittoBench scoring engine

Production Go processes expose loopback-only pprof listeners. Collection from
both host services and the scorer's shared Compose network namespace is covered
by [`../../docs/PERFORMANCE-PROFILING.md`](../../docs/PERFORMANCE-PROFILING.md).

DittoBench is the benchmark for Bittensor SN118, the Ditto subnet. This service
(`services/dittobench-api/` in the `ditto-subnet` monorepo) is the engine that
runs it: per submission it generates a fresh anti-cheat dataset (procedural tool
cases and a procedural persona memory haystack), runs a miner's harness over
every case, and scores the result deterministically.

The same binary runs in two places:

- On-chain, each subnet validator runs it to score miner submissions on its own
  hardware. See [What a validator does](#what-a-validator-does).
- Off-chain, the team hosts it as a keyless practice endpoint so miners can
  iterate without TAO or the chain. See [Off-chain practice](#off-chain-practice).

Generation is non-LLM and scoring is judge-free: a score is a pure function of
(dataset, transcript), graded by the deterministic checker in the in-tree
[`research/dittobench-datagen`](../../research/dittobench-datagen) module.
Anyone can reproduce a composite from the dataset seed and the transcript, so
there is no central scorer to trust.

## What a validator does

A subnet validator scores miner submissions and sets on-chain weights from the
results. This service is the scoring half of that job. Per submission it:

1. Loads the exact language-neutral OCI image built by the trusted screener.
   Validators never receive miner source: the scorer advertises
   `screened-image-source-free-v1`, and Platform then sends only the screened
   image and the artifact digest. Platform computes the structural anti-copy
   fingerprint from the trusted upload. A legacy request that still carries
   `tarball_url` is fingerprinted here as before; no ticket rebuilds source.
2. Generates a fresh randomized DittoBench dataset, so no two evaluations match
   and a memorized lookup table cannot score.
3. Seeds the harness, runs every tool and memory case, and grades each case
   deterministically.
4. Returns a `ScoreReport`: the composite, the per-case breakdown, and the
   anti-copy sketch the platform's duplicate gate consumes.

The validator worker in [`ditto/validator`](../../ditto/validator) drives the
engine end to end: it leases a scoring ticket from the platform, runs this engine
on a Docker-capable host, submits the signed score to the public ledger, and
recomputes the deterministic weights it sets on-chain. Because scoring is
judge-free and reproducible from the seed, any validator or third party can
re-derive a composite independently; no validator has to trust another's number.

Loading an image needs a Docker daemon, so a validator runs the engine on a VM
or similar host, not on a daemon-less platform. Point it at a dedicated
rootless daemon and require that boundary before accepting work (run from
`services/dittobench-api/`):

```sh
export DOCKER_HOST=unix:///run/ditto-validator-docker/docker.sock
export DITTOBENCH_REQUIRE_ROOTLESS_DOCKER=1
go run ./cmd/dittobench-api   # listens on :8000 (or $PORT; -port to override)
```

The validator image adds the Docker CLI and Git to the same statically linked
API binary. Build from the monorepo root because `services/dittobench-api/Dockerfile`
copies both `services/dittobench-api/go.mod` and `research/dittobench-datagen/go.mod`.
If the scorer is itself containerized, mount only the dedicated rootless socket
and set the same policy flag; do not mount `/var/run/docker.sock`:

```sh
# Run from the monorepo root
docker build -f services/dittobench-api/Dockerfile --target sandbox -t dittobench-api:sandbox .
docker run --rm \
  --user 65532:65532 \
  --group-add "$(stat -c '%g' /run/ditto-validator-docker/docker.sock)" \
  -v /run/ditto-validator-docker/docker.sock:/run/docker.sock \
  -e DOCKER_HOST=unix:///run/docker.sock \
  -e DITTOBENCH_REQUIRE_ROOTLESS_DOCKER=1 \
  -p 127.0.0.1:8000:8000 \
  dittobench-api:sandbox
```

The image runs the API as a non-root UID. The supplemental group must match the
Docker socket's group on the host; in Compose, use `group_add` with that numeric
GID. Docker Desktop users may need the socket GID exposed inside its VM instead
of the macOS host's value.

> **Security:** a rootful Docker socket is host-root-equivalent control even
> when the API process is non-root. The rootless daemon must run as a separate,
> empty host identity with no validator credentials. V7/V8 images are built by
> screeners without credentials, then run read-only with bounded tmpfs, memory,
> CPU, PIDs, file descriptors, IPC, logs, dropped capabilities, and
> no-new-privileges. Rootless limits a daemon/container escape to that empty
> identity; it does not make a shared host safe.

The binary is self-contained: dataset generation, execution, and grading run
locally with no external services. For how it slots into the validator stack,
see [`docs/VALIDATOR.md`](../../docs/VALIDATOR.md).

## Build targets and release alignment

`services/dittobench-api/Dockerfile` is a multi-stage Dockerfile built with the
monorepo root as context (`.`), so `services/dittobench-api/` and its in-tree
dependency `research/dittobench-datagen/` are always built as one reviewed
source unit. The retired `relay` target lives separately under
[`compat/model-relay/`](compat/model-relay/README.md):

| Target | Dockerfile | Context | Role |
| --- | --- | --- | --- |
| `sandbox` | `services/dittobench-api/Dockerfile` | `.` (monorepo root) | Active validator sidecar image (`dittobench-api` in [`docker-compose.yml`](../../docker-compose.yml)): statically linked `dittobench-api`, `updater-bootstrap`, Docker CLI, Git, and pinned confirmation/coding assets. |
| `runtime` | `services/dittobench-api/Dockerfile` | `.` (monorepo root) | Distroless (`gcr.io/distroless/static:nonroot`) image for hosted Cloud Run / off-chain practice (no Docker daemon or CLI). |
| `coding-executor-scorer` | `services/dittobench-api/Dockerfile` | `.` (monorepo root) | Dedicated coding-track scorer binary (`dittobench-coding-executor-scorer`) with Docker CLI and the locked coding policy. |
| `relay` | `services/dittobench-api/compat/model-relay/Dockerfile` | `services/dittobench-api/compat/model-relay` | Retired compatibility target verified against [`compat/model-relay/SHA256SUMS`](compat/model-relay/SHA256SUMS) and built only for `compat-2` validator updaters. Active inference uses the in-scorer broker and Platform inference proxy rather than `model-relay`. |

Both deployment paths eliminate local-vs-compose drift:

- **Source builds:** [`scripts/validator-compose.sh`](../../scripts/validator-compose.sh)
  requires a clean `services/dittobench-api` and `research/dittobench-datagen`
  tree, resolves `DITTOBENCH_SOURCE_REVISION` directly from
  `git log -1 --format=%H -- services/dittobench-api research/dittobench-datagen`
  (and `DITTOBENCH_SOFTWARE_VERSION` from root `pyproject.toml`), stamps those
  values into the `sandbox` image via build args, and rebuilds/replaces
  `dittobench-api` whenever that component revision changes.
- **Managed releases:** [`scripts/build-stack-release.py`](../../scripts/build-stack-release.py)
  removes every `build:` stanza and source-build anchor from
  `docker-compose.yml`, substitutes immutable GHCR `@sha256:` image digests for
  all managed services, and sets `pull_policy: never` so hosts only run the
  signed release artifacts.

Audits and releases always pin against the monorepo commit SHA (or the component
revision derived from it) or the immutable GHCR `@sha256:` digest rather than a
separate upstream repository pin.

## Off-chain practice

The team hosts the same engine as a practice endpoint so miners can iterate
against a fresh dataset without the chain:

```
https://dittobench-api-22790208601.us-central1.run.app
```

The hosted service covers fresh-dataset orchestration and memory recall. A
remote `harness_url` cannot reach the service's loopback-only tool endpoint, so
observable tool cases are self-report-capped rather than certified as observed.
For exact local tool observation, run
`python3 scripts/local-rehearsal.py --run-size small` from
[`miners/dittobench-starter-kit`](../../miners/dittobench-starter-kit). That
command starts this API with private-loopback practice enabled and drives a
local harness through the full v8 generator/scorer path.

The hosted instance does not build images (it has no Docker daemon), so to
practice you expose a reachable harness and submit its URL. No API key is
needed; your harness brings whatever model access it uses. Every request rotates
the dataset seed, so you cannot overfit to the practice set. The authoritative
evaluation is the on-chain validator run.

| Dimension              | Hosted remote rehearsal | On-chain validator |
| ---------------------- | ------------------------ | ------------------ |
| Tool-calling accuracy  | capped self-report for remote harnesses | validator-observed |
| Tool efficiency        | no exact remote observation | yes        |
| Latency (measured)     | yes (reported)     | yes                |
| Memory / embeddings    | yes (`run_size`)   | yes                |
| Fresh anti-cheat data  | yes                | yes                |
| Harness image execution | no (use `harness_url`) | yes            |
| TAO / chain            | no                 | yes                |

## How it fits with the starter kit

The companion monorepo directory
[`miners/dittobench-starter-kit`](../../miners/dittobench-starter-kit)
defines the miner harness: an HTTP server exposing `POST /run` (`RunRequest` to
`RunResponse`), `POST /seed` (load a fresh memory haystack), and `GET /health`.
You build your harness there, run it, expose it, then point this engine at its
URL.

```
miner harness (starter-kit)              scoring engine (services/dittobench-api)
  POST /seed <───────────────────────────  install a fresh memory haystack
  POST /run  <───────────────────────────  run a fresh anti-cheat dataset
  GET  /health                              health check + score
```

The future coding-repair lane has a separate, permanently weight-zero v1
contract. Its unexposed runner/freezer core and security boundary are documented
in [`docs/coding-runner-shadow.md`](docs/coding-runner-shadow.md); the separate
fresh-replay grader boundary is in
[`docs/coding-grader-shadow.md`](docs/coding-grader-shadow.md), and the
networkless supervisor adapter is in
[`docs/coding-sandbox-shadow.md`](docs/coding-sandbox-shadow.md). Health discovery
and the artifact-bound active canary are separated by
[`docs/coding-capability-certification-shadow.md`](docs/coding-capability-certification-shadow.md).
The locked Luna policy, miner-safe request fixture, and validator-only receipt
authority are frozen separately in
[`docs/coding-luna-relay-contract-shadow.md`](docs/coding-luna-relay-contract-shadow.md).
The unwired ticket-bound request, journal, settlement, revocation, and evidence
core is documented in
[`docs/coding-luna-relay-core-shadow.md`](docs/coding-luna-relay-core-shadow.md).
Green core tests do not imply a production supervisor/test-driver image,
private catalog, Platform lease, deployment, or score activation.

## Control-plane authentication

The API port serves the validator's operator control plane. Every route on it
except `GET /health` requires a high-entropy bearer credential:

```
Authorization: Bearer $DITTOBENCH_BROKER_CONTROL_TOKEN
```

The credential is the same bearer the validator already presents on the
inference-session routes, so there is one secret per host rather than a second
scheme. `DITTOBENCH_CONTROL_TOKEN` overrides it if a deployment wants the
control-plane secret separated from the inference-broker one. A valid token
must be at least **32 bytes** (e.g. `openssl rand -hex 32`), valid UTF-8 with
no whitespace or control characters, and must not be the published Compose
default placeholder.

### Zero-downtime secret rotation

Set `DITTOBENCH_CONTROL_TOKEN_PREVIOUS` (or
`DITTOBENCH_BROKER_CONTROL_TOKEN_PREVIOUS`) to the retiring 32+ byte secret
while rolling validators to the new primary token. Both primary and previous
tokens are compared in constant time; weak or default previous values are
ignored. Remove the `_PREVIOUS` variable once all callers use the new primary
token.

### Private interface binding

By default `dittobench-api` listens on `:<port>` (`0.0.0.0:<port>`) so Docker
Compose and Cloud Run deployments keep working unchanged. Host-systemd and
non-containerized deployments should bind strictly to loopback or a private
interface IP via `-bind <ip>` or `DITTOBENCH_BIND_ADDR=<ip>` (for example,
`-bind 127.0.0.1` or `DITTOBENCH_BIND_ADDR=127.0.0.1`; the `-bind` flag takes
precedence over `DITTOBENCH_BIND_ADDR`).

`GET /health` is the only route served without a credential. It returns a
constant `{"status":"ok"}` and reads nothing off the server, which is what makes
it safe to leave open for a container healthcheck. Any route added to the mux
later is protected by default — the public set is an allowlist, and a test
fails the build if a new route lands outside it unclassified.

### Rollout

`DITTOBENCH_CONTROL_AUTH_MODE` selects the posture:

| Mode | Behavior |
|---|---|
| `shadow` (default) | Checks the credential, logs what enforcement *would* reject (including weak/default tokens and unauthenticated loopback calls), serves the request anyway. |
| `enforce` | Rejects with `401` when the credential is absent, malformed, or unrecognized on every protected route and inference-broker control route, with **no loopback bypass**. |

Shadow is the default in `docker-compose.yml` so upgrading this service alone
changes no behavior for self-hosted stacks. Managed Ansible validator stacks
default to `enforce` using a generated 64-hex-char host-local secret. Before
switching a self-hosted deployment to `enforce`, set a per-host 32+ byte
`DITTOBENCH_BROKER_CONTROL_TOKEN` in `.env`, recreate both `dittobench-api` and
`ditto-subnet`, watch for `(shadow, would reject)` lines and confirm they have
stopped, then set `DITTOBENCH_CONTROL_AUTH_MODE=enforce` in `.env` and recreate
`dittobench-api`. Under `enforce` the process refuses to start if the token is
missing, shorter than 32 bytes, contains whitespace/control characters, or uses
the published Compose default.

## Endpoints

### `GET /health`
```sh
curl localhost:8000/health
# {"status":"ok"}
```

### `GET /v1/dataset?n=&seed=&bench_version=`
Pull a fresh randomized dataset to practice against. `seed` is random unless
pinned (pinning only reproduces a specific set); `n` defaults to 30 and
`bench_version` defaults to v9. Explicit v8 remains available for compatibility.
```sh
curl 'localhost:8000/v1/dataset?n=10'
```

### Validator capability negotiation

`GET /v1/capabilities` is a read-only validator-control-plane endpoint that
reports only public release identity and supported protocol numbers. Like every
control-plane route except `GET /health`, it takes the control-plane credential
(see [Control-plane authentication](#control-plane-authentication)). That
credential cannot authenticate the scorer's *answer*, though, because the scorer
itself holds it. Production Compose does not publish the
scorer port on the host. The validator instead binds the response to the
immutable signed stack descriptor supplied by Compose:

```json
{
  "software_version": "0.10.0",
  "source_revision": "0123456789abcdef0123456789abcdef01234567",
  "source_revision_origin": "binary",
  "source_revision_mismatch": false,
  "supported_bench_versions": [8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20]
}
```

`supported_bench_versions` lists the versions in the advertised v8–v20 window
that this build reports as production-ready (`supportedBenchVersions` in
`cmd/dittobench-api/main.go`). It is empty when the v8 efficiency readiness
check fails, and every scoring and practice request is then rejected. A
deployment that can launch untrusted miner images (screened images or source
builds) also reports it empty until its sandbox executor passes the isolation
check (`runtimeSupportedBenchVersions`), so validators do not negotiate work
that host cannot run safely.

Release identity is **derived from the compiled binary**, not asserted by the
environment. The image build links it in (run from the monorepo root):

```sh
docker build -f services/dittobench-api/Dockerfile --target sandbox \
  --build-arg DITTOBENCH_SOURCE_SHA=<40-hex commit> \
  --build-arg DITTOBENCH_SOFTWARE_VERSION=<release> .
```

`DITTOBENCH_SOFTWARE_VERSION` / `DITTOBENCH_SOURCE_SHA` remain as a **fallback**
used only when the image embedded nothing — they keep pre-existing images
working, but an environment variable can only ever state what an operator
*believes* is running. Recreating a container applies a new variable while
reusing the cached image, so the scorer would advertise a revision whose code it
does not contain. Two additive fields let a consumer tell the cases apart:

| field | meaning |
| --- | --- |
| `source_revision_origin` | `"binary"` (proven, compiled in) or `"env"` (asserted). Absent on scorers older than this field. |
| `source_revision_mismatch` | `true` when the binary and the environment named different revisions. The binary-derived value is still reported; treat the deployment as stale. |

`software_version_origin` reports the same distinction for the release string. A
mismatch never blocks startup — it is surfaced loudly in the log and in this
response so the subnet can degrade the validator instead of scoring blind.

Ask a container what it actually is, without starting it:

```sh
docker run --rm <image> version          # human-readable
docker run --rm <image> version -json    # machine-readable
```

It prints the embedded and asserted revisions, which one won, whether they
disagree, the release version, the supported bench versions, and the v7
calibration manifest digest with whether v7 is advertised.

The endpoint fails closed with 503 when the winning identity is absent or
malformed (including a deliberately stamped-but-malformed build). Validators
park the scoring attempt when an older scorer returns 404, the endpoint is
unreachable, the response is malformed, or the descriptor identity mismatches.
They do not retry against another version; an operator must issue a validator
retry from Backroom after correcting the scorer deployment.

Validators send canonical work to `POST /v2/score`, where `bench_version` is
required and must be one of the advertised `supported_bench_versions`. The
accepted response and every polled job echo `bench_version`; a completed report
also echoes it at `report.details.bench_version`. Validators must reject
disagreement at any layer. There is no `POST /v1/score`. Public practice
(`POST /v1/submit`) defaults an omitted `bench_version` to v9 and applies the
same supported-version check.

### `GET /v1/catalog?bench_version=`
The Ditto tool catalog the harness receives on every `/run`. It defaults to v9
and accepts explicit v8 for compatibility.
```sh
curl localhost:8000/v1/catalog
```

### `POST /v1/submit`
Generate a fresh dataset (rotating seed), run the harness over it, score, store,
and return. Three modes:

**Direct**: you run your own harness and the engine scores it (synchronous):
```sh
curl -X POST localhost:8000/v1/submit \
  -H 'Content-Type: application/json' \
  -d '{"harness_url":"http://localhost:9000","n":30}'
# {"run_id":"...","status":"done","composite":0.93,"tool_mean":0.93,"median_ms":42,"n":30,"seed":...}
```

**Sandbox**: the engine builds your submission in Docker and runs it, matching
the on-chain path (asynchronous; the build is slow). Returns `202` and a
`run_id`; poll `GET /v1/runs/{id}`. The container reaches only the locked gateway;
any model or provider key in `env` is dropped, so you cannot route around the
locked model:
```sh
curl -X POST localhost:8000/v1/submit \
  -H 'Content-Type: application/json' \
  -d '{"git_url":"https://github.com/<you>/<harness>","git_ref":"<40-character-commit-sha>","n":30}'
# {"run_id":"...","status":"queued","poll":"/v1/runs/..."}
```

For a monorepo, `git_subdir` selects the repository-relative Docker context.
Absolute paths, parent traversal, non-directories, and symlink escapes are
rejected after clone:

```json
{
  "git_url": "https://github.com/ditto-assistant/ditto-subnet",
  "git_ref": "<40-character-commit-sha>",
  "git_subdir": "miners/dittobench-starter-kit",
  "run_size": "small"
}
```

The Git source path requires the full lowercase commit SHA (`git rev-parse HEAD`)
after the commit has been pushed. Branches, tags, abbreviated SHAs, and an
omitted `git_ref` are rejected. The sandbox fetches that object and verifies
the checked-out `HEAD` before the Docker build begins.

**Full pipeline (`run_size`)**: the complete SN118 evaluation. Generate a fresh
anti-cheat dataset, push the haystack to the harness's `POST /seed`, run every
tool and memory case, grade deterministically, and aggregate. No key needed.
Target a reachable `harness_url`, or `git_url` for the Docker-build path (local
or on-chain only). Asynchronous; returns `202` and a `run_id`. Poll
`GET /v1/runs/{id}` for `queued`, `building`, `generating`, `seeding`,
`running`, a transient `waiting_for_relay` recovery pause, `scoring`, then
`done` or `failed`, with live `progress` and
`partial` per-case scores.

```sh
curl -X POST https://dittobench-api-22790208601.us-central1.run.app/v1/submit \
  -H 'Content-Type: application/json' \
  -d '{"harness_url":"https://<your-harness>","run_size":"small"}'
  # small | medium | full ; "seed":N pins the dataset
# {"run_id":"...","status":"queued","poll":"/v1/runs/..."}
```

| run_size | tool cases | memory cases | seeding waves | raw-pairs frac | isolation |
| -------- | ---------- | ------------ | ------------- | -------------- | --------- |
| small    | 6          | 6            | 1             | 0              | 0         |
| medium   | 40         | 52           | 4             | 0.45           | 4         |
| full     | 84         | 185          | 5             | 0.5            | 10        |

Config for the `run_size` path (all optional):

| Source                  | Default            | Purpose                                              |
| ----------------------- | ------------------ | ---------------------------------------------------- |
| `DITTOBENCH_PLATFORM_INFERENCE_PROXY_URL` env | required in production | exact platform chat endpoint accepted during ticket activation |
| `DITTOBENCH_EMBEDDING_UPSTREAM_URL` env | required in production | exact platform embedding endpoint used by the source-bound broker |
| `DITTOBENCH_BROKER_PORT` env | `11436` | harness-only local listener for ticket-scoped chat and embeddings |

The locked models are scored against every harness; their identities are frozen
in code and in the platform-issued ticket, not selected by validator or miner
environment.

### Harness images (on-chain only)

The active V7/V8 path loads the content-addressed image produced by the trusted
screener, then runs its HTTP contract. Rust, Python, TypeScript/JavaScript, Go,
Java, C/C++, C#, Ruby, or any other language is valid: the runtime contract is
only a root `Dockerfile` and the documented HTTP endpoints. Local development
may still build `git_url`/`tarball_url` source, but no GitHub/provider credential
is mounted into that untrusted build. The hosted practice instance has no Docker
daemon; submit a reachable `harness_url` there instead.

### `GET /v1/runs/{id}`
Fetch the job: `status`, `mode`, and (when `done`) the full `ScoreReport` with
the per-case breakdown, plus `transcript_sha256` — the digest of the run's
canonical transcript artifact. A sandboxed run that finishes or fails with its
memory sampled also carries `harness_memory`: the harness cgroup's
`memory.peak` and time-weighted P50/P95 of `memory.current` (1 MiB buckets),
which the validator forwards to Platform as unsigned operator telemetry
(SN-500). Returns `404` if unknown.
```sh
curl localhost:8000/v1/runs/<run_id>
```

Failed sandbox runs may also include a bounded `failure` object. Only
validator-owned resource exhaustion is marked `kind=validator_infrastructure`
with `retryable=true`; ordinary non-zero miner exits remain non-retryable. Its
diagnostics are limited to Docker state, exit code, OOM/cgroup counters, and
aggregate `/tmp` usage. Container IDs, environment, output, paths, and source
are never returned.

### `GET /v1/runs/{id}/transcript`
The run's canonical transcript artifact: every graded case's exact inputs (the
`RunResponse` as graded plus the validator-observed trajectory), sorted by
case id so the bytes — and therefore `transcript_sha256` — are deterministic.
Together with the seed-regenerated dataset this is everything a third party
needs to re-run the public grader and reproduce the score offline. Returns
`404` until the run finishes.
```sh
curl localhost:8000/v1/runs/<run_id>/transcript
```

## Scoring

Scoring is deterministic: a pure function of (dataset, transcript), reproducible
by anyone from the in-tree
[`research/dittobench-datagen`](../../research/dittobench-datagen) module. See
`docs/judge-determinism.md` for the grading rules.

Tool cases: deterministic trajectory and argument accuracy
(0.4 name-F1 + 0.4 arg-F1 + 0.2 order and extra-call discipline), scored on the
validator-observed trajectory. An observable case the harness did not execute
through the tool endpoint is capped at 0.5 in practice and scores 0 on the
scored path (observed execution is mandatory there). Result-usage cases also
require the served needle value in the answer; an answer carrying the served
decoy instead zeroes the usage half.

Memory cases (`run_size` only): per-`answer_kind` deterministic grading (value,
number, list, ordered list, duration, reversal, decline) with distractor
zeroing, over the response's answer slot with a prose fallback.

Composite: the mean tool score in direct mode; in the full pipeline
`0.5·tool_mean + 0.5·memory_mean`, then multiplied by three bounded integrity
factors (each at most 1): observed tool-efficiency (penalizes overshooting the
expected call budget on correctly-answered cases the validator watched execute
through the tool endpoint), canary-integrity (a canary leak multiplies by 0.5 and
compounds; an honest miss carries no composite penalty, since it is already
reflected in the case's own accuracy), and metamorphic-consistency (penalizes answering
paraphrased twins of the same fact inconsistently). tool_mean, memory_mean, and
per_category stay pure accuracy; the factors touch only the composite.

Latency is measured by the validator (the `/run` round trip, never
self-reported) and reported as `median_ms`. It is advisory telemetry: accuracy
and efficiency drive the score, not wall-clock, which on a remote harness mostly
reflects network and hardware.

## Anti-overfit

Every `/v1/submit` (and `/v1/dataset` without a pinned seed) rotates the seed, so
the dataset is fresh each time. Memorizing answers does not help; only a
genuinely correct harness scores well. The authoritative, larger evaluation lives
on the on-chain validator.

## Anti-copy

Duplicate detection is a platform-side gate, not part of any score computed here.
Platform computes the structural sketch itself at upload
(`apps/platform/ditto/api_server/structural_fingerprint.py`, a parity port of
`internal/astfp`). This engine forwards the observed tool-call trajectory, plus a
`structural_fingerprint` only on legacy source-bearing requests, which Platform
uses to fill a missing sketch and never to replace a stored one (see
`PROTOCOL.md`, Anti-copy signals). The gate holds a suspected copy for review, with first-seen protecting
the original author, and requires agreement across independent signals before
flagging, so independent convergence on the shared reference harness is not
penalized.

## Public endpoint hardening

The hosted practice instance is public, unauthenticated, and dials
caller-supplied harness URLs, so it guards against abuse:

- SSRF: `harness_url` must be an `http(s)` URL resolving to a public address.
  Loopback, RFC1918 private, link-local (including the `169.254.169.254` metadata
  IP), CGNAT, and multicast are rejected up front (`internal/netguard`), and the
  outbound dialer re-checks the connected IP to defeat DNS rebinding.
- Rate limiting: a per-IP sliding window on `/v1/submit` (`internal/ratelimit`)
  plus a single active `run_size` job per scorer; both return `429`. A full
  miner container is capped at 3 GiB RAM, 2 CPUs, 512 PIDs, and a 512 MiB
  writable `/tmp`; the root filesystem remains read-only. Keeping concurrency
  is bounded separately so those limits cannot overcommit the validator host
  alongside Docker, Pylon, and the worker. A request-body cap rejects oversized
  payloads.
- `DITTOBENCH_TRUSTED_PROXY_HOPS` (default `1`, range `0`–`8`): how many
  right-most `X-Forwarded-For` entries come from proxies this service trusts.
  The per-IP key is the entry that many positions from the right, never the
  left-most one, because callers can write the start of the header themselves.
  Use `1` behind the Google front end of a `*.run.app` URL, `2` behind an
  external Application Load Balancer (which appends client then its own
  address), and `0` when the service is exposed directly. A missing, short, or
  non-IP header falls back to the connection's peer address.
- `DITTOBENCH_ALLOW_PRIVATE_HARNESS`: set truthy for local dev or the Docker
  sandbox (loopback containers) to relax the SSRF guard. Leave it unset in
  production; the guard is on by default.
- Screened-image metadata pins integrity but is not an authentication token.
  The prebuilt-image path is therefore rejected on the public practice API and
  is only enabled on validator-owned sandbox deployments by the narrow
  `DITTOBENCH_ALLOW_SCREENED_IMAGES=1` opt-in. The validator must keep that API
  private. `DITTOBENCH_ALLOW_PRIVATE_HARNESS` is mutually exclusive with it: the
  API refuses to start when both are truthy.
  Imported archive and local runner tags are removed after each run so validator
  disks do not accumulate submission images.
- Canonical scoring requires the screener-built, digest- and image-ID-bound
  archive for every benchmark version. The sandbox also rejects a missing image
  before fetching source, unless a local development caller explicitly enables
  source builds in code. A `harness_url` practice submission builds nothing — the miner
  runs their own harness and this engine only drives and scores it — so it is
  outside the contract and remains the supported v8 practice path. The canonical
  validator path (`POST /v2/score`) still requires the screened image for every
  source kind, `harness_url` included.
- Miner containers run as an unprivileged UID with a read-only root filesystem,
  an ephemeral no-exec `/tmp`, all capabilities dropped, no-new-privileges,
  bounded CPU/memory/PIDs/file descriptors, and request-scoped cleanup.
  `DITTOBENCH_DB=/tmp/dittobench.db` is enforced after caller/image environment
  values so a screened image cannot depend on writing under `/app`. A container
  that exits before health is reported immediately instead of consuming the
  full health timeout.
  Set
  `DITTOBENCH_SANDBOX_SECCOMP_PROFILE` and
  `DITTOBENCH_SANDBOX_APPARMOR_PROFILE` to reviewed host profiles where those
  Linux security modules are available.

## See also

- `PROTOCOL.md`: the shared wire contract, including ticket-scoped platform
  inference and hosted embedding identity.
- `docs/judge-determinism.md`: why scoring is judge-free and how each case kind
  is graded.
- `docs/token-efficiency-v7.md`: the current quality-only scorer contract and
  platform-owned dynamic relative efficiency policy.
- `docs/hermes-benchmark/README.md`: the reproducible Hermes Agent adapter and
  sanitized full-v6 OpenRouter measurement.
- `docs/openclaw-benchmark/README.md`: the retired OpenClaw adapter’s history and
  sanitized full-v6 OpenRouter measurement.

## License

MIT. See [`LICENSE`](LICENSE).
