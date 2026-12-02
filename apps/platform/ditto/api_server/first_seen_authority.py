"""Shared first-seen ordering authority interface (SN-521).

Consumed by :mod:`ditto.api_server.unreleased_copy` (agent lane) and designed
to be consumed directly by the generator copy check (SN-520) behind the
default-off ``DITTO_FIRST_SEEN_AUTHORITY_ENABLED`` flag.

Also provides :func:`compute_agent_tree_sha256`, which hashes an uploaded agent
tarball's regular files using the exact same canonical ``path NUL sha256 LF``
tree-digest format as :func:`ditto.generator_archive.tree_digest`.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from ditto.api_server.source_inspect import SourceInspectError, TarSourceInspector
from ditto.db.queries.first_seen_log import load_first_seen_seq_map
from ditto.first_seen_log import Lane

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


def tree_digest_from_member_digests(digests: Mapping[str, str]) -> str:
    """SHA-256 over ``path NUL hex(sha256(content)) LF`` in sorted path order.

    Byte-identical to :func:`ditto.generator_archive.tree_digest` so agent and
    generator first-seen entries commit to the same content-tree digest format.
    """
    hasher = hashlib.sha256()
    for path in sorted(digests):
        hasher.update(path.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(digests[path].encode("ascii"))
        hasher.update(b"\n")
    return hasher.hexdigest()


def compute_agent_tree_sha256(tar_bytes: bytes) -> str | None:
    """Compute a deterministic file-tree SHA-256 for an uploaded agent tarball.

    Best-effort: returns ``None`` if the archive cannot be inspected (e.g., an
    unreadable legacy object during backfill).
    """
    try:
        digests = TarSourceInspector(tar_bytes).member_digests()
    except SourceInspectError:
        return None
    if not digests:
        return None
    return tree_digest_from_member_digests(digests)


@dataclass(frozen=True)
class OrderingDecision:
    """Result of checking whether ``earlier`` was uploaded strictly before ``later``."""

    strictly_before: bool
    basis: str
    """``"first_seen_log"`` when both entries are in the log and the authority
    flag is enabled; ``"db_timestamp"`` otherwise."""
    earlier_seq: int | None = None
    later_seq: int | None = None


class FirstSeenOrderingAuthority(Protocol):
    """Minimal interface for copy checks (agent & generator lanes) to query order."""

    async def seq_map(
        self,
        session: AsyncSession,
        *,
        lane: Lane,
        artifact_ids: Collection[UUID],
    ) -> dict[UUID, int]: ...

    async def is_strictly_before(
        self,
        session: AsyncSession,
        *,
        lane: Lane,
        earlier_id: UUID,
        earlier_uploaded_at: datetime,
        later_id: UUID,
        later_uploaded_at: datetime,
    ) -> OrderingDecision: ...


def decide_strictly_before(
    *,
    earlier_id: UUID,
    earlier_uploaded_at: datetime,
    later_id: UUID,
    later_uploaded_at: datetime,
    seq_by_id: Mapping[UUID, int] | None,
) -> OrderingDecision:
    """Pure ordering predicate used by both agent and generator copy checks.

    Matches :func:`ditto.api_server.unreleased_copy._before`:
    - When ``seq_by_id`` is ``None`` (authority off) or neither artifact has a
      live log entry, falls back to DB timestamp + UUID tie-break chronology.
    - When both artifacts have live log entries, compares ``seq``.
    - Under mixed log coverage (exactly one live-logged artifact), unlogged
      artifacts strictly precede live-logged artifacts regardless of timestamps
      so ordering stays transitive.
    """
    if seq_by_id is not None:
        seq_a = seq_by_id.get(earlier_id)
        seq_b = seq_by_id.get(later_id)
        if seq_a is not None and seq_b is not None:
            return OrderingDecision(
                strictly_before=seq_a < seq_b,
                basis="first_seen_log",
                earlier_seq=seq_a,
                later_seq=seq_b,
            )
        if (seq_a is None) != (seq_b is None):
            return OrderingDecision(
                strictly_before=seq_a is None,
                basis="first_seen_log",
                earlier_seq=seq_a,
                later_seq=seq_b,
            )
    return OrderingDecision(
        strictly_before=(earlier_uploaded_at, earlier_id.int)
        < (later_uploaded_at, later_id.int),
        basis="db_timestamp",
        earlier_seq=None,
        later_seq=None,
    )


class FirstSeenLogOrderingAuthority:
    """Flag-guarded authority backed by ``first_seen_log_entries``."""

    def __init__(self, *, enabled: bool) -> None:
        self._enabled = enabled

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def seq_map(
        self,
        session: AsyncSession,
        *,
        lane: Lane,
        artifact_ids: Collection[UUID],
    ) -> dict[UUID, int]:
        if not self._enabled or not artifact_ids:
            return {}
        return await load_first_seen_seq_map(
            session, lane=lane, artifact_ids=artifact_ids
        )

    async def is_strictly_before(
        self,
        session: AsyncSession,
        *,
        lane: Lane,
        earlier_id: UUID,
        earlier_uploaded_at: datetime,
        later_id: UUID,
        later_uploaded_at: datetime,
    ) -> OrderingDecision:
        seq_by_id = (
            await self.seq_map(session, lane=lane, artifact_ids=(earlier_id, later_id))
            if self._enabled
            else None
        )
        return decide_strictly_before(
            earlier_id=earlier_id,
            earlier_uploaded_at=earlier_uploaded_at,
            later_id=later_id,
            later_uploaded_at=later_uploaded_at,
            seq_by_id=seq_by_id,
        )
