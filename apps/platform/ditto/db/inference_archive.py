"""Resumable S3 archival and bounded pruning for settled ``inference_requests``.

``inference_requests`` grows to tens of millions of rows (~23 GB / 62M+ rows in
production). Full-table scans time out, and non-resizable managed Postgres
volumes need bounded retention before migration.

Safety invariants
-----------------
1. **Settled rows only:** never archive or delete ``status = 'started'`` rows.
2. **Retention floor:** refuse ``retention_days < 7`` (default 30 days).
3. **Index-driven keyset pagination:** iterate in ascending
   ``(started_at, grant_id, nonce)`` order using ``inference_requests_started_idx``
   with bounded ``statement_timeout`` and ``lock_timeout``; never run
   ``SELECT count(*)`` over the full table.
4. **Verify-before-delete:** every archived ``.jsonl.gz`` object is read back
   from S3, verified against its exact gzip SHA-256, uncompressed JSONL SHA-256,
   row count, and primary-key set before any ``DELETE`` executes.
5. **Dry-run by default:** callers must explicitly opt into ``apply=True`` to
   upload and ``prune=True`` to delete.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID

from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncEngine

    from ditto.api_server.hippius import HippiusClient

SETTLED_STATUSES: frozenset[str] = frozenset({"completed", "failed", "canceled"})
MIN_RETENTION_DAYS = 7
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


class ArchiveError(RuntimeError):
    """Fail-closed archival or verification error."""


@dataclass(frozen=True)
class ArchivePolicy:
    retention_days: int = 30
    batch_size: int = 5_000
    max_batches: int = 100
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
class ArchiveRunReport:
    cutoff: datetime
    dry_run: bool
    prune: bool
    batches_processed: int
    rows_scanned: int
    rows_archived: int
    rows_verified: int
    rows_pruned: int
    last_cursor: ArchiveCursor | None
    manifest_keys: tuple[str, ...]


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
        normalized = {col: _serialize_value(row.get(col)) for col in ARCHIVE_COLUMNS}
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
) -> int:
    """Verify an archived ``.jsonl.gz`` payload against its manifest.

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
    return len(observed_keys)


async def fetch_archivable_batch(
    engine: AsyncEngine,
    *,
    cutoff: datetime,
    cursor: ArchiveCursor | None,
    policy: ArchivePolicy,
) -> list[dict[str, Any]]:
    """Fetch one index-bounded batch of settled rows older than *cutoff*."""
    cols = ", ".join(ARCHIVE_COLUMNS)
    if cursor is None:
        query = text(
            f"SELECT {cols} FROM inference_requests "
            "WHERE started_at < :cutoff "
            "AND status IN ('completed', 'failed', 'canceled') "
            "ORDER BY started_at ASC, grant_id ASC, nonce ASC "
            "LIMIT :limit"
        )
        params: dict[str, Any] = {"cutoff": cutoff, "limit": policy.batch_size}
    else:
        query = text(
            f"SELECT {cols} FROM inference_requests "
            "WHERE started_at < :cutoff "
            "AND status IN ('completed', 'failed', 'canceled') "
            "AND (started_at > :c_started "
            "     OR (started_at = :c_started "
            "         AND (grant_id, nonce) > "
            "             (CAST(:c_grant AS uuid), CAST(:c_nonce AS uuid)))) "
            "ORDER BY started_at ASC, grant_id ASC, nonce ASC "
            "LIMIT :limit"
        )
        params = {
            "cutoff": cutoff,
            "c_started": cursor.started_at,
            "c_grant": cursor.grant_id,
            "c_nonce": cursor.nonce,
            "limit": policy.batch_size,
        }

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
    keys: Sequence[tuple[str, str]],
    policy: ArchivePolicy,
) -> int:
    """Delete an exact set of verified settled primary keys under lock_timeout."""
    if not keys:
        return 0
    grant_ids = [grant_id for grant_id, _ in keys]
    nonces = [nonce for _, nonce in keys]
    stmt = text(
        "DELETE FROM inference_requests AS ir "
        "USING unnest(CAST(:grant_ids AS uuid[]), CAST(:nonces AS uuid[])) "
        "AS target(grant_id, nonce) "
        "WHERE ir.grant_id = target.grant_id "
        "AND ir.nonce = target.nonce "
        "AND ir.started_at < :cutoff "
        "AND ir.status IN ('completed', 'failed', 'canceled')"
    )
    async with engine.begin() as conn:
        await conn.execute(text(f"SET LOCAL lock_timeout = '{policy.lock_timeout}'"))
        await conn.execute(
            text(f"SET LOCAL statement_timeout = '{policy.statement_timeout}'")
        )
        result = await conn.execute(
            stmt,
            {"grant_ids": grant_ids, "nonces": nonces, "cutoff": cutoff},
        )
        return int(result.rowcount or 0)


async def verify_remote_manifest(
    storage: ArchiveStorage, *, manifest_key: str
) -> ArchiveBatchManifest:
    """Download a manifest and its ``.jsonl.gz`` object and verify integrity."""
    raw_manifest = await storage.get_object(key=manifest_key)
    manifest = ArchiveBatchManifest.from_json(raw_manifest)
    gzip_bytes = await storage.get_object(key=manifest.object_key)
    verify_gzip_archive(gzip_bytes=gzip_bytes, manifest=manifest)
    return manifest


async def run_archive(
    engine: AsyncEngine,
    *,
    storage: ArchiveStorage | None,
    policy: ArchivePolicy,
    now: datetime | None = None,
    cursor: ArchiveCursor | None = None,
    cursor_file: Path | None = None,
    apply: bool = False,
    prune: bool = False,
) -> ArchiveRunReport:
    """Run dry-run inspection or verified S3 archival + optional bounded pruning."""
    if prune and not apply:
        raise ValueError("prune=True requires apply=True (verify-before-delete)")
    if apply and storage is None:
        raise ValueError("storage is required when apply=True")

    resolved_now = (now or datetime.now(UTC)).astimezone(UTC)
    cutoff = resolved_now - timedelta(days=policy.retention_days)
    active_cursor = cursor
    if active_cursor is None and cursor_file is not None:
        active_cursor = ArchiveCursor.load(cursor_file)

    prefix = policy.prefix.strip("/")
    batches_processed = 0
    rows_scanned = 0
    rows_archived = 0
    rows_verified = 0
    rows_pruned = 0
    manifest_keys: list[str] = []

    for batch_num in range(1, policy.max_batches + 1):
        rows = await fetch_archivable_batch(
            engine,
            cutoff=cutoff,
            cursor=active_cursor,
            policy=policy,
        )
        if not rows:
            break

        batches_processed += 1
        rows_scanned += len(rows)
        first_started = _serialize_value(rows[0]["started_at"])
        last_row = rows[-1]
        last_started_dt = last_row["started_at"]
        if isinstance(last_started_dt, str):
            last_started_dt = datetime.fromisoformat(last_started_dt)
        if last_started_dt.tzinfo is None:
            last_started_dt = last_started_dt.replace(tzinfo=UTC)
        next_cursor = ArchiveCursor(
            started_at=last_started_dt.astimezone(UTC),
            grant_id=str(last_row["grant_id"]),
            nonce=str(last_row["nonce"]),
        )

        if apply:
            assert storage is not None
            _, gzip_bytes, jsonl_sha, gzip_sha = serialize_batch_rows(rows)
            date_path = next_cursor.started_at.strftime("%Y/%m/%d")
            batch_id = (
                f"{next_cursor.started_at.strftime('%Y%m%dT%H%M%SZ')}-{jsonl_sha[:12]}"
            )
            object_key = f"{prefix}/{date_path}/batch-{batch_id}.jsonl.gz"
            manifest_key = f"{prefix}/{date_path}/manifest-{batch_id}.json"
            manifest = ArchiveBatchManifest(
                format_version=1,
                batch_id=batch_id,
                cutoff=cutoff.isoformat(),
                min_started_at=str(first_started),
                max_started_at=next_cursor.started_at.isoformat(),
                row_count=len(rows),
                gzip_bytes=len(gzip_bytes),
                gzip_sha256=gzip_sha,
                jsonl_sha256=jsonl_sha,
                object_key=object_key,
                cursor_end=next_cursor.to_dict(),
            )
            await storage.put_object(
                key=object_key,
                body=gzip_bytes,
                content_type="application/gzip",
            )
            await storage.put_object(
                key=manifest_key,
                body=manifest.to_json(),
                content_type="application/json",
            )
            rows_archived += len(rows)
            manifest_keys.append(manifest_key)

            # Read back and verify every archived batch before advancing cursor/pruning.
            roundtrip_gzip = await storage.get_object(key=object_key)
            expected_keys = {(str(row["grant_id"]), str(row["nonce"])) for row in rows}
            verified_count = verify_gzip_archive(
                gzip_bytes=roundtrip_gzip,
                manifest=manifest,
                expected_keys=expected_keys,
            )
            rows_verified += verified_count

            if prune:
                deleted = await prune_verified_keys(
                    engine,
                    cutoff=cutoff,
                    keys=sorted(expected_keys),
                    policy=policy,
                )
                rows_pruned += deleted

        active_cursor = next_cursor
        if apply and cursor_file is not None:
            active_cursor.save(cursor_file)

        if len(rows) < policy.batch_size:
            break
        if policy.sleep_ms > 0 and batch_num < policy.max_batches:
            await asyncio.sleep(policy.sleep_ms / 1000.0)

    return ArchiveRunReport(
        cutoff=cutoff,
        dry_run=not apply,
        prune=prune,
        batches_processed=batches_processed,
        rows_scanned=rows_scanned,
        rows_archived=rows_archived,
        rows_verified=rows_verified,
        rows_pruned=rows_pruned,
        last_cursor=active_cursor,
        manifest_keys=tuple(manifest_keys),
    )
