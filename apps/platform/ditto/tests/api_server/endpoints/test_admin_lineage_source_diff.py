"""Database-free coverage for the any-pair lineage source diff (#2673).

The HTTP round trips, audit rows, and copy-review parity live with the other
source-diff tests in ``test_admin_copy_review.py`` (they need Postgres). These
pin the route contract and the pair loader without a database.
"""

import gzip
import hashlib
import io
import tarfile
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException

from ditto.api_server import create_api_server
from ditto.api_server.dependencies import get_session, get_storage_client
from ditto.api_server.endpoints import admin_copy_review
from ditto.api_server.storage import ObjectDownloadFailedError
from ditto.db.models import Agent, AgentStatus, ArtifactFetchAudit
from ditto.tests.api_server.conftest import make_api_server_config

_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_TOKEN}", "X-Admin-Actor": "operator"}
_LINEAGE = "/api/v1/admin/agents/{agent_id}/lineage-source-diff"
_COPY_REVIEW = "/api/v1/admin/copy-reviews/{agent_id}/source-diff"


def _tarball(files: dict[str, str]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as archive:
        for path, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name=path)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return gzip.compress(raw.getvalue())


def _agent(agent_id: UUID, tar: bytes) -> Agent:
    return Agent(
        agent_id=agent_id,
        miner_hotkey="5Lineage",
        name=f"agent-{agent_id.hex[:6]}",
        sha256=hashlib.sha256(tar).hexdigest(),
        status=AgentStatus.SCORED,
    )


def _fakes(
    agents: dict[UUID, Agent], objects: dict[str, bytes]
) -> tuple[MagicMock, MagicMock]:
    session = MagicMock()

    async def _get(model: type, key: UUID) -> Agent | None:
        assert model is Agent
        return agents.get(key)

    session.get = AsyncMock(side_effect=_get)
    storage = MagicMock()

    async def _get_object(*, key: str, max_bytes: int) -> bytes:
        del max_bytes
        if key not in objects:
            raise ObjectDownloadFailedError(key)
        return objects[key]

    storage.get_object = AsyncMock(side_effect=_get_object)
    return session, storage


def _pair_fixture(
    candidate_files: dict[str, str], reference_files: dict[str, str]
) -> tuple[UUID, UUID, MagicMock, MagicMock]:
    candidate_id, reference_id = uuid4(), uuid4()
    candidate_tar, reference_tar = _tarball(candidate_files), _tarball(reference_files)
    session, storage = _fakes(
        {
            candidate_id: _agent(candidate_id, candidate_tar),
            reference_id: _agent(reference_id, reference_tar),
        },
        {
            f"{candidate_id}/agent.tar.gz": candidate_tar,
            f"{reference_id}/agent.tar.gz": reference_tar,
        },
    )
    return candidate_id, reference_id, session, storage


def _operation(schema: dict[str, Any], template: str, suffix: str = "") -> Any:
    return schema["paths"][template + suffix]["get"]


async def test_missing_or_tampered_artifact_is_502() -> None:
    candidate_id, reference_id, session, storage = _pair_fixture(
        {"a.rs": "x\n"}, {"a.rs": "y\n"}
    )
    real_get = storage.get_object.side_effect

    async def _drop_reference(*, key: str, max_bytes: int) -> bytes:
        if key.startswith(str(reference_id)):
            raise ObjectDownloadFailedError(key)
        return await real_get(key=key, max_bytes=max_bytes)

    storage.get_object = AsyncMock(side_effect=_drop_reference)
    with pytest.raises(HTTPException) as caught:
        await admin_copy_review._lineage_diff_pair(
            candidate_id, reference_id, session, storage
        )
    assert caught.value.status_code == 502

    async def _tamper(*, key: str, max_bytes: int) -> bytes:
        del key, max_bytes
        return _tarball({"a.rs": "tampered\n"})

    storage.get_object = AsyncMock(side_effect=_tamper)
    with pytest.raises(HTTPException) as caught:
        await admin_copy_review._lineage_diff_pair(
            candidate_id, reference_id, session, storage
        )
    assert caught.value.status_code == 502


async def test_http_round_trip_serves_and_audits_without_a_review_row() -> None:
    """Drive the real routes over ASGI with a fake session and storage.

    Pins routing, auth, query binding, and the two audit rows end to end where
    no Postgres is available; the DB-backed twins in test_admin_copy_review.py
    cover the same flow against real tables.
    """
    candidate_id, reference_id, session, storage = _pair_fixture(
        {"src/util.rs": "fn util() -> i32 { 1 }\n"},
        {"src/util.rs": "fn util() -> i32 { 2 }\n"},
    )
    added: list[ArtifactFetchAudit] = []
    session.add = MagicMock(side_effect=added.append)
    session.commit = AsyncMock()
    app = create_api_server(make_api_server_config(admin_api_token=_TOKEN))

    async def _session() -> Any:
        yield session

    async def _storage() -> MagicMock:
        return storage

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_storage_client] = _storage
    base = _LINEAGE.format(agent_id=candidate_id)
    params = {"reference_agent_id": str(reference_id)}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        manifest = await client.get(base, params=params, headers=_HEADERS)
        detail = await client.get(
            f"{base}/file", params={**params, "path": "src/util.rs"}, headers=_HEADERS
        )
        same = await client.get(
            base, params={"reference_agent_id": str(candidate_id)}, headers=_HEADERS
        )
        unauthenticated = await client.get(
            base, params=params, headers={"X-Admin-Actor": "operator"}
        )

    assert manifest.status_code == 200, manifest.text
    assert manifest.json()["files"][0]["status"] == "modified"
    assert detail.status_code == 200, detail.text
    assert detail.json()["reference_agent_id"] == str(reference_id)
    assert same.status_code == 400
    assert unauthenticated.status_code == 401
    assert [(row.endpoint, row.agent_id) for row in added] == [
        ("admin.get_lineage_source_diff", candidate_id),
        ("admin.get_lineage_source_diff", reference_id),
        ("admin.get_lineage_source_diff_file", candidate_id),
        ("admin.get_lineage_source_diff_file", reference_id),
    ]
