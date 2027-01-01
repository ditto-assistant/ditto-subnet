# Platform PostgreSQL backup and restore

SN-49 protects `ditto-pg-platform` in `ditto-app-dev/us-central1-a`. PGDATA
and WAL remain on its existing boot disk; the raw 50 GB data disk is untouched.
Snapshots are crash-consistent (`guest_flush=false`): recovery replays WAL as
after power loss. The online dump never stops/restarts PostgreSQL.

## Backup policy at a glance

This table describes what is configured. It is not a statement of SOC 2
compliance. How long backups, snapshots and keys must live is decided by the
policy agreed with the auditor; if that policy differs, change the configuration
and this table together.

| Topic | Current setting |
| --- | --- |
| Encrypted database backup | Nightly at 06:30 UTC, stored outside Google Cloud in a private Hippius bucket |
| Database disk snapshot | Daily at 06:00 UTC in Google Cloud |
| Backup retention | 30 newest complete daily backups, plus the first-day backup of each of the 12 newest months |
| Snapshot retention | 14 days |
| Encryption | The database dump and role export are encrypted with age on the database host before upload. The private key is not on that host. The manifest (sizes, digests, row counts, migration marker) is not encrypted. |
| Backup check | Every 6 hours from GitHub Actions: the newest backup is complete, matches its manifest in size, and is at most 36 hours old |
| Restore drill | Every Sunday at 08:17 UTC: a full restore into an isolated database |
| Who is alerted | The owner, Peyton-Spencer, by an assigned GitHub issue, and the private operations Slack channel once its webhook is configured |
| Backup key lifetime | One year, renewed every year. Current keys: created 2026-12-24, expire 2027-12-24 |
| Second copy of the encrypted backup | Not in place. The code is ready but disabled; see [Off-provider mirror](#off-provider-mirror) |

Evidence: runs of `platform-pg-restore-drill.yml` (check and drill), runs of
`platform-pg-backup-monitor.yml`, closed alert issues, and the incident record at
the end of this guide.

## Alerts

`platform-pg-backup-monitor.yml` runs every 2 hours and on every push to `main`.
It runs on GitHub, not on the database host, and holds no backup credential. It
alerts when:

- the latest backup check did not pass. That check fails when there is no backup
  from the last 36 hours, when the newest backup is missing or incomplete, and
  when the check itself cannot run;
- no backup check has passed for 20 hours;
- the latest restore drill did not pass, or none has passed for 10 days;
- a backup key expires within 45 days, again at 14 and 7 days, and weekly once it
  has expired;
- the monitor cannot read one of these sources.

While anything is wrong there is one open issue, "Platform database backup check
failed", assigned to the owner. A new kind of failure adds a comment; an ongoing
failure is repeated every 7 days. The issue closes itself on recovery. It is
public, so it never says what failed. The reason goes to Slack; a message Slack
refuses is retried on every run until it is accepted. Without Slack,
read `get_database_backup_status` in Backroom and the workflow runs.

Slack uses the existing operations webhook. It needs one owner step, because CI
has no read access to that secret:

```sh
gcloud secrets versions access latest --project=ditto-app-dev \
  --secret=SLACK_OPS_WEBHOOK_URL |
  gh secret set SLACK_OPS_WEBHOOK_URL --repo ditto-assistant/ditto-subnet --env prod
```

To run the check now: `gh workflow run platform-pg-restore-drill.yml -f task=check`.

**Key expiry dates** are in `infra/scripts/pg-restore/key-expiry.json`. Hippius
can list them, but only for the management token, which can also create and revoke
every storage key. A small reviewed file with two dates avoids giving CI that
power, and changing it needs admin review. A wrong date cannot hide a dead key for
long: the check uses the real reader key every 6 hours, and a dead writer key
fails the check once the last backup is 36 hours old.

Not covered: if GitHub Actions is down, or GitHub stops both cron and push runs
for this repository, no alert is sent until it recovers. The database disk
snapshots have no alert here; Backroom shows the newest one.

## Activation gates and evidence

Source/CI, merge/application release, protected Terraform apply, secret custody,
host convergence, and live backup/restore are separate stages. Token-creation
authorization does not authorize IAM changes, a merge, or production convergence.

1. Review the exact PR head and merge only with owner authorization. Application
   semantic releases can deploy Platform and Backroom after merge, but reader
   config and the DB timer are disabled until explicitly converged.
2. Dispatch `infra-plan-apply.yml` with root `gcp-platform`, operation `plan`,
   and these two targets (one comma-separated value):

   ```
   google_compute_resource_policy.platform_postgres_daily,module.pg_vm.google_compute_disk_resource_policy_attachment.boot_snapshot
   ```

   The first dedicated plan checker reports **2 creates, 0 updates, 0 deletes**.
   If that apply created the exact policy before an attachment failure, a fresh
   plan may report **1 create, 0 updates, 0 deletes** with that policy unchanged.
   The checker verifies the exact policy name, target disk/project/zone, daily
   schedule and retention in both cases.
   Paste its real output, exact main SHA, run id and sealed plan checksum into
   the PR. A local mocked-provider plan is not this evidence. Reject any VM
   replacement, disk recreation, or unrelated mutation. Apply only the reviewed
   binary plan through protected `infra-apply`, reusing the exact target string.
3. Provision recovery custody in the existing **`ditto-subnet`** project using
   [`subnet-recovery-project.md`](subnet-recovery-project.md). Its separate
   owner bootstrap links billing/enables APIs/delegates metadata administration;
   the protected `gcp-subnet-recovery` root creates six empty containers and the
   isolated restore identity. The old `gcp-platform` root owns only snapshot
   metadata IAM and two now-obsolete narrow state grants from the initial
   bootstrap. Recovery CI, federation, state and plan storage now have dedicated
   resources in `ditto-subnet`; their migration removes the shared CI grants
   that were reachable through inherited backend impersonation. Each plan has its own
   review/approval; never fold these into the two-resource snapshot plan.
   Verify the live app uses the dedicated Platform API identity. The DB VM has no attached
   service account (read-only inspection, 2026-10-04). The role fetches its three
   secrets on the authorized Ansible controller and copies root-owned files;
   the VM needs no cloud identity. Do not attach an identity to the DB VM (that
   could restart PostgreSQL). Do not create IAM or secrets out of band to bypass this
   reviewed Terraform phase.
4. Before storing the age identity, inspect **effective** Secret Manager IAM,
   including project/folder/org grants. The DB VM must have no path to the
   identity; neither Platform nor deploy/probe/worker identities may read it.
   Terraform creates containers only, never secret versions. Do not store any
   backup credential or age identity in `ditto-app-dev`: an audit on 2026-10-04
   found unconditional
   `roles/secretmanager.secretAccessor` grants to the default compute,
   Cloud Build, backend, GitHub Action and staging backend service accounts.
   These grants are not copied into `ditto-subnet`. The new project's initial
   project policy contained only Peyton's Owner grant on 2026-10-05, with no
   folder and no service-account members in the inspected organization policy.
   Recheck after apply, including indirect impersonation. CI apply has IAM
   administration and could change secret policies, so protected human review
   remains a custody boundary even without direct payload-read permissions.
   Keep the private-key secret empty until this effective-access review passes.
5. In Hippius Console (in-app Browser when available), verify
   `ditto-platform-pg-backups` stays private.
   Create distinct single-bucket writer and reader sub-tokens, using the
   owner-approved lifetime (one year since 2026-12-24). No all-bucket grant and no reuse
   of avatars, traces or Coding credentials. The writer needs write/delete;
   the reader must not write/delete. Capture one-time pairs directly into these
   Secret Manager versions **in `ditto-subnet`** without printing,
   screenshotting, returning or logging their bytes:

   | Credential | Secret |
   | --- | --- |
   | Writer access ID | platform-pg-backup-hippius-access-key-id |
   | Writer secret | platform-pg-backup-hippius-secret-access-key |
   | Reader access ID | platform-pg-backup-reader-access-key-id |
   | Reader secret | platform-pg-backup-reader-secret-access-key |

   Use a protected file/clipboard consumer and `gcloud secrets versions add
   --project=ditto-subnet --data-file=<protected-file>`, never command arguments
   containing a payload.
   Delete protected staging copies and clear the clipboard after capture.
   Verify anonymous GET/HEAD/LIST refusal, exact-bucket writer operations,
   reader write/delete refusal and cross-bucket refusal with synthetic encrypted
   objects before binding either token to production. Fail closed on a scope
   mismatch; do not broaden the token to make a probe pass.
6. The owner generates an age identity **offline**. Store the public recipient
   in `ditto-subnet/platform-pg-backup-age-recipient` and the private identity in
   `ditto-subnet/platform-pg-backup-age-identity`. Keep an independently
   protected human recovery copy. The DB VM receives only the public recipient. Restrict private
   identity reads to humans and the dedicated restore service account after
   checking inherited IAM. No private key in Terraform state, host config or PR.
7. Set protected prod environment variables from Terraform outputs:
   `GCP_PG_RESTORE_SERVICE_ACCOUNT` and
   `GCP_PG_RESTORE_WORKLOAD_IDENTITY_PROVIDER`. The isolated WIF provider admits
   only this main workflow, on schedule or dispatch, in prod. It has no SSH,
   production DB, provider writer, state bucket, or project-wide secret access.
   Install and read back `infra/github/platform-pg-backup-ruleset.json` with
   separately authorized repository-admin access before adding the private
   identity. It protects the workflow, every imported restore file, dependency
   lock and custody configuration with independent `admin` team review.
8. With separate host-convergence authorization, run
   `infra/ansible/playbooks/gcp-platform-pg-backup.yml`, limited to
   `ditto-pg-platform`, with `postgres_backup_enabled=true` in the reviewed
   host/group configuration after qualification. Do not rely on a one-time flag
   as a permanent source of truth.
   Run from an authorized controller whose `gcloud` identity may read only the
   needed writer pair and public recipient for this convergence. Secret fetches
   use `delegate_to: localhost`, `become: false` and `no_log: true`; do not use
   `--diff`, verbose secret debugging, fact caching or a delegated master token.
   The role installs exact Debian 13 amd64 pins:
   [age 1.2.1-1+b5](https://packages.debian.org/trixie/age),
   [awscli 2.23.6-1](https://packages.debian.org/trixie/awscli), and
   [python3-boto3 1.37.9-1](https://packages.debian.org/trixie/python3-boto3), plus
   [python3-requests 2.32.3+dfsg-5+deb13u1](https://packages.debian.org/trixie/python3-requests).
   Refresh pins through review if Debian archives change; do not silently float.
9. Enable the production-only Platform reader with
   `platform_database_backup_reader_enabled=true` in its separately authorized
   host configuration. Use `gcp-platform-backup-reader.yml`, limited to
   `ditto-platform-prod`, to write only the two reader entries into the existing
   app environment and create an exclusive protected temporary rollback copy. It
   verifies unrelated environment lines stay identical and restores the original
   file on a failed update, retaining the copy for recovery on failure and
   removing it after a verified successful update. Then run the normal reviewed app
   deployment to load the pair. It recreates both API processes and fails if either
   one does not have the settings on disk. Do not use `pm2 reload`: it keeps the
   old environment.
   Platform receives only the reader pair, never the writer or
   private age identity. Verify served API/Backroom SHA and authenticated
   `get_database_backup_status`; `disabled` or `unavailable` is not freshness.
10. On the DB VM, assert the three files in `/etc/ditto-pg-backup` are root-owned,
    single-link mode 0600; directory mode 0700; no age identity exists there.
    Assert `systemctl is-enabled ditto-postgres-backup.timer` and inspect
    `systemctl list-timers ditto-postgres-backup.timer`. Manually start only
    `ditto-postgres-backup.service` (never Postgres). Inspect its exit status,
    journal, remote encrypted objects and `last_success` marker.
11. Dispatch the real restore drill against the actual backup; inspect the run's
    exact SHA and result. Record two consecutive **unattended** 06:30 UTC timer
    successes, then the first 06:00 UTC GCE snapshot within 24 hours of apply.
    A successful manual run is not the two-night acceptance criterion.

## Backup contract and monitoring

Each run holds one read-only exported PostgreSQL snapshot while collecting the
migration marker and counts for `agents`, `screening_attempts`, `scores` and
running `pg_dump --snapshot`. The source counts therefore describe the archive,
not a moving live database. Roles/password hashes from `pg_dumpall --globals-only`
are streamed through age separately. No plaintext archive is staged or uploaded.

Staging is a private directory on `/var/tmp`, never the VM's RAM-backed `/tmp`.
The guard requires database size plus max(10 GiB, 20% of filesystem capacity).
The service uses flock, Nice=10 and idle I/O scheduling. Its failure unit emits
the fixed error marker `ditto-pg-backup: FAILED`. Catching SIGTERM unwinds staging
cleanup; a power loss/SIGKILL cannot run a trap, so review orphan encrypted local
directories after abnormal shutdown rather than claiming cleanup happened.

Multipart presigned requests avoid the existing provider direct-SDK signature
problem. Dumps and encrypted globals are uploaded and HEAD-size-verified before
the manifest commit marker. Retention runs only after those commits succeed:
30 newest complete daily groups and the latest first-day dump in each of the
12 newest months. Only exact date/timestamp/type-matching keys in daily/monthly
are eligible for deletion. Unknown keys and incomplete groups are untouched.

Listing parsers decode object keys once when the response declares
`EncodingType=url`, preserving literal percent escapes and opaque pagination
tokens; otherwise retention, restore discovery and status cannot match names.

A successful run atomically writes `/var/lib/ditto-pg-backup/last_success`
(UTC epoch and manifest SHA-256). Backroom reports newest object metadata and the
validated remote manifest commit, hours since its completion, freshness based
on the dump's start (stale after 36 h), and independently observed GCE snapshot
metadata. Remote commit freshness does not prove that a later retention operation
or the local service exit succeeded; inspect the local marker/journal for that.
The read reports missing/unavailable explicitly. It neither returns database
contents nor grants write authority. The weekly Sunday 08:17 UTC restore drill
fails on stale backups, mismatched encrypted SHA-256/size, wrong PostgreSQL major,
failed decryption/restore, different migration marker, or empty/core counts
outside 5%. It also restores the globals in the isolated database. The restore drill
and metadata reader allow at most five minutes of future clock skew; the
36-hour recovery-point age limit remains unchanged. The container
has no network or published ports; the runner shreds the key and DB files in an
always-run cleanup step. No decrypted artifact is uploaded.

## Restore from a GCE snapshot

This is an authorized recovery procedure, not part of online backup convergence.

1. Read and record the newest READY snapshot's exact source disk and timestamp.
   Prefer recovery into a new isolated VM first; keep the original disk intact.
2. Create a new disk from that exact snapshot in the intended zone. Attach it
   to the recovery VM, inspect filesystems, then boot/recover PostgreSQL and
   verify schema, roles and core counts. Never format the restored disk.
3. For a production swap, schedule a separately approved outage: stop the
   database/instance, detach the old boot disk without deleting it, attach the
   restored boot disk, and boot. Verify PostgreSQL recovery and both Platform
   environments before traffic restoration. Record Terraform drift and reconcile
   it without replacing the recovered VM/disk.
4. Roll back by stopping the replacement, reattaching the retained original
   boot disk, and booting it. Keep snapshots and original disk until acceptance.

## Restore from Hippius

Use the exact reviewed restore-drill script as the rehearsal. A manifest is the
commit marker; never select a dump without its matching encrypted globals and
manifest. Check backup age, both encrypted SHA-256 values and sizes before
decrypting. Use the matching PostgreSQL major plus pgvector/extensions.

Database collation must also match. Production uses libc (`locale_provider=c`),
`UTF8` encoding and `C.UTF-8` for both `collate` and `ctype`; the recovery image's
default `en_US.utf8` reverses some canonical hotkey comparisons and rejects valid
rows at the `owner_attestations` CHECK. The drill initializes with
`POSTGRES_INITDB_ARGS=--locale=C.UTF-8 --encoding=UTF8` and verifies the resulting
database profile before restoring globals or data. New manifests record
`database_locale` from the source database. Other declared profiles fail closed.
Only the first backup, `20261009T021522Z`, may omit that field: the drill pins
its two encrypted object digests and uses the independently verified source
profile above. Later backups must declare their locale. Retain all constraints;
never bypass a CHECK or alter production rows to make a rehearsal pass.

For an authorized human recovery, download only encrypted objects into a private
mode-0700 directory, consume the separately protected identity with
`age -d -i <identity-file> <encrypted-file>`, and pipe directly into
`pg_restore --exit-on-error --no-owner --no-privileges` against an isolated
target. Restore globals into that isolated target first (review collisions with
the target's initial superuser). Verify the Alembic row and all three counts,
then approve cutover separately. Never restore directly over production as a
test. Shred any plaintext staging copies; remove the disposable DB and identity
copies on success and failure. Preserve encrypted evidence for recovery.

## Off-provider mirror

Optional and **disabled** (`postgres_backup_mirror_enabled: false`). When enabled,
the database host uploads the same encrypted objects to a second S3-compatible
provider after the Hippius upload. It exists for the case where Hippius or its
keys fail, so nothing in the mirror path uses a Hippius credential.

- The mirror is attempted even when the primary upload fails, and any mirror
  problem, including an unreadable `mirror.json`, leaves the primary backup and
  its `last_success` marker intact. `last_mirror_success` records mirror copies.
- With `postgres_backup_mirror_required: true` (default) a failed mirror copy still
  makes the backup service exit non-zero: `FAILED (primary=ok mirror=http-403)`.
- The host never lists or deletes in the mirror. A stolen writer key, or a bug in
  retention, must not be able to destroy both copies.

Activation needs owner authorization at each step:

1. Create a private bucket at the second provider with versioning, **object lock**
   (at least 30 days) and a lifecycle rule that expires objects after that. A
   write-only key can still overwrite a name, so versioning and the lock are what
   protect old copies. Lifecycle may expire `daily/` sooner than `monthly/`.
2. Create two keys limited to that bucket. **Writer**: write, multipart, and read
   metadata (the upload checks the stored size). No delete, no lifecycle, no
   object-lock bypass. **Reader**: list and read only. Prove with a synthetic
   object that the writer cannot delete it.
3. Through a reviewed change to the `gcp-subnet-recovery` root and
   `check-subnet-recovery-plan.py`, add four empty secrets,
   `platform-pg-backup-mirror-{access-key-id,secret-access-key}` (writer) and
   `platform-pg-backup-mirror-reader-{access-key-id,secret-access-key}`, and grant
   the restore identity access to the reader pair only. Apply it, then add versions.
4. Set the `prod` environment variables `PG_BACKUP_MIRROR_ENDPOINT`,
   `PG_BACKUP_MIRROR_BUCKET` and `PG_BACKUP_MIRROR_REGION`. Set the matching
   `postgres_backup_mirror_*` host settings, enable the mirror, and converge
   `gcp-platform-pg-backup.yml --limit ditto-pg-platform`.
5. Start `ditto-postgres-backup.service` once and confirm `last_mirror_success`.
   Then restore from the mirror. An unrestored copy does not count as a backup:

   ```sh
   gh workflow run platform-pg-restore-drill.yml -f task=restore-mirror
   ```

6. Add the mirror keys to `key-expiry.json` and `KEY_NAMES` in `monitor.py` if they
   expire.

Not covered yet: the monitor does not watch the mirror. A mirror failure shows only
in the host journal and in a dispatched `restore-mirror` run, which has its own
run name and never counts as a primary drill. Schedule that drill as part of
activation.

To recover from the mirror by hand, follow "Restore from Hippius" with the mirror
reader key; names, manifests and encryption are identical.

## Rotation and rollback

### Yearly Hippius key rotation

Start when the 45-day alert opens. Rotate the writer and the reader. Keep the old
keys active until step 6 has passed. Do not use the API's `rotate` call: it
revokes the old key before the new one is installed. Creating and revoking keys
and touching the hosts each need the owner's authorization.

1. **Record the old keys.** With the management token (`HIPPIUS_MANAGEMENT_TOKEN`
   in `ditto-app-dev`), call
   `GET https://api.hippius.com/api/objectstore/sub-tokens/?status=active`. Note
   the `id`, `actions`, `buckets` and `expires_at` of the backup writer and
   reader. The [API schema](https://api.hippius.com/openapi.json) is the
   reference. Never print or paste the token.
2. **Create the replacements.** `POST` to the same URL once per key, with the same
   `actions` as the old key, `"scope_type": "single_bucket"`, the one backup
   bucket in `bucket_names`, and `expires_at` one year ahead. The answer contains
   `accessKeyId` and `secret` once only.
3. **Add Secret Manager versions** in project `ditto-subnet`. Pass the values from
   the API answer straight to `gcloud secrets versions add <secret>
   --project=ditto-subnet --data-file=-` inside one process. Nothing may reach the
   terminal, the shell history or an unprotected file. The writer pair goes to
   `platform-pg-backup-hippius-access-key-id` and
   `platform-pg-backup-hippius-secret-access-key`; the reader pair goes to
   `platform-pg-backup-reader-access-key-id` and
   `platform-pg-backup-reader-secret-access-key`.
4. **Install on both hosts.** Database host (writer):
   `gcp-platform-pg-backup.yml --limit ditto-pg-platform`. PostgreSQL is not
   restarted. Platform host (reader): `gcp-platform-backup-reader.yml --limit
   ditto-platform-prod`, then dispatch the normal Platform deploy so the API loads
   the new pair.
5. **Verify scope** with synthetic encrypted objects: the writer can write and
   delete only in the backup bucket; the reader can read but not write or delete;
   neither reaches another bucket; anonymous access is refused.
6. **Verify use.** Start `ditto-postgres-backup.service` on the database host and
   confirm it succeeds. Dispatch `platform-pg-restore-drill.yml` twice, with
   `task=check` and `task=restore`. Confirm Backroom
   `get_database_backup_status` reports `fresh`.
7. **Record the new dates** in `infra/scripts/pg-restore/key-expiry.json` and in
   the policy table above, through a reviewed pull request. The alert closes after
   it merges.
8. **Revoke the old keys**: `POST
   https://api.hippius.com/api/objectstore/sub-tokens/<id>/revoke/` for the two
   ids from step 1, and only those. Then disable their Secret Manager versions
   with `gcloud secrets versions disable <version> --secret=<secret>
   --project=ditto-subnet`. Run `task=check` once more.

### Age key rotation and pausing

For age rotation, generate offline, retain old identities for as long as any
retained backup needs them, and add the new identity to the restore identity
file before switching the DB's public recipient. Test both an old and a new
backup with the combined restore identity file. Delete no old key until its
last encrypted backup has aged out and human recovery custody is confirmed.

To pause uploads after authorization, stop/disable only
`ditto-postgres-backup.timer`; do not stop PostgreSQL or delete retained objects.
Keep snapshots active. Re-enable/restart the timer to resume. Removing the
snapshot attachment/policy or revoking IAM is a separate reviewed Terraform
rollback; `KEEP_AUTO_SNAPSHOTS` preserves existing recovery snapshots.

## Local validation

```sh
terraform -chdir=infra/terraform/stacks/gcp-platform init -backend=false -input=false -lockfile=readonly
terraform -chdir=infra/terraform/stacks/gcp-platform validate
terraform -chdir=infra/tests/compute-snapshot init -backend=false -input=false -lockfile=readonly
terraform -chdir=infra/tests/compute-snapshot test
python3 infra/ansible/tests/test_postgres_backup.py
python3 infra/scripts/test-platform-pg-backup-workflow.py
python3 infra/scripts/pg-restore/test_monitor.py
(cd infra/ansible && uvx --from ansible-core==2.21.2 ansible-playbook --check -i localhost, tests/postgres-backup.yml)
(cd apps/platform && make lint lint-copy typecheck test)
(cd apps/backroom && scripts/platform-contract/generate.sh && pnpm check && pnpm test && pnpm build)
```

Render/check-mode assertions prove configured modes/enabling, not actual host
files or timer execution. Mocked providers and fixtures do not prove the live
Terraform plan, private bucket permissions, encrypted production upload,
restore, or two-night unattended run.

## Incident record: no encrypted backup from 2026-11-01 to 2026-12-24

| | |
| --- | --- |
| Last good backup before the gap | 2026-11-01 |
| Next good backup | 2026-12-24 |
| Expired keys first noted | 2026-12-05, in [#3716](https://github.com/ditto-assistant/ditto-subnet/pull/3716) |
| Fixed | 2026-12-24 |

**What happened.** The nightly encrypted backup stopped succeeding after
2026-11-01. The weekly restore drill failed every Sunday from 2026-11-08 to
2026-12-20.

**Cause.** The Hippius storage keys had a 30-day lifetime and expired on
2026-11-08 without being renewed. Later the free-space guard on the database host
also refused to start a backup. The available records do not explain the failures
between 2026-11-01 and the key expiry on 2026-11-08.

**Why it lasted.** The failures were written to the database host's journal, to
Backroom and to the GitHub Actions history. No alert was sent to a person. An audit
in #3716 noted the expired keys on 2026-12-05, but they were not renewed then.

**Impact.** No new encrypted copy of the database was stored outside Google Cloud
for about seven and a half weeks. Daily disk snapshots with 14-day retention
continued throughout, so recovery to a recent day stayed possible from Google
Cloud. Production service was not affected by the backup failures. No data loss
is known.

**Fix (2026-12-24).** New storage keys were created and installed, the database
disk was enlarged ([#3959](https://github.com/ditto-assistant/ditto-subnet/pull/3959)),
a backup succeeded, and a full
[restore drill](https://github.com/ditto-assistant/ditto-subnet/actions/runs/51509760215)
passed.

**Prevention.**

- The alerts described above reach the owner when a backup, a drill or a key needs
  work, and when the check itself cannot run.
- Keys now last one year, with notices 45, 14 and 7 days before expiry.
- Platform deploys now load changed settings and fail if a running API process
  does not have them, so a rotated reader key cannot be left unused.
- Still open: turning on the [off-provider mirror](#off-provider-mirror).
