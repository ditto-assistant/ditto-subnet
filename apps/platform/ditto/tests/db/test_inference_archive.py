"""Unit tests for resumable inference_requests archival and bounded pruning."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.ticket_status import TicketStatus
from ditto.db.inference_archive import (
    ARCHIVE_COLUMNS,
    ArchiveCursor,
    ArchivedBatch,
    ArchiveError,
    ArchivePolicy,
    ArchiveState,
    fetch_verified_batch,
    prune_verified_keys,
    run_archive,
    run_prune,
    serialize_batch_rows,
    verify_gzip_archive,
)
from ditto.db.models import (
    Agent,
    BenchmarkRollout,
    InferenceGrant,
    InferenceRequest,
    ValidatorTicket,
)

if TYPE_CHECKING:
    from types import ModuleType

    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession


def _cli() -> ModuleType:
    path = Path(__file__).parents[3] / "scripts" / "archive_inference_requests.py"
    spec = importlib.util.spec_from_file_location("archive_cli", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _MemoryStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str] = {}

    async def put_object(self, *, key: str, body: bytes, content_type: str) -> str:
        self.objects[key] = body
        self.content_types[key] = content_type
        return f"memory://{key}"

    async def get_object(self, *, key: str) -> bytes:
        return self.objects[key]


def _make_row(*, started_at: datetime, status: str = "completed") -> dict[str, Any]:
    return {
        "grant_id": uuid4(),
        "nonce": uuid4(),
        "bench_version": 19,
        "generation": 1,
        "status": status,
        "request_kind": "chat",
        "model": "openai/gpt-oss-20b",
        "reserved_tokens": 1024,
        "max_chargeable_tokens": 1024,
        "prompt_tokens": 400,
        "completion_tokens": 120,
        "cost_microusd": 150,
        "ledger_cost_microusd": 150,
        "upstream_provider": "nebius",
        "upstream_attempts": 1,
        "openrouter_attempts": 1,
        "fallback_phase": 0,
        "terminal_error_code": None,
        "timed_out": False,
        "latency_ms": 420,
        "started_at": started_at,
        "completed_at": started_at + timedelta(milliseconds=420),
    }


def test_policy_rejects_short_retention_and_bad_prefix() -> None:
    with pytest.raises(ValueError, match="retention_days"):
        ArchivePolicy(retention_days=6)
    with pytest.raises(ValueError, match="batch_size"):
        ArchivePolicy(batch_size=0)
    with pytest.raises(ValueError, match="prune_lag_hours"):
        ArchivePolicy(prune_lag_hours=23)
    with pytest.raises(ValueError, match="prefix"):
        ArchivePolicy(prefix="a/../b")


def test_serialize_rejects_inflight_started_rows() -> None:
    now = datetime(2026, 10, 1, tzinfo=UTC)
    row = _make_row(started_at=now, status="started")
    with pytest.raises(ArchiveError, match="non-settled"):
        serialize_batch_rows([row])


def test_cursor_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "cursor.json"
    assert ArchiveCursor.load(path) is None
    cursor = ArchiveCursor(
        started_at=datetime(2026, 10, 1, 12, 30, tzinfo=UTC),
        grant_id=str(uuid4()),
        nonce=str(uuid4()),
    )
    cursor.save(path)
    loaded = ArchiveCursor.load(path)
    assert loaded == cursor


def test_a_torn_log_line_costs_only_itself(tmp_path: Path) -> None:
    state = ArchiveState(tmp_path)
    now = datetime(2026, 12, 26, tzinfo=UTC)
    first, second = (ArchivedBatch(key, now, 19) for key in ("a", "b"))
    state.record_archived(first)
    with state.log_path.open("a") as log:
        log.write('{"event": "archived", "manif')
    assert state.pending() == [first]
    state.record_archived(second)
    assert state.pending() == [first, second]
    state.record_pruned("a", rows=1)
    assert state.pending() == [second]


_NOW = datetime(2026, 12, 26, tzinfo=UTC)
_ACTIVE = 20
_POLICY = ArchivePolicy(batch_size=2, sleep_ms=0)


@pytest.fixture
async def _active_bench(session: AsyncSession) -> None:
    async with session.begin():
        session.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=_ACTIVE - 1,
                desired_version=_ACTIVE,
                status="activated",
                cohort_size=5,
                created_at=_NOW - timedelta(days=20),
                activated_at=_NOW - timedelta(days=19),
            )
        )


async def _seed_grant(
    session: AsyncSession,
    *,
    started_at: datetime,
    rows: int = 1,
    status: str = "completed",
    bench_version: int = _ACTIVE - 1,
    expires_at: datetime | None = None,
) -> UUID:
    agent_id, grant_id = uuid4(), uuid4()
    async with session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=f"miner-{agent_id}",
                name="miner",
                sha256=uuid4().hex * 2,
                status=AgentStatus.SCORED,
            )
        )
        await session.flush()
        session.add(
            ValidatorTicket(
                agent_id=agent_id,
                bench_version=bench_version,
                validator_hotkey="validator",
                slot_id="slot-0",
                status=TicketStatus.SCORED,
                issued_at=started_at,
                deadline=started_at + timedelta(hours=3),
            )
        )
        await session.flush()
        session.add(
            InferenceGrant(
                grant_id=grant_id,
                agent_id=agent_id,
                bench_version=bench_version,
                validator_hotkey="validator",
                slot_id="slot-0",
                ticket_deadline=started_at + timedelta(hours=3),
                status="revoked",
                generation=1,
                allowed_models=["m"],
                request_budget=10,
                token_budget=1000,
                embedding_model="e",
                embedding_profile="p",
                embedding_provider="p",
                embedding_dimensions=768,
                embedding_request_budget=10,
                embedding_token_budget=1000,
                request_count=0,
                prompt_tokens=0,
                completion_tokens=0,
                cost_microusd=0,
                active_requests=0,
                expires_at=expires_at or started_at + timedelta(hours=3),
                created_at=started_at,
                updated_at=started_at,
            )
        )
        await session.flush()
        session.add_all(
            InferenceRequest(
                grant_id=grant_id,
                nonce=uuid4(),
                generation=1,
                status=status,
                request_kind="chat",
                model="m",
                reserved_tokens=16,
                # Equal timestamps make the cursor's tie-break matter.
                started_at=started_at,
                completed_at=None if status == "started" else started_at,
            )
            for _ in range(rows)
        )
    return grant_id


async def _grants_left(session: AsyncSession) -> dict[UUID, int]:
    async with session.begin():
        rows = await session.execute(
            select(InferenceRequest.grant_id, func.count()).group_by(
                InferenceRequest.grant_id
            )
        )
        return dict(rows.tuples().all())


async def test_archive_takes_only_settled_rows_of_expired_grants(
    engine: AsyncEngine, session: AsyncSession, tmp_path: Path, _active_bench: None
) -> None:
    old = _NOW - timedelta(days=45)
    done = await _seed_grant(session, started_at=old, rows=5)
    await _seed_grant(session, started_at=old, status="started")
    await _seed_grant(session, started_at=_NOW - timedelta(days=5))
    # An old row on a grant that is still usable: its nonce must stay on record.
    await _seed_grant(session, started_at=old, expires_at=_NOW + timedelta(hours=1))
    before = await _grants_left(session)
    storage, state = _MemoryStorage(), ArchiveState(tmp_path / "state")

    dry = await run_archive(engine, storage=None, policy=_POLICY, state=state, now=_NOW)
    assert (dry.dry_run, dry.rows_scanned, dry.rows_archived) == (True, 5, 0)
    assert not storage.objects and not (tmp_path / "state").exists()

    report = await run_archive(
        engine, storage=storage, policy=_POLICY, state=state, now=_NOW, apply=True
    )
    assert (report.batches_processed, report.rows_archived) == (3, 5)
    keys: set[tuple[str, str]] = set()
    for manifest_key in report.manifest_keys:
        manifest, batch = await fetch_verified_batch(storage, manifest_key=manifest_key)
        assert manifest.max_bench_version == _ACTIVE - 1
        keys |= batch
    assert len(keys) == 5 and {grant for grant, _ in keys} == {str(done)}
    # Archiving never deletes, and a second run resumes after the last row.
    assert await _grants_left(session) == before
    again = await run_archive(
        engine, storage=storage, policy=_POLICY, state=state, now=_NOW, apply=True
    )
    assert again.rows_scanned == 0


async def test_prune_waits_for_the_lag_then_deletes_archived_rows(
    engine: AsyncEngine, session: AsyncSession, tmp_path: Path, _active_bench: None
) -> None:
    old = _NOW - timedelta(days=45)
    done = await _seed_grant(session, started_at=old, rows=3)
    storage, state = _MemoryStorage(), ArchiveState(tmp_path)
    await run_archive(
        engine, storage=storage, policy=_POLICY, state=state, now=_NOW, apply=True
    )
    # Same age and just as deletable, but nobody archived it.
    unarchived = await _seed_grant(session, started_at=old)

    early = await run_prune(
        engine,
        storage=storage,
        policy=_POLICY,
        state=state,
        now=_NOW + timedelta(hours=47),
        apply=True,
    )
    assert (early.batches_too_recent, early.rows_pruned) == (2, 0)

    later = _NOW + timedelta(hours=49)
    dry = await run_prune(
        engine, storage=storage, policy=_POLICY, state=state, now=later
    )
    assert (dry.rows_verified, dry.rows_pruned) == (3, 0)
    assert await _grants_left(session) == {done: 3, unarchived: 1}

    report = await run_prune(
        engine, storage=storage, policy=_POLICY, state=state, now=later, apply=True
    )
    assert (report.batches_pruned, report.rows_pruned) == (2, 3)
    assert await _grants_left(session) == {unarchived: 1}
    assert state.pending() == []


async def test_prune_keeps_active_bench_rows_for_outage_voids(
    engine: AsyncEngine, session: AsyncSession, tmp_path: Path, _active_bench: None
) -> None:
    active = await _seed_grant(
        session, started_at=_NOW - timedelta(days=45), rows=2, bench_version=_ACTIVE
    )
    storage, state = _MemoryStorage(), ArchiveState(tmp_path)
    await run_archive(
        engine, storage=storage, policy=_POLICY, state=state, now=_NOW, apply=True
    )
    report = await run_prune(
        engine,
        storage=storage,
        policy=_POLICY,
        state=state,
        now=_NOW + timedelta(days=3),
        apply=True,
    )
    assert (report.batches_held_for_active_bench, report.rows_pruned) == (1, 0)
    assert await _grants_left(session) == {active: 2}
    assert len(state.pending()) == 1

    # The delete itself refuses too, whatever the batch log says.
    (batch,) = state.pending()
    _, keys = await fetch_verified_batch(storage, manifest_key=batch.manifest_key)
    assert await prune_verified_keys(
        engine,
        cutoff=_NOW,
        active_bench_version=_ACTIVE,
        keys=sorted(keys),
        policy=_POLICY,
    ) == (0, 2)


async def test_a_grant_renewed_after_archiving_keeps_its_rows(
    engine: AsyncEngine, session: AsyncSession, tmp_path: Path, _active_bench: None
) -> None:
    old = _NOW - timedelta(days=45)
    renewed = await _seed_grant(session, started_at=old)
    expired = await _seed_grant(session, started_at=old)
    storage, state = _MemoryStorage(), ArchiveState(tmp_path)
    await run_archive(
        engine, storage=storage, policy=_POLICY, state=state, now=_NOW, apply=True
    )
    later = _NOW + timedelta(days=3)
    async with session.begin():
        await session.execute(
            update(InferenceGrant)
            .where(InferenceGrant.grant_id == renewed)
            .values(expires_at=later + timedelta(hours=1))
        )
    report = await run_prune(
        engine, storage=storage, policy=_POLICY, state=state, now=later, apply=True
    )
    assert (report.batches_partly_held, report.batches_pruned) == (1, 0)
    assert await _grants_left(session) == {renewed: 1}
    assert expired not in await _grants_left(session)
    assert len(state.pending()) == 1


async def test_a_damaged_archive_blocks_the_cursor_and_the_prune(
    engine: AsyncEngine, session: AsyncSession, tmp_path: Path, _active_bench: None
) -> None:
    grant = await _seed_grant(session, started_at=_NOW - timedelta(days=45))

    class _CorruptingStorage(_MemoryStorage):
        async def get_object(self, *, key: str) -> bytes:
            data = self.objects[key]
            if key.endswith(".json"):
                return data
            return data[:-1] + bytes([data[-1] ^ 0xFF])

    broken, state = _CorruptingStorage(), ArchiveState(tmp_path)
    with pytest.raises(ArchiveError, match="SHA-256 mismatch"):
        await run_archive(
            engine, storage=broken, policy=_POLICY, state=state, now=_NOW, apply=True
        )
    assert state.load_cursor() is None and state.pending() == []

    good = _MemoryStorage()
    await run_archive(
        engine, storage=good, policy=_POLICY, state=state, now=_NOW, apply=True
    )
    broken.objects = good.objects
    with pytest.raises(ArchiveError, match="SHA-256 mismatch"):
        await run_prune(
            engine,
            storage=broken,
            policy=_POLICY,
            state=state,
            now=_NOW + timedelta(days=3),
            apply=True,
        )
    assert await _grants_left(session) == {grant: 1}


@pytest.mark.parametrize(
    "argv",
    [
        ["--verify-manifest", "k", "--prune"],
        ["--verify-manifest", "k", "--apply"],
        ["--verify-manifest", "", "--prune", "--state-dir", "s"],
        ["--apply"],
        ["--prune"],
    ],
)
def test_cli_rejects_unsafe_flag_combinations(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as error:
        _cli()._parse_args(argv)
    assert error.value.code == 2


def test_cli_defaults_to_a_dry_run() -> None:
    args = _cli()._parse_args([])
    assert not args.apply and not args.prune


def test_verify_gzip_rejects_mismatched_key_set() -> None:
    now = datetime(2026, 10, 1, tzinfo=UTC)
    rows = [_make_row(started_at=now)]
    _, gzip_bytes, jsonl_sha, gzip_sha = serialize_batch_rows(rows)
    from ditto.db.inference_archive import ArchiveBatchManifest

    manifest = ArchiveBatchManifest(
        format_version=1,
        batch_id="test",
        archived_at=now.isoformat(),
        max_bench_version=19,
        cutoff=now.isoformat(),
        min_started_at=now.isoformat(),
        max_started_at=now.isoformat(),
        row_count=1,
        gzip_bytes=len(gzip_bytes),
        gzip_sha256=gzip_sha,
        jsonl_sha256=jsonl_sha,
        object_key="k",
        cursor_end={},
    )
    assert len(ARCHIVE_COLUMNS) == 21
    with pytest.raises(ArchiveError, match="primary-key set differs"):
        verify_gzip_archive(
            gzip_bytes=gzip_bytes,
            manifest=manifest,
            expected_keys={(str(uuid4()), str(uuid4()))},
        )

    # Truncated gzip whose manifest size and digest match still raises ArchiveError.
    import hashlib

    truncated = gzip_bytes[:12]
    bad_manifest = ArchiveBatchManifest(
        format_version=1,
        batch_id="truncated",
        archived_at=now.isoformat(),
        max_bench_version=19,
        cutoff=now.isoformat(),
        min_started_at=now.isoformat(),
        max_started_at=now.isoformat(),
        row_count=1,
        gzip_bytes=len(truncated),
        gzip_sha256=hashlib.sha256(truncated).hexdigest(),
        jsonl_sha256=jsonl_sha,
        object_key="k",
        cursor_end={},
    )
    with pytest.raises(ArchiveError, match="gzip decompression failed"):
        verify_gzip_archive(gzip_bytes=truncated, manifest=bad_manifest)
