"""The partial-fingerprint replay counts holds, saves nothing, and names nobody."""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import sys
import tarfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server import fingerprint
from ditto.api_server.storage import (
    create_storage_client,
    parse_storage_config_from_env,
)
from ditto.db import create_db_engine
from ditto.db.models import Agent
from ditto.db.queries.scores import upsert_score

SCRIPTS = Path(__file__).parents[3] / "scripts"
_NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def script() -> Iterator[ModuleType]:
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(
        "replay_partial_fingerprints", SCRIPTS / "replay_partial_fingerprints.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    sys.path.remove(str(SCRIPTS))


def _archive(tag: str, *, large: bool) -> bytes:
    source = "\n".join(
        f"fn {tag}_{i}(input_value: usize) -> usize {{ input_value * {i} + 17 }}"
        for i in range(60)
    ).encode()
    files = {"a.rs": source}
    if large:
        files["big.bin"] = b"\0" * (fingerprint._MAX_FILE_BYTES + 1)
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


async def _seed(
    session: AsyncSession,
    hotkey: str,
    tag: str,
    hours: int,
    *,
    agent_id: UUID | None = None,
    large: bool = True,
) -> UUID:
    agent_id = agent_id or uuid4()
    body = _archive(tag, large=large)
    async with session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=hotkey,
                name="agent",
                sha256=agent_id.hex * 2,
                size_bytes=hours * 1_000_000,
                status=AgentStatus.SCORED,
                content_fingerprint=None
                if large
                else fingerprint.compute_content_fingerprint(body),
                created_at=_NOW + timedelta(hours=hours),
            )
        )
    async with session.begin():
        for validator in range(3):
            await upsert_score(
                session,
                agent_id=agent_id,
                validator_hotkey=f"5Validator{validator}",
                bench_version=7,
                run_id=f"run{validator}",
                seed=1,
                composite=0.5,
                tool_mean=0.5,
                memory_mean=0.5,
                median_ms=1,
                n=114,
                generated_at=_NOW,
                details=None,
            )
    async with create_storage_client(parse_storage_config_from_env()) as storage:
        await storage.put_object(key=f"{agent_id}/agent.tar.gz", body=body)
    return agent_id


def _open(private: rsa.RSAPrivateKey, sealed: str) -> list[dict]:
    raw = base64.b64decode(sealed)
    size = private.key_size // 8
    secret = private.decrypt(
        raw[:size], padding.OAEP(padding.MGF1(hashes.SHA256()), hashes.SHA256(), None)
    )
    return json.loads(
        AESGCM(secret).decrypt(raw[size : size + 12], raw[size + 12 :], None)
    )


@pytest.mark.usefixtures("object_storage")
async def test_replay_counts_the_hold_and_seals_the_agent(
    script: ModuleType,
    session: AsyncSession,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def healthy() -> None:
        import asyncio

        await asyncio.Event().wait()

    monkeypatch.setattr(script, "watch_health", healthy)
    original = await _seed(session, "5Original", "alpha", 1)
    copy = await _seed(session, "5Copier", "alpha", 2)
    other = await _seed(session, "5Other", "beta", 3)
    private = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    public = base64.b64encode(
        private.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    ).decode()

    assert await script._run(workers=1, report_key=public) == 0

    output = capsys.readouterr().out
    assert "computed=3 partial=3 download_failed=0" in output
    assert "held=1 agents=1 review_none=1" in output
    for agent_id in (original, copy, other):
        assert str(agent_id) not in output and str(agent_id)[:8] not in output
    sealed = output.split("partial replay report ")[1].split()[0]
    report = _open(private, sealed)
    assert [row["agent"] for row in report] == [str(copy)]
    assert str(original) in report[0]["reason"]
    # Nothing was saved.
    stored = await session.scalars(select(Agent.content_fingerprint))
    assert set(stored.all()) == {None}


@pytest.mark.usefixtures("object_storage")
async def test_equal_upload_times_follow_the_gate_order(
    script: ModuleType, session: AsyncSession
) -> None:
    first, second = UUID(int=1), UUID(int=2)
    await _seed(session, "5Original", "alpha", 1, agent_id=first)
    await _seed(session, "5Copier", "alpha", 1, agent_id=second, large=False)
    stored = fingerprint.compute_content_fingerprint(_archive("alpha", large=True))
    assert stored is not None
    compared, held = await script.replay(session, {first: stored})
    assert compared == 2
    assert [row["agent"] for row in held] == [str(second)]


async def test_the_replay_database_session_cannot_write(session: AsyncSession) -> None:
    del session
    engine = create_db_engine().execution_options(postgresql_readonly=True)
    try:
        async with engine.connect() as connection:
            with pytest.raises(DBAPIError, match="read-only transaction"):
                await connection.execute(text("UPDATE agents SET name = 'x'"))
    finally:
        await engine.dispose()


async def test_an_unhealthy_api_stops_the_replay(
    script: ModuleType,
    session: AsyncSession,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del session

    async def unhealthy() -> None:
        return None

    async def slow(_session: object) -> tuple[int, list]:
        import asyncio

        await asyncio.sleep(60)
        return 0, []

    monkeypatch.setattr(script, "watch_health", unhealthy)
    monkeypatch.setattr(script, "list_stale", slow)
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key()
    encoded = base64.b64encode(
        key.public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    ).decode()
    assert await script._run(workers=1, report_key=encoded) == 1
    assert "the API is not healthy" in capsys.readouterr().out
