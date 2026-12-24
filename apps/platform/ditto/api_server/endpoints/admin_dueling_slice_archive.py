"""Operator control of the dueling slice archive, and the database disk.

- ``GET .../slice-archive``: settings, bytes in Postgres, bytes archived,
  failures, growth, table bloat and the database disk. ``verify_preparation_id``
  also reads one archived object and checks its digest.
- ``POST .../slice-archive/settings``: one audited settings revision.
- ``POST .../slice-archive/{preparation_id}/restore``: put one archived slice's
  verified bytes back in Postgres (audited), to reproduce a disputed score.

No response carries slice bytes: they are hidden benchmark cases.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.dueling_slice_archive import (
    SLICE_ARCHIVE_CONFIRMATION,
    SliceArchiveFailure,
    SliceArchiveSettingsRequest,
    SliceArchiveSettingsRevisionView,
    SliceArchiveStatusResponse,
    SliceArchiveTick,
    SliceArchiveVerification,
    SliceRestoreRequest,
    SliceRestoreResponse,
    restore_slice_confirmation,
)
from ditto.api_server.dependencies import get_session, get_storage_client
from ditto.api_server.dueling_slice_archive import (
    HOLD_AFTER_REVEAL,
    SliceArchiveCorrupt,
    SliceArchiveError,
    database_bytes,
    disk_status,
    eligible_clauses,
    latest_settings_row,
    load_archived_slice,
    settings_from_row,
)
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.storage import S3StorageClient
from ditto.db.models import (
    DuelingSliceArchiveSettingsRevision,
    DuelingSliceArchiveState,
    DuelingSlicePreparation,
)
from ditto.db.queries.generator import record_operator_action

router = APIRouter(
    prefix="/admin/generator-competition/dueling/slice-archive", tags=["admin"]
)
SessionDep = Annotated[AsyncSession, Depends(get_session)]
StorageDep = Annotated[S3StorageClient, Depends(get_storage_client)]
AdminDep = Annotated[None, Depends(require_admin)]

_GROWTH_DAYS = 7
_MAX_FAILURES = 20
_HISTORY = 20


def _revision(
    row: DuelingSliceArchiveSettingsRevision,
) -> SliceArchiveSettingsRevisionView:
    return SliceArchiveSettingsRevisionView.model_validate(row, from_attributes=True)


async def _verify(
    session: AsyncSession, storage: S3StorageClient, preparation_id: UUID
) -> SliceArchiveVerification:
    prep = DuelingSlicePreparation
    row = (
        await session.execute(
            select(prep.slice_sha256, prep.archive_key).where(prep.id == preparation_id)
        )
    ).one_or_none()
    if row is None or row.slice_sha256 is None:
        raise HTTPException(status_code=404, detail="unknown or unready slice")
    # Do not hold a pooled connection while object storage answers.
    await session.rollback()
    raw_bytes: int | None = None
    detail: str | None = (
        "no archived copy; the database holds the bytes or they were pruned"
    )
    if row.archive_key is not None:
        try:
            raw = await load_archived_slice(
                storage, key=row.archive_key, slice_sha256=row.slice_sha256
            )
            raw_bytes, detail = len(raw), None
        except SliceArchiveError as error:
            detail = str(error)
    return SliceArchiveVerification(
        preparation_id=preparation_id,
        slice_sha256=row.slice_sha256,
        location="none" if row.archive_key is None else "archive",
        verified=raw_bytes is not None,
        raw_bytes=raw_bytes,
        detail=detail,
    )


@router.get("", response_model=SliceArchiveStatusResponse)
async def get_slice_archive(
    _admin: AdminDep,
    session: SessionDep,
    storage: StorageDep,
    verify_preparation_id: UUID | None = None,
) -> SliceArchiveStatusResponse:
    now = datetime.now(UTC)
    verification = (
        None
        if verify_preparation_id is None
        else await _verify(session, storage, verify_preparation_id)
    )
    prep = DuelingSlicePreparation
    # pg_column_size of a TOASTed value reads its pointer, never the bytes.
    stored = func.pg_column_size(prep.slice_bytes)
    has_bytes = prep.slice_bytes.is_not(None)
    archived = prep.bytes_archived_at.is_not(None)
    totals = (
        await session.execute(
            select(
                func.count().filter(has_bytes).label("rows"),
                func.coalesce(func.sum(stored), 0).label("bytes"),
                func.count().filter(has_bytes, prep.archive_key.is_not(None)),
                func.count().filter(archived).label("archived"),
                func.coalesce(func.sum(prep.archive_raw_bytes).filter(archived), 0),
                func.coalesce(func.sum(prep.archive_stored_bytes).filter(archived), 0),
                func.count().filter(prep.archive_attempts > 0),
                func.coalesce(
                    func.sum(stored).filter(
                        prep.ready_at > now - timedelta(days=_GROWTH_DAYS)
                    ),
                    0,
                ),
            )
        )
    ).one()
    eligible_rows, eligible_bytes = (
        await session.execute(
            select(func.count(), func.coalesce(func.sum(stored), 0)).where(
                *eligible_clauses(now)
            )
        )
    ).one()
    table_bytes, toast_bytes = (
        await session.execute(
            text(
                "SELECT pg_total_relation_size(oid), "
                "CASE WHEN reltoastrelid = 0 THEN 0 "
                "ELSE pg_relation_size(reltoastrelid) END "
                "FROM pg_class WHERE oid = 'dueling_slice_preparations'::regclass"
            )
        )
    ).one()
    failures = (
        await session.execute(
            select(
                prep.id.label("preparation_id"),
                prep.season_id,
                prep.archive_attempts.label("attempts"),
                prep.archive_error.label("error"),
                prep.archive_retry_at.label("retry_at"),
            )
            .where(prep.archive_attempts > 0)
            .order_by(prep.archive_attempts.desc(), prep.id)
            .limit(_MAX_FAILURES)
        )
    ).all()
    history = list(
        await session.scalars(
            select(DuelingSliceArchiveSettingsRevision)
            .order_by(DuelingSliceArchiveSettingsRevision.revision.desc())
            .limit(_HISTORY)
        )
    )
    latest = history[0] if history else None
    state = await session.get(DuelingSliceArchiveState, 1)
    return SliceArchiveStatusResponse(
        observed_at=now,
        settings=settings_from_row(latest),
        settings_revision=latest.revision if latest is not None else 0,
        history=[_revision(row) for row in history],
        hold_days_after_reveal=HOLD_AFTER_REVEAL.days,
        rows_in_database=totals[0],
        bytes_in_database=totals[1],
        eligible_rows=eligible_rows,
        eligible_bytes=eligible_bytes,
        copied_rows=totals[2],
        archived_rows=totals[3],
        archived_raw_bytes=totals[4],
        archived_stored_bytes=totals[5],
        failed_rows=totals[6],
        failures=[
            SliceArchiveFailure.model_validate(row, from_attributes=True)
            for row in failures
        ],
        slice_growth_bytes_per_day=int(totals[7]) // _GROWTH_DAYS,
        table_bytes=table_bytes,
        reusable_bytes=max(0, int(toast_bytes) - int(totals[1])),
        database_bytes=await database_bytes(session),
        last_tick=(
            None
            if state is None
            else SliceArchiveTick.model_validate(state, from_attributes=True)
        ),
        disk=await disk_status(session, now=now),
        verification=verification,
    )


@router.post("/settings", response_model=SliceArchiveSettingsRevisionView)
async def set_slice_archive_settings(
    payload: SliceArchiveSettingsRequest, _admin: AdminDep, session: SessionDep
) -> SliceArchiveSettingsRevisionView:
    if payload.confirmation != SLICE_ARCHIVE_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {SLICE_ARCHIVE_CONFIRMATION}",
        )
    latest = await latest_settings_row(session)
    current = latest.revision if latest is not None else 0
    if payload.expected_revision != current:
        raise HTTPException(
            status_code=409,
            detail="slice archive settings changed; refresh before applying "
            f"(expected {payload.expected_revision}, current {current})",
        )
    row = DuelingSliceArchiveSettingsRevision(
        parent_revision=current,
        mode=payload.settings.mode,
        max_slices_per_tick=payload.settings.max_slices_per_tick,
        reason=payload.reason,
        actor=payload.actor,
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError as error:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="slice archive settings changed concurrently; refresh and retry",
        ) from error
    await session.refresh(row)
    return _revision(row)


@router.post("/{preparation_id}/restore", response_model=SliceRestoreResponse)
async def restore_slice(
    preparation_id: UUID,
    payload: SliceRestoreRequest,
    _admin: AdminDep,
    session: SessionDep,
    storage: StorageDep,
) -> SliceRestoreResponse:
    expected = restore_slice_confirmation(preparation_id)
    if payload.confirmation != expected:
        raise HTTPException(
            status_code=409, detail=f"confirmation must be exactly {expected}"
        )
    prep = DuelingSlicePreparation
    row = (
        await session.execute(
            select(prep.slice_sha256, prep.archive_key, prep.bytes_archived_at).where(
                prep.id == preparation_id
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown slice preparation")
    if row.bytes_archived_at is None:
        raise HTTPException(status_code=409, detail="the slice is not archived")
    await session.rollback()
    try:
        raw = await load_archived_slice(
            storage, key=row.archive_key, slice_sha256=row.slice_sha256
        )
    except SliceArchiveError as error:
        raise HTTPException(
            status_code=502 if isinstance(error, SliceArchiveCorrupt) else 503,
            detail=str(error),
        ) from error
    now = datetime.now(UTC)
    restored = await session.scalar(
        update(prep)
        .where(prep.id == preparation_id, prep.bytes_archived_at.is_not(None))
        .values(slice_bytes=raw, bytes_archived_at=None, archive_restored_at=now)
        .returning(prep.id)
        .execution_options(synchronize_session=False)
    )
    if restored is None:
        raise HTTPException(status_code=409, detail="the slice was already restored")
    record_operator_action(
        session,
        action="restore_dueling_slice_bytes",
        subject=f"dueling_slice:{preparation_id}",
        actor=payload.actor,
        reason=payload.reason,
        detail={"slice_sha256": row.slice_sha256, "raw_bytes": len(raw)},
    )
    await session.commit()
    return SliceRestoreResponse(
        preparation_id=preparation_id,
        slice_sha256=row.slice_sha256,
        raw_bytes=len(raw),
        restored_at=now,
        keep_until=now + HOLD_AFTER_REVEAL,
    )
