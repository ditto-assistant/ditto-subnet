"""The built-in frontier oracle's reserved ``agents`` row.

Tickets, grants and heartbeats need the row; nothing else may treat it as a
miner's submission, and nobody may take its place.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import SCOREABLE_AGENT_STATUSES, AgentStatus
from ditto.api_models.generator_round_validator import BUILTIN_ORACLE_VERSION
from ditto.api_server.endpoints.validator import _runs_on_validators
from ditto.api_server.generator_competition import select_panel
from ditto.db.builtin_oracle import (
    BUILTIN_ORACLE_AGENT_ID,
    BUILTIN_ORACLE_SHA256,
    ensure_builtin_oracle,
    oracle_name,
)
from ditto.db.models import BUILTIN_ORACLE_HOTKEY, Agent
from ditto.db.queries.agents import (
    get_latest_agent_by_hotkey,
    get_public_activity_by_id,
    list_public_activity,
)
from ditto.db.queries.scores import get_public_health
from ditto.db.queries.tickets import (
    issue_confirmation_ticket,
    issue_generator_round_ticket,
)
from ditto.db.queries.unreleased_copy import agents_missing_items, index_coverage
from ditto.tests.api_server.endpoints.test_generator_competition import _ADMIN
from ditto.tests.api_server.endpoints.test_generator_rounds import (
    _install,
    _seed_agent,
)

_LEASE: dict[str, Any] = {
    "ttl": timedelta(minutes=5),
    "seed": 1,
    "dataset_sha256": "ab" * 32,
    "bench_version": 18,
}


@pytest.fixture
async def oracle(session_maker: async_sessionmaker[AsyncSession]) -> Agent:
    async with session_maker() as session, session.begin():
        await ensure_builtin_oracle(session)
        await ensure_builtin_oracle(session)  # every lease calls it
    async with session_maker() as session:
        agent = await session.get(Agent, BUILTIN_ORACLE_AGENT_ID)
        assert agent is not None
        return agent


async def test_the_row_can_never_become_a_submission(
    oracle: Agent, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    assert oracle.status == AgentStatus.REJECTED
    assert oracle.status not in SCOREABLE_AGENT_STATUSES
    for change in (
        {"status": AgentStatus.SCORED},
        {"status": AgentStatus.EVALUATING},
        {"name": "mine"},
    ):
        with pytest.raises(IntegrityError, match="agents_builtin_oracle_check"):
            async with session_maker() as session, session.begin():
                await session.execute(
                    update(Agent)
                    .where(Agent.agent_id == BUILTIN_ORACLE_AGENT_ID)
                    .values(**change)
                )
    # No upload can be filed under its hotkey, whatever the path in.
    with pytest.raises(IntegrityError, match="agents_builtin_oracle_check"):
        async with session_maker() as session, session.begin():
            session.add(
                Agent(
                    agent_id=uuid4(),
                    miner_hotkey=BUILTIN_ORACLE_HOTKEY,
                    name="generator-frontier-oracle",
                    sha256="ab" * 32,
                    status=AgentStatus.UPLOADED,
                )
            )


async def test_only_the_round_lane_leases_it(
    oracle: Agent, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    now = datetime.now(UTC)
    async with session_maker() as session, session.begin():
        assert (
            await issue_confirmation_ticket(
                session,
                agent_id=BUILTIN_ORACLE_AGENT_ID,
                validator_hotkey="5V",
                now=now,
                slot_id="slot-0",
                **_LEASE,
            )
            is None
        )
        ticket = await issue_generator_round_ticket(
            session,
            agent_id=BUILTIN_ORACLE_AGENT_ID,
            validator_hotkey="5V",
            now=now,
            slot_id="slot-0",
            **_LEASE,
        )
        assert ticket is not None and ticket.attempt_count == 0
        # Its lease is real work: a validator's heartbeat may report on it.
        assert _runs_on_validators(oracle)


@pytest.mark.usefixtures("oracle")
async def test_it_is_on_no_surface_that_lists_submissions(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    miner = await _seed_agent(session_maker, 0)
    async with session_maker() as session:
        assert await session.scalar(select(func.count()).select_from(Agent)) == 2
        rows, total = await list_public_activity(session, bench_version=18)
        assert [row.agent.agent_id for row in rows] == [miner] and total == 1
        assert (
            await get_public_activity_by_id(
                session, agent_id=BUILTIN_ORACLE_AGENT_ID, bench_version=18
            )
            is None
        )
        assert (await get_public_health(session, now=datetime.now(UTC))).miners == 1
        assert (
            await get_latest_agent_by_hotkey(
                session, miner_hotkey=BUILTIN_ORACLE_HOTKEY
            )
            is None
        )
        # Copy checks never index it, so it neither blocks nor matches anyone.
        missing = await agents_missing_items(session, limit=10)
        assert [agent.agent_id for agent in missing] == [miner]
        assert (await index_coverage(session, signal_version="x"))["agents"] == 1
        # Panels, the leaderboard and emissions all start from the ledger.
        panel = await select_panel(session, size=None)
        assert str(BUILTIN_ORACLE_AGENT_ID) not in {s["agent_id"] for s in panel}
    for path in ("summary", "pipeline", "scores", "artifact"):
        resp = await client.get(
            f"/api/v1/public/agent/{BUILTIN_ORACLE_AGENT_ID}/{path}"
        )
        assert resp.status_code == 404, path
    listed = (await client.get("/api/v1/public/activity")).json()
    assert str(BUILTIN_ORACLE_AGENT_ID) not in str(listed)
    found = await client.get("/api/v1/admin/screening-submissions", headers=_ADMIN)
    assert found.status_code == 200, found.text
    assert str(BUILTIN_ORACLE_AGENT_ID) not in found.text


def test_an_oracle_is_named_by_what_it_is() -> None:
    assert oracle_name(BUILTIN_ORACLE_AGENT_ID) == f"builtin-v{BUILTIN_ORACLE_VERSION}"
    uploaded = uuid4()
    assert oracle_name(str(uploaded)) == f"uploaded agent {uploaded}"
    assert len(BUILTIN_ORACLE_SHA256) == 64
