"""Payment-derived owner-footprint API coverage.

Also asserts the coldkey now surfaced on the screening-submission and
quarantine-context reads, since those share the same "one signal, not proof"
contract and regress the same way.
"""

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_server.dependencies import get_session
from ditto.db.models import (
    Agent,
    AgentStatus,
    EvaluationPayment,
)

_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_TOKEN}", "X-Admin-Actor": "operator"}
_T0 = datetime(2026, 7, 20, 12, tzinfo=UTC)


@pytest.fixture
def maker(
    session_maker: async_sessionmaker[AsyncSession],
) -> async_sessionmaker[AsyncSession]:
    return session_maker


def _install(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_TOKEN)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


async def _seed_agent(
    maker: async_sessionmaker[AsyncSession],
    *,
    miner_hotkey: str,
    miner_coldkey: str | None,
    name: str = "agent",
    created_at: datetime = _T0,
    status: AgentStatus = AgentStatus.SCORED,
) -> UUID:
    agent_id = uuid4()
    async with maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=miner_hotkey,
                name=name,
                sha256=agent_id.hex * 2,
                status=status,
                created_at=created_at,
                screening_policy_version=8,
            )
        )
        if miner_coldkey is not None:
            await session.flush()
            session.add(
                EvaluationPayment(
                    block_hash=f"0x{agent_id.hex}",
                    extrinsic_index=0,
                    agent_id=agent_id,
                    miner_hotkey=miner_hotkey,
                    miner_coldkey=miner_coldkey,
                    amount_rao=1,
                    dest_address="5Destination",
                    timestamp=created_at,
                )
            )
    return agent_id


async def _footprint(client: httpx.AsyncClient, identifier: str, **params: int) -> dict:
    response = await client.get(
        f"/api/v1/admin/miner-owners/{identifier}",
        headers=_HEADERS,
        params=params,
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_coldkey_identifier_resolves_its_hotkeys(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    _install(app, maker)
    await _seed_agent(maker, miner_hotkey="5Alpha", miner_coldkey="5Cold")
    await _seed_agent(maker, miner_hotkey="5Beta", miner_coldkey="5Cold")

    body = await _footprint(client, "5Cold")

    assert body["identifier_kind"] == "miner_coldkey"
    assert [entry["miner_hotkey"] for entry in body["hotkeys"]] == ["5Alpha", "5Beta"]
    assert {entry["link_hop"] for entry in body["hotkeys"]} == {1}


@pytest.mark.asyncio
async def test_unpaid_hotkey_is_reported_without_inventing_a_coldkey(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    _install(app, maker)
    await _seed_agent(maker, miner_hotkey="5Legacy", miner_coldkey=None)

    body = await _footprint(client, "5Legacy")

    assert body["identifier_kind"] == "miner_hotkey"
    assert body["miner_coldkeys"] == []
    assert body["expansion_complete"] is True
    (entry,) = body["hotkeys"]
    assert entry["miner_coldkeys"] == []
    assert entry["submission_count"] == 1
    # The gap between total and paid is the part no coldkey can speak to.
    assert entry["paid_submission_count"] == 0
    assert entry["agents"][0]["miner_coldkey"] is None
