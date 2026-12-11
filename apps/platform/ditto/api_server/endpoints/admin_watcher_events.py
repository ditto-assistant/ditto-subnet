"""Append-only subnet-watcher event log, read and written through Backroom.

An automated watcher reports what it observed, decided and did outside the
subnet (miner replies, GitHub issues, coding jobs, PR review requests). The
log is operator telemetry: recording an event changes no subnet state, and an
event proves only that the watcher said it happened.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.admin_watcher_events import (
    WATCHER_EVENT_MAX_PER_ACTOR_PER_DAY,
    AdminWatcherEvent,
    AdminWatcherEventPage,
    AdminWatcherEventRecordRequest,
    AdminWatcherEventRecordResponse,
    WatcherEventKind,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.db.models import WatcherEvent
from ditto.db.queries.watcher_events import (
    WatcherEventFilter,
    count_actor_watcher_events_since,
    get_watcher_event,
    insert_watcher_event,
    list_watcher_events,
    lock_watcher_event_actor,
)

router = APIRouter(prefix="/admin/watcher-events", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]


def _payload_sha256(body: AdminWatcherEventRecordRequest) -> str:
    payload = body.model_dump(mode="json")
    if body.occurred_at is not None:
        occurred = body.occurred_at
        if occurred.tzinfo is None:
            occurred = occurred.replace(tzinfo=UTC)
        payload["occurred_at"] = occurred.astimezone(UTC).isoformat()
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _event(row: WatcherEvent) -> AdminWatcherEvent:
    return AdminWatcherEvent(
        seq=row.seq,
        event_id=row.event_id,
        run_id=row.run_id,
        kind=row.kind,  # type: ignore[arg-type]  # DB check pins the vocabulary
        summary=row.summary,
        agent_id=row.agent_id,
        hotkey=row.hotkey,
        github_repo=row.github_repo,
        pr_number=row.pr_number,
        issue_number=row.issue_number,
        job_id=row.job_id,
        external_url=row.external_url,
        dedupe_key=row.dedupe_key,
        details=row.details,
        actor=row.actor,
        client_name=row.client_name,
        occurred_at=row.occurred_at,
        recorded_at=row.recorded_at,
        redacted_at=row.redacted_at,
    )


@router.post("", response_model=AdminWatcherEventRecordResponse)
async def record_watcher_event(
    body: AdminWatcherEventRecordRequest,
    _admin: AdminDep,
    session: SessionDep,
    x_admin_actor: Annotated[str | None, Header()] = None,
) -> AdminWatcherEventRecordResponse:
    """Append one watcher event; an identical replay of ``event_id`` returns it."""
    actor = x_admin_actor.strip() if x_admin_actor else ""
    if not 1 <= len(actor) <= 120:
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    digest = _payload_sha256(body)
    values: dict[str, object] = {
        **body.model_dump(),
        "actor": actor,
        "payload_sha256": digest,
    }
    async with session.begin():
        existing = await get_watcher_event(session, body.event_id)
        if existing is not None:
            row: WatcherEvent | None = existing
            created = False
        else:
            await lock_watcher_event_actor(session, actor)
            existing = await get_watcher_event(session, body.event_id)
            if existing is not None:
                row = existing
                created = False
            else:
                since = datetime.now(UTC) - timedelta(days=1)
                recent_count = await count_actor_watcher_events_since(
                    session, actor, since=since, lock=False
                )
                if recent_count >= WATCHER_EVENT_MAX_PER_ACTOR_PER_DAY:
                    raise HTTPException(
                        status_code=429,
                        detail=(
                            "actor exceeded daily watcher event limit "
                            f"({WATCHER_EVENT_MAX_PER_ACTOR_PER_DAY} events per 24h)"
                        ),
                    )
                row = await insert_watcher_event(session, values)
                created = row is not None
                if row is None:
                    row = await get_watcher_event(session, body.event_id)
    if row is None:  # pragma: no cover - the conflicting row cannot vanish
        raise HTTPException(status_code=409, detail="event_id conflict; retry")
    if not created and (row.payload_sha256 != digest or row.actor != actor):
        raise HTTPException(
            status_code=409,
            detail=(
                "event_id was already recorded with different content or actor; "
                "use a new event_id for a new event"
            ),
        )
    return AdminWatcherEventRecordResponse(created=created, event=_event(row))


@router.get("", response_model=AdminWatcherEventPage)
async def watcher_events(
    _admin: AdminDep,
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    event_id: UUID | None = None,
    run_id: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    kind: WatcherEventKind | None = None,
    agent_id: UUID | None = None,
    hotkey: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    dedupe_key: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    github_repo: Annotated[str | None, Query(min_length=3, max_length=200)] = None,
    pr_number: Annotated[int | None, Query(gt=0)] = None,
    issue_number: Annotated[int | None, Query(gt=0)] = None,
    job_id: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    since: datetime | None = None,
) -> AdminWatcherEventPage:
    """Page watcher events newest first, filtered by exact subject or run."""
    filters = WatcherEventFilter(
        event_id=event_id,
        run_id=run_id,
        kind=kind,
        agent_id=agent_id,
        hotkey=hotkey,
        dedupe_key=dedupe_key,
        github_repo=github_repo,
        pr_number=pr_number,
        issue_number=issue_number,
        job_id=job_id,
        since=since,
    )
    async with session.begin():
        total, counts, rows = await list_watcher_events(
            session, filters, limit=limit, offset=offset
        )
    return AdminWatcherEventPage(
        total=total,
        limit=limit,
        offset=offset,
        has_more=offset + len(rows) < total,
        counts_by_kind=counts,
        events=[_event(row) for row in rows],
    )
