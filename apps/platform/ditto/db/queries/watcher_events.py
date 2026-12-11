"""Queries for the append-only ``watcher_events`` log."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.dialects.postgresql import insert

from ditto.db.models import WatcherEvent

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class WatcherEventFilter:
    event_id: UUID | None = None
    run_id: str | None = None
    kind: str | None = None
    agent_id: UUID | None = None
    hotkey: str | None = None
    dedupe_key: str | None = None
    github_repo: str | None = None
    pr_number: int | None = None
    issue_number: int | None = None
    job_id: str | None = None
    since: datetime | None = None


def _where(stmt: Select, filters: WatcherEventFilter, *, with_kind: bool) -> Select:
    exact = {
        WatcherEvent.event_id: filters.event_id,
        WatcherEvent.run_id: filters.run_id,
        WatcherEvent.agent_id: filters.agent_id,
        WatcherEvent.hotkey: filters.hotkey,
        WatcherEvent.dedupe_key: filters.dedupe_key,
        WatcherEvent.github_repo: filters.github_repo,
        WatcherEvent.pr_number: filters.pr_number,
        WatcherEvent.issue_number: filters.issue_number,
        WatcherEvent.job_id: filters.job_id,
    }
    for column, value in exact.items():
        if value is not None:
            stmt = stmt.where(column == value)
    if with_kind and filters.kind is not None:
        stmt = stmt.where(WatcherEvent.kind == filters.kind)
    if filters.since is not None:
        stmt = stmt.where(WatcherEvent.recorded_at >= filters.since)
    return stmt


async def insert_watcher_event(
    session: AsyncSession, values: dict[str, object]
) -> WatcherEvent | None:
    """Insert one event; return None when ``event_id`` already exists."""
    stmt = (
        insert(WatcherEvent)
        .values(**values)
        .on_conflict_do_nothing(index_elements=[WatcherEvent.event_id])
        .returning(WatcherEvent)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_watcher_event(
    session: AsyncSession, event_id: UUID
) -> WatcherEvent | None:
    return await session.scalar(
        select(WatcherEvent).where(WatcherEvent.event_id == event_id)
    )


async def count_actor_watcher_events_since(
    session: AsyncSession, actor: str, *, since: datetime
) -> int:
    """Count rows recorded by ``actor`` at or after ``since``."""
    count = await session.scalar(
        select(func.count())
        .select_from(WatcherEvent)
        .where(WatcherEvent.actor == actor, WatcherEvent.recorded_at >= since)
    )
    return int(count or 0)


async def list_watcher_events(
    session: AsyncSession,
    filters: WatcherEventFilter,
    *,
    limit: int,
    offset: int,
) -> tuple[int, dict[str, int], list[WatcherEvent]]:
    """Return the filtered total, per-kind counts (kind filter ignored), and a page."""
    total = await session.scalar(
        _where(select(func.count()).select_from(WatcherEvent), filters, with_kind=True)
    )
    counts_rows = await session.execute(
        _where(
            select(WatcherEvent.kind, func.count()).group_by(WatcherEvent.kind),
            filters,
            with_kind=False,
        )
    )
    rows = await session.scalars(
        _where(select(WatcherEvent), filters, with_kind=True)
        .order_by(WatcherEvent.seq.desc())
        .limit(limit)
        .offset(offset)
    )
    counts = {kind: int(count) for kind, count in counts_rows.all()}
    return int(total or 0), counts, list(rows)
