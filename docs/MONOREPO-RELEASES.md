# Monorepo releases and hosted deploys

`release/components.toml` is the source of truth for release coupling. A path
selects its own component and reverse-dependents only. In particular, a miner
CLI-only change does not build the validator stack, while a DittoBench API
change rebuilds the digest-bound stack directly from the same checkout. There
is no cross-repository version-bump pull request.

The scorer's Go module replaces `dittobench-datagen` with the in-tree
`research/dittobench-datagen` module. A datagen change therefore selects the
generator, scorer, and validator-stack components in one release plan.

The shadow-only coding-repair compiler under
`research/dittobench-coding-datagen` is independently release-owned. It
verifies public practice and curation tooling but does not select the scorer or
validator stack, publish a runtime image, or affect weights. A future scored
coding service must add its own explicit dependencies rather than silently
joining the existing validator stack.

The shadow coding-agent reference harness under
`miners/dittobench-coding-starter-kit` is a separate release component that
depends on that public coding contract. Coding-datagen changes therefore
re-verify both components, while a starter-only change remains isolated. Its
release gate runs Rust formatting, Clippy, and tests from the exact merge
source and proves the pinned Dockerfile builds. It publishes no image, deploys
no service, and cannot affect scores or weights.

Language-neutral coding contract vectors live under
`packages/dittobench-coding-contract`. Changes there select the validator,
DittoBench API, coding datagen, coding starter kit, and validator stack so the
Python, Go, and Rust consumers cannot release against different canonical
bytes. The package remains shadow-only and contains no private corpus material.

Screener controller delivery does not depend on the legacy submission-builder
image job. Fleet descriptors retain the protocol 1 builder-image field so
existing hosts can accept them: a valid job digest wins, otherwise the producer
uses `release/screener-fleet-builder.digest` and emits a warning. Builder failure
or skip does not block descriptor promotion; cancellation still stops it. The
builder job continues to report its own failures. If neither reference is
valid, descriptor publication stops. Before publishing a fallback descriptor,
the protected `prod` job authenticates through the existing build WIF identity
and checks that the exact selected digest still exists in Artifact Registry.
A missing image, lookup failure, or mismatched digest stops publication; a
valid builder-job image skips this extra verification. Update the fallback only
from an immutable builder reference in a published fleet descriptor or Artifact
Registry.

The `Release` workflow first rejects a merge that a newer queued `main` push
already superseded. For the current merge, affected root surfaces and every
selected component verify the exact source in parallel before one aggregate
gate permits the semantic monorepo release. Hosted deploys and image publication
consume the resulting immutable release commit:

- the miner starter kit is released from `miners/dittobench-starter-kit`
  without rebuilding the validator stack;
- the shadow coding starter kit is exact-source verified without publishing or
  deploying a runtime artifact;
- Platform uses the reusable exact-SHA IAP deploy and migrates from
  `/opt/ditto-subnet/apps/platform`;
- Platform API/runtime changes also select Backroom, so both build and deploy
  from the same release. Dashboard-only changes deploy Platform without the
  practically unrelated Backroom redeploy;
- Backroom deploys `backroom.dittobench.ai` automatically and preserves its
  Cloudflare-encrypted Worker secrets;
- hosted DittoBench builds its Cloud Run runtime from the release commit;
- datagen publishes an immutable component digest, stages it on a zero-traffic
  Cloud Run revision, verifies an authenticated v8 generation, and only then
  promotes it to 100% traffic;
- screener image publication builds the exact release on a trusted GitHub
  runner and registers its immutable digest with Platform;
- an assembled, signed validator-stack descriptor advances the non-activating
  `candidate-compat-2` channel while remaining smoke tests continue, allowing
  opted-in validators to authenticate and pre-pull its exact component images;
  only the later `compat-2` promotion authorizes a transactional update;
- the capacity controller deploys from the exact release commit over IAP
  whenever orchestrator or screener source changes;
- release publication advances one keyless-signed screener-fleet descriptor;
  both Hetzner and live GCE overflow workers authenticate and pull that stable
  channel themselves. A zero-sized GCE fleet is a successful no-op and creates
  no GitHub-hosted discovery or SSH deployment run.

Release planning starts from the latest published semantic tag so queued or
failed pre-tag runs carry their changes into the next attempt. Once semantic
release has published a tag, that tag becomes the next planning baseline even
if a downstream deploy fails. Recover that release by re-running its failed
jobs; do not rely on a later source push to select already-tagged components.
Before spending runners on exact-source verification, a release attempt
refreshes `origin/main` and reports an already-stale merge as superseded. The
release job repeats that check immediately before making any version, tag, or
release mutation. If the verified merge is no longer current, it exits
successfully without releasing or deploying; GitHub's latest queued `main` run
then carries every change since the last published tag. Python Semantic Release
retains its own upstream check as the final fail-closed guard for a push in the
remaining race window.

## Release runner capacity

Root exact-source verification follows the affected source instead of running
the complete Python project for every component. Validator, miner CLI, shared
protocol, sandbox, and root dependency changes keep formatting, lint, typing,
integration checks, and three deterministic ordinary-test shards. A direct
validator-stack orchestration change runs the focused release-plan, workflow
security, Compose, and updater contract instead. An isolated Platform,
DittoBench, Backroom, screener, or starter-kit change relies on its owning
exact-source gate and skips unrelated root work. Mixed changes select the
strongest required mode, and an unknown mode or path fails closed.

The stable root fan-in accepts only the planned combination of successful and
skipped jobs before `verify-source` can permit semantic release. It never reuses
pull-request artifacts or trusts a caller-supplied shortcut. The v0.67.1 release
spent 100 seconds on the slowest root shard while its selected DittoBench gate
finished in 30 seconds; the focused contract covers more than 100 release and
stack assertions plus the updater integration cases, moving roughly 70 seconds
off that release shape's critical path. Full root changes preserve the existing
verification cost.

The release job runs the repository's hash-locked Python Semantic Release CLI
directly on the GitHub host after the final superseded-main check. Keep its
exact version in the dedicated `release` dependency group and `uv.lock`; the
upstream Docker action installs the same package but rebuilds a compiler-heavy
container before every invocation. The CLI itself emits the `released`,
`version`, `tag`, and `commit_sha` GitHub outputs consumed by the fan-out.

Platform pull-request CI and exact-source release verification both call
`.github/workflows/platform-verify.yml`. The reusable workflow runs static and
dashboard gates independently and splits the complete backend suite across four
standard public-repository runners. Release planning selects the backend and
dashboard surfaces separately, so neither surface reruns for an unrelated
Platform component.

The later DittoBench scorer build publishes one native child on each of the
standard GitHub-hosted `ubuntu-24.04` and `ubuntu-24.04-arm` runners. It
previously used the organization-configured `ubuntu-24.04-release-8core` and
`ubuntu-24.04-release-arm64-8core` larger runners in the
`release-larger-runners` group (limited to this repository and `release.yml`
on `main`, one concurrent runner per architecture). On 2026-11-29 that pool
stopped serving jobs and the v0.508.2 release queued indefinitely, so both
children moved to the standard runners per the fallback rule below. Moving
them back requires an organization admin to confirm the pool and its billing.
The fan-in job combines those immutable digests into the canonical
multi-platform index. This avoids running the cgo/tree-sitter arm64 compile
through QEMU: it took 2m38s under emulation in v0.62.2 versus 19.4s in a
cacheless native arm64 validation.

The frozen relay compatibility image builds in its own standard-runner lane
while both native scorer children compile. Keep its QEMU setup and cached
multi-platform build out of the scorer fan-in: that job should only combine the
two immutable native digests, so stack assembly can begin as soon as the last
scorer child is available.

Changed DittoBench API source runs its complete Go suite in the pre-release
exact-source gate. After semantic release, `prepare-dittobench` should only bind
the in-tree source revision and authenticate the pinned compatibility source;
the two native image builds then compile the exact release checkout. Do not put
the same Go toolchain setup and test suite back on that fan-out critical path.

The scorer's checksum-pinned LongMemEval input downloads in a deterministic
Docker `RUN` layer. A clean builder still fetches the immutable upstream URL
and fails unless its full SHA-256 matches, while subsequent release builds
restore the already-verified bytes from each architecture's BuildKit cache.
Do not switch this back to remote `ADD`: BuildKit revalidates that URL on every
build, which put 110 seconds of avoidable network work on the v0.63.4 arm64
critical path.

The validator image follows the same immutable native-child pattern, but uses
the standard `ubuntu-24.04` and `ubuntu-24.04-arm` runners. Standard-runner use
is free for this public repository, and keeping the validator off the bounded
larger-runner group lets its two builds run concurrently with the scorer builds.
The v0.63.2 release's emulated multi-platform validator job took 3m53s,
including 3m24s in the build-and-publish step.

Stack assembly keeps authentication fail-closed while overlapping independent
network work. The four first-party image indexes authenticate concurrently;
Pylon authenticates in its own build lane before that lane can satisfy the
assembly dependency; and the generated amd64 runtime smoke runs beside
descriptor assembly, pulling its exact dependency images concurrently before
startup. Final promotion still requires that smoke, both validator architecture
smokes, the signed descriptor, and candidate staging. In the v0.65.2 release,
the runtime boot alone occupied 54 seconds of the serialized assembly path.

Do not move short planning, tagging, verification, deployment, smoke, or
promotion jobs to the billed pools without measured job-level evidence. If
either larger runner or the group is removed, restore its native build job to
the matching standard GitHub-hosted architecture in the same change so
releases cannot queue indefinitely on a missing label.

Semantic release writes the monorepo version into datagen's Go provenance,
publishes the source-SHA tag once, and attaches that same monorepo release tag
to the exact digest so a partial rerun converges without overwriting immutable
tags. Semantic release, not Terraform, owns the running datagen image version.
Terraform owns its service shape and least-privilege release IAM, and ignores
image drift after the one-time creation bootstrap so an unrelated apply cannot
roll the generator back.

Manual Platform and screener dispatches also require the selected commit to be
the target of a semantic `vX.Y.Z` release tag. The visible `force` input is the
break-glass path for an exact non-release commit; using it delegates the
exception to the protected environment reviewer and is never automatic.
The capacity-controller workflow's direct manual dispatch is a separate
break-glass operator override: it intentionally bypasses
`SCREENER_CAPACITY_CONTROLLER_ENABLED` and the automatic tag opt-in, while
still requiring repository Actions access, the `prod` environment's branch
policy, and an exact 40-character revision. The current `prod` environment
has no required reviewer; manual dispatch is an explicit operator action,
not a separate approval gate.

Automatic capacity-controller deployment also requires the repository variable
`SCREENER_CAPACITY_CONTROLLER_AUTO_DEPLOY_TAG` to equal the exact semantic
release tag emitted by that run. An absent, empty, or different tag skips the
controller deploy even when `SCREENER_CAPACITY_CONTROLLER_ENABLED=true`. The
called workflow rechecks the tag byte-for-byte before authenticating because
GitHub expression equality is case-insensitive.
The screener owner must review the release and deliberately opt in to one tag;
clear the variable after that release to prevent a later matching rerun. A
manual controller dispatch remains the explicit path to deploy an exact
main-ancestry commit without enabling automatic deployment for later runs;
it does not require that commit to have a published release tag.

## Merge queue and GitHub rulesets

Ready pull requests land on `main` through Ditto Merge Queue
(`.ditto/merge-queue.toml`) instead of manual `gh pr merge` calls.

### Queue workflow and checks

- **Enqueue:** comment `@ditto merge` on the PR, run `heyditto merge add <pr>`,
  or call `update_merge_queue` (`action: add`). Leave with `@ditto merge stop`
  or `heyditto merge leave <pr>`, and check position with
  `heyditto merge status [<pr>]`.
- **Modifiers:** pass `urgent` to skip the 15-minute release batch window, or
  `fixes-base` to repair a held `main` branch after a failed post-merge gate.
- **Merge method:** squash (`method = "squash"`).
- **Unconditional `required_checks`:** `.ditto/merge-queue.toml` lists only
  checks that run unconditionally on every PR (`title`, `release-plan`,
  `validator-stack-runtime-e2e`, `lint-and-test / static`, and
  `lint-and-test / tests (0..2)`). A skipped or missing check in
  `required_checks` never settles as passed; path-filtered component CI checks
  (such as Platform, Backroom, DittoBench, and screener workflows) are still
  awaited while running without being listed in `required_checks`.
- **Post-merge watches and batching:** `[[merge_queue.after]]` watches
  `verify-source` on every push to `main` and `release` whenever a PR touches
  release-selecting paths. `[merge_queue.batch]` holds a 15-minute window on
  those same release-selecting paths so ready release PRs collapse into one
  `Release` run, while non-releasing PRs merge without waiting for a batch
  window. `ditto/tests/test_merge_queue_config.py` keeps the queue's required
  checks, Alembic sequence entry, and release path list aligned with
  `release/components.toml` and `.github/workflows/`.

### Alembic linear-history auto-reparenting

`.ditto/merge-queue.toml` configures a `[[merge_queue.sequence]]` block for
Platform migrations:

```toml
[[merge_queue.sequence]]
dir = "apps/platform/alembic/versions"
format = "alembic"
extension = ".py"
checks = ["Platform migration order", "migration-order/merge-result"]
```

When multiple PRs adding Alembic revisions are queued concurrently:

1. The first migration PR merges cleanly onto `main`, advancing the Alembic head.
2. Before merging the next queued migration PR, the merge queue parses its new
   `.py` migration under `apps/platform/alembic/versions`, automatically
   reparents its `down_revision` onto the newly merged head on `main` (and
   adjusts ordering metadata if needed), and pushes the updated PR branch.
3. The queue waits for both `Platform migration order` (the workflow job) and
   `migration-order/merge-result` (the commit status enforced by branch
   protection) to pass on the reparented head before squash-merging.

Authors should still rebase onto current `origin/main` before opening a PR and
verify locally with `python scripts/check_migration_order.py origin/main`.
Auto-reparenting resolves linear `down_revision` chaining, not semantic schema
conflicts on the same tables.

### GitHub branch ruleset prerequisite

GitHub rejects merge queue squash merges with HTTP 405 if a repository
`"update"` ruleset restricts who can update `main` without authorizing the
merge queue app.

- Repository `"update"` rulesets (specifically
  `ditto-subnet main admin-only updates`, ID `23616518`) must include
  `ditto-code` (`Integration 3889634`) with `bypass_mode: "pull_request"`.
- `bypass_mode: "pull_request"` permits `ditto-code` to merge approved pull
  requests while keeping direct pushes to `main` completely blocked.
- All SOC 2, independent code review, and required status-check rulesets must
  remain 100% enforced with zero bypass for `ditto-code`.

## Protected environment configuration

The `prod` GitHub environment must allow only `main` and contain:

- `GCP_WIF_PROVIDER`
- `GCP_PLATFORM_DEPLOY_SA`
- `GCP_SUBNET_BUILD_SA`
- `GCP_DITTOBENCH_DEPLOY_SA`
- `GCP_DATAGEN_RELEASE_SA`
- `GCP_SCREENER_DEPLOY_SA`
- `CLOUDFLARE_API_TOKEN`
- `CLOUDFLARE_ACCOUNT_ID`
- the existing Platform deploy-time application values

The `dev` environment needs only the Platform deploy identity and application
values. Infra outputs the service-account emails and exact WIF provider. No
static GCP key is used.

The release job reads `screener-controller-api-token-prod` through its dedicated
WIF identity into a mode-0600 runner file to register the trusted image digest.

Backroom application secrets are not Terraform values. Bootstrap them once
with `apps/backroom/scripts/bootstrap-worker-secrets.sh`; the script consumes
Google's OAuth JSON locally, streams `ADMIN_API_PASSWORD` from GCP Secret
Manager, and installs the encrypted Worker bindings in one Cloudflare deploy.
Only the scoped Cloudflare deployment token belongs in the GitHub environment.

## First activation order

1. Merge and apply the infra stack, but leave the capacity-controller flag off.
2. Configure the protected GitHub environments and populate the controller
   bearer secret version out of band.
3. Deploy Platform from a reviewed release so the trusted-build queue migration
   and controller API exist.
4. Enable and converge the capacity controller. For a later semantic release,
   opt in to its exact tag before automatic controller deployment, or use the
   protected manual dispatch for an already published release. Ansible remains
   the first-boot/configuration path.
5. Publish one screener image and verify the immutable digest registered in Platform.
6. Exercise GCE worker scale-out `0 -> 1` and verify the desired target returns
   to zero before retiring the pet screener. Physical scale-in remains deferred
   until claims can be fenced throughout deletion; drain excess capacity under
   operator control.

Merging application source performs semantic release and automatic runtime
deployment. Infrastructure remains separate: Terraform apply, first-boot
Ansible convergence, and initial secret population are explicit operator
actions backed by a reviewed plan.


## Generator scorer pull updates

`publish-generator-scorer` publishes a signed native scorer bundle after the
exact-source release gates. The generator scorer VM polls its own protocol-1
channel every minute; it verifies the digest and release identity, prepares the
sandbox images, drains its current lease and activates with rollback. See
`services/dittobench-api/docs/challenge-scorer.md` for adoption and recovery.

Datagen publication reuses the successful exact-source gate SHA instead of
running the full suite a second time. The publication script verifies ancestry
and an unchanged module tree, permitting only the literal semantic-release
version stamp. Any other source change refuses reuse. Standalone invocation
still runs the full suite, and publication always reruns the known vector and
builds the image from the tagged source. This removes the second ~20-minute
suite observed in the October 27 release without removing the merge gate.
