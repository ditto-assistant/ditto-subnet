"""Resumable S3 archival and bounded pruning for settled ``inference_requests``.

``inference_requests`` grows to tens of millions of rows (~23 GB / 62M+ rows in
production). Full-table scans time out, and non-resizable managed Postgres
volumes need bounded retention before migration.

Archiving and pruning are separate runs. ``run_archive`` never deletes.
``run_prune`` deletes only batches archived by an earlier run at least
``prune_lag_hours`` ago, after downloading and verifying each object again.

Safety invariants
-----------------
1. **Settled rows only:** never archive or delete ``status = 'started'`` rows.
2. **Retention floor:** refuse ``retention_days < 7`` (default 30 days).
3. **Expired grants only:** the table is the ``(grant_id, nonce)`` replay ledger,
   so both the select and the delete require a grant that expired before the
   retention cutoff. A live grant's nonces can never become replayable.
4. **Active bench rows stay:** outage voids re-count a run's requests on its
   serving grant, at any age, but only for the active bench version. The prune
   skips every batch holding a grant at or above that version, and the delete
   checks it again, so a void never sees missing or partial evidence.
5. **Verify-before-delete:** each object must match its gzip SHA-256, JSONL
   SHA-256, row count and primary-key set, both after upload and before delete.
6. **Bounded reads:** keyset pagination in ``(started_at, grant_id, nonce)``
   order on ``inference_requests_started_idx``; never a full-table count.
7. **Dry-run by default:** uploading and deleting each need ``apply=True``.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import os
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.db.queries.benchmark_rollout import active_bench_version

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncEngine

    from ditto.api_server.hippius import HippiusClient

SETTLED_STATUSES: frozenset[str] = frozenset({"completed", "failed", "canceled"})
MIN_RETENTION_DAYS = 7
MIN_PRUNE_LAG_HOURS = 24
FORMAT_VERSION = 1
MAX_BATCH_SIZE = 50_000

ARCHIVE_COLUMNS: tuple[str, ...] = (
    "grant_id",
    "nonce",
    "generation",
    "status",
    "request_kind",
    "model",
    "reserved_tokens",
    "max_chargeable_tokens",
    "prompt_tokens",
    "completion_tokens",
    "cost_microusd",
    "ledger_cost_microusd",
    "upstream_provider",
    "upstream_attempts",
    "openrouter_attempts",
    "fallback_phase",
    "terminal_error_code",
    "timed_out",
    "latency_ms",
    "started_at",
    "completed_at",
)
"""``inference_requests`` columns kept in the archive. Each row also carries its
grant's ``bench_version``; the grant row itself is never deleted."""


class ArchiveError(RuntimeError):
    """Fail-closed archival or verification error."""


@dataclass(frozen=True)
class ArchivePolicy:
    retention_days: int = 30
    batch_size: int = 5_000
    max_batches: int = 100
    prune_lag_hours: int = 48
    sleep_ms: int = 100
    prefix: str = "inference-requests-archive"
    statement_timeout: str = "30s"
    lock_timeout: str = "3s"

    def __post_init__(self) -> None:
        if self.retention_days < MIN_RETENTION_DAYS:
            raise ValueError(
                f"retention_days must be >= {MIN_RETENTION_DAYS}, "
                f"got {self.retention_days}"
            )
        if not 1 <= self.batch_size <= MAX_BATCH_SIZE:
            raise ValueError(
                f"batch_size must be in 1..{MAX_BATCH_SIZE}, got {self.batch_size}"
            )
        if self.max_batches < 1:
            raise ValueError(f"max_batches must be >= 1, got {self.max_batches}")
        if self.prune_lag_hours < MIN_PRUNE_LAG_HOURS:
            raise ValueError(
                f"prune_lag_hours must be >= {MIN_PRUNE_LAG_HOURS}, "
                f"got {self.prune_lag_hours}"
            )
        if self.sleep_ms < 0:
            raise ValueError(f"sleep_ms must be >= 0, got {self.sleep_ms}")
        clean = self.prefix.strip("/")
        if not clean or ".." in clean.split("/"):
            raise ValueError(f"invalid archive prefix {self.prefix!r}")


@dataclass(frozen=True)
class ArchiveCursor:
    """Resumable keyset cursor ordered by ``(started_at, grant_id, nonce)``."""

    started_at: datetime
    grant_id: str
    nonce: str

    def to_dict(self) -> dict[str, str]:
        return {
            "started_at": self.started_at.astimezone(UTC).isoformat(),
            "grant_id": self.grant_id,
            "nonce": self.nonce,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ArchiveCursor:
        raw_started = datetime.fromisoformat(str(data["started_at"]))
        if raw_started.tzinfo is None:
            raw_started = raw_started.replace(tzinfo=UTC)
        return cls(
            started_at=raw_started.astimezone(UTC),
            grant_id=str(UUID(str(data["grant_id"]))),
            nonce=str(UUID(str(data["nonce"]))),
        )

    def save(self, path: Path) -> None:
        pending = path.with_suffix(path.suffix + ".tmp")
        pending.write_text(json.dumps(self.to_dict(), sort_keys=True) + "\n")
        pending.replace(path)

    @classmethod
    def load(cls, path: Path) -> ArchiveCursor | None:
        if not path.exists():
            return None
        return cls.from_dict(json.loads(path.read_text()))


@dataclass(frozen=True)
class ArchiveBatchManifest:
    format_version: int
    batch_id: str
    archived_at: str
    max_bench_version: int
    cutoff: str
    min_started_at: str
    max_started_at: str
    row_count: int
    gzip_bytes: int
    gzip_sha256: str
    jsonl_sha256: str
    object_key: str
    cursor_end: dict[str, str]

    def to_json(self) -> bytes:
        return (
            json.dumps(
                {
                    "format_version": self.format_version,
                    "batch_id": self.batch_id,
                    "archived_at": self.archived_at,
                    "max_bench_version": self.max_bench_version,
                    "cutoff": self.cutoff,
                    "min_started_at": self.min_started_at,
                    "max_started_at": self.max_started_at,
                    "row_count": self.row_count,
                    "gzip_bytes": self.gzip_bytes,
                    "gzip_sha256": self.gzip_sha256,
                    "jsonl_sha256": self.jsonl_sha256,
                    "object_key": self.object_key,
                    "cursor_end": self.cursor_end,
                },
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")

    @classmethod
    def from_json(cls, raw: bytes) -> ArchiveBatchManifest:
        data = json.loads(raw.decode("utf-8"))
        return cls(
            format_version=int(data["format_version"]),
            batch_id=str(data["batch_id"]),
            archived_at=str(data["archived_at"]),
            max_bench_version=int(data["max_bench_version"]),
            cutoff=str(data["cutoff"]),
            min_started_at=str(data["min_started_at"]),
            max_started_at=str(data["max_started_at"]),
            row_count=int(data["row_count"]),
            gzip_bytes=int(data["gzip_bytes"]),
            gzip_sha256=str(data["gzip_sha256"]),
            jsonl_sha256=str(data["jsonl_sha256"]),
            object_key=str(data["object_key"]),
            cursor_end=dict(data["cursor_end"]),
        )


@dataclass(frozen=True)
class ArchivedBatch:
    """One verified batch waiting to be pruned."""

    manifest_key: str
    archived_at: datetime
    max_bench_version: int


class ArchiveState:
    """Local progress: the archive cursor and the log of archived batches.

    The log is append-only. A batch is pending until a ``pruned`` line follows
    its ``archived`` line. Losing the directory is safe: archiving starts again
    from the oldest row, and nothing already archived is deleted without a log
    entry.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self.cursor_path = directory / "cursor.json"
        self.log_path = directory / "batches.jsonl"

    def load_cursor(self) -> ArchiveCursor | None:
        return ArchiveCursor.load(self.cursor_path)

    def save_cursor(self, cursor: ArchiveCursor) -> None:
        cursor.save(self.cursor_path)

    def _append(self, entry: dict[str, Any]) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        # A crash can leave the last line cut short. End it here, so it does not
        # swallow the entry that follows.
        torn = False
        if self.log_path.exists() and self.log_path.stat().st_size:
            with self.log_path.open("rb") as existing:
                existing.seek(-1, os.SEEK_END)
                torn = existing.read(1) != b"\n"
        with self.log_path.open("a") as log:
            log.write(("\n" if torn else "") + json.dumps(entry, sort_keys=True) + "\n")
            log.flush()
            os.fsync(log.fileno())

    def record_archived(self, batch: ArchivedBatch) -> None:
        self._append(
            {
                "event": "archived",
                "manifest_key": batch.manifest_key,
                "archived_at": batch.archived_at.astimezone(UTC).isoformat(),
                "max_bench_version": batch.max_bench_version,
            }
        )

    def record_pruned(self, manifest_key: str, *, rows: int) -> None:
        self._append({"event": "pruned", "manifest_key": manifest_key, "rows": rows})

    def pending(self) -> list[ArchivedBatch]:
        if not self.log_path.exists():
            return []
        batches: dict[str, ArchivedBatch] = {}
        for line in self.log_path.read_text().splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                # Cut short by a crash. A lost ``archived`` line is written
                # again, because the cursor had not moved past its batch; a lost
                # ``pruned`` line only repeats a delete that finds no rows.
                continue
            key = str(entry["manifest_key"])
            if entry["event"] == "pruned":
                batches.pop(key, None)
            else:
                batches[key] = ArchivedBatch(
                    manifest_key=key,
                    archived_at=datetime.fromisoformat(entry["archived_at"]),
                    max_bench_version=int(entry["max_bench_version"]),
                )
        return list(batches.values())


@dataclass(frozen=True)
class ArchiveRunReport:
    cutoff: datetime
    dry_run: bool
    batches_processed: int
    rows_scanned: int
    rows_archived: int
    last_cursor: ArchiveCursor | None
    manifest_keys: tuple[str, ...]


@dataclass(frozen=True)
class PruneRunReport:
    cutoff: datetime
    dry_run: bool
    active_bench_version: int
    batches_verified: int
    batches_pruned: int
    batches_too_recent: int
    batches_held_for_active_bench: int
    batches_partly_held: int
    rows_verified: int
    rows_pruned: int


class ArchiveStorage(Protocol):
    async def put_object(self, *, key: str, body: bytes, content_type: str) -> str: ...

    async def get_object(self, *, key: str) -> bytes: ...


class HippiusArchiveStorage:
    """Adapter over :class:`HippiusClient` using presigned S3 operations."""

    def __init__(self, client: HippiusClient) -> None:
        self._client = client

    async def put_object(self, *, key: str, body: bytes, content_type: str) -> str:
        return await self._client.put_object(
            key=key, body=body, content_type=content_type
        )

    async def get_object(self, *, key: str) -> bytes:
        return await self._client.get_object(key=key)


def _serialize_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return (
            value.astimezone(UTC).isoformat()
            if value.tzinfo is not None
            else value.replace(tzinfo=UTC).isoformat()
        )
    if isinstance(value, UUID):
        return str(value)
    return value


def serialize_batch_rows(
    rows: Sequence[dict[str, Any]],
) -> tuple[bytes, bytes, str, str]:
    """Encode settled rows into deterministic JSONL and gzip bytes + SHA-256s.

    Refuses any in-flight row (``status == 'started'``) before serialization.
    """
    if not rows:
        raise ArchiveError("cannot serialize an empty archive batch")
    lines: list[str] = []
    for row in rows:
        status = row.get("status")
        if status not in SETTLED_STATUSES:
            raise ArchiveError(
                f"refusing to archive non-settled row with status={status!r}"
            )
        normalized = {
            col: _serialize_value(row.get(col))
            for col in (*ARCHIVE_COLUMNS, "bench_version")
        }
        lines.append(json.dumps(normalized, sort_keys=True, separators=(",", ":")))
    jsonl_bytes = ("\n".join(lines) + "\n").encode("utf-8")
    jsonl_sha = hashlib.sha256(jsonl_bytes).hexdigest()
    # mtime=0 makes gzip output byte-deterministic for reproducible digests.
    gzip_bytes = gzip.compress(jsonl_bytes, compresslevel=6, mtime=0)
    gzip_sha = hashlib.sha256(gzip_bytes).hexdigest()
    return jsonl_bytes, gzip_bytes, jsonl_sha, gzip_sha


def verify_gzip_archive(
    *,
    gzip_bytes: bytes,
    manifest: ArchiveBatchManifest,
    expected_keys: set[tuple[str, str]] | None = None,
) -> set[tuple[str, str]]:
    """Verify an archived ``.jsonl.gz`` payload and return its primary keys.

    Checks exact byte length, gzip SHA-256, uncompressed JSONL SHA-256, row
    count, settled status on every row, and optional exact primary-key set.
    """
    if len(gzip_bytes) != manifest.gzip_bytes:
        raise ArchiveError(
            f"archive size mismatch: expected {manifest.gzip_bytes}, "
            f"got {len(gzip_bytes)}"
        )
    actual_gzip_sha = hashlib.sha256(gzip_bytes).hexdigest()
    if actual_gzip_sha != manifest.gzip_sha256:
        raise ArchiveError("archive gzip SHA-256 mismatch")

    try:
        jsonl_bytes = gzip.decompress(gzip_bytes)
    except (OSError, EOFError, zlib.error) as exc:
        raise ArchiveError("archive gzip decompression failed") from exc

    actual_jsonl_sha = hashlib.sha256(jsonl_bytes).hexdigest()
    if actual_jsonl_sha != manifest.jsonl_sha256:
        raise ArchiveError("archive JSONL SHA-256 mismatch")

    try:
        lines = [line for line in jsonl_bytes.decode("utf-8").splitlines() if line]
    except UnicodeDecodeError as exc:
        raise ArchiveError("archive UTF-8 decoding failed") from exc
    if len(lines) != manifest.row_count:
        raise ArchiveError(
            f"archive row count mismatch: expected {manifest.row_count}, "
            f"got {len(lines)}"
        )

    observed_keys: set[tuple[str, str]] = set()
    for line in lines:
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ArchiveError("archive contains malformed JSONL row") from exc
        if not isinstance(item, dict):
            raise ArchiveError("archive JSONL row must be an object")
        if item.get("status") not in SETTLED_STATUSES:
            raise ArchiveError(
                f"archive contains non-settled status {item.get('status')!r}"
            )
        if "grant_id" not in item or "nonce" not in item:
            raise ArchiveError("archive JSONL row missing primary key fields")
        observed_keys.add((str(item["grant_id"]), str(item["nonce"])))

    if len(observed_keys) != manifest.row_count:
        raise ArchiveError("archive contains duplicate (grant_id, nonce) keys")
    if expected_keys is not None and observed_keys != expected_keys:
        raise ArchiveError("archive primary-key set differs from source batch")
    return observed_keys


async def fetch_archivable_batch(
    engine: AsyncEngine,
    *,
    cutoff: datetime,
    cursor: ArchiveCursor | None,
    policy: ArchivePolicy,
) -> list[dict[str, Any]]:
    """Fetch one index-bounded batch of settled rows older than *cutoff*."""
    cols = ", ".join(f"r.{column}" for column in ARCHIVE_COLUMNS)
    params: dict[str, Any] = {"cutoff": cutoff, "limit": policy.batch_size}
    after = ""
    if cursor is not None:
        # The plain ``>=`` bound is what the started_at index can seek to. The
        # row comparison alone, or an OR, would rescan from the oldest row.
        after = (
            "AND r.started_at >= :c_started "
            "AND (r.started_at, r.grant_id, r.nonce) > "
            "(:c_started, CAST(:c_grant AS uuid), CAST(:c_nonce AS uuid)) "
        )
        params |= {
            "c_started": cursor.started_at,
            "c_grant": cursor.grant_id,
            "c_nonce": cursor.nonce,
        }
    query = text(
        f"SELECT {cols}, g.bench_version FROM inference_requests r "
        "JOIN inference_grants g ON g.grant_id = r.grant_id "
        "WHERE r.started_at < :cutoff "
        "AND r.status IN ('completed', 'failed', 'canceled') "
        "AND g.expires_at < :cutoff "
        f"{after}"
        "ORDER BY r.started_at, r.grant_id, r.nonce LIMIT :limit"
    )

    async with engine.connect() as conn:
        await conn.execute(
            text(f"SET LOCAL statement_timeout = '{policy.statement_timeout}'")
        )
        result = await conn.execute(query, params)
        return [dict(row) for row in result.mappings().all()]


async def prune_verified_keys(
    engine: AsyncEngine,
    *,
    cutoff: datetime,
    active_bench_version: int,
    keys: Sequence[tuple[str, str]],
    policy: ArchivePolicy,
) -> tuple[int, int]:
    """Delete verified keys; return ``(rows deleted, rows still present)``.

    The settled, age, expired-grant and active-bench conditions are checked
    again here, so a grant renewed since archiving keeps its rows.
    """
    if not keys:
        return 0, 0
    grant_ids = [grant_id for grant_id, _ in keys]
    nonces = [nonce for _, nonce in keys]
    target = (
        "unnest(CAST(:grant_ids AS uuid[]), CAST(:nonces AS uuid[])) "
        "AS target(grant_id, nonce)"
    )
    delete = text(
        "DELETE FROM inference_requests AS ir "
        f"USING {target} "
        "JOIN inference_grants g ON g.grant_id = target.grant_id "
        "WHERE ir.grant_id = target.grant_id "
        "AND ir.nonce = target.nonce "
        "AND ir.started_at < :cutoff "
        "AND ir.status IN ('completed', 'failed', 'canceled') "
        "AND g.expires_at < :cutoff "
        "AND g.bench_version < :active_bench_version"
    )
    left = text(
        f"SELECT count(*) FROM {target} "
        "JOIN inference_requests ir "
        "ON ir.grant_id = target.grant_id AND ir.nonce = target.nonce"
    )
    arrays = {"grant_ids": grant_ids, "nonces": nonces}
    async with engine.begin() as conn:
        await conn.execute(text(f"SET LOCAL lock_timeout = '{policy.lock_timeout}'"))
        await conn.execute(
            text(f"SET LOCAL statement_timeout = '{policy.statement_timeout}'")
        )
        result = await conn.execute(
            delete,
            {**arrays, "cutoff": cutoff, "active_bench_version": active_bench_version},
        )
        remaining = await conn.scalar(left, arrays)
        return int(result.rowcount or 0), int(remaining or 0)


async def fetch_verified_batch(
    storage: ArchiveStorage, *, manifest_key: str
) -> tuple[ArchiveBatchManifest, set[tuple[str, str]]]:
    """Download a manifest and its object; return it with its verified keys."""
    raw_manifest = await storage.get_object(key=manifest_key)
    manifest = ArchiveBatchManifest.from_json(raw_manifest)
    if manifest.format_version != FORMAT_VERSION:
        raise ArchiveError(f"unsupported archive format {manifest.format_version}")
    gzip_bytes = await storage.get_object(key=manifest.object_key)
    return manifest, verify_gzip_archive(gzip_bytes=gzip_bytes, manifest=manifest)


async def verify_remote_manifest(
    storage: ArchiveStorage, *, manifest_key: str
) -> ArchiveBatchManifest:
    """Download a manifest and its ``.jsonl.gz`` object and verify integrity."""
    manifest, _ = await fetch_verified_batch(storage, manifest_key=manifest_key)
    return manifest


async def run_archive(
    engine: AsyncEngine,
    *,
    storage: ArchiveStorage | None,
    policy: ArchivePolicy,
    state: ArchiveState | None = None,
    now: datetime | None = None,
    apply: bool = False,
) -> ArchiveRunReport:
    """Upload and verify settled rows. Never deletes; a dry run only reads."""
    if apply and (storage is None or state is None):
        raise ValueError("storage and state are required when apply=True")

    archived_at = (now or datetime.now(UTC)).astimezone(UTC)
    cutoff = archived_at - timedelta(days=policy.retention_days)
    cursor = state.load_cursor() if state is not None else None
    prefix = policy.prefix.strip("/")
    batches_processed = 0
    rows_scanned = 0
    rows_archived = 0
    manifest_keys: list[str] = []

    for batch_num in range(1, policy.max_batches + 1):
        rows = await fetch_archivable_batch(
            engine, cutoff=cutoff, cursor=cursor, policy=policy
        )
        if not rows:
            break
        batches_processed += 1
        rows_scanned += len(rows)
        last_row = rows[-1]
        next_cursor = ArchiveCursor(
            started_at=last_row["started_at"].astimezone(UTC),
            grant_id=str(last_row["grant_id"]),
            nonce=str(last_row["nonce"]),
        )

        if apply:
            assert storage is not None and state is not None
            _, gzip_bytes, jsonl_sha, gzip_sha = serialize_batch_rows(rows)
            date_path = next_cursor.started_at.strftime("%Y/%m/%d")
            batch_id = (
                f"{next_cursor.started_at.strftime('%Y%m%dT%H%M%SZ')}-{jsonl_sha[:12]}"
            )
            object_key = f"{prefix}/{date_path}/batch-{batch_id}.jsonl.gz"
            manifest_key = f"{prefix}/{date_path}/manifest-{batch_id}.json"
            manifest = ArchiveBatchManifest(
                format_version=FORMAT_VERSION,
                batch_id=batch_id,
                archived_at=archived_at.isoformat(),
                max_bench_version=max(int(row["bench_version"]) for row in rows),
                cutoff=cutoff.isoformat(),
                min_started_at=str(_serialize_value(rows[0]["started_at"])),
                max_started_at=next_cursor.started_at.isoformat(),
                row_count=len(rows),
                gzip_bytes=len(gzip_bytes),
                gzip_sha256=gzip_sha,
                jsonl_sha256=jsonl_sha,
                object_key=object_key,
                cursor_end=next_cursor.to_dict(),
            )
            await storage.put_object(
                key=object_key, body=gzip_bytes, content_type="application/gzip"
            )
            await storage.put_object(
                key=manifest_key,
                body=manifest.to_json(),
                content_type="application/json",
            )
            verify_gzip_archive(
                gzip_bytes=await storage.get_object(key=object_key),
                manifest=manifest,
                expected_keys={
                    (str(row["grant_id"]), str(row["nonce"])) for row in rows
                },
            )
            rows_archived += len(rows)
            manifest_keys.append(manifest_key)
            # Log first: a crash before the cursor moves re-archives the batch.
            # The reverse order would leave it archived but never prunable.
            state.record_archived(
                ArchivedBatch(manifest_key, archived_at, manifest.max_bench_version)
            )
            state.save_cursor(next_cursor)

        cursor = next_cursor
        if len(rows) < policy.batch_size:
            break
        if policy.sleep_ms > 0 and batch_num < policy.max_batches:
            await asyncio.sleep(policy.sleep_ms / 1000.0)

    return ArchiveRunReport(
        cutoff=cutoff,
        dry_run=not apply,
        batches_processed=batches_processed,
        rows_scanned=rows_scanned,
        rows_archived=rows_archived,
        last_cursor=cursor,
        manifest_keys=tuple(manifest_keys),
    )


async def run_prune(
    engine: AsyncEngine,
    *,
    storage: ArchiveStorage,
    policy: ArchivePolicy,
    state: ArchiveState,
    now: datetime | None = None,
    apply: bool = False,
) -> PruneRunReport:
    """Delete batches an earlier run archived, after verifying them again.

    A dry run does everything except the delete.
    """
    resolved_now = (now or datetime.now(UTC)).astimezone(UTC)
    cutoff = resolved_now - timedelta(days=policy.retention_days)
    archived_before = resolved_now - timedelta(hours=policy.prune_lag_hours)
    # Read once per run: the active version only ever rises, so an older value
    # keeps more rows, never fewer.
    async with AsyncSession(engine) as session:
        active_version = await active_bench_version(session)

    verified = pruned = partly_held = rows_verified = rows_pruned = 0
    pending = state.pending()
    old_enough = [b for b in pending if b.archived_at <= archived_before]
    ready = [b for b in old_enough if b.max_bench_version < active_version]
    for index, batch in enumerate(ready[: policy.max_batches]):
        if index and policy.sleep_ms > 0:
            await asyncio.sleep(policy.sleep_ms / 1000.0)
        _, keys = await fetch_verified_batch(storage, manifest_key=batch.manifest_key)
        verified += 1
        rows_verified += len(keys)
        if not apply:
            continue
        deleted, remaining = await prune_verified_keys(
            engine,
            cutoff=cutoff,
            active_bench_version=active_version,
            keys=sorted(keys),
            policy=policy,
        )
        rows_pruned += deleted
        if remaining:
            partly_held += 1
            continue
        state.record_pruned(batch.manifest_key, rows=deleted)
        pruned += 1

    return PruneRunReport(
        cutoff=cutoff,
        dry_run=not apply,
        active_bench_version=active_version,
        batches_verified=verified,
        batches_pruned=pruned,
        batches_too_recent=len(pending) - len(old_enough),
        batches_held_for_active_bench=len(old_enough) - len(ready),
        batches_partly_held=partly_held,
        rows_verified=rows_verified,
        rows_pruned=rows_pruned,
    )
