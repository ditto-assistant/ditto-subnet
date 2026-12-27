"""The fingerprint backfill against a real database, object store and process."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import signal
import subprocess
import sys
import tarfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer_group

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server import fingerprint
from ditto.api_server.storage import (
    create_storage_client,
    parse_storage_config_from_env,
)
from ditto.db.models import Agent, AgentKingship

SCRIPT = Path(__file__).parents[3] / "scripts" / "backfill_reference_fingerprints.py"
_NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("backfill_fingerprints", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _artifact(tag: str) -> bytes:
    source = "\n".join(
        f"fn {tag}_{i}(input: &str) -> String {{ // note\n    let value_{tag}_{i} = "
        f'input.replace("the quick brown fox jumps over {tag} lazy dogs {i}", "");\n'
        f"    value_{tag}_{i}.to_uppercase()\n}}"
        for i in range(30)
    ).encode()
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        # The same file twice, so a cache hit happens inside one artifact too.
        for name, data in {"a.rs": source, "b.rs": source, "c.bin": b"\xff\0"}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def _stored(corpus: str) -> dict:
    return {
        "v": 2,
        "corpus": corpus,
        "k": 256,
        "card": 0,
        "m": [],
        "lines": {"v": "l1", "corpus": corpus, "k": 256, "card": 0, "m": []},
    }


async def _seed(
    session: AsyncSession,
    *,
    status: AgentStatus = AgentStatus.SCORED,
    stored: dict | None,
    age_hours: int = 1,
    king: bool = False,
) -> UUID:
    agent_id = uuid4()
    async with session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=f"5Hotkey{agent_id.hex[:8]}",
                name="agent",
                sha256="ab" * 32,
                status=status,
                content_fingerprint=stored,
                created_at=_NOW - timedelta(hours=age_hours),
            )
        )
        if king:
            await session.flush()
            session.add(AgentKingship(agent_id=agent_id, first_crowned_at=_NOW))
    return agent_id


async def _put(agent_id: UUID, body: bytes) -> None:
    async with create_storage_client(parse_storage_config_from_env()) as storage:
        await storage.put_object(key=f"{agent_id}/agent.tar.gz", body=body)


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_cached_channels_match_the_serving_functions(script: ModuleType) -> None:
    artifacts = [_artifact("alpha"), _artifact("beta"), _artifact("alpha")]
    expected = [
        (
            fingerprint.compute_content_fingerprint(a),
            fingerprint.compute_normalized_source_hash(a),
            fingerprint.compute_prompt_fingerprint(a),
        )
        for a in artifacts
    ]
    assert all(content and content["m"] for content, _, _ in expected)
    names = script._CACHED_FILE_FUNCTIONS
    originals = {name: getattr(fingerprint, name) for name in names}
    try:
        for name in names:
            setattr(fingerprint, name, script._cached_by_content(originals[name]))
        assert [script._compute(a) for a in artifacts] == expected
    finally:
        for name, original in originals.items():
            setattr(fingerprint, name, original)


def test_cache_is_bounded_and_skips_large_files(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script, "_CACHE_BUDGET_BYTES", 40)
    calls: list[bytes] = []

    def compute(raw: bytes) -> int:
        calls.append(raw)
        return len(raw)

    cached = script._cached_by_content(compute)
    large = b"x" * 11
    assert [cached(large), cached(large)] == [11, 11]
    small = [bytes([i]) * 10 for i in range(5)]
    for raw in small:
        cached(raw)
    cached(small[4])
    cached(small[0])
    assert calls == [large, large, *small, small[0]]


async def test_stale_rows_come_in_the_order_the_gates_need(
    script: ModuleType, session: AsyncSession
) -> None:
    current = fingerprint.reference_corpus_provenance()["corpus_id"]
    old = _stored("old")
    await _seed(session, stored=_stored(current))
    missing = await _seed(session, stored=None)
    rejected = await _seed(session, stored=old, status=AgentStatus.REJECTED)
    older = await _seed(session, stored=old, age_hours=9)
    banned = await _seed(session, stored=old, status=AgentStatus.BANNED, age_hours=5)
    king = await _seed(session, stored=old, king=True, age_hours=99)
    in_flight = await _seed(session, stored=old, status=AgentStatus.EVALUATING)
    bare_king = await _seed(session, stored=None, king=True, age_hours=100)
    no_lines = await _seed(
        session, stored={**_stored(current), "lines": None}, age_hours=3
    )

    total, stale = await script.list_stale(session)

    assert total == 9
    assert [(row.agent_id, row.tier) for row in stale[:6]] == [
        (in_flight, 0),
        (king, 0),
        (bare_king, 0),
        (no_lines, 1),
        (banned, 1),
        (older, 1),
    ]
    assert {(row.agent_id, row.tier) for row in stale[6:]} == {
        (rejected, 2),
        (missing, 2),
    }


@pytest.mark.usefixtures("object_storage")
async def test_dry_run_counts_then_apply_updates_only_fingerprints(
    session: AsyncSession,
) -> None:
    body = _artifact("gamma")
    good = await _seed(session, stored=_stored("old"))
    unreadable = await _seed(session, stored=None)
    await _put(good, body)
    await _put(unreadable, b"not a tarball")

    dry = _run()
    assert dry.returncode == 0, dry.stderr
    assert "agents=2 current=0 stale=2 active=0 history=1 unread=1" in dry.stdout
    untouched = await session.scalar(
        select(Agent.content_fingerprint).where(Agent.agent_id == good)
    )
    assert untouched is not None and untouched["corpus"] == "old"
    await session.rollback()

    applied = _run("--apply")
    assert applied.returncode == 0, applied.stderr
    assert "updated=1 unfingerprintable=1 download_failed=0" in applied.stdout
    agent = await session.scalar(
        select(Agent).where(Agent.agent_id == good).options(undefer_group("anticopy"))
    )
    assert agent is not None
    assert agent.content_fingerprint == fingerprint.compute_content_fingerprint(body)
    assert agent.normalized_source_hash == fingerprint.compute_normalized_source_hash(
        body
    )
    assert agent.prompt_fingerprint == fingerprint.compute_prompt_fingerprint(body)
    assert (agent.status, agent.sha256) == (AgentStatus.SCORED, "ab" * 32)

    # Resumable: a second pass only retries the row that has no fingerprint.
    again = _run("--apply")
    assert "current=1 stale=1" in again.stdout


@pytest.mark.usefixtures("object_storage")
async def test_partial_fingerprints_are_saved_only_on_request(
    session: AsyncSession,
) -> None:
    agent_id = await _seed(session, stored=None)
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in {
            "a.rs": b"\n".join(
                b"fn value_%d() -> usize { 12345678 }" % i for i in range(40)
            ),
            "big.bin": b"\0" * (fingerprint._MAX_FILE_BYTES + 1),
        }.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    await _put(agent_id, out.getvalue())

    async def stored() -> dict | None:
        value = await session.scalar(
            select(Agent.content_fingerprint).where(Agent.agent_id == agent_id)
        )
        await session.rollback()
        return value

    assert "updated=0 unfingerprintable=1" in _run("--apply").stdout
    assert await stored() is None
    assert "updated=1 unfingerprintable=0" in _run("--apply", "--partial").stdout
    assert fingerprint.partial_sketch(await stored()) is not None
    # It is current now, so the next pass leaves it alone.
    assert "current=1 stale=0" in _run("--apply").stdout


@pytest.mark.usefixtures("object_storage")
@pytest.mark.parametrize(("missing", "code"), [(1, 0), (6, 1)])
async def test_failed_downloads_are_reported_and_many_fail_the_run(
    session: AsyncSession, missing: int, code: int
) -> None:
    for _ in range(missing):
        await _seed(session, stored=_stored("old"))
    result = _run("--apply")
    assert result.returncode == code
    assert f"download_failed={missing}" in result.stdout
    assert f"::warning::fingerprint backfill could not download {missing} " in (
        result.stdout
    )


async def test_a_dropped_download_does_not_end_the_pass(script: ModuleType) -> None:
    class DroppingStorage:
        async def get_object(self, *, key: str, max_bytes: int) -> bytes:
            raise ConnectionResetError(f"{key} {max_bytes}")

    rows = [script.StaleRow(agent_id=uuid4(), tier=tier) for tier in (0, 1)]
    progress = script.Progress(total=2)
    await script._recompute(
        iter(rows),
        session_maker=None,
        storage=DroppingStorage(),
        pool=None,
        progress=progress,
    )
    assert progress.download_failed == 2
    assert progress.done_by_tier == {0: 1, 1: 1}


@pytest.mark.usefixtures("object_storage")
@pytest.mark.parametrize("how", ["sigterm", "listener_gone"])
async def test_a_cancelled_run_stops_on_the_host(
    session: AsyncSession, how: str, tmp_path: Path
) -> None:
    """Neither a signal nor a dropped SSH session may leave a process behind."""
    agent_id = await _seed(session, stored=_stored("old"))
    await _put(agent_id, _artifact("delta"))
    # Enough repeated work to outlive the check, with a fast heartbeat.
    driver = tmp_path / "driver.py"
    driver.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(SCRIPT.parent)!r})\n"
        "import backfill_reference_fingerprints as b\n"
        "if __name__ == '__main__':\n"
        "    b._HEARTBEAT_SECONDS = 0.2\n"
        "    real = b.list_stale\n"
        "    async def many(session):\n"
        "        total, rows = await real(session)\n"
        "        return total, rows * 100000\n"
        "    b.list_stale = many\n"
        "    sys.argv = ['x', '--apply', '--workers', '1']\n"
        "    sys.exit(b.main())\n"
    )
    process = subprocess.Popen(
        [sys.executable, str(driver)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env=dict(os.environ),
        start_new_session=True,
    )
    assert process.stdout is not None
    try:
        for line in process.stdout:
            if " progress " in line and "updated=0" not in line:
                break
        if how == "sigterm":
            process.send_signal(signal.SIGTERM)
        else:
            process.stdout.close()
        assert process.wait(timeout=30) != 0
        # The session's process group is empty: the workers are gone too.
        for _ in range(50):
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            pytest.fail("a worker process outlived the run")
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
