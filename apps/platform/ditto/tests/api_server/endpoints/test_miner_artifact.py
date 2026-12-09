"""Owner downloads must never disclose another miner's private source."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.miner_session import hash_secret
from ditto.db.models import Agent, ArtifactFetchAudit, MinerSession
from ditto.db.queries.miner_sessions import create_session, issue_session_token
from ditto.tests.api_server.endpoints.test_miner_auth import _install

HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
OTHER = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
SHA = "ab" * 32


async def seed_access(
    app, maker, *, status=AgentStatus.REJECTED, scopes="download,read", version=3
):
    _install(app, maker)
    now = datetime.now(UTC)
    agent_id = uuid4()
    token = "ditto_ms_" + uuid4().hex
    async with maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=HOTKEY,
                name="alpha",
                version=version,
                sha256=SHA,
                status=status,
            )
        )
        row = await create_session(
            session,
            miner_hotkey=HOTKEY,
            scopes=scopes,
            label="mcp",
            now=now,
            expires_at=now + timedelta(hours=1),
        )
        await issue_session_token(
            session,
            session_id=row.session_id,
            token_hash=hash_secret(token),
            now=now,
        )
    storage = app.state.storage
    storage.presigned_get_url = AsyncMock(return_value="https://storage.example/source")
    return agent_id, {"authorization": f"Bearer {token}"}, storage, row.session_id


@pytest.mark.parametrize("denial", ["expired", "revoked", "scope"])
async def test_download_requires_a_valid_read_session(
    app, client, session_maker, denial
):
    agent_id, headers, storage, sid = await seed_access(
        app,
        session_maker,
        scopes="read" if denial == "scope" else "download,read",
    )
    if denial in ("expired", "revoked"):
        async with session_maker() as session, session.begin():
            row = await session.get(MinerSession, sid)
            if denial == "expired":
                row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            else:
                row.revoked_at = datetime.now(UTC)
    got = await client.get(
        f"/api/v1/me/agents/{agent_id}/artifact",
        headers={} if denial == "missing" else headers,
    )
    assert got.status_code == (403 if denial == "scope" else 401), got.text
    storage.presigned_get_url.assert_not_awaited()


async def call_mcp(client, headers, name, arguments=None):
    reply = await client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        },
    )
    assert reply.status_code == 200, reply.text
    result = reply.json()["result"]
    return result["isError"], json.loads(result["content"][0]["text"])


async def test_mcp_download_and_submission_versions(app, client, session_maker):
    agent_id, headers, storage, _ = await seed_access(app, session_maker, version=7)
    got = await client.get("/api/v1/me/submissions", headers=headers)
    assert got.json()[0]["version"] == 7
    error, submissions = await call_mcp(client, headers, "list_my_submissions")
    assert not error and submissions[0]["version"] == 7
    error, body = await call_mcp(
        client, headers, "get_my_submission_artifact", {"agent_id": str(agent_id)}
    )
    assert not error and body["version"] == 7 and body["sha256"] == SHA
    storage.presigned_get_url.assert_awaited_once()
    async with session_maker() as session:
        audit = (await session.scalars(select(ArtifactFetchAudit))).one()
        assert audit.endpoint == "miner_mcp.get_my_submission_artifact"
        assert audit.requester_id == HOTKEY and audit.requester_kind == "miner"
    # MCP shares the same private ownership gate, including nonexistent UUIDs.
    async with session_maker() as session, session.begin():
        agent = await session.get(Agent, agent_id)
        agent.miner_hotkey = OTHER
    for aid in (agent_id, uuid4()):
        error, body = await call_mcp(
            client, headers, "get_my_submission_artifact", {"agent_id": str(aid)}
        )
        assert error and body == {"error": "no such agent for this hotkey"}
    error, body = await call_mcp(
        client, headers, "get_my_submission_artifact", {"agent_id": "bad"}
    )
    assert error and body == {"error": "agent_id is not a UUID"}
    storage.presigned_get_url.assert_awaited_once()
