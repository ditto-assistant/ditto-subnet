"""Old dueling slice bytes move to private storage, and never go missing."""

from __future__ import annotations

import gzip
import hashlib
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from botocore.exceptions import ClientError
from fastapi import FastAPI
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.dependencies import get_session, get_storage_client
from ditto.api_server.dueling_seasons import (
    DuelingSliceUnavailable,
    resolve_dueling_slice,
)
from ditto.api_server.dueling_slice_archive import (
    DuelingSliceArchiver,
    archive_key,
    disk_status,
    eligible_clauses,
)
from ditto.api_server.storage import (
    ObjectDownloadFailedError,
    ObjectUploadFailedError,
    StoredObject,
)
from ditto.db.models import (
    Agent,
    DatabaseDiskSample,
    DuelingSeason,
    DuelingSliceArchiveSettingsRevision,
    DuelingSliceArchiveState,
    DuelingSlicePreparation,
    GeneratorOperatorAction,
    ValidatorTicket,
)
from ditto.tests.api_server.test_dueling_seasons import (
    _DEFAULT_KEY,
    _generator,
    _open_season,
)

pytestmark = pytest.mark.asyncio

_NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_URL = "/api/v1/admin/generator-competition/dueling/slice-archive"
_PHRASE = "APPLY DUELING SLICE ARCHIVE SETTINGS"
Maker = async_sessionmaker[AsyncSession]


class FakeStorage:
    """Private-bucket double; refuses any explicit (public) bucket."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.corrupt_writes = False
        self.down = False
        self.puts = 0

    async def put_object(
        self, *, key: str, body: bytes, content_type: str, bucket: str | None = None
    ) -> StoredObject:
        assert bucket is None and content_type == "application/gzip"
        if self.down:
            raise ObjectUploadFailedError("bucket='secret-bucket-name' down")
        self.puts += 1
        self.objects[key] = gzip.compress(b"wrong") if self.corrupt_writes else body
        return StoredObject(key=key, size_bytes=len(body), sha256="")

    async def get_object(self, *, key: str, max_bytes: int) -> bytes:
        if self.down:
            raise ObjectDownloadFailedError("bucket='secret-bucket-name' down")
        if key not in self.objects:
            raise ObjectDownloadFailedError("missing") from ClientError(
                {"Error": {"Code": "NoSuchKey"}}, "GetObject"
            )
        assert len(self.objects[key]) <= max_bytes
        return self.objects[key]


async def _season(
    maker: Maker, *, status: str = "revealed", revealed: timedelta = timedelta(days=8)
) -> UUID:
    """The shared open-season fixture, moved on to ``status``."""
    async with maker() as session:
        index = 5 + int(
            await session.scalar(select(func.count()).select_from(DuelingSeason)) or 0
        )
    default = await _generator(
        maker,
        hotkey=_DEFAULT_KEY,
        owner="public-default",
        salt=f"default-{index}",
        public_default=False,
    )
    season_id = await _open_season(maker, default, season_index=index)
    if status != "open":
        async with maker() as session, session.begin():
            await session.execute(
                update(DuelingSeason)
                .where(DuelingSeason.id == season_id)
                .values(
                    status=status,
                    opened_at=_NOW - timedelta(days=9),
                    closed_at=_NOW - timedelta(days=9),
                    revealed_at=_NOW - revealed if status == "revealed" else None,
                )
            )
    return season_id


async def _slice(maker: Maker, season_id: UUID, seed: int = 1) -> tuple[UUID, bytes]:
    raw = b'{"cases":[' + str(seed).encode() * 500 + b"]}"
    preparation_id = uuid4()
    async with maker() as session, session.begin():
        session.add(
            DuelingSlicePreparation(
                id=preparation_id,
                season_id=season_id,
                run_seed=seed,
                status="ready",
                slice_sha256=hashlib.sha256(raw).hexdigest(),
                slice_bytes=raw,
                ready_at=_NOW - timedelta(days=9),
            )
        )
    return preparation_id, raw


async def _mode(maker: Maker, mode: str, batch: int = 10) -> None:
    async with maker() as session, session.begin():
        parent = await session.scalar(
            select(func.max(DuelingSliceArchiveSettingsRevision.revision))
        )
        session.add(
            DuelingSliceArchiveSettingsRevision(
                parent_revision=parent or 0,
                mode=mode,
                max_slices_per_tick=batch,
                reason="exercise the archive",
                actor="test",
            )
        )


async def _row(maker: Maker, preparation_id: UUID) -> DuelingSlicePreparation:
    async with maker() as session:
        row = await session.get(DuelingSlicePreparation, preparation_id)
        assert row is not None
        return row


def _archiver(maker: Maker, storage: Any) -> DuelingSliceArchiver:
    return DuelingSliceArchiver(session_maker=maker, storage=storage)


async def _lease(maker: Maker, season_id: UUID, raw: bytes, storage: Any) -> bytes:
    served = await resolve_dueling_slice(
        maker,
        bench_version=16,
        run_seed=1,
        pinned_season_id=season_id,
        pinned_slice_sha256=hashlib.sha256(raw).hexdigest(),
        now=_NOW,
        storage=storage,
    )
    return served.slice_bytes


async def test_off_by_default_then_dry_run_writes_nothing(session_maker: Maker) -> None:
    season_id = await _season(session_maker)
    preparation_id, raw = await _slice(session_maker, season_id)
    storage = FakeStorage()
    archiver = _archiver(session_maker, storage)
    assert await archiver.tick(now=_NOW) is None

    await _mode(session_maker, "dry_run")
    tick = await archiver.tick(now=_NOW)
    assert tick is not None and tick.selected == 1
    assert tick.raw_bytes == len(raw) and 0 < tick.stored_bytes < len(raw)
    assert await archiver.tick(now=_NOW) is None  # one batch per revision
    row = await _row(session_maker, preparation_id)
    assert row.slice_bytes == raw and row.archive_key is None
    assert storage.objects == {}


async def test_copy_keeps_bytes_and_archive_clears_only_after_read_back(
    session_maker: Maker,
) -> None:
    season_id = await _season(session_maker)
    preparation_id, raw = await _slice(session_maker, season_id)
    storage = FakeStorage()
    archiver = _archiver(session_maker, storage)

    await _mode(session_maker, "copy")
    assert (await archiver.tick(now=_NOW)).copied == 1  # type: ignore[union-attr]
    row = await _row(session_maker, preparation_id)
    key = archive_key(season_id, hashlib.sha256(raw).hexdigest())
    assert row.slice_bytes == raw and row.archive_key == key
    assert (await archiver.tick(now=_NOW)).selected == 0  # type: ignore[union-attr]

    # The recorded copy is lost before archive mode: it is uploaded again.
    storage.objects.clear()
    await _mode(session_maker, "archive")
    tick = await archiver.tick(now=_NOW)
    assert tick is not None and (tick.copied, tick.cleared) == (1, 1)
    row = await _row(session_maker, preparation_id)
    assert row.slice_bytes is None and row.bytes_pruned_at is None
    assert row.bytes_archived_at == _NOW and row.archive_raw_bytes == len(raw)
    assert gzip.decompress(storage.objects[key]) == raw

    # A late re-lease of the pinned slice still gets the exact bytes.
    assert await _lease(session_maker, season_id, raw, storage) == raw


async def test_unverified_bytes_are_never_cleared(session_maker: Maker) -> None:
    season_id = await _season(session_maker)
    preparation_id, raw = await _slice(session_maker, season_id)
    storage = FakeStorage()
    storage.corrupt_writes = True
    await _mode(session_maker, "archive")
    archiver = _archiver(session_maker, storage)
    tick = await archiver.tick(now=_NOW)
    assert tick is not None and (tick.failed, tick.cleared) == (1, 0)
    row = await _row(session_maker, preparation_id)
    assert row.slice_bytes == raw and row.archive_key is None
    assert row.archive_attempts == 1
    assert row.archive_retry_at is not None and row.archive_retry_at > _NOW
    assert (await archiver.tick(now=_NOW)).selected == 0  # type: ignore[union-attr]

    storage.corrupt_writes = False
    later = _NOW + timedelta(hours=1)
    assert (await archiver.tick(now=later)).cleared == 1  # type: ignore[union-attr]
    assert (await _row(session_maker, preparation_id)).archive_attempts == 0


async def test_storage_outage_stops_the_batch_and_names_no_bucket(
    session_maker: Maker,
) -> None:
    season_id = await _season(session_maker)
    for seed in range(1, 4):
        await _slice(session_maker, season_id, seed)
    storage = FakeStorage()
    storage.down = True
    await _mode(session_maker, "archive")
    tick = await _archiver(session_maker, storage).tick(now=_NOW)
    assert tick is not None and (tick.selected, tick.failed) == (3, 1)
    async with session_maker() as session:
        state = await session.get(DuelingSliceArchiveState, 1)
    assert state is not None and state.last_error is not None
    assert "secret-bucket-name" not in state.last_error


async def test_live_and_disputable_work_is_left_alone(session_maker: Maker) -> None:
    kept = [
        await _slice(session_maker, await _season(session_maker, status="closed")),
        await _slice(
            session_maker, await _season(session_maker, revealed=timedelta(days=6))
        ),
    ]
    restored, _ = await _slice(session_maker, await _season(session_maker))
    # Last: only one season may be open at a time.
    kept.append(
        await _slice(session_maker, await _season(session_maker, status="open"))
    )
    async with session_maker() as session, session.begin():
        await session.execute(
            update(DuelingSlicePreparation)
            .where(DuelingSlicePreparation.id == restored)
            .values(archive_restored_at=_NOW - timedelta(days=1))
        )
        eligible = await session.scalars(
            select(DuelingSlicePreparation.id).where(*eligible_clauses(_NOW))
        )
        assert list(eligible) == []
    await _mode(session_maker, "archive")
    await _archiver(session_maker, FakeStorage()).tick(now=_NOW)
    for preparation_id, raw in kept:
        assert (await _row(session_maker, preparation_id)).slice_bytes == raw


@pytest.mark.parametrize(
    ("status", "issued", "eligible"),
    [
        ("issued", timedelta(days=40), False),
        ("expired", timedelta(days=5), False),
        ("expired", timedelta(days=40), True),
        ("scored", timedelta(days=5), True),
    ],
)
async def test_a_ticket_that_may_run_again_holds_its_slice(
    session_maker: Maker, status: str, issued: timedelta, eligible: bool
) -> None:
    season_id = await _season(session_maker)
    preparation_id, raw = await _slice(session_maker, season_id)
    agent_id = uuid4()
    async with session_maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=_DEFAULT_KEY,
                name="pins-a-slice",
                sha256="c" * 64,
                status=AgentStatus.EVALUATING,
                created_at=_NOW,
            )
        )
        await session.flush()
        session.add(
            ValidatorTicket(
                agent_id=agent_id,
                validator_hotkey=_DEFAULT_KEY,
                slot_id="slot-0",
                status=status,
                issued_at=_NOW - issued,
                deadline=_NOW - issued + timedelta(hours=1),
                bench_version=16,
                seed=1,
                dueling_season_id=season_id,
                slice_sha256=hashlib.sha256(raw).hexdigest(),
            )
        )
    async with session_maker() as session:
        ids = list(
            await session.scalars(
                select(DuelingSlicePreparation.id).where(*eligible_clauses(_NOW))
            )
        )
    assert ids == ([preparation_id] if eligible else [])


async def test_a_lease_never_serves_unverified_archive_bytes(
    session_maker: Maker,
) -> None:
    season_id = await _season(session_maker)
    _, raw = await _slice(session_maker, season_id)
    storage = FakeStorage()
    await _mode(session_maker, "archive")
    await _archiver(session_maker, storage).tick(now=_NOW)
    [key] = storage.objects

    storage.down = True
    with pytest.raises(DuelingSliceUnavailable) as down:
        await _lease(session_maker, season_id, raw, storage)
    assert down.value.retry_after == 60
    assert "secret-bucket-name" not in down.value.detail
    storage.down = False
    for damaged in (gzip.compress(raw + b" "), storage.objects[key][:-9], b"junk"):
        storage.objects[key] = damaged
        with pytest.raises(DuelingSliceUnavailable) as corrupt:
            await _lease(session_maker, season_id, raw, storage)
        assert corrupt.value.retry_after == 300


async def test_the_database_refuses_a_cleared_slice_without_an_archive(
    session_maker: Maker,
) -> None:
    preparation_id, _ = await _slice(session_maker, await _season(session_maker))
    with pytest.raises(IntegrityError):
        async with session_maker() as session, session.begin():
            await session.execute(
                update(DuelingSlicePreparation)
                .where(DuelingSlicePreparation.id == preparation_id)
                .values(slice_bytes=None, bytes_archived_at=_NOW)
            )


def _sample(age: timedelta, free: float, database: float) -> DatabaseDiskSample:
    return DatabaseDiskSample(
        source="host",
        observed_at=_NOW - age,
        database_bytes=int(database * 1e9),
        filesystem_total_bytes=int(100e9),
        filesystem_available_bytes=int(free * 1e9),
        wal_bytes=0,
        log_bytes=0,
    )


async def test_disk_status_estimates_days_and_survives_a_cleanup(
    session_maker: Maker,
) -> None:
    async with session_maker() as session:
        assert (await disk_status(session, now=_NOW)).level == "unknown"
        session.add(_sample(timedelta(days=4), free=24, database=30))
        session.add(_sample(timedelta(minutes=5), free=20, database=33))
        await session.flush()
        status = await disk_status(session, now=_NOW)
        assert status.level == "warning"
        assert status.days_until_full == pytest.approx(20, abs=0.2)
        # Logs were deleted: free space rose, but the database still grows.
        session.add(_sample(timedelta(minutes=1), free=60, database=34))
        await session.flush()
        status = await disk_status(session, now=_NOW)
        assert status.level == "ok"
        assert status.days_until_full == pytest.approx(60, abs=0.2)
        session.add(_sample(timedelta(0), free=8, database=34))
        await session.flush()
        assert (await disk_status(session, now=_NOW)).level == "critical"
        await session.rollback()


async def test_operator_reads_settings_verification_and_restore(
    app: FastAPI, client: httpx.AsyncClient, session_maker: Maker
) -> None:
    storage = FakeStorage()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)
    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_storage_client] = lambda: storage
    season_id = await _season(session_maker)
    preparation_id, raw = await _slice(session_maker, season_id)

    assert (await client.get(_URL)).status_code in (401, 403)
    before = (await client.get(_URL, headers=_HEADERS)).json()
    assert before["settings"]["mode"] == "off"
    assert before["eligible_rows"] == before["rows_in_database"] == 1
    assert before["disk"]["level"] == "unknown"

    body: dict[str, Any] = {
        "expected_revision": 0,
        "settings": {"mode": "archive"},
        "reason": "start the archive",
        "actor": "operator@example.com",
        "confirmation": "yes",
    }
    refused = await client.post(f"{_URL}/settings", headers=_HEADERS, json=body)
    assert refused.status_code == 409
    body["confirmation"] = _PHRASE
    applied = await client.post(f"{_URL}/settings", headers=_HEADERS, json=body)
    assert applied.status_code == 200, applied.text
    stale = await client.post(f"{_URL}/settings", headers=_HEADERS, json=body)
    assert stale.status_code == 409

    await _archiver(session_maker, storage).tick(now=_NOW)
    after = await client.get(
        _URL, headers=_HEADERS, params={"verify_preparation_id": str(preparation_id)}
    )
    status = after.json()
    assert status["archived_rows"] == 1 and status["rows_in_database"] == 0
    assert status["archived_raw_bytes"] == len(raw)
    assert status["last_tick"]["cleared"] == 1
    assert status["verification"]["verified"] is True
    assert "cases" not in after.text

    restore = {
        "reason": "reproduce a disputed score",
        "actor": "operator@example.com",
        "confirmation": f"RESTORE DUELING SLICE {preparation_id}",
    }
    done = await client.post(
        f"{_URL}/{preparation_id}/restore", headers=_HEADERS, json=restore
    )
    assert done.status_code == 200, done.text
    row = await _row(session_maker, preparation_id)
    assert row.slice_bytes == raw and row.bytes_archived_at is None
    again = await client.post(
        f"{_URL}/{preparation_id}/restore", headers=_HEADERS, json=restore
    )
    assert again.status_code == 409
    async with session_maker() as session:
        actions = list(await session.scalars(select(GeneratorOperatorAction.action)))
    assert "restore_dueling_slice_bytes" in actions
