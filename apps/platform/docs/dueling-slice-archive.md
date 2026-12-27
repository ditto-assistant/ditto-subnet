# Dueling slice archive

Each dueling slice (bench v16+) is kept in
`dueling_slice_preparations.slice_bytes`. While miner source stays private,
nobody can regenerate a slice, so Platform's copy is the only one and is never
pruned. This job moves old copies to private object storage.

## What moves, and when

A slice is eligible when all of these hold (`eligible_clauses`):

- its season is revealed, and was at least 7 days ago (the score dispute window);
- no issued ticket pins it, and no expired ticket issued in the last 30 days
  does (that slot can be leased again on the same slice);
- no Cathedral lease is issued or running on it;
- no operator restored it in the last 7 days.

For each one, the archiver uploads a gzip copy, reads it back, checks the
SHA-256 of the decompressed bytes against `slice_sha256`, and only then clears
the column. The clearing `UPDATE` checks eligibility again. A crash at any step
leaves the database bytes, a verified object, or both.

## Who reads slice bytes

| Reader | After archiving |
|---|---|
| Validator lease (`resolve_dueling_slice`) | reads the archive, checks the digest; 503 with `Retry-After` if it cannot |
| Cathedral lease (`resolve_slice`) | same path |
| Queue readiness (`dueling_season_window`) | open seasons only; an archived row counts as ready |
| `list_dueling_slices` | size from `archive_raw_bytes`, plus `bytes_archived` |
| Public slice list, scores, audits | use digests, never the bytes |
| Reproducing a disputed score | `restore_dueling_slice` puts the bytes back for 7 days |

## Storage

- **Where:** the Platform's existing private object bucket (`STORAGE_BUCKET`),
  under `dueling-slices/v1/`. No new cloud resource or credential. Never the
  public mirror, never Hippius.
- **Privacy:** public access prevention is enforced and access is by IAM only.
  Anyone who can read that bucket can read hidden cases, the same people who
  can read private miner archives. Objects use the provider's default
  encryption, not a key of ours.
- **Retention:** kept until someone deletes them. No lifecycle rule matches the
  prefix. A replaced or deleted object stays recoverable for 30 days.
- **Cost:** roughly 0.4 GB a day at about $0.026 per GB-month, so about $0.30 a
  month after the first month and about $4 a month after a year.

## Turn it on

Use Backroom. Read `get_dueling_slice_archive` before and after each step, and
move on only when `failed_rows` is 0.

1. `set_dueling_slice_archive` with `mode: dry_run`. `last_tick` shows one
   batch's raw and compressed size. Nothing is written to storage or to a slice.
2. `mode: copy`. Objects are uploaded and verified; the database keeps its
   bytes. Wait for `copied_rows` to reach `eligible_rows`, then check a few with
   `verifyPreparationId`.
3. `mode: archive`, `maxSlicesPerTick: 1`. Check that `archived_rows` rises and
   that one archived slice still verifies.
4. Raise `maxSlicesPerTick` to 10 (about 14,000 slices a day; about 800 are
   made).

`mode: off` stops it within a minute. Archived slices stay readable.

## What it gives back

Clearing a column does not shrink the disk. Autovacuum marks the space free
inside the table's own file and new slices reuse it (`reusable_bytes`). So this
stops the growth; it does not lower disk usage. With about 9 days of slices
kept in the database, the table levels off near its current size.

Shrinking the file is optional and rarely worth it. `VACUUM (FULL)` rewrites
the table under an exclusive lock that blocks every v16+ lease, and needs free
space for a full second copy. If it is ever needed: pause scoring, set
`lock_timeout = '5s'`, and run it on `dueling_slice_preparations` alone.
`pg_repack` avoids the long lock but is not installed. Never do either on
`inference_requests` while the disk is tight.
