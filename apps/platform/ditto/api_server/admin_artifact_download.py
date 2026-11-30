"""Cut digest-verified byte ranges of a stored archive for an operator.

Both admin download routes (agent tarballs and generator source) share this
so the verification order cannot drift: hash the WHOLE stored archive, refuse
a mismatch, and only then slice. A refused archive is never served, and the
caller audits only after a chunk exists.
"""

from __future__ import annotations

import base64
import hashlib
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


def verified_chunk(
    data: bytes, *, expected_sha256: str, offset: int, max_bytes: int
) -> ArchiveChunk:
    """Re-verify ``data`` against its recorded digest, then cut one range.

    Raises 502 when the stored bytes no longer match, and 416 when ``offset``
    lies past the end (offset 0 of an empty archive is allowed).
    """
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise HTTPException(
            status_code=502, detail="stored archive does not match its digest"
        )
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
