"""Move old dueling slice bytes from Postgres to private object storage.

Slices hold hidden benchmark cases from private generators. They go to the
Platform's own private bucket (never the public mirror, never Hippius), are
read back, and must hash to ``slice_sha256`` before the column is cleared.

What counts as no longer needed for live scoring:

* the season is revealed, and was at least :data:`HOLD_AFTER_REVEAL` ago (the
  score dispute window), so open, closed and committed seasons are untouched;
* no issued ticket and no recently expired one (which can be leased again)
  pins the slice, and no Cathedral lease is running on it;
* an operator did not restore it within the hold.

A late re-lease of an archived slice still works: the lease path reads the
archive through :func:`load_archived_slice`, which checks the same digest.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import logging
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import Text, cast, delete, exists, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ditto.api_models.dueling_slice_archive import (
    DatabaseDiskStatus,
    SliceArchiveSettings,
)
from ditto.api_models.ticket_status import TicketStatus
from ditto.api_server.generator_source_releases import SLICE_SCORE_DISPUTE_WINDOW
from ditto.api_server.storage import ObjectDownloadTooLargeError, StorageError
from ditto.db.models import (
    CathedralEvalLease,
    DatabaseDiskSample,
    DuelingSeason,
    DuelingSliceArchiveSettingsRevision,
    DuelingSliceArchiveState,
    DuelingSlicePreparation,
    ValidatorTicket,
)

if TYPE_CHECKING:
    from sqlalchemy import ColumnElement
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from ditto.api_server.storage import S3StorageClient

logger = logging.getLogger(__name__)

HOLD_AFTER_REVEAL = SLICE_SCORE_DISPUTE_WINDOW
EXPIRED_TICKET_HOLD = timedelta(days=30)
"""An expired ticket's slot can be leased again on the same pinned slice."""
MAX_SLICE_BYTES = 33_554_432
_MAX_OBJECT_BYTES = MAX_SLICE_BYTES + 1024 * 1024
KEY_PREFIX = "dueling-slices/v1"
IO_TIMEOUT_SECONDS = 60.0
READ_TIMEOUT_SECONDS = 20.0
"""Bound on a lease request's archive read."""
INTERVAL_SECONDS = 60.0
SAMPLE_INTERVAL = timedelta(hours=1)
SAMPLE_RETENTION = timedelta(days=90)
MAX_RETRY_DELAY = timedelta(hours=6)

HOST_SAMPLE_STALE = timedelta(hours=3)
GROWTH_WINDOW = timedelta(days=7)
MIN_GROWTH_SPAN = timedelta(hours=12)
WARNING_USED_PERCENT = 80.0
CRITICAL_USED_PERCENT = 90.0
WARNING_DAYS = 14.0
CRITICAL_DAYS = 5.0


class SliceArchiveError(Exception):
    """An archived slice could not be served. Messages never name the bucket."""


class SliceArchiveUnavailable(SliceArchiveError):
    """Storage did not answer; worth retrying."""


class SliceArchiveCorrupt(SliceArchiveError):
    """The stored object is missing or does not match ``slice_sha256``."""


def archive_key(season_id: UUID, slice_sha256: str) -> str:
    return f"{KEY_PREFIX}/{season_id}/{slice_sha256}.json.gz"


def _compress(raw: bytes) -> bytes:
    # mtime=0: the same slice always produces the same object.
    return gzip.compress(raw, compresslevel=6, mtime=0)


def _decompress_verified(body: bytes, slice_sha256: str) -> bytes:
    inflater = zlib.decompressobj(wbits=31)
    try:
        raw = inflater.decompress(body, MAX_SLICE_BYTES + 1)
    except zlib.error as error:
        raise SliceArchiveCorrupt("archived slice is not valid gzip") from error
    if len(raw) > MAX_SLICE_BYTES or not inflater.eof or inflater.unused_data:
        raise SliceArchiveCorrupt("archived slice is truncated or oversized")
    if hashlib.sha256(raw).hexdigest() != slice_sha256:
        raise SliceArchiveCorrupt("archived slice does not match slice_sha256")
    return raw


def _is_missing(error: BaseException) -> bool:
    """Whether storage answered that the key does not exist."""
    response = getattr(error.__cause__, "response", None) or {}
    return response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}


async def load_archived_slice(
    storage: S3StorageClient | None,
    *,
    key: str,
    slice_sha256: str,
    timeout_seconds: float = READ_TIMEOUT_SECONDS,
) -> bytes:
    """The exact slice bytes from the archive, or a :class:`SliceArchiveError`."""
    if storage is None:
        raise SliceArchiveUnavailable("object storage is not configured")
    try:
        async with asyncio.timeout(timeout_seconds):
            body = await storage.get_object(key=key, max_bytes=_MAX_OBJECT_BYTES)
    except (StorageError, TimeoutError) as error:
        if _is_missing(error):
            raise SliceArchiveCorrupt("archived slice object is missing") from error
        if isinstance(error, ObjectDownloadTooLargeError):
            raise SliceArchiveCorrupt("archived slice is oversized") from error
        raise SliceArchiveUnavailable(
            f"object storage read failed ({type(error).__name__})"
        ) from error
    return await asyncio.to_thread(_decompress_verified, body, slice_sha256)


def settings_from_row(
    row: DuelingSliceArchiveSettingsRevision | None,
) -> SliceArchiveSettings:
    if row is None:
        return SliceArchiveSettings()
    return SliceArchiveSettings.model_validate(
        {"mode": row.mode, "max_slices_per_tick": row.max_slices_per_tick}
    )


async def latest_settings_row(
    session: AsyncSession,
) -> DuelingSliceArchiveSettingsRevision | None:
    return await session.scalar(
        select(DuelingSliceArchiveSettingsRevision)
        .order_by(DuelingSliceArchiveSettingsRevision.revision.desc())
        .limit(1)
    )


def eligible_clauses(now: datetime) -> list[ColumnElement[bool]]:
    """Every condition under which a slice's database bytes may be cleared."""
    prep = DuelingSlicePreparation
    cutoff = now - HOLD_AFTER_REVEAL
    return [
        prep.status == "ready",
        prep.slice_bytes.is_not(None),
        prep.lease_id.is_(None),
        or_(prep.archive_restored_at.is_(None), prep.archive_restored_at <= cutoff),
        exists().where(
            DuelingSeason.id == prep.season_id,
            DuelingSeason.status == "revealed",
            DuelingSeason.revealed_at <= cutoff,
        ),
        ~exists().where(
            ValidatorTicket.dueling_season_id == prep.season_id,
            ValidatorTicket.slice_sha256 == prep.slice_sha256,
            or_(
                ValidatorTicket.status == TicketStatus.ISSUED,
                (ValidatorTicket.status == TicketStatus.EXPIRED)
                & (ValidatorTicket.issued_at > now - EXPIRED_TICKET_HOLD),
            ),
        ),
        ~exists().where(
            CathedralEvalLease.dueling_season_id == cast(prep.season_id, Text),
            CathedralEvalLease.dueling_slice_sha256 == prep.slice_sha256,
            CathedralEvalLease.status.in_(("issued", "running")),
        ),
    ]


@dataclass
class _Tick:
    selected: int = 0
    copied: int = 0
    cleared: int = 0
    skipped: int = 0
    failed: int = 0
    raw_bytes: int = 0
    stored_bytes: int = 0
    last_error: str | None = None


class DuelingSliceArchiver:
    """One bounded batch per tick; every step is safe to repeat.

    Nothing is held across object storage I/O. The clearing UPDATE re-checks
    eligibility and the digest, so a crash or a second process at any point
    leaves either the database bytes or a verified object, never neither.
    """

    def __init__(
        self,
        *,
        session_maker: async_sessionmaker[AsyncSession],
        storage: S3StorageClient | None,
        interval_seconds: float = INTERVAL_SECONDS,
    ) -> None:
        self._sessions = session_maker
        self._storage = storage
        self._interval = interval_seconds
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="dueling-slice-archive")

    async def aclose(self) -> None:
        self._stop.set()
        task, self._task = self._task, None
        if task is not None:
            await task

    async def _run(self) -> None:
        while not self._stop.is_set():
            for step in (self.sample_database, self.tick):
                try:
                    await step()
                except Exception:  # noqa: BLE001 - housekeeping never stops the API
                    logger.exception("dueling slice archive: %s failed", step.__name__)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval)
            except TimeoutError:
                continue

    async def sample_database(self, *, now: datetime | None = None) -> None:
        """Hourly: record the database size and log a disk warning if due."""
        now = now or datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            newest = await session.scalar(
                select(func.max(DatabaseDiskSample.observed_at)).where(
                    DatabaseDiskSample.source == "platform"
                )
            )
            if newest is not None and now - newest < SAMPLE_INTERVAL:
                return
            session.add(
                DatabaseDiskSample(
                    source="platform",
                    observed_at=now,
                    database_bytes=await database_bytes(session),
                )
            )
            await session.execute(
                delete(DatabaseDiskSample).where(
                    DatabaseDiskSample.observed_at < now - SAMPLE_RETENTION
                )
            )
            disk = await disk_status(session, now=now)
        if disk.level in ("warning", "critical"):
            logger.error("database disk %s: %s", disk.level, disk.detail)

    async def tick(self, *, now: datetime | None = None) -> _Tick | None:
        now = now or datetime.now(UTC)
        tick = _Tick()
        async with self._sessions() as session:
            row = await latest_settings_row(session)
            settings = settings_from_row(row)
            revision = row.revision if row is not None else 0
            if settings.mode == "off":
                return None
            state = await session.get(DuelingSliceArchiveState, 1)
            if (
                settings.mode == "dry_run"
                and state is not None
                and state.settings_revision == revision
            ):
                return None  # one dry-run batch per settings revision
            prep = DuelingSlicePreparation
            clauses = [
                *eligible_clauses(now),
                or_(prep.archive_retry_at.is_(None), prep.archive_retry_at <= now),
            ]
            if settings.mode == "copy":
                clauses.append(prep.archive_key.is_(None))
            ids = list(
                await session.scalars(
                    select(prep.id)
                    .where(*clauses)
                    .order_by(prep.ready_at, prep.id)
                    .limit(settings.max_slices_per_tick)
                )
            )
        tick.selected = len(ids)
        for preparation_id in ids:
            if self._stop.is_set():
                break
            try:
                await self._one(preparation_id, settings.mode, tick, now=now)
            except SliceArchiveError as error:
                tick.failed += 1
                tick.last_error = str(error)
                if settings.mode != "dry_run":
                    await self._record_failure(preparation_id, str(error), now=now)
                logger.error(
                    "dueling slice archive: preparation=%s %s", preparation_id, error
                )
                if isinstance(error, SliceArchiveUnavailable):
                    break  # storage is down: do not fail the whole batch
        await self._record_tick(tick, settings.mode, revision, now=now)
        return tick

    async def _one(
        self, preparation_id: UUID, mode: str, tick: _Tick, *, now: datetime
    ) -> None:
        prep = DuelingSlicePreparation
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(
                        prep.season_id,
                        prep.slice_sha256,
                        prep.slice_bytes,
                        prep.archive_key,
                    ).where(prep.id == preparation_id)
                )
            ).one_or_none()
        if row is None or row.slice_bytes is None or row.slice_sha256 is None:
            tick.skipped += 1
            return
        raw, sha = row.slice_bytes, row.slice_sha256
        if await asyncio.to_thread(lambda: hashlib.sha256(raw).hexdigest()) != sha:
            raise SliceArchiveCorrupt("database bytes do not match slice_sha256")
        body = await asyncio.to_thread(_compress, raw)
        if mode == "dry_run":
            tick.raw_bytes += len(raw)
            tick.stored_bytes += len(body)
            return
        key = archive_key(row.season_id, sha)
        # Read the object back in this tick, whatever an earlier one recorded.
        # A recorded copy that is gone or damaged is uploaded again.
        if row.archive_key != key or not await self._stored_copy_matches(key, sha):
            await self._upload(key, body)
            tick.copied += 1
            await self._read_back(key, sha)
        values: dict[str, Any] = {
            "archive_key": key,
            "archive_raw_bytes": len(raw),
            "archive_stored_bytes": len(body),
            "archive_verified_at": now,
            "archive_attempts": 0,
            "archive_error": None,
            "archive_retry_at": None,
        }
        if mode == "archive":
            values |= {"slice_bytes": None, "bytes_archived_at": now}
        async with self._sessions() as session, session.begin():
            done = await session.scalar(
                update(prep)
                .where(
                    prep.id == preparation_id,
                    prep.slice_sha256 == sha,
                    *eligible_clauses(now),
                )
                .values(**values)
                .returning(prep.id)
                .execution_options(synchronize_session=False)
            )
        if done is None:
            tick.skipped += 1  # leased, restored or pruned meanwhile
            return
        tick.cleared += int(mode == "archive")
        tick.raw_bytes += len(raw)
        tick.stored_bytes += len(body)

    async def _stored_copy_matches(self, key: str, sha: str) -> bool:
        try:
            await self._read_back(key, sha)
        except SliceArchiveCorrupt:
            return False
        return True

    async def _read_back(self, key: str, sha: str) -> None:
        await load_archived_slice(
            self._storage, key=key, slice_sha256=sha, timeout_seconds=IO_TIMEOUT_SECONDS
        )

    async def _upload(self, key: str, body: bytes) -> None:
        if self._storage is None:
            raise SliceArchiveUnavailable("object storage is not configured")
        try:
            async with asyncio.timeout(IO_TIMEOUT_SECONDS):
                # No bucket argument: always the private bucket.
                await self._storage.put_object(
                    key=key, body=body, content_type="application/gzip"
                )
        except (StorageError, TimeoutError) as error:
            raise SliceArchiveUnavailable(
                f"object storage write failed ({type(error).__name__})"
            ) from error

    async def _record_failure(
        self, preparation_id: UUID, error: str, *, now: datetime
    ) -> None:
        prep = DuelingSlicePreparation
        async with self._sessions() as session, session.begin():
            attempts = await session.scalar(
                update(prep)
                .where(prep.id == preparation_id)
                .values(archive_attempts=prep.archive_attempts + 1)
                .returning(prep.archive_attempts)
                .execution_options(synchronize_session=False)
            )
            if attempts is None:
                return
            delay = min(timedelta(minutes=2 ** min(attempts, 10)), MAX_RETRY_DELAY)
            await session.execute(
                update(prep)
                .where(prep.id == preparation_id)
                .values(
                    archive_error=error[:500],
                    archive_retry_at=now + delay,
                )
                .execution_options(synchronize_session=False)
            )

    async def _record_tick(
        self, tick: _Tick, mode: str, revision: int, *, now: datetime
    ) -> None:
        values = {
            "last_tick_at": now,
            "settings_revision": revision,
            "mode": mode,
            **tick.__dict__,
        }
        async with self._sessions() as session, session.begin():
            await session.execute(
                pg_insert(DuelingSliceArchiveState)
                .values(id=1, **values)
                .on_conflict_do_update(index_elements=["id"], set_=values)
            )
        logger.info(
            "dueling slice archive: mode=%s selected=%d copied=%d cleared=%d "
            "skipped=%d failed=%d raw_bytes=%d stored_bytes=%d",
            mode,
            tick.selected,
            tick.copied,
            tick.cleared,
            tick.skipped,
            tick.failed,
            tick.raw_bytes,
            tick.stored_bytes,
        )


async def database_bytes(session: AsyncSession) -> int:
    return int(
        await session.scalar(text("SELECT pg_database_size(current_database())")) or 0
    )


async def disk_status(session: AsyncSession, *, now: datetime) -> DatabaseDiskStatus:
    """The database host's disk, from the newest sample its own timer wrote."""
    samples = list(
        await session.scalars(
            select(DatabaseDiskSample)
            .where(
                DatabaseDiskSample.source == "host",
                DatabaseDiskSample.observed_at >= now - GROWTH_WINDOW,
            )
            .order_by(DatabaseDiskSample.observed_at)
        )
    )
    latest = samples[-1] if samples else None
    if (
        latest is None
        or latest.filesystem_total_bytes is None
        or latest.filesystem_available_bytes is None
    ):
        return DatabaseDiskStatus(
            level="unknown",
            detail="the database host has reported no disk sample in 7 days; "
            "converge its disk probe (roles/postgres)",
            observed_at=None,
            total_bytes=None,
            available_bytes=None,
            used_percent=None,
            wal_bytes=None,
            log_bytes=None,
            growth_bytes_per_day=None,
            days_until_full=None,
        )
    total, available = latest.filesystem_total_bytes, latest.filesystem_available_bytes
    used_percent = 100.0 * (total - available) / total
    first = samples[0]
    span = latest.observed_at - first.observed_at
    growth: int | None = None
    if (
        span >= MIN_GROWTH_SPAN
        and first.filesystem_total_bytes is not None
        and first.filesystem_available_bytes is not None
    ):
        used_change = (total - available) - (
            first.filesystem_total_bytes - first.filesystem_available_bytes
        )
        # A log or cache cleanup inside the window hides growth in the used
        # figure, so the database's own growth is a floor.
        change = max(used_change, latest.database_bytes - first.database_bytes)
        growth = int(change / (span / timedelta(days=1)))
    days = available / growth if growth is not None and growth > 0 else None
    stale = now - latest.observed_at > HOST_SAMPLE_STALE
    if used_percent >= CRITICAL_USED_PERCENT or (
        days is not None and days <= CRITICAL_DAYS
    ):
        level = "critical"
    elif used_percent >= WARNING_USED_PERCENT or (
        days is not None and days <= WARNING_DAYS
    ):
        level = "warning"
    else:
        level = "unknown" if stale else "ok"
    detail = f"{used_percent:.1f}% used, {available / 1e9:.1f} GB free"
    if days is not None:
        detail += f", about {days:.0f} days until full"
    if stale:
        detail += "; the sample is stale, check the host's disk probe timer"
    return DatabaseDiskStatus(
        level=level,  # type: ignore[arg-type]
        detail=detail,
        observed_at=latest.observed_at,
        total_bytes=total,
        available_bytes=available,
        used_percent=round(used_percent, 1),
        wal_bytes=latest.wal_bytes,
        log_bytes=latest.log_bytes,
        growth_bytes_per_day=growth,
        days_until_full=None if days is None else round(days, 1),
    )


__all__ = [
    "HOLD_AFTER_REVEAL",
    "DuelingSliceArchiver",
    "SliceArchiveCorrupt",
    "SliceArchiveError",
    "SliceArchiveUnavailable",
    "archive_key",
    "database_bytes",
    "disk_status",
    "eligible_clauses",
    "latest_settings_row",
    "load_archived_slice",
    "settings_from_row",
]
