"""Cut digest-verified byte ranges of a stored archive for an operator.

Both admin download routes (agent tarballs and generator source) share this
so the verification order cannot drift: hash the WHOLE stored archive, refuse
a mismatch, and only then slice. A refused archive is never served, and the
caller audits only after a chunk exists.
"""

from __future__ import annotations

import base64
import hashlib
import time
from collections import OrderedDict
from dataclasses import dataclass

from fastapi import HTTPException

# 4 MiB covers a whole generator archive (its upload cap) in one call; the
# base64 body stays under the wire model's 6 MB bound.
MAX_ARCHIVE_CHUNK_BYTES = 4 << 20
DEFAULT_ARCHIVE_CHUNK_BYTES = 1 << 20


@dataclass(frozen=True)
class ArchiveChunk:
    size_bytes: int
    offset: int
    chunk_bytes: int
    chunk_sha256: str
    data_base64: str
    next_offset: int | None


def verify_archive(data: bytes, *, expected_sha256: str) -> None:
    """Raise 502 unless ``data`` hashes to its recorded digest."""
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise HTTPException(
            status_code=502, detail="stored archive does not match its digest"
        )


def cut_chunk(data: bytes, *, offset: int, max_bytes: int) -> ArchiveChunk:
    """Cut one range of an archive that was already verified.

    Raises 416 when ``offset`` lies past the end (offset 0 of an empty archive
    is allowed).
    """
    size = len(data)
    if offset > size or (offset == size and size > 0):
        raise HTTPException(
            status_code=416, detail=f"offset {offset} is past the {size}-byte archive"
        )
    chunk = data[offset : offset + max_bytes]
    end = offset + len(chunk)
    return ArchiveChunk(
        size_bytes=size,
        offset=offset,
        chunk_bytes=len(chunk),
        chunk_sha256=hashlib.sha256(chunk).hexdigest(),
        data_base64=base64.b64encode(chunk).decode("ascii"),
        next_offset=end if end < size else None,
    )


def verified_chunk(
    data: bytes, *, expected_sha256: str, offset: int, max_bytes: int
) -> ArchiveChunk:
    """Re-verify ``data`` against its recorded digest, then cut one range."""
    verify_archive(data, expected_sha256=expected_sha256)
    return cut_chunk(data, offset=offset, max_bytes=max_bytes)


class VerifiedArchiveCache:
    """Bounded, short-lived in-process cache of digest-verified archives.

    Paging a 64 MiB agent tarball in 1 MiB chunks would otherwise download
    and hash the whole object once per chunk (about 4 GiB of storage reads).
    An entry is admitted only after its bytes matched the recorded digest and
    is keyed on that digest, so a cached chunk is cut from bytes that were
    verified; ``bytes`` is immutable, so they cannot change afterwards. Total
    size and age are both bounded; least recently used entries go first.
    """

    def __init__(self, *, max_total_bytes: int, ttl_seconds: float) -> None:
        self._max_total_bytes = max_total_bytes
        self._ttl_seconds = ttl_seconds
        self._entries: OrderedDict[tuple[str, str], tuple[float, bytes]] = OrderedDict()
        self._total = 0

    def get(self, key: str, sha256: str) -> bytes | None:
        entry = self._entries.get((key, sha256))
        if entry is None:
            return None
        stored_at, data = entry
        if time.monotonic() - stored_at > self._ttl_seconds:
            self._drop((key, sha256))
            return None
        self._entries.move_to_end((key, sha256))
        return data

    def put(self, key: str, sha256: str, data: bytes) -> None:
        if len(data) > self._max_total_bytes:
            return
        self._drop((key, sha256))
        self._entries[(key, sha256)] = (time.monotonic(), data)
        self._total += len(data)
        while self._total > self._max_total_bytes:
            self._drop(next(iter(self._entries)))

    def clear(self) -> None:
        self._entries.clear()
        self._total = 0

    def _drop(self, entry_key: tuple[str, str]) -> None:
        entry = self._entries.pop(entry_key, None)
        if entry is not None:
            self._total -= len(entry[1])


# One 64 MiB tarball plus headroom; a download pages through in well under
# the TTL, and nothing outlives it.
VERIFIED_TARBALLS = VerifiedArchiveCache(max_total_bytes=160 << 20, ttl_seconds=600)
