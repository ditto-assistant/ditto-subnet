# Inference request archive

`inference_requests` keeps one row per brokered model call and is the largest
table in the database (about 62M rows, 23 GB in December 2026).
`scripts/archive_inference_requests.py` copies old rows to object storage and,
in a separate later run, deletes them. Nothing runs it automatically: no
deploy, timer or API route calls it.

## What can go

A row is archived when it is settled, older than `--retention-days` (default
30, minimum 7), and its grant expired before that same cutoff. The table is the
replay ledger for `(grant_id, nonce)`, so a row whose grant could still be used
stays.

A batch is deleted only when all of these also hold:

- an earlier run archived it at least `--prune-lag-hours` ago (default 48,
  minimum 24), so the readback is not served from the upload's own cache;
- its object is downloaded again and matches its size, both SHA-256 digests,
  row count and key set;
- every row's grant is for a bench version below the active one.

## Who reads old rows

| Reader | Age it needs |
|---|---|
| Admission, settlement, nonce replay | the grant's lifetime (hours) |
| Runtime, failure and decision-lane metrics | 24 hours at most |
| Outage voids (sweep, `void_infra_confirmation_scores`) and retest sample evidence | any age, **active bench version only** |
| Frontier oracle refusal check | its current attempt |
| `model-relay trace-backfill` | any age; a pruned row can no longer be exported this way |

The active-version rule is what keeps outage voids correct. They re-count a
run's failed calls on its serving grant, so a half-pruned grant would raise the
failure share and could void a good score.

## Running it

`INFERENCE_ARCHIVE_BUCKET`, `INFERENCE_ARCHIVE_ACCESS_KEY_ID` and
`INFERENCE_ARCHIVE_SECRET_ACCESS_KEY` are required (`_ENDPOINT` and `_REGION`
are optional). Use a private bucket. `--state-dir` holds the cursor and the log
of archived batches; keep the same directory for every run.

```sh
A="uv run python scripts/archive_inference_requests.py --state-dir /var/lib/inference-archive"
$A                                  # 1. dry run: what would be archived
$A --apply --max-batches 20         # 2. archive a small window, delete nothing
$A --prune                          # 3. at least 48 hours later: verify, delete nothing
$A --prune --apply --max-batches 5  # 4. delete a small window
```

A dry run is always the default. `--verify-manifest <key>` checks one batch
without touching Postgres. Both modes resume where they stopped, and repeating
a batch is harmless.

Deleting rows does not shrink the files. Autovacuum frees the space for reuse
inside the table. Returning it to the disk needs a rewrite of the table, which
is a separate decision.

## Overlap with the relay

`model-relay trace-backfill --delete` also exports and deletes these rows, into
the trace buckets. It deletes in the same run as the export and does not keep
rows for the active bench version. Do not run both tools with deletion on.
