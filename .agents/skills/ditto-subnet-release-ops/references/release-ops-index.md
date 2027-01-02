# Release and operations index

## Ownership

| Concern | Canonical paths |
|---|---|
| Affected-component graph | `release/components.toml`, `scripts/release-plan.py` |
| Ditto Merge Queue and GitHub rulesets | `.ditto/merge-queue.toml`, `ditto/tests/test_merge_queue_config.py`, `docs/MONOREPO-RELEASES.md` |
| Semantic release and images | `.github/workflows/release.yml` |
| Platform deployment | `.github/workflows/platform-deploy.yml` |
| Screener controller deployment | `.github/workflows/screener-controller-deploy.yml` |
| Hosted DittoBench checks/build | `.github/workflows/dittobench.yml` |
| Capacity controller | `services/screener-orchestrator/` |
| Screening worker runtime | `workers/screener/` |
| Production DB / Targon logs | `.agents/skills/gcloud-ditto-readonly/` |
| GCP and Cloudflare state | `infra/terraform/stacks/` |
| Hippius Coding secret containers | `infra/terraform/stacks/gcp-platform/main.tf`, `infra/ansible/roles/platform_app/` |
| Hetzner screener journals | `.agents/skills/ditto-subnet-release-ops/scripts/read_screener_logs.sh` (`logs`, company Tailscale, no sudo) |
| Host convergence | `infra/ansible/` |
| Platform app VM disk | `.agents/skills/ditto-subnet-release-ops/references/platform-host-disk.md`, `app_boot_disk_gb` |
| Validator updater | `scripts/validator-stack-auto-update.sh` |
| Generator scorer (`challenge-scorer`) pull updater | `scripts/generator-scorer-auto-update.sh`, `infra/ansible/roles/generator_scorer/`, `services/dittobench-api/docs/challenge-scorer.md`; live build via Backroom `get_generator_scorer` |
| CPM (model_context) scorer GPU image and pull updater | `Dockerfile.cpm-scorer-release`, `scripts/cpm-scorer-auto-update.sh`, `infra/ansible/roles/cpm_scorer/`, `infra/terraform/stacks/gcp-platform/cpm-scorer.tf`; channel `ditto-subnet-stack:cpm-scorer-stable-1` |
| Bench activation across agents and generators | `.agents/skills/ditto-subnet-bench-version-bump/SKILL.md`, `research/dittobench-datagen/docs/tandem-upgrades.md` |
| Screener fleet updater (rolling activation, drain fallback) | `scripts/screener-fleet-auto-update.sh`, `scripts/screener-fleet-drain.py`, `docs/hetzner-screener-fleet.md` |

## Release graph expectations

- `platform_api` affects aggregate `platform` and dependent `backroom`.
- `platform_dashboard` affects aggregate `platform`, not `backroom`.
- `screener_orchestrator` depends on `screener` and deploys controller plus trusted builder behavior from the exact release commit.
- `validator_stack` binds validator, sandbox Docker, and DittoBench images into one signed descriptor.
- Infrastructure paths produce plan/apply work, not an application semantic release shortcut.

Verify rather than memorize:

```bash
python3 scripts/release-plan.py --help
rg -n '^\[component\.|depends_on|paths' release/components.toml
rg -n 'permissions:|environment:|workload_identity|needs\.|if:' .github/workflows
```

## Validation

```bash
uv run pytest ditto/tests/test_release_plan.py ditto/tests/test_release_workflow.py -q
uv run --project services/screener-orchestrator pytest services/screener-orchestrator/tests -q
terraform -chdir=infra/terraform/stacks/gcp-platform fmt -check
terraform -chdir=infra/terraform/stacks/gcp-platform validate
terraform -chdir=infra/terraform/stacks/cloudflare-dittobench validate
```

Validate shell syntax for every changed operational script and parse every changed workflow as YAML.

## Live proof ladder

1. Exact source and PR head.
2. Current required checks and reviews.
3. Merge commit and semantic release/tag.
4. Built artifact digest and provenance.
5. Deployed revision on the owning runtime.
6. Health plus functional/client-visible behavior.
7. Rollback rehearsal or a bounded, reviewed rollback command.

Do not collapse these into “green” or “deployed.”

## Secret boundary

Use GitHub environments and WIF for CI identity, Secret Manager for provider/runtime secrets, and encrypted Worker bindings for Backroom. Tests may invoke `gcloud secrets versions access` only inside a consumer pipeline that never echoes, logs, returns, or stores the value beyond a mode-0600 temporary file with cleanup.
