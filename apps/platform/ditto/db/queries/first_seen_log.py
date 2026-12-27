"""Database queries for the append-only signed first-seen commitment log (SN-521)."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast
from uuid import UUID

from sqlalchemy import func, select

from ditto.db.models import FirstSeenCheckpoint, FirstSeenLogEntry
from ditto.first_seen_log import (
    GENESIS_HASH,
    FirstSeenCheckpointData,
    FirstSeenInclusionProof,
    FirstSeenLeaf,
    FirstSeenSigner,
    Lane,
    canonical_utc_iso,
    merkle_inclusion_path,
    merkle_root,
    sign_checkpoint,
    sign_entry,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class FirstSeenLogConflictError(Exception):
    """Raised when an existing commitment disagrees with the requested upload."""


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def lock_first_seen_log(session: AsyncSession) -> None:
    """Serialize entry appends so ``seq`` is strictly contiguous and gap-free."""
    await session.execute(
        select(
            func.pg_advisory_xact_lock(func.hashtextextended("ditto-first-seen-log", 0))
        )
    )


async def lock_first_seen_checkpoints(session: AsyncSession) -> None:
    """Serialize checkpoint publication so ids and ``tree_size`` stay monotonic."""
    await session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended("ditto-first-seen-checkpoints", 0)
            )
        )
    )


def entry_to_leaf(row: FirstSeenLogEntry) -> FirstSeenLeaf:
    return FirstSeenLeaf(
        schema_version=row.schema_version,
        seq=row.seq,
        artifact_id=str(row.artifact_id),
        lane=cast("Lane", row.lane),
        source_sha256=row.source_sha256,
        tree_sha256=row.tree_sha256,
        owner_commitment=row.owner_commitment,
        uploaded_at=canonical_utc_iso(_utc(row.uploaded_at)),
        prev_entry_hash=row.prev_entry_hash,
        entry_hash=row.entry_hash,
        leaf_hash=row.leaf_hash,
        signer_key_id=row.signer_key_id,
        entry_signature=row.entry_signature,
        backfilled=row.backfilled,
    )


def checkpoint_to_data(row: FirstSeenCheckpoint) -> FirstSeenCheckpointData:
    return FirstSeenCheckpointData(
        schema_version=row.schema_version,
        checkpoint_id=row.checkpoint_id,
        tree_size=row.tree_size,
        first_seq=row.first_seq,
        last_seq=row.last_seq,
        head_entry_hash=row.head_entry_hash,
        merkle_root=row.merkle_root,
        prev_checkpoint_hash=row.prev_checkpoint_hash,
        checkpoint_hash=row.checkpoint_hash,
        published_at=canonical_utc_iso(_utc(row.published_at)),
        signer_key_id=row.signer_key_id,
        signature=row.signature,
        chain_anchor_tx=row.chain_anchor_tx,
    )


async def append_first_seen_entry_with_status(
    session: AsyncSession,
    *,
    signer: FirstSeenSigner,
    artifact_id: UUID,
    lane: Lane,
    source_sha256: str,
    tree_sha256: str | None,
    owner_key: str,
    uploaded_at: datetime,
    backfilled: bool = False,
) -> tuple[FirstSeenLogEntry, bool]:
    """Append one signed, hash-chained entry inside the caller's transaction.

    Returns ``(entry, inserted)`` where ``inserted`` is ``True`` only when a
    new row was persisted and ``False`` when an existing matching row was
    returned idempotently. Raises :class:`FirstSeenLogConflictError` if an
    existing row has a different ``source_sha256``. ``backfilled=True`` marks
    historical entries appended out-of-band so ordering authorities do not treat
    their append sequence as live upload chronology.
    """
    await lock_first_seen_log(session)
    existing = await session.scalar(
        select(FirstSeenLogEntry).where(
            FirstSeenLogEntry.lane == lane,
            FirstSeenLogEntry.artifact_id == artifact_id,
        )
    )
    if existing is not None:
        if existing.source_sha256 != source_sha256:
            raise FirstSeenLogConflictError(
                f"first-seen entry for {lane}:{artifact_id} already exists with a "
                "different source_sha256"
            )
        return existing, False

    head = await session.scalar(
        select(FirstSeenLogEntry)
        .order_by(FirstSeenLogEntry.seq.desc())
        .limit(1)
        .with_for_update()
    )
    next_seq = (head.seq + 1) if head is not None else 1
    prev_hash = head.entry_hash if head is not None else GENESIS_HASH
    stamped = _utc(uploaded_at)
    leaf = sign_entry(
        signer,
        seq=next_seq,
        artifact_id=str(artifact_id),
        lane=lane,
        source_sha256=source_sha256,
        tree_sha256=tree_sha256,
        owner_key=owner_key,
        uploaded_at=stamped,
        prev_entry_hash=prev_hash,
        backfilled=backfilled,
    )
    row = FirstSeenLogEntry(
        seq=leaf.seq,
        schema_version=leaf.schema_version,
        artifact_id=artifact_id,
        lane=leaf.lane,
        source_sha256=leaf.source_sha256,
        tree_sha256=leaf.tree_sha256,
        owner_commitment=leaf.owner_commitment,
        uploaded_at=stamped,
        prev_entry_hash=leaf.prev_entry_hash,
        entry_hash=leaf.entry_hash,
        leaf_hash=leaf.leaf_hash,
        signer_key_id=leaf.signer_key_id,
        entry_signature=leaf.entry_signature,
        backfilled=backfilled,
        recorded_at=datetime.now(UTC),
    )
    session.add(row)
    await session.flush()
    return row, True


async def append_first_seen_entry(
    session: AsyncSession,
    *,
    signer: FirstSeenSigner,
    artifact_id: UUID,
    lane: Lane,
    source_sha256: str,
    tree_sha256: str | None,
    owner_key: str,
    uploaded_at: datetime,
    backfilled: bool = False,
) -> FirstSeenLogEntry:
    """Append one signed, hash-chained entry and return the persisted row."""
    entry, _ = await append_first_seen_entry_with_status(
        session,
        signer=signer,
        artifact_id=artifact_id,
        lane=lane,
        source_sha256=source_sha256,
        tree_sha256=tree_sha256,
        owner_key=owner_key,
        uploaded_at=uploaded_at,
        backfilled=backfilled,
    )
    return entry


async def publish_first_seen_checkpoint(
    session: AsyncSession,
    *,
    signer: FirstSeenSigner,
    now: datetime | None = None,
) -> FirstSeenCheckpoint | None:
    """Publish a signed Merkle root covering every committed entry ``1..N``.

    Returns ``None`` when the log is empty or no new entries have landed since
    the latest checkpoint, checking the indexed log head before scanning rows.
    Must run inside a caller-owned transaction.
    """
    await lock_first_seen_checkpoints(session)
    latest_cp = await session.scalar(
        select(FirstSeenCheckpoint)
        .order_by(FirstSeenCheckpoint.checkpoint_id.desc())
        .limit(1)
        .with_for_update()
    )
    latest_seq = await session.scalar(select(func.max(FirstSeenLogEntry.seq)))
    if latest_seq is None or (
        latest_cp is not None and latest_seq <= latest_cp.tree_size
    ):
        return None
    rows = (
        await session.execute(
            select(
                FirstSeenLogEntry.seq,
                FirstSeenLogEntry.leaf_hash,
                FirstSeenLogEntry.entry_hash,
            ).order_by(FirstSeenLogEntry.seq.asc())
        )
    ).all()
    if not rows:
        return None
    tree_size = len(rows)
    if rows[0][0] != 1 or rows[-1][0] != tree_size:
        raise RuntimeError(
            "first_seen_log_entries sequence is not contiguous "
            f"(count={tree_size}, first={rows[0][0]}, last={rows[-1][0]})"
        )
    if latest_cp is not None and tree_size <= latest_cp.tree_size:
        return None
    leaf_hashes = [str(row[1]) for row in rows]
    head_entry_hash = str(rows[-1][2])
    root = merkle_root(leaf_hashes)
    next_id = (latest_cp.checkpoint_id + 1) if latest_cp is not None else 1
    prev_cp_hash = latest_cp.checkpoint_hash if latest_cp is not None else GENESIS_HASH
    published_at = _utc(now or datetime.now(UTC))
    signed = sign_checkpoint(
        signer,
        checkpoint_id=next_id,
        tree_size=tree_size,
        head_entry_hash=head_entry_hash,
        root_hash=root,
        prev_checkpoint_hash=prev_cp_hash,
        published_at=published_at,
    )
    checkpoint = FirstSeenCheckpoint(
        checkpoint_id=signed.checkpoint_id,
        schema_version=signed.schema_version,
        tree_size=signed.tree_size,
        first_seq=signed.first_seq,
        last_seq=signed.last_seq,
        head_entry_hash=signed.head_entry_hash,
        merkle_root=signed.merkle_root,
        prev_checkpoint_hash=signed.prev_checkpoint_hash,
        checkpoint_hash=signed.checkpoint_hash,
        published_at=published_at,
        signer_key_id=signed.signer_key_id,
        signature=signed.signature,
        chain_anchor_tx=signed.chain_anchor_tx,
    )
    session.add(checkpoint)
    await session.flush()
    return checkpoint


async def list_first_seen_checkpoints(
    session: AsyncSession, *, since_checkpoint_id: int = 0, limit: int = 100
) -> list[FirstSeenCheckpoint]:
    stmt = (
        select(FirstSeenCheckpoint)
        .where(FirstSeenCheckpoint.checkpoint_id > since_checkpoint_id)
        .order_by(FirstSeenCheckpoint.checkpoint_id.asc())
        .limit(limit)
    )
    return list((await session.scalars(stmt)).all())


async def get_latest_first_seen_checkpoint(
    session: AsyncSession,
) -> FirstSeenCheckpoint | None:
    return await session.scalar(
        select(FirstSeenCheckpoint)
        .order_by(FirstSeenCheckpoint.checkpoint_id.desc())
        .limit(1)
    )


async def get_first_seen_checkpoint(
    session: AsyncSession, checkpoint_id: int
) -> FirstSeenCheckpoint | None:
    return await session.get(FirstSeenCheckpoint, checkpoint_id)


async def lookup_first_seen_entries(
    session: AsyncSession,
    *,
    artifact_id: UUID | None = None,
    source_sha256: str | None = None,
    tree_sha256: str | None = None,
    lane: Lane | None = None,
    limit: int = 20,
) -> tuple[int, list[FirstSeenLogEntry]]:
    """Return ``(total, entries)`` ordered by ascending ``seq`` (first-seen first)."""
    where = []
    if artifact_id is not None:
        where.append(FirstSeenLogEntry.artifact_id == artifact_id)
    if source_sha256 is not None:
        where.append(FirstSeenLogEntry.source_sha256 == source_sha256)
    if tree_sha256 is not None:
        where.append(FirstSeenLogEntry.tree_sha256 == tree_sha256)
    if lane is not None:
        where.append(FirstSeenLogEntry.lane == lane)
    if not where:
        raise ValueError("at least one lookup filter is required")
    total = int(
        await session.scalar(
            select(func.count()).select_from(FirstSeenLogEntry).where(*where)
        )
        or 0
    )
    rows = list(
        (
            await session.scalars(
                select(FirstSeenLogEntry)
                .where(*where)
                .order_by(FirstSeenLogEntry.seq.asc())
                .limit(limit)
            )
        ).all()
    )
    return total, rows


async def build_inclusion_proofs(
    session: AsyncSession,
    *,
    entries: Sequence[FirstSeenLogEntry],
    checkpoint_id: int | None = None,
) -> list[FirstSeenInclusionProof | None]:
    """Build Merkle inclusion proofs for ``entries`` with a single leaf-hash scan.

    Returns one :class:`FirstSeenInclusionProof` (or ``None`` when no published
    checkpoint covers that entry's ``seq`` yet) per entry in input order.
    """
    if not entries:
        return []
    checkpoint: FirstSeenCheckpoint | None
    if checkpoint_id is not None:
        checkpoint = await session.get(FirstSeenCheckpoint, checkpoint_id)
    else:
        checkpoint = await get_latest_first_seen_checkpoint(session)
    if checkpoint is None:
        return [None for _ in entries]

    covered = [entry for entry in entries if entry.seq <= checkpoint.tree_size]
    if not covered:
        return [None for _ in entries]

    leaf_hashes = list(
        (
            await session.scalars(
                select(FirstSeenLogEntry.leaf_hash)
                .where(FirstSeenLogEntry.seq <= checkpoint.tree_size)
                .order_by(FirstSeenLogEntry.seq.asc())
            )
        ).all()
    )
    if len(leaf_hashes) != checkpoint.tree_size:
        raise RuntimeError(
            "first_seen_log_entries leaf count does not match checkpoint tree_size"
        )
    cp_data = checkpoint_to_data(checkpoint)
    proofs: list[FirstSeenInclusionProof | None] = []
    for entry in entries:
        if entry.seq > checkpoint.tree_size:
            proofs.append(None)
            continue
        leaf_index = entry.seq - 1
        audit_path = merkle_inclusion_path(leaf_hashes, leaf_index)
        proofs.append(
            FirstSeenInclusionProof(
                leaf=entry_to_leaf(entry),
                checkpoint=cp_data,
                leaf_index=leaf_index,
                audit_path=audit_path,
            )
        )
    return proofs


async def build_inclusion_proof(
    session: AsyncSession,
    *,
    entry: FirstSeenLogEntry,
    checkpoint_id: int | None = None,
) -> FirstSeenInclusionProof | None:
    """Build a verifiable Merkle inclusion proof for one ``entry``."""
    return (
        await build_inclusion_proofs(
            session, entries=(entry,), checkpoint_id=checkpoint_id
        )
    )[0]


async def load_first_seen_seq_map(
    session: AsyncSession,
    *,
    lane: Lane,
    artifact_ids: Collection[UUID],
    include_backfilled: bool = False,
) -> dict[UUID, int]:
    """Return ``artifact_id -> seq`` for logged artifacts in ``lane``.

    Excludes out-of-band backfilled rows by default so their append sequence
    cannot reverse upload chronology against live upload commitments.
    """
    if not artifact_ids:
        return {}
    where = [
        FirstSeenLogEntry.lane == lane,
        FirstSeenLogEntry.artifact_id.in_(list(artifact_ids)),
    ]
    if not include_backfilled:
        where.append(FirstSeenLogEntry.backfilled.is_(False))
    rows = (
        await session.execute(
            select(FirstSeenLogEntry.artifact_id, FirstSeenLogEntry.seq).where(*where)
        )
    ).all()
    return {artifact_id: int(seq) for artifact_id, seq in rows}
