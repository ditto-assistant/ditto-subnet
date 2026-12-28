"""Storage, indexing, evaluation, and hold placement for generator copy checks.

The pure signal lives in :mod:`ditto.api_server.generator_unreleased_copy`.
This module owns ``generator_distinctive_items`` indexing, lazy backfill from
stored ``generator_submissions.source_bytes``, owner/release resolution as of a
candidate's upload, recorded ``generator_unreleased_copy_signals`` rows, and
placing a hold (never an auto-reject) when ``unreleased_copy_mode == "enforce"``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

import numpy as np
from sqlalchemy import Text, and_, cast, exists, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import defer

from ditto.api_server.generator_unreleased_copy import (
    ITEMS_VERSION,
    SIGNAL_VERSION,
    GeneratorArchiveItems,
    GeneratorCopySignal,
    IndexedGenerator,
    attach_generator_evidence,
    canonical_generator_owners,
    evaluate_generator,
    extract_generator_items,
    generator_hold_reason,
    public_generator_item_keys,
)
from ditto.db.models import (
    ArtifactFetchAudit,
    GeneratorDistinctiveItems,
    GeneratorSourceRelease,
    GeneratorSubmission,
    GeneratorUnreleasedCopySignal,
)
from ditto.db.queries.artifact_fetch_audit import ENDPOINT_PUBLIC_GENERATOR_ARCHIVE
from ditto.db.queries.attestation import list_linked_hotkeys

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from ditto.api_models.generator import GeneratorCompetitionSettings

logger = logging.getLogger(__name__)

EVIDENCE_MATCHES = 3
# Fetch one archive per backfill step so a cold backfill never retains multiple
# 4 MiB source_bytes blobs in memory simultaneously.
_BACKFILL_BATCH = 1


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def index_generator_keys_from(items: Iterable[int]) -> list[int]:
    """Sorted feature keys with the packaged generator public corpus removed."""
    public = public_generator_item_keys()
    return sorted(k for k in items if k not in public)


def index_generator_keys(extracted: GeneratorArchiveItems) -> list[int]:
    return index_generator_keys_from(extracted.items)


def prepare_submission_index(
    source_bytes: bytes,
) -> tuple[list[int] | None, str | None]:
    """CPU-bound archive extraction and public-corpus filtering for indexing."""
    extracted = extract_generator_items(source_bytes)
    if extracted is None:
        return None, "unreadable archive"
    return index_generator_keys(extracted), None


async def store_generator_items(
    session: AsyncSession,
    *,
    submission_id: UUID,
    extracted: GeneratorArchiveItems | None = None,
    keys: list[int] | None = None,
    error: str | None = None,
) -> None:
    """Insert or replace one generator submission's feature-key index row."""
    if keys is None and extracted is not None:
        keys = index_generator_keys(extracted)
    readable = keys is not None
    keys = keys or []
    values = {
        "submission_id": submission_id,
        "items_version": ITEMS_VERSION,
        "item_keys": keys,
        "item_count": len(keys),
        "error": None if readable else (error or "unreadable"),
        "indexed_at": datetime.now(UTC),
    }
    statement = insert(GeneratorDistinctiveItems).values(**values)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[GeneratorDistinctiveItems.submission_id],
            set_={k: statement.excluded[k] for k in values if k != "submission_id"},
        )
    )


async def index_submission_bytes(
    session: AsyncSession, *, submission_id: UUID, source_bytes: bytes
) -> GeneratorArchiveItems | None:
    """Extract and persist feature keys for one generator archive."""
    extracted = extract_generator_items(source_bytes)
    await store_generator_items(
        session,
        submission_id=submission_id,
        extracted=extracted,
        error=None if extracted is not None else "unreadable archive",
    )
    return extracted


def _unindexed_submissions_filter(up_to: datetime | None) -> list[Any]:
    clauses: list[Any] = [GeneratorDistinctiveItems.submission_id.is_(None)]
    if up_to is not None:
        clauses.append(
            (GeneratorSubmission.submitted_at <= up_to)
            | GeneratorSubmission.public_default.is_(True)
        )
    return clauses


async def _eligible_index_counts(
    session: AsyncSession, *, up_to: datetime | None = None
) -> tuple[int, int]:
    """Return ``(total_eligible, unindexed_eligible)`` for completeness checks."""
    stmt = select(
        func.count(GeneratorSubmission.submission_id),
        func.count(GeneratorSubmission.submission_id).filter(
            GeneratorDistinctiveItems.submission_id.is_(None)
        ),
    ).outerjoin(
        GeneratorDistinctiveItems,
        and_(
            GeneratorDistinctiveItems.submission_id
            == GeneratorSubmission.submission_id,
            GeneratorDistinctiveItems.items_version == ITEMS_VERSION,
        ),
    )
    if up_to is not None:
        stmt = stmt.where(
            (GeneratorSubmission.submitted_at <= up_to)
            | GeneratorSubmission.public_default.is_(True)
        )
    total, missing = (await session.execute(stmt)).one()
    return int(total or 0), int(missing or 0)


async def count_unindexed_generator_items(
    session: AsyncSession, *, up_to: datetime | None = None
) -> int:
    """Count eligible generator submissions missing current-version index rows."""
    _total, missing = await _eligible_index_counts(session, up_to=up_to)
    return missing


async def ensure_generator_items_indexed(
    session: AsyncSession,
    *,
    up_to: datetime | None = None,
    commit_each: bool = False,
) -> int:
    """Backfill any unindexed/stale generator submissions from ``source_bytes``.

    Includes ``public_default`` rows regardless of ``up_to`` so the public
    default baseline is always present before comparing a candidate. Callers
    should invoke this outside any global scoring advisory lock; passing
    ``commit_each=True`` commits each indexed archive in its own short
    transaction.
    """
    indexed = 0
    while True:
        stmt = (
            select(GeneratorSubmission.submission_id, GeneratorSubmission.source_bytes)
            .outerjoin(
                GeneratorDistinctiveItems,
                and_(
                    GeneratorDistinctiveItems.submission_id
                    == GeneratorSubmission.submission_id,
                    GeneratorDistinctiveItems.items_version == ITEMS_VERSION,
                ),
            )
            .where(*_unindexed_submissions_filter(up_to))
            .order_by(
                GeneratorSubmission.submitted_at.asc(),
                GeneratorSubmission.submission_id.asc(),
            )
            .limit(_BACKFILL_BATCH)
        )
        rows = (await session.execute(stmt)).all()
        if not rows:
            break
        for sid, raw in rows:
            keys, err = await asyncio.to_thread(prepare_submission_index, bytes(raw))
            await store_generator_items(
                session,
                submission_id=sid,
                keys=keys,
                error=err,
            )
            indexed += 1
        if commit_each:
            await session.commit()
        else:
            await session.flush()
    return indexed


async def _generator_release_times(
    session: AsyncSession, submission_ids: Sequence[UUID]
) -> dict[UUID, datetime]:
    """Earliest public release timestamp for each generator submission.

    Combines ``generator_source_releases.released_at`` and any exact-SHA public
    archive handoff recorded in ``artifact_fetch_audit``.
    """
    if not submission_ids:
        return {}
    ids = list(submission_ids)
    out: dict[UUID, datetime] = {}
    for sid, released_at in (
        await session.execute(
            select(
                GeneratorSourceRelease.submission_id,
                GeneratorSourceRelease.released_at,
            ).where(
                GeneratorSourceRelease.submission_id.in_(ids),
                GeneratorSourceRelease.released_at.is_not(None),
            )
        )
    ).all():
        if released_at is not None:
            out[sid] = _utc(released_at)
    # Exact-SHA public handoffs recorded in artifact_fetch_audit.
    for sid, fetched_at in (
        await session.execute(
            select(
                ArtifactFetchAudit.agent_id,
                func.min(ArtifactFetchAudit.fetched_at),
            )
            .where(
                ArtifactFetchAudit.agent_id.in_(ids),
                ArtifactFetchAudit.endpoint == ENDPOINT_PUBLIC_GENERATOR_ARCHIVE,
                ArtifactFetchAudit.requester_kind == "public",
                ArtifactFetchAudit.requester_id.is_(None),
            )
            .group_by(ArtifactFetchAudit.agent_id)
        )
    ).all():
        if fetched_at is not None:
            ts = _utc(fetched_at)
            prior = out.get(sid)
            if prior is None or ts < prior:
                out[sid] = ts
    return out


async def _all_owner_links(
    session: AsyncSession, hotkeys: Sequence[str]
) -> list[tuple[str, str]]:
    """Attested hotkey links for the candidate's hotkey(s)."""
    from ditto.api_server.attestation import expected_netuid

    netuid = expected_netuid()
    links: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for hk in sorted(set(hotkeys)):
        if not hk:
            continue
        for link in await list_linked_hotkeys(session, hotkey=hk, netuid=netuid):
            pair = (hk, link.hotkey)
            if pair not in seen:
                seen.add(pair)
                links.append(pair)
    return links


@dataclass(frozen=True)
class GeneratorSignalContext:
    candidate: IndexedGenerator
    others: list[IndexedGenerator]
    compared_submission_count: int


async def load_generator_signal_context(
    session: AsyncSession,
    submission: GeneratorSubmission,
    *,
    ensure_indexed: bool = True,
) -> GeneratorSignalContext | None:
    """Build the comparison context for one generator submission.

    Uses the GIN index on ``generator_distinctive_items.item_keys`` (``&&``)
    so only submissions sharing at least one feature key with ``submission``
    transfer their key arrays, plus a lightweight ``COUNT(*)`` over earlier
    eligible submissions for ``compared_submission_count``.
    """
    submitted_at = _utc(submission.submitted_at)
    if ensure_indexed:
        await ensure_generator_items_indexed(session, up_to=submitted_at)
    row = await session.get(GeneratorDistinctiveItems, submission.submission_id)
    if row is None or row.error is not None or row.items_version != ITEMS_VERSION:
        return None
    keys = list(row.item_keys)
    candidate_arr = (
        np.unique(np.asarray(keys, dtype=np.int64))
        if keys
        else np.empty(0, dtype=np.int64)
    )

    if submission.public_default:
        owners = canonical_generator_owners(
            [(submission.submission_id, submission.miner_hotkey, submission.owner_key)]
        )
        candidate_indexed = IndexedGenerator(
            submission_id=submission.submission_id,
            owner=owners[submission.submission_id],
            submitted_at=submitted_at,
            released_at=None,
            keys=frozenset(keys),
            public_default=True,
            hotkey=submission.miner_hotkey,
            owner_key=submission.owner_key,
            status=submission.status,
            name=submission.name,
            source_sha256=submission.source_sha256,
        )
        return GeneratorSignalContext(
            candidate=candidate_indexed,
            others=[],
            compared_submission_count=0,
        )

    # Indexed array-overlap lookup (GIN on item_keys): only rows sharing at
    # least one non-public key with the candidate can affect exclusions or scores.
    overlap_rows = (
        (
            await session.execute(
                select(
                    GeneratorSubmission.submission_id,
                    GeneratorSubmission.miner_hotkey,
                    GeneratorSubmission.owner_key,
                    GeneratorSubmission.name,
                    GeneratorSubmission.status,
                    GeneratorSubmission.submitted_at,
                    GeneratorSubmission.public_default,
                    GeneratorSubmission.source_sha256,
                    GeneratorDistinctiveItems.item_keys,
                )
                .join(
                    GeneratorDistinctiveItems,
                    GeneratorDistinctiveItems.submission_id
                    == GeneratorSubmission.submission_id,
                )
                .where(
                    GeneratorSubmission.submission_id != submission.submission_id,
                    GeneratorDistinctiveItems.items_version == ITEMS_VERSION,
                    GeneratorDistinctiveItems.error.is_(None),
                    (GeneratorSubmission.submitted_at <= submission.submitted_at)
                    | GeneratorSubmission.public_default.is_(True),
                    GeneratorDistinctiveItems.item_keys.overlap(keys),
                )
            )
        ).all()
        if keys
        else []
    )

    overlap_keys: dict[UUID, frozenset[int]] = {}
    for entry in overlap_rows:
        other_arr = np.asarray(entry.item_keys, dtype=np.int64)
        hit = np.intersect1d(other_arr, candidate_arr)
        overlap_keys[entry.submission_id] = (
            frozenset(int(x) for x in hit.tolist()) if len(hit) else frozenset()
        )

    owner_inputs: list[tuple[UUID, str, str]] = [
        (submission.submission_id, submission.miner_hotkey, submission.owner_key)
    ]
    hotkeys_to_check = [submission.miner_hotkey]
    seen_sids = {submission.submission_id}
    for entry in overlap_rows:
        owner_inputs.append((entry.submission_id, entry.miner_hotkey, entry.owner_key))
        seen_sids.add(entry.submission_id)
        if overlap_keys.get(entry.submission_id):
            hotkeys_to_check.append(entry.miner_hotkey)

    links = await _all_owner_links(session, hotkeys_to_check)
    # Include distinct (hotkey, owner_key) rows for linked hotkeys so transitive
    # owner chains through non-overlapping submissions stay unified.
    linked_hotkeys = {hk for pair in links for hk in pair if hk}
    if linked_hotkeys:
        bridge_rows = (
            await session.execute(
                select(
                    GeneratorSubmission.submission_id,
                    GeneratorSubmission.miner_hotkey,
                    GeneratorSubmission.owner_key,
                )
                .where(GeneratorSubmission.miner_hotkey.in_(linked_hotkeys))
                .distinct(
                    GeneratorSubmission.miner_hotkey,
                    GeneratorSubmission.owner_key,
                )
            )
        ).all()
        for sid, hk, ok in bridge_rows:
            if sid not in seen_sids:
                owner_inputs.append((sid, hk, ok))
                seen_sids.add(sid)

    owners = canonical_generator_owners(owner_inputs, links)
    candidate_owner = owners[submission.submission_id]
    own_hotkeys = {submission.miner_hotkey}
    own_owner_keys: set[str] = set()
    if submission.owner_key:
        own_owner_keys.add(submission.owner_key)
    for sid, hk, ok in owner_inputs:
        if owners.get(sid) == candidate_owner:
            if hk:
                own_hotkeys.add(hk)
            if ok:
                own_owner_keys.add(ok)
    # Include directly linked hotkeys even if they have no overlapping submission.
    changed = True
    while changed:
        changed = False
        for a, b in links:
            if a in own_hotkeys and b not in own_hotkeys:
                own_hotkeys.add(b)
                changed = True
            elif b in own_hotkeys and a not in own_hotkeys:
                own_hotkeys.add(a)
                changed = True

    earlier_filter = (GeneratorSubmission.submitted_at < submission.submitted_at) | (
        (GeneratorSubmission.submitted_at == submission.submitted_at)
        & (
            cast(GeneratorSubmission.submission_id, Text)
            < str(submission.submission_id)
        )
    )
    released_before_upload = exists(
        select(1).where(
            GeneratorSourceRelease.submission_id == GeneratorSubmission.submission_id,
            GeneratorSourceRelease.released_at.is_not(None),
            GeneratorSourceRelease.released_at < submission.submitted_at,
        )
    ) | exists(
        select(1).where(
            ArtifactFetchAudit.agent_id == GeneratorSubmission.submission_id,
            ArtifactFetchAudit.endpoint == ENDPOINT_PUBLIC_GENERATOR_ARCHIVE,
            ArtifactFetchAudit.requester_kind == "public",
            ArtifactFetchAudit.requester_id.is_(None),
            ArtifactFetchAudit.fetched_at < submission.submitted_at,
        )
    )
    count_where = [
        GeneratorSubmission.submission_id != submission.submission_id,
        GeneratorSubmission.public_default.is_(False),
        GeneratorDistinctiveItems.items_version == ITEMS_VERSION,
        GeneratorDistinctiveItems.error.is_(None),
        earlier_filter,
        ~GeneratorSubmission.miner_hotkey.in_(own_hotkeys),
        ~released_before_upload,
    ]
    if own_owner_keys:
        count_where.append(~GeneratorSubmission.owner_key.in_(own_owner_keys))
    compared_count = int(
        (
            await session.scalar(
                select(func.count())
                .select_from(GeneratorSubmission)
                .join(
                    GeneratorDistinctiveItems,
                    GeneratorDistinctiveItems.submission_id
                    == GeneratorSubmission.submission_id,
                )
                .where(*count_where)
            )
        )
        or 0
    )

    released = await _generator_release_times(
        session,
        [entry.submission_id for entry in overlap_rows if not entry.public_default],
    )

    candidate_indexed = IndexedGenerator(
        submission_id=submission.submission_id,
        owner=candidate_owner,
        submitted_at=submitted_at,
        released_at=None,
        keys=frozenset(keys),
        public_default=False,
        hotkey=submission.miner_hotkey,
        owner_key=submission.owner_key,
        status=submission.status,
        name=submission.name,
        source_sha256=submission.source_sha256,
    )
    others_indexed = [
        IndexedGenerator(
            submission_id=entry.submission_id,
            owner=owners[entry.submission_id],
            submitted_at=_utc(entry.submitted_at),
            released_at=released.get(entry.submission_id),
            keys=overlap_keys.get(entry.submission_id, frozenset()),
            public_default=bool(entry.public_default),
            hotkey=entry.miner_hotkey,
            owner_key=entry.owner_key,
            status=entry.status,
            name=entry.name,
            source_sha256=entry.source_sha256,
        )
        for entry in overlap_rows
    ]
    return GeneratorSignalContext(
        candidate=candidate_indexed,
        others=others_indexed,
        compared_submission_count=compared_count,
    )


async def score_generator_signal(
    session: AsyncSession,
    submission: GeneratorSubmission,
    *,
    threshold: float,
    ensure_indexed: bool = True,
) -> tuple[GeneratorCopySignal, str] | None:
    """Evaluate a generator submission and attach ``path:line`` evidence."""
    context = await load_generator_signal_context(
        session, submission, ensure_indexed=ensure_indexed
    )
    if context is None:
        return None
    signal = evaluate_generator(
        context.candidate,
        context.others,
        threshold=threshold,
        compared_submission_count=context.compared_submission_count,
    )
    if not signal.matches or signal.top_score < threshold / 2:
        return signal, "not_needed"
    candidate_extracted = await asyncio.to_thread(
        extract_generator_items, bytes(submission.source_bytes)
    )
    if candidate_extracted is None:
        return signal, "unavailable"
    matched_ids = [m.matched_submission_id for m in signal.matches[:EVIDENCE_MATCHES]]
    matched_rows = (
        await session.execute(
            select(
                GeneratorSubmission.submission_id, GeneratorSubmission.source_bytes
            ).where(GeneratorSubmission.submission_id.in_(matched_ids))
        )
    ).all()
    matched_items = {}
    for sid, raw in matched_rows:
        extracted = await asyncio.to_thread(extract_generator_items, bytes(raw))
        if extracted is not None:
            matched_items[sid] = extracted.items
    evidenced = attach_generator_evidence(
        signal, candidate_extracted.items, matched_items
    )
    return evidenced, "attached"


def generator_signal_payload(
    signal: GeneratorCopySignal, *, evidence_status: str
) -> dict[str, Any]:
    """Operator-only JSON evidence payload for one generator copy signal."""
    return {
        "signal_version": signal.version,
        "items_version": ITEMS_VERSION,
        "threshold": signal.threshold,
        "flagged": signal.flagged,
        "top_score": signal.top_score,
        "candidate_item_count": signal.candidate_item_count,
        "compared_submission_count": signal.compared_submission_count,
        "excluded": signal.excluded,
        "evidence_status": evidence_status,
        "matches": [
            {
                "submission_id": str(m.matched_submission_id),
                "miner_hotkey": m.matched_hotkey,
                "owner_key": m.matched_owner_key,
                "name": m.matched_name,
                "status": m.matched_status,
                "submitted_at": m.matched_submitted_at.isoformat(),
                "released_at": (
                    m.matched_released_at.isoformat() if m.matched_released_at else None
                ),
                "release_state": (
                    "released_after_upload"
                    if m.matched_released_at is not None
                    else "unreleased"
                ),
                "score": m.score,
                "shared_count": m.shared_count,
                "shared_by_kind": m.shared_by_kind,
                "items": [
                    {
                        "kind": it.kind,
                        "preview": it.preview,
                        "candidate": f"{it.candidate_path}:{it.candidate_line}",
                        "matched": f"{it.matched_path}:{it.matched_line}",
                    }
                    for it in m.items
                ],
            }
            for m in signal.matches
        ],
    }


async def record_generator_signal(
    session: AsyncSession,
    *,
    signal: GeneratorCopySignal,
    mode: str,
    payload: dict[str, Any],
    now: datetime,
) -> None:
    values = {
        "submission_id": signal.candidate_submission_id,
        "signal_version": signal.version,
        "mode": mode,
        "threshold": signal.threshold,
        "flagged": signal.flagged,
        "top_score": signal.top_score,
        "top_matched_submission_id": (
            signal.matches[0].matched_submission_id if signal.matches else None
        ),
        "compared_submission_count": signal.compared_submission_count,
        "candidate_item_count": signal.candidate_item_count,
        "evidence": payload,
        "computed_at": now,
    }
    statement = insert(GeneratorUnreleasedCopySignal).values(**values)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[
                GeneratorUnreleasedCopySignal.submission_id,
                GeneratorUnreleasedCopySignal.signal_version,
            ],
            set_={
                k: statement.excluded[k]
                for k in values
                if k not in {"submission_id", "signal_version"}
            },
        )
    )


@dataclass(frozen=True)
class GeneratorCopyCheckOutcome:
    signal: GeneratorCopySignal | None
    held: bool
    outcome: str


async def evaluate_and_record_generator_copy(
    session: AsyncSession,
    submission: GeneratorSubmission,
    *,
    settings: GeneratorCompetitionSettings,
    now: datetime,
    ensure_indexed: bool = False,
) -> GeneratorCopyCheckOutcome:
    """Run the generator unreleased-copy check at qualification (caller commits).

    * ``off``: no-op.
    * ``shadow``: computes and records the signal; never holds or rejects.
    * ``enforce``: computes and records the signal; if flagged (and not
      previously cleared by an operator), places a **hold** on ``submission``
      (never rejects) so it stays out of round columns and the paid ledger
      until an operator rules on it.

    When ``ensure_indexed`` is ``False`` (the locked qualification path), the
    check refuses to score against an incomplete index and returns
    ``outcome="deferred:index_incomplete"`` so the caller never drains a cold
    backfill while holding the global scoring advisory lock.
    """
    mode = settings.unreleased_copy_mode
    if mode == "off" or submission.public_default:
        return GeneratorCopyCheckOutcome(signal=None, held=False, outcome="off")
    submitted_at = _utc(submission.submitted_at)
    pre_total: int | None = None
    if not ensure_indexed:
        pre_total, missing = await _eligible_index_counts(session, up_to=submitted_at)
        if missing > 0:
            logger.info(
                "generator unreleased-copy check deferred submission=%s unindexed=%d",
                submission.submission_id,
                missing,
            )
            return GeneratorCopyCheckOutcome(
                signal=None, held=False, outcome="deferred:index_incomplete"
            )
    scored = await score_generator_signal(
        session,
        submission,
        threshold=settings.unreleased_copy_threshold,
        ensure_indexed=ensure_indexed,
    )
    if not ensure_indexed:
        post_total, post_missing = await _eligible_index_counts(
            session, up_to=submitted_at
        )
        if post_missing > 0 or post_total != pre_total:
            logger.info(
                "generator unreleased-copy check deferred after score "
                "submission=%s unindexed=%d eligible_before=%s eligible_after=%d",
                submission.submission_id,
                post_missing,
                pre_total,
                post_total,
            )
            return GeneratorCopyCheckOutcome(
                signal=None, held=False, outcome="deferred:index_incomplete"
            )
    if scored is None:
        return GeneratorCopyCheckOutcome(
            signal=None, held=False, outcome="not_held:unreadable"
        )
    signal, evidence_status = scored
    payload = generator_signal_payload(signal, evidence_status=evidence_status)

    held = False
    if mode == "shadow":
        outcome = "shadow:flagged" if signal.flagged else "shadow:clear"
    elif not signal.flagged or not signal.matches:
        outcome = "not_held:below_threshold"
    elif submission.copy_hold_cleared_at is not None:
        outcome = "not_held:operator_cleared"
    elif submission.status != "active":
        outcome = f"not_held:status_{submission.status}"
    else:
        reason = generator_hold_reason(
            payload, top_score=signal.top_score, threshold=signal.threshold
        )
        submission.copy_held_at = now
        submission.copy_hold_reason = reason[:1000]
        submission.copy_hold_matched_submission_id = signal.matches[
            0
        ].matched_submission_id
        submission.status_reason = reason[:1000]
        submission.qualified_at = None
        submission.updated_at = now
        held = True
        outcome = "held"

    payload["enforcement"] = {
        "outcome": outcome,
        "mode": mode,
        "at": now.isoformat(),
    }
    await record_generator_signal(
        session, signal=signal, mode=mode, payload=payload, now=now
    )
    if signal.flagged:
        logger.info(
            "generator unreleased-copy flag mode=%s submission=%s top=%.2f "
            "matched=%s outcome=%s",
            mode,
            submission.submission_id,
            signal.top_score,
            signal.matches[0].matched_submission_id if signal.matches else None,
            outcome,
        )
    return GeneratorCopyCheckOutcome(signal=signal, held=held, outcome=outcome)


async def list_generator_signals(
    session: AsyncSession,
    *,
    signal_version: str = SIGNAL_VERSION,
    flagged_only: bool = True,
    min_score: float = 0.0,
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[tuple[GeneratorUnreleasedCopySignal, GeneratorSubmission]]]:
    where = [
        GeneratorUnreleasedCopySignal.signal_version == signal_version,
        GeneratorUnreleasedCopySignal.top_score >= min_score,
    ]
    if flagged_only:
        where.append(GeneratorUnreleasedCopySignal.flagged.is_(True))
    total = await session.scalar(
        select(func.count()).select_from(GeneratorUnreleasedCopySignal).where(*where)
    )
    rows = (
        await session.execute(
            select(GeneratorUnreleasedCopySignal, GeneratorSubmission)
            .join(
                GeneratorSubmission,
                GeneratorSubmission.submission_id
                == GeneratorUnreleasedCopySignal.submission_id,
            )
            .options(defer(GeneratorSubmission.source_bytes))
            .where(*where)
            .order_by(
                GeneratorUnreleasedCopySignal.top_score.desc(),
                GeneratorSubmission.submitted_at.desc(),
                GeneratorSubmission.submission_id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
    ).tuples()
    return int(total or 0), list(rows.all())


async def generator_index_coverage(
    session: AsyncSession, *, signal_version: str = SIGNAL_VERSION
) -> dict[str, Any]:
    row = (
        await session.execute(
            text(
                """
                SELECT
                  (SELECT count(*) FROM generator_submissions) AS submissions,
                  (SELECT count(*) FROM generator_distinctive_items
                    WHERE items_version = :iv) AS indexed,
                  (SELECT count(*) FROM generator_distinctive_items
                    WHERE items_version = :iv AND error IS NOT NULL) AS unreadable,
                  (SELECT count(*) FROM generator_unreleased_copy_signals
                    WHERE signal_version = :sv) AS evaluated,
                  (SELECT count(*) FROM generator_unreleased_copy_signals
                    WHERE signal_version = :sv AND flagged) AS flagged,
                  (SELECT count(*) FROM generator_submissions
                    WHERE status = 'active' AND copy_held_at IS NOT NULL
                      AND copy_hold_matched_submission_id IS NOT NULL) AS held
                """
            ),
            {"iv": ITEMS_VERSION, "sv": signal_version},
        )
    ).one()
    return dict(row._mapping)
