"""Honest fail-once admission state on the public pipeline (issue #1215).

``admission_retry`` distinguishes parked provider failures, stuck Ditto
infrastructure, and guarded retries. Only a fleet-owned failure in
``INFRA_AUTO_RETRY_REASON_CODES`` promises (and schedules) an automatic retry.
``lane`` names the admission lane only where Platform holds evidence for it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_server.dependencies import get_session
from ditto.db.models import (
    Agent,
    ScreeningAttempt,
    SubmissionImageBuild,
)
from ditto.db.queries.screening import (
    expire_screening_attempts,
)
from ditto.db.queries.screening_infra_retry import (
    INFRA_AUTO_RETRY_MAX_STREAK,
)

_BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _hotkey(name: str) -> str:
    digest = sha256(name.encode()).digest()
    body = "".join(_BASE58[byte % len(_BASE58)] for byte in digest)
    return ("5" + (body * 2))[:48]


@pytest.fixture
def maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


def _install(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


async def _seed_agent(
    maker: async_sessionmaker[AsyncSession],
    *,
    name: str,
    status: AgentStatus,
) -> UUID:
    agent_id = uuid4()
    async with maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=_hotkey(name),
                name=name,
                sha256=sha256(name.encode()).hexdigest(),
                status=status,
            )
        )
    return agent_id


async def _seed_failed_attempt(
    maker: async_sessionmaker[AsyncSession],
    *,
    agent_id: UUID,
    finished_at: datetime,
    deadline: datetime,
    reason_code: str,
) -> UUID:
    attempt_id = uuid4()
    async with maker() as session, session.begin():
        session.add(
            ScreeningAttempt(
                attempt_id=attempt_id,
                agent_id=agent_id,
                screener_hotkey=_hotkey("screener"),
                policy_version=SCREENING_POLICY_VERSION,
                status="failed",
                started_at=finished_at - timedelta(minutes=15),
                deadline=deadline,
                finished_at=finished_at,
                reason_code=reason_code,
                public_reason="Screening was interrupted; retry scheduled",
            )
        )
    return attempt_id


async def test_capped_infrastructure_failure_reports_stuck(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id = await _seed_agent(
        maker, name="infra-capped", status=AgentStatus.SCREENING_FAILED
    )
    now = datetime.now(UTC)
    for index in range(INFRA_AUTO_RETRY_MAX_STREAK):
        await _seed_failed_attempt(
            maker,
            agent_id=agent_id,
            finished_at=now - timedelta(hours=5) + timedelta(minutes=30 * index),
            deadline=now + timedelta(minutes=60),
            reason_code="docker-build-infrastructure",
        )
    _install(app, maker)

    response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert response.status_code == 200, response.text
    retry = response.json()["admission_retry"]
    assert retry["state"] == "stuck"
    assert retry["next_retry_at"] is None
    assert retry["last_failure_infrastructure"] is True


async def _seed_infra_failure(
    maker: async_sessionmaker[AsyncSession], agent_id: UUID
) -> None:
    now = datetime.now(UTC)
    await _seed_failed_attempt(
        maker,
        agent_id=agent_id,
        finished_at=now - timedelta(minutes=1),
        deadline=now + timedelta(minutes=60),
        reason_code="docker-build-infrastructure",
    )


async def _seed_running_attempt(
    maker: async_sessionmaker[AsyncSession],
    *,
    agent_id: UUID,
    build: tuple[str, str] | None,
    build_only: bool = False,
) -> None:
    """A running attempt, with its (status, runtime_status) image build if any."""
    attempt_id = uuid4()
    now = datetime.now(UTC)
    async with maker() as session, session.begin():
        session.add(
            ScreeningAttempt(
                attempt_id=attempt_id,
                agent_id=agent_id,
                screener_hotkey=_hotkey("screener"),
                policy_version=SCREENING_POLICY_VERSION,
                status="running",
                started_at=now - timedelta(minutes=5),
                deadline=now + timedelta(minutes=40),
                build_only=build_only,
            )
        )
        await session.flush()
        if build is not None:
            build_id = uuid4()
            session.add(
                SubmissionImageBuild(
                    build_id=build_id,
                    agent_id=agent_id,
                    attempt_id=attempt_id,
                    environment="prod",
                    artifact_sha256=sha256(str(agent_id).encode()).hexdigest(),
                    image_ref=f"ditto-screen/{agent_id}-{attempt_id}:latest",
                    output_key=f"remote-builds/{build_id}/image.tar",
                    status=build[0],
                    runtime_status=build[1],
                )
            )


@pytest.mark.parametrize(
    ("build", "build_only", "lane"),
    [
        (("queued", "pending"), False, "build"),
        (("succeeded", "pending"), False, "runtime_smoke"),
        (("succeeded", "succeeded"), False, "source_review"),
        # A build-only rebuild never enters source review.
        (("succeeded", "succeeded"), True, None),
        # The worker builds or smokes locally: no row evidences its lane.
        (("fallback_required", "skipped"), False, None),
        (("succeeded", "skipped"), False, None),
        (None, False, None),
    ],
)
async def test_running_attempt_reports_only_an_evidenced_lane(
    app: FastAPI,
    client: httpx.AsyncClient,
    maker: async_sessionmaker[AsyncSession],
    build: tuple[str, str] | None,
    build_only: bool,
    lane: str | None,
) -> None:
    agent_id = await _seed_agent(
        maker, name=f"lane-{build}-{build_only}", status=AgentStatus.SCREENING
    )
    await _seed_running_attempt(
        maker, agent_id=agent_id, build=build, build_only=build_only
    )
    _install(app, maker)

    response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert response.status_code == 200, response.text
    retry = response.json()["admission_retry"]
    assert retry["state"] == "running"
    assert retry["lane"] == lane


async def test_expired_lease_reports_the_lane_its_build_reached(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id = await _seed_agent(
        maker, name="lane-lease-expired", status=AgentStatus.SCREENING
    )
    await _seed_running_attempt(
        maker, agent_id=agent_id, build=("succeeded", "pending")
    )
    async with maker() as session, session.begin():
        assert (
            await expire_screening_attempts(
                session, now=datetime.now(UTC) + timedelta(hours=1)
            )
            == 1
        )
    _install(app, maker)

    response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert response.status_code == 200, response.text
    retry = response.json()["admission_retry"]
    assert retry["state"] == "parked"
    assert retry["last_failure_infrastructure"] is False
    assert retry["lane"] == "runtime_smoke"
