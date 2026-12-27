# Signed First-Seen Commitment Log (SN-521)

Status: **default OFF** (`DITTO_FIRST_SEEN_LOG_ENABLED=false`,
`DITTO_FIRST_SEEN_AUTHORITY_ENABLED=false`, `DITTO_FIRST_SEEN_CHAIN_ANCHOR=false`).
Code: `ditto/first_seen_log.py` (pure cryptographic core and offline verifier),
`ditto/db/queries/first_seen_log.py` (append-only DB queries),
`ditto/api_server/first_seen_authority.py` (shared ordering authority interface),
`ditto/api_server/first_seen_publisher.py` (periodic checkpoint publisher + chain-anchor stub),
`ditto/api_server/endpoints/public_first_seen.py` (public checkpoint feed),
`ditto/api_server/endpoints/admin_first_seen.py` (read-only inclusion proof API),
and Backroom MCP `get_first_seen_proof` (`backroom:read`).

## Problem

Copy court can only clear reuse of code that was public first, and proving
"who had it first" between two unreleased artifacts previously rested solely
on Platform's private database timestamps.

The first-seen commitment log provides a **commit-reveal** ordering ledger:

1. **Commit at upload:** inside the same atomic database transaction as an
   agent (`POST /api/v1/upload/agent`) or generator
   (`POST /api/v1/generator/submissions`) upload, Platform appends one
   hash-chained, Ed25519-signed commitment entry to `first_seen_log_entries`.
2. **Publish periodic Merkle roots:** Platform periodically builds an
   RFC-6962 binary Merkle tree over all entries `1..tree_size`, hash-chains the
   checkpoint to `prev_checkpoint_hash`, signs it with its Ed25519 role key,
   and publishes the checkpoint publicly on
   `GET /api/v1/public/first-seen/checkpoints`.
3. **Verify offline without trusting Backroom:** in a copy dispute, Backroom's
   read-only `get_first_seen_proof` tool returns a leaf commitment, its
   RFC-6962 Merkle audit path, and the covering signed checkpoint. Anyone with
   the published public Ed25519 key(s) can verify both inclusion and strict
   upload order offline using `ditto.first_seen_log` without trusting Backroom
   or Platform's database timestamps.

## Privacy & Leaf Schema

No source bytes, raw hotkeys, or raw coldkeys are ever written to the log or
published in checkpoints or proofs.

Each leaf (`schema_version = 1`) commits to:

| Field | Meaning |
|---|---|
| `seq` | Strictly contiguous 1-based log sequence number (`leaf_index = seq - 1`). |
| `artifact_id` | UUID of `agents.agent_id` or `generator_submissions.submission_id`. |
| `lane` | `"agent"` or `"generator"`. |
| `source_sha256` | Exact 64-hex SHA-256 of the uploaded archive bytes. |
| `tree_sha256` | Canonical 64-hex file-tree SHA-256 (`path NUL sha256 LF` in sorted path order), matching `generator_archive.tree_digest` across both lanes (nullable only if an unreadable legacy archive is backfilled). |
| `owner_commitment` | Keyed `HMAC-SHA256(owner_hmac_key, "ditto-first-seen-v1:owner:" + owner_key)`. Raw coldkeys/hotkeys are never stored or published; keying prevents metagraph dictionary attacks. |
| `uploaded_at` | Canonical UTC ISO-8601 upload timestamp. |
| `prev_entry_hash` | Previous entry's `entry_hash` (`"0" * 64` at `seq = 1`). |
| `entry_hash` | `SHA256("ditto-first-seen-v1:entry:" || canonical_json(leaf_body))`. |
| `leaf_hash` | `SHA256(0x00 || "ditto-first-seen-v1:leaf:" || bytes(entry_hash))`. |
| `signer_key_id` | `SHA256(raw_32_byte_ed25519_public_key)`. |
| `entry_signature` | Ed25519 signature over `"ditto-first-seen-v1:entry-sig:" || bytes(entry_hash)`. |

Both `first_seen_log_entries` and `first_seen_checkpoints` enforce append-only
immutability at the PostgreSQL layer with `BEFORE UPDATE OR DELETE` and
`BEFORE TRUNCATE` triggers (`guard_first_seen_log_append_only`).

## Signing-Key Custody & Rollout Flags

Every knob defaults to OFF (zero behavior change when unset):

| Env variable | Default | Purpose |
|---|---|---|
| `DITTO_FIRST_SEEN_LOG_ENABLED` | `false` | Enables atomic upload-time commitment writes and the periodic signed checkpoint loop. |
| `DITTO_FIRST_SEEN_AUTHORITY_ENABLED` | `false` | Enables using `first_seen_log_entries.seq` as the "uploaded strictly before" authority in `unreleased_copy` (and in the generator copy check via `ditto.api_server.first_seen_authority`). |
| `DITTO_FIRST_SEEN_CHAIN_ANCHOR` | `false` | Stub flag for optional on-chain checkpoint anchoring. Anchoring costs extrinsics and requires explicit operator approval; `anchor_checkpoint_on_chain(..., enabled=True)` raises `NotImplementedError`. |
| `DITTO_FIRST_SEEN_CHECKPOINT_INTERVAL_SECONDS` | `300` | Interval (>= 10s) between periodic checkpoint publication ticks. |
| `DITTO_FIRST_SEEN_LOG_SIGNING_KEY` | unset | Optional 32-byte Ed25519 seed (64 hex). When unset, Platform reuses its existing Ed25519 role key `DITTO_MODERATION_AUDIT_SIGNING_KEY` with strict cryptographic domain separation — no new secret infrastructure is required. |
| `DITTO_FIRST_SEEN_LOG_PREVIOUS_PUBLIC_KEYS` | unset | Comma-separated rotated 64-hex Ed25519 public keys kept for historical verification (falls back to `DITTO_MODERATION_AUDIT_PREVIOUS_PUBLIC_KEYS` when sharing the moderation key). |
| `DITTO_FIRST_SEEN_LOG_OWNER_HMAC_KEY` | unset | Optional 32-byte HMAC key (64 hex) for `owner_commitment`. When unset, derived via HKDF-SHA256 from the Ed25519 signing seed (`salt="ditto-first-seen-v1"`, `info="ditto-first-seen-v1:owner-commitment-hmac-key"`). |

If `DITTO_FIRST_SEEN_LOG_ENABLED=true` and no valid signing key is configured,
`check_config()` fails fast at boot so Platform never writes unsigned entries.

## Optional Additive Backfill

Historical `agents` and `generator_submissions` rows that predate activation
are never backfilled automatically. An operator may optionally run the
idempotent, additive script:

```bash
cd apps/platform
DITTO_FIRST_SEEN_LOG_ENABLED=true uv run python scripts/backfill_first_seen_log.py          # dry-run
DITTO_FIRST_SEEN_LOG_ENABLED=true uv run python scripts/backfill_first_seen_log.py --apply --publish-checkpoint
```

Backfill only appends missing `(lane, artifact_id)` rows at the tail of the
log with `backfilled = true`; it never rewrites or reorders existing entries,
and ordering authorities exclude `backfilled = true` entries from sequence
comparisons so out-of-band historical appends cannot reverse upload chronology
against live commitments.

## Offline Verification

Use `ditto.first_seen_log` directly in Python or via its CLI:

```bash
cd apps/platform
uv run python -m ditto.first_seen_log verify-proof proof_a.json --pubkey <64-hex-pubkey>
uv run python -m ditto.first_seen_log verify-order proof_a.json proof_b.json --pubkey <64-hex-pubkey>
```

To compare two artifacts offline:

1. Fetch the public checkpoints (`GET /api/v1/public/first-seen/checkpoints`)
   and pin the trusted `signer_public_keys` and the latest covering
   `checkpoint_id`.
2. Request both inclusion proofs pinned to that same `checkpoint_id` (via
   Backroom `get_first_seen_proof` or `GET /api/v1/admin/first-seen/proof`).
3. Run `verify_ordering(proof_a, proof_b, trusted_public_keys=...)`. Because
   RFC-6962 inclusion proofs bind the exact 0-based leaf index (`seq - 1`) via
   the split geometry of `tree_size`, valid proofs under the same signed
   checkpoint cryptographically establish `seq_a < seq_b` without trusting
   Backroom or Platform's live database. If the proofs anchor to different
   checkpoints, pass `--checkpoints checkpoints.json` so the verifier validates
   the signed checkpoint chain and checks `cp_a.tree_size < leaf_b.seq`.

## Interaction with Exact-SHA Public Handoff (SN-299) and Embargo (SN-302)

The first-seen commitment log and SN-299 / SN-302 answer **orthogonal**
questions in copy court and anti-copy enforcement:

| Mechanism | Question answered | Authoritative source |
|---|---|---|
| **First-seen log (SN-521)** | **Upload precedence:** Was artifact `A` uploaded strictly before artifact `B`? | Signed append-only `first_seen_log_entries` (`seq_a < seq_b`) anchored in public signed Merkle checkpoints (`first_seen_checkpoints`). |
| **Exact-SHA public handoff (SN-299)** | **Actual public availability:** Was artifact `A`'s exact SHA actually handed out on the unauthenticated public artifact route before `B` uploaded? | `artifact_fetch_audit` rows (`endpoint=public.artifact`, `requester_kind='public'`, `requester_id IS NULL`, exact `artifact_sha256 == sha256`, `fetched_at <= t_b`), read by `get_agent_source_release_evidence` and `copy_court_triage`. |
| **Source embargo (SN-302)** | **Release eligibility window:** When does a winning artifact become eligible for public source download? | Completed-payout `emission_confirmed_at + embargo_hours` for king agents (`artifact_release_settings_revisions`), or, for a paid or pinned generator, the earlier of `first_paid_at + embargo_hours` and `max(first_revealed_at, first_closed_at + embargo_hours)`, never earlier than the release row's `created_at + embargo_hours` (a 48h public notice on every row) (`generator_source_releases.py`). Under `disclosure = never` nothing new becomes eligible. |

How they interact across all four cases for two artifacts `A` and `B` from
different owners:

1. **`A` committed strictly before `B`, and `A` was still unreleased / inside its SN-302 embargo (no SN-299 public handoff before `B` uploaded):**
   - The first-seen log cryptographically proves `A` held the artifact first
     (`seq_a < seq_b`) without revealing `A`'s source or owner key.
   - Because SN-299 shows no exact-SHA public handoff before `B`'s upload,
     copy court cannot clear `B` as a fork of public code.
2. **`A` committed strictly before `B`, and `A` had an exact-SHA public handoff (SN-299) before `B`'s upload (after SN-302 embargo lapsed):**
   - Building on publicly released SN118 code is permitted. The first-seen log
     does **not** override SN-299 public-handoff clearance; it establishes the
     authoritative upload ordering and timestamp anchor against which `A`'s
     exact-SHA public handoff is compared.
3. **SN-302 embargo policy changes after `A` was released (`embargo_hours` lengthened or `disclosure` switched to `never`):**
   - Under SN-299, an actual exact-SHA public handoff remains permanent
     publication evidence even after a policy tightens (releases cannot be
     recalled). Likewise, first-seen log commitments remain permanent,
     append-only upload-order evidence. Neither rewrites history. The copy gates
     apply the same rule to a release that opened under an earlier policy
     revision, whether or not a handoff was recorded.
4. **Late SN-302 emission confirmation:**
   - Derived eligibility (`emission_confirmed_at + embargo_hours`) can arrive
     retroactively when the emission collector catches up; SN-299 explicitly
     separates derived eligibility from actual public handoff proof. The
     first-seen log similarly keeps upload precedence immutable at upload time
     regardless of later scoring, emission, or embargo state transitions.

## Shared Ordering Interface for `unreleased_copy` and Generator Copy Check (SN-520)

Both lanes share `ditto.api_server.first_seen_authority`:

- `FirstSeenLogOrderingAuthority(enabled=config.first_seen_log.authority_enabled)`
  exposes `seq_map(session, lane=..., artifact_ids=...)` and
  `is_strictly_before(session, lane=..., earlier_id=..., earlier_uploaded_at=..., later_id=..., later_uploaded_at=...)`.
- `decide_strictly_before(...)` is the pure comparison helper: when
  `authority_enabled=True` and both artifacts carry a first-seen log entry,
  `seq_a < seq_b` is authoritative (immune to cross-host DB clock skew); when
  `authority_enabled=False` or either artifact is a pre-log legacy row, it
  falls back identically to `(uploaded_at, artifact_id.int)` ordering.
- `unreleased_copy.py` (`IndexedAgent.first_seen_seq`) consumes this for
  `lane="agent"`. The generator copy check (SN-520) can call the exact same
  `FirstSeenLogOrderingAuthority` with `lane="generator"`.
