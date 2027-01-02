# Ditto Subnet Monorepo

This repository owns the public SN118 product and runtime as one release unit.
Use the repository agent skills instead of reconstructing cross-repository
context.

## Start every substantial task

```bash
python3 .agents/skills/ditto-subnet-context/scripts/lookup-context.py "<task>"
```

Load only the returned anchors and the relevant specialized skill:

- `.agents/skills/mine` for miner setup, local rehearsal vs on-chain scoring,
  packaging, upload, and local pre-submit review against the operator bar;
- `.agents/skills/subnet-status` for the miner view of live parameters: scoring
  bench, emission split, payout curve, champion, next epoch, and a hotkey's
  agents (public endpoints only);
- `.agents/skills/ditto-subnet-platform` for Platform, migrations, dashboard,
  and Backroom;
- `.agents/skills/ditto-subnet-benchmark` for validator, scoring, DittoBench,
  live case concurrency, datagen, and adapters;
- `.agents/skills/ditto-subnet-bench-version-bump` for shipping, activating, or
  auditing a `bench_version` contract across every layer;
- `.agents/skills/ditto-subnet-release-ops` for releases, deployments,
  screeners, Hetzner/GCE, GCP, Cloudflare, Terraform, and Ansible;
- `.agents/skills/ditto-subnet-preview` for preview plan validation, Foundry-style
  cheatcodes, the localstack/phase-1 scorer, and `.github/workflows/preview.yml`;
- `.agents/skills/wandb-ops` for live W&B run, metric, and table diagnosis;
- `.agents/skills/gcloud-ditto-readonly` for production DB reads, screener
  deployment diagnosis, and Platform app-VM disk inventory;
- `.agents/skills/ditto-subnet-worktree` plus `.agents/skills/github` for
  isolation and stacked PRs;
- `.agents/skills/ditto-subnet-dependabot-review` for Dependabot and other
  dependency-PR security review;
- `.agents/skills/backroom-review` for quarantine triage, high-score ATH
  review, and precedents;
- `.agents/skills/scoring-infra-triage` for a low or failed score that looks
  like infrastructure: find the failure, fix ours before any retry, pick the
  retry tool, or explain why the agent cannot be retried;
- `.agents/skills/miner-comms` for Discord/DM miner replies after a live
  Backroom investigation.

## Ownership map

| Surface | Path |
|---|---|
| Miner starter kit and local rehearsal | `miners/dittobench-starter-kit/`, `.agents/skills/mine/` |
| Miner live-status lookup | `.agents/skills/subnet-status/` |
| Miner CLI, validator, chain client | `ditto/` |
| Validator Compose and updater | `docker-compose.yml`, `scripts/` |
| Platform API, DB, dashboard | `apps/platform/` |
| Public subnet Backroom | `apps/backroom/` |
| DittoBench API and adapters | `services/dittobench-api/` |
| Screener capacity controller | `services/screener-orchestrator/` |
| Screener worker | `workers/screener/` |
| Shared screening protocol | `packages/ditto-screening-protocol/` |
| Benchmark datagen research | `research/dittobench-datagen/` |
| Shadow coding-repair research | `research/dittobench-coding-datagen/` |
| Shadow coding-agent starter kit | `miners/dittobench-coding-starter-kit/` |
| Terraform and Ansible | `infra/` |
| Release ownership graph | `release/components.toml` |
| Backroom quarantine and ATH review | `.agents/skills/backroom-review/` |
| Scoring infra-failure triage and retries | `.agents/skills/scoring-infra-triage/` |
| Miner Discord / DM replies | `.agents/skills/miner-comms/` |
| Dependabot / dependency-PR review | `.agents/skills/ditto-subnet-dependabot-review/` |
| Preview channels and mock engine | `ditto/preview/`, `preview/` |

## Cross-component changes

Change every producer, consumer, generated artifact, migration, test, release
selector, and operational contract in one monorepo stack. Do not create a
repository dispatch, version-bump PR, or bot sync between directories.

The validator remains stateless; Platform owns durable queues, leases, policy,
and persistence. DittoBench owns versioned execution/scoring. Research adapters
must use normal score paths. Backroom is the public SN118 operator console and
must keep privileged tokens and OAuth state server-side.

When a live diagnosis cannot see a production knob through Backroom MCP, add
the read tool. Do not leave operator settings, review budgets, last-applied
worker state, or audit trails only on the UI. Err toward more Backroom
visibility.

## Delivery

Conventional commits drive semantic releases for affected components. Platform
API changes affect Backroom; dashboard-only changes do not. Application deploys
may follow releases automatically. Enqueue ready PRs through Ditto Merge Queue
(`.ditto/merge-queue.toml`) with `@ditto merge` or `heyditto merge add <pr>`
instead of racing manual merges against Platform migrations or `Release` runs.
`required_checks` covers only unconditional PR checks, and `[[merge_queue.sequence]]`
(`format = "alembic"` on `apps/platform/alembic/versions`) automatically
reparents concurrent Platform migration PRs onto the latest head on `main` and
waits for `Platform migration order` and `migration-order/merge-result`. Keep
`ditto-code` (`Integration 3889634`, `bypass_mode: "pull_request"`) on the
`ditto-subnet main admin-only updates` ruleset (ID `23616518`) so merge queue
merges are not rejected with HTTP 405 while direct pushes stay blocked and SOC 2,
review, and status-check rulesets stay strictly enforced (see
`docs/MONOREPO-RELEASES.md`).
The preview workflow (`ditto.preview`) does not publish releases or `compat-2`;
ordinary merged package changes still use the release graph. Infrastructure
always uses protected Terraform plan/apply. Verify source, CI, merge, release,
deployment, migration, and live behavior as separate facts.

Never read or print provider secrets. Use Secret Manager or encrypted provider
bindings through consumers that do not return secret values.
