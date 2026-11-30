"""Unit tests for the operator archive chunker and its verified-bytes cache."""

from __future__ import annotations

import base64
import hashlib

import pytest
from fastapi import HTTPException

from ditto.api_server import admin_artifact_download as module
from ditto.api_server.admin_artifact_download import (
    VerifiedArchiveCache,
    verified_chunk,
)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_verified_chunk_refuses_a_digest_mismatch() -> None:
    with pytest.raises(HTTPException) as caught:
        verified_chunk(b"abc", expected_sha256=_sha(b"abd"), offset=0, max_bytes=8)
    assert caught.value.status_code == 502


def test_verified_chunk_pages_to_the_end() -> None:
    data = bytes(range(10))
    first = verified_chunk(data, expected_sha256=_sha(data), offset=0, max_bytes=4)
    assert (first.chunk_bytes, first.next_offset) == (4, 4)
    last = verified_chunk(data, expected_sha256=_sha(data), offset=8, max_bytes=4)
    assert base64.b64decode(last.data_base64) == data[8:]
    assert last.next_offset is None
    with pytest.raises(HTTPException) as caught:
        verified_chunk(data, expected_sha256=_sha(data), offset=10, max_bytes=4)
    assert caught.value.status_code == 416
    empty = verified_chunk(b"", expected_sha256=_sha(b""), offset=0, max_bytes=4)
    assert (empty.size_bytes, empty.next_offset) == (0, None)


def test_cache_is_bounded_by_size_and_keyed_on_digest() -> None:
    cache = VerifiedArchiveCache(max_total_bytes=10, ttl_seconds=60)
    cache.put("a", "sha-a", b"12345")
    cache.put("b", "sha-b", b"12345")
    assert cache.get("a", "sha-a") == b"12345"  # now most recently used
    cache.put("c", "sha-c", b"123")
    assert cache.get("b", "sha-b") is None  # least recently used went first
    assert cache.get("a", "sha-a") == b"12345"
    assert cache.get("a", "other-digest") is None
    cache.put("huge", "sha-h", b"x" * 11)  # larger than the whole cache
    assert cache.get("huge", "sha-h") is None


def test_cache_entries_expire(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    cache = VerifiedArchiveCache(max_total_bytes=10, ttl_seconds=5)
    cache.put("a", "sha-a", b"1")
    now[0] += 6
    assert cache.get("a", "sha-a") is None
