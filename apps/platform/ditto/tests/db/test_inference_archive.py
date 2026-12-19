"""Unit tests for resumable inference_requests archival and bounded pruning."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from ditto.db.inference_archive import (
    ARCHIVE_COLUMNS,
    ArchiveCursor,
    ArchiveError,
    ArchivePolicy,
    run_archive,
    serialize_batch_rows,
    verify_gzip_archive,
    verify_remote_manifest,
)

if TYPE_CHECKING:
    from pathlib import Path


class _MemoryStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str] = {}

    async def put_object(self, *, key: str, body: bytes, content_type: str) -> str:
        self.objects[key] = body
        self.content_types[key] = content_type
        return f"memory://{key}"

    async def get_object(self, *, key: str) -> bytes:
        return self.objects[key]


def _make_row(*, started_at: datetime, status: str = "completed") -> dict[str, Any]:
    return {
        "grant_id": uuid4(),
        "nonce": uuid4(),
        "generation": 1,
        "status": status,
        "request_kind": "chat",
        "model": "openai/gpt-oss-20b",
        "reserved_tokens": 1024,
        "max_chargeable_tokens": 1024,
        "prompt_tokens": 400,
        "completion_tokens": 120,
        "cost_microusd": 150,
        "ledger_cost_microusd": 150,
        "upstream_provider": "nebius",
        "upstream_attempts": 1,
        "openrouter_attempts": 1,
        "fallback_phase": 0,
        "terminal_error_code": None,
        "timed_out": False,
        "latency_ms": 420,
        "started_at": started_at,
        "completed_at": started_at + timedelta(milliseconds=420),
    }


def test_policy_rejects_short_retention_and_bad_prefix() -> None:
    with pytest.raises(ValueError, match="retention_days"):
        ArchivePolicy(retention_days=6)
    with pytest.raises(ValueError, match="batch_size"):
        ArchivePolicy(batch_size=0)
    with pytest.raises(ValueError, match="prefix"):
        ArchivePolicy(prefix="a/../b")


def test_serialize_rejects_inflight_started_rows() -> None:
    now = datetime(2026, 10, 1, tzinfo=UTC)
    row = _make_row(started_at=now, status="started")
    with pytest.raises(ArchiveError, match="non-settled"):
        serialize_batch_rows([row])


def test_cursor_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "cursor.json"
    assert ArchiveCursor.load(path) is None
    cursor = ArchiveCursor(
        started_at=datetime(2026, 10, 1, 12, 30, tzinfo=UTC),
        grant_id=str(uuid4()),
        nonce=str(uuid4()),
    )
    cursor.save(path)
    loaded = ArchiveCursor.load(path)
    assert loaded == cursor


@pytest.mark.asyncio
async def test_dry_run_scans_without_uploading_or_deleting(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 5, tzinfo=UTC)
    old = now - timedelta(days=45)
    rows = [_make_row(started_at=old + timedelta(seconds=i)) for i in range(3)]
    cursor_file = tmp_path / "cursor.json"

    with (
        patch(
            "ditto.db.inference_archive.fetch_archivable_batch",
            new=AsyncMock(side_effect=[rows]),
        ),
        patch(
            "ditto.db.inference_archive.prune_verified_keys",
            new=AsyncMock(),
        ) as mock_prune,
    ):
        report = await run_archive(
            AsyncMock(),
            storage=None,
            policy=ArchivePolicy(batch_size=10, sleep_ms=0),
            now=now,
            cursor_file=cursor_file,
            apply=False,
            prune=False,
        )

    assert report.dry_run is True
    assert report.rows_scanned == 3
    assert report.rows_archived == 0
    assert report.rows_pruned == 0
    assert mock_prune.await_count == 0
    assert not cursor_file.exists()


@pytest.mark.asyncio
async def test_apply_and_prune_verifies_roundtrip_and_resumes_cursor(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 5, tzinfo=UTC)
    old = now - timedelta(days=40)
    batch1 = [_make_row(started_at=old + timedelta(seconds=i)) for i in range(2)]
    batch2 = [_make_row(started_at=old + timedelta(seconds=10))]
    storage = _MemoryStorage()
    cursor_file = tmp_path / "cursor.json"

    with (
        patch(
            "ditto.db.inference_archive.fetch_archivable_batch",
            new=AsyncMock(side_effect=[batch1, batch2]),
        ),
        patch(
            "ditto.db.inference_archive.prune_verified_keys",
            new=AsyncMock(side_effect=[2, 1]),
        ) as mock_prune,
    ):
        report = await run_archive(
            AsyncMock(),
            storage=storage,
            policy=ArchivePolicy(batch_size=2, max_batches=5, sleep_ms=0),
            now=now,
            cursor_file=cursor_file,
            apply=True,
            prune=True,
        )

    assert report.dry_run is False
    assert report.batches_processed == 2
    assert report.rows_archived == 3
    assert report.rows_verified == 3
    assert report.rows_pruned == 3
    assert len(report.manifest_keys) == 2
    assert mock_prune.await_count == 2
    assert ArchiveCursor.load(cursor_file) == report.last_cursor

    for key in report.manifest_keys:
        verified = await verify_remote_manifest(storage, manifest_key=key)
        assert verified.row_count in (1, 2)


@pytest.mark.asyncio
async def test_corrupted_remote_archive_blocks_prune_and_cursor_advance(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 5, tzinfo=UTC)
    old = now - timedelta(days=40)
    batch = [_make_row(started_at=old)]
    cursor_file = tmp_path / "cursor.json"

    class _CorruptingStorage(_MemoryStorage):
        async def get_object(self, *, key: str) -> bytes:
            data = self.objects[key]
            return data[:-1] + bytes([data[-1] ^ 0xFF])

    with (
        patch(
            "ditto.db.inference_archive.fetch_archivable_batch",
            new=AsyncMock(return_value=batch),
        ),
        patch(
            "ditto.db.inference_archive.prune_verified_keys",
            new=AsyncMock(),
        ) as mock_prune,
        pytest.raises(ArchiveError, match="SHA-256 mismatch"),
    ):
        await run_archive(
            AsyncMock(),
            storage=_CorruptingStorage(),
            policy=ArchivePolicy(batch_size=10, sleep_ms=0),
            now=now,
            cursor_file=cursor_file,
            apply=True,
            prune=True,
        )

    assert mock_prune.await_count == 0
    assert not cursor_file.exists()


def test_verify_gzip_rejects_mismatched_key_set() -> None:
    now = datetime(2026, 10, 1, tzinfo=UTC)
    rows = [_make_row(started_at=now)]
    _, gzip_bytes, jsonl_sha, gzip_sha = serialize_batch_rows(rows)
    from ditto.db.inference_archive import ArchiveBatchManifest

    manifest = ArchiveBatchManifest(
        format_version=1,
        batch_id="test",
        cutoff=now.isoformat(),
        min_started_at=now.isoformat(),
        max_started_at=now.isoformat(),
        row_count=1,
        gzip_bytes=len(gzip_bytes),
        gzip_sha256=gzip_sha,
        jsonl_sha256=jsonl_sha,
        object_key="k",
        cursor_end={},
    )
    assert len(ARCHIVE_COLUMNS) == 21
    with pytest.raises(ArchiveError, match="primary-key set differs"):
        verify_gzip_archive(
            gzip_bytes=gzip_bytes,
            manifest=manifest,
            expected_keys={(str(uuid4()), str(uuid4()))},
        )

    # Truncated gzip whose manifest size and digest match still raises ArchiveError.
    import hashlib

    truncated = gzip_bytes[:12]
    bad_manifest = ArchiveBatchManifest(
        format_version=1,
        batch_id="truncated",
        cutoff=now.isoformat(),
        min_started_at=now.isoformat(),
        max_started_at=now.isoformat(),
        row_count=1,
        gzip_bytes=len(truncated),
        gzip_sha256=hashlib.sha256(truncated).hexdigest(),
        jsonl_sha256=jsonl_sha,
        object_key="k",
        cursor_end={},
    )
    with pytest.raises(ArchiveError, match="gzip decompression failed"):
        verify_gzip_archive(gzip_bytes=truncated, manifest=bad_manifest)
