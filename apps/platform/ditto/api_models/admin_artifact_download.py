"""Wire model for audited, digest-verified operator archive downloads.

An operator agent auditing a submission end to end needs the exact stored
bytes, not a 400-line window. These chunks carry them as base64 so an MCP
client can reassemble and save the archive without a second transport, and
Platform re-verifies the whole stored archive against its recorded digest on
every chunk it serves.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

ArchiveKind = Literal["agent_tarball", "generator_source"]


class AdminArchiveChunk(BaseModel):
    """One byte range of a stored submission archive.

    Reassemble by decoding ``data_base64`` from ``offset`` 0 and following
    ``next_offset`` until it is ``None``; the concatenation hashes to
    ``sha256``.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    kind: ArchiveKind
    submission_id: UUID
    """Agent id for ``agent_tarball``, generator submission id otherwise."""
    miner_hotkey: str
    status: str
    filename: str
    """Suggested file name for the reassembled archive."""
    sha256: str
    """Recorded digest of the WHOLE archive. Platform re-hashed the stored
    bytes and they matched before this chunk was cut."""
    digest_verified: Literal[True] = True
    tree_sha256: str | None = None
    """Generator only: the recorded content identity of the file tree."""
    tree_sha256_verified: bool | None = None
    """Generator only: whether re-deriving the tree digest from the stored
    bytes matched ``tree_sha256``. ``None`` when the archive no longer passes
    today's upload inspection (the bytes are still digest-verified)."""
    size_bytes: int
    offset: int
    chunk_bytes: int
    chunk_sha256: str
    data_base64: Annotated[str, Field(max_length=6_000_000)]
    next_offset: int | None
    """Offset of the next chunk, or ``None`` when this chunk ends the archive."""
