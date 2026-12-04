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
    BenchmarkRollout,
    ScreeningAttempt,
    ScreeningRetryOverride,
    SubmissionImageBuild,
    ValidatorQueueWithdrawal,
)
from ditto.db.queries.benchmark_rollout import active_bench_version
from ditto.db.queries.screening import (
    PROVIDER_BACKOFF_REASON_CODES,
    expire_screening_attempts,
)
from ditto.db.queries.screening_infra_retry import (
    INFRA_AUTO_RETRY_MAX_STREAK,
    INFRA_AUTO_RETRY_REASON_CODES,
    infra_retry_delay,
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


@pytest.mark.parametrize(
    ("reason_code", "infrastructure"),
    [
        ("source-review-model-timeout", True),
        # Historical spelling: still parked in the source-review lane, no
        # longer a live backoff code (#2458).
        ("source-review-retryable-infra", False),
    ],
)
async def test_source_review_failure_reports_parked_without_retry_time(
    app: FastAPI,
    client: httpx.AsyncClient,
    maker: async_sessionmaker[AsyncSession],
    reason_code: str,
    infrastructure: bool,
) -> None:
    agent_id = await _seed_agent(
        maker, name=f"retry-visible-{reason_code}", status=AgentStatus.SCREENING_FAILED
    )
    now = datetime.now(UTC)
    finished_at = now - timedelta(minutes=3)
    await _seed_failed_attempt(
        maker,
        agent_id=agent_id,
        finished_at=finished_at,
        deadline=now + timedelta(minutes=40),
        reason_code=reason_code,
    )
    _install(app, maker)

    response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert response.status_code == 200, response.text
    retry = response.json()["admission_retry"]
    assert retry is not None
    assert retry["state"] == "parked"
    assert retry["attempt_count"] == 1
    assert retry["last_failure_infrastructure"] is infrastructure
    assert retry["next_retry_at"] is None
    assert retry["lane"] == "source_review"


async def test_operator_override_reports_immediate_eligibility(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id = await _seed_agent(
        maker, name="retry-waived", status=AgentStatus.SCREENING_FAILED
    )
    now = datetime.now(UTC)
    attempt_id = await _seed_failed_attempt(
        maker,
        agent_id=agent_id,
        finished_at=now - timedelta(minutes=1),
        deadline=now + timedelta(minutes=60),
        reason_code="cloudrun-build-unavailable",
    )
    async with maker() as session, session.begin():
        session.add(
            ScreeningRetryOverride(
                override_id=uuid4(),
                attempt_id=attempt_id,
                agent_id=agent_id,
                artifact_sha256=sha256(b"retry-waived").hexdigest(),
                expected_score_count=0,
                reason="operator waiver",
                actor="test-operator",
            )
        )
    _install(app, maker)

    response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert response.status_code == 200, response.text
    retry = response.json()["admission_retry"]
    assert retry is not None
    assert retry["state"] == "retry_queued"
    assert retry["next_retry_at"] is None


async def test_ditto_infrastructure_failure_reports_stuck(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id = await _seed_agent(
        maker, name="infra-stuck", status=AgentStatus.SCREENING_FAILED
    )
    now = datetime.now(UTC)
    await _seed_failed_attempt(
        maker,
        agent_id=agent_id,
        finished_at=now - timedelta(minutes=1),
        deadline=now + timedelta(minutes=60),
        reason_code="cloudrun-build-unavailable",
    )
    _install(app, maker)

    response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert response.status_code == 200, response.text
    retry = response.json()["admission_retry"]
    assert retry["state"] == "stuck"
    assert retry["last_failure_infrastructure"] is True
    assert retry["next_retry_at"] is None


@pytest.mark.parametrize("reason_code", ["docker-build-infrastructure"])
async def test_automatic_infrastructure_failure_reports_the_scheduled_retry(
    app: FastAPI,
    client: httpx.AsyncClient,
    maker: async_sessionmaker[AsyncSession],
    reason_code: str,
) -> None:
    agent_id = await _seed_agent(
        maker, name=f"infra-auto-{reason_code}", status=AgentStatus.SCREENING_FAILED
    )
    now = datetime.now(UTC)
    finished_at = now - timedelta(minutes=1)
    attempt_id = await _seed_failed_attempt(
        maker,
        agent_id=agent_id,
        finished_at=finished_at,
        deadline=now + timedelta(minutes=60),
        reason_code=reason_code,
    )
    _install(app, maker)

    response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert response.status_code == 200, response.text
    retry = response.json()["admission_retry"]
    assert retry["state"] == "retry_queued"
    assert retry["last_failure_infrastructure"] is True
    assert datetime.fromisoformat(retry["next_retry_at"]) == (
        finished_at + infra_retry_delay(1, attempt_id)
    )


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


async def test_public_endpoint_does_not_run_the_fleet_history_query(
    app: FastAPI,
    client: httpx.AsyncClient,
    maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ditto.db.queries import screening_infra_retry as module

    def forbidden(_cutoff: datetime):  # noqa: ANN202
        raise AssertionError("public endpoint must not scan fleet history")

    monkeypatch.setattr(module, "failing_agents_query", forbidden)
    agent_id = await _seed_agent(
        maker, name="infra-cheap", status=AgentStatus.SCREENING_FAILED
    )
    now = datetime.now(UTC)
    await _seed_failed_attempt(
        maker,
        agent_id=agent_id,
        finished_at=now - timedelta(minutes=1),
        deadline=now + timedelta(minutes=60),
        reason_code="docker-build-infrastructure",
    )
    _install(app, maker)

    response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert response.status_code == 200, response.text
    assert response.json()["admission_retry"]["state"] == "retry_queued"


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


async def test_withdrawn_agent_is_not_promised_an_automatic_retry(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id = await _seed_agent(
        maker, name="infra-withdrawn", status=AgentStatus.SCREENING_FAILED
    )
    await _seed_infra_failure(maker, agent_id)
    async with maker() as session, session.begin():
        session.add(
            ValidatorQueueWithdrawal(
                withdrawal_id=uuid4(),
                agent_id=agent_id,
                bench_version=await active_bench_version(session),
                actor="operator@example.com",
                reason="withdrawn",
                expected_snapshot="x",
                score_count=0,
                ticket_snapshot=[],
                created_at=datetime.now(UTC),
            )
        )
    _install(app, maker)

    response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert response.status_code == 200, response.text
    retry = response.json()["admission_retry"]
    assert retry["state"] == "stuck"
    assert retry["next_retry_at"] is None


async def test_old_era_agent_is_not_promised_an_automatic_retry(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id = await _seed_agent(
        maker, name="infra-old-era", status=AgentStatus.SCREENING_FAILED
    )
    await _seed_infra_failure(maker, agent_id)
    now = datetime.now(UTC)
    async with maker() as session, session.begin():
        # An activated rollout newer than the agent: it is from a previous era.
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        agent.created_at = now - timedelta(hours=2)
        session.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=6,
                desired_version=7,
                status="activated",
                cohort_size=5,
                created_at=now - timedelta(hours=1),
                activated_at=now,
            )
        )
    _install(app, maker)

    response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert response.status_code == 200, response.text
    assert response.json()["admission_retry"]["state"] == "stuck"


async def test_miner_docker_build_rejection_is_not_retryable_admission(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id = await _seed_agent(
        maker, name="miner-build-failed", status=AgentStatus.REJECTED
    )
    now = datetime.now(UTC)
    await _seed_failed_attempt(
        maker,
        agent_id=agent_id,
        finished_at=now - timedelta(minutes=1),
        deadline=now + timedelta(minutes=60),
        reason_code="docker-build",
    )
    _install(app, maker)

    response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert response.status_code == 200, response.text
    assert response.json()["admission_retry"] is None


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


@pytest.mark.parametrize(
    ("reason_code", "lane"),
    [
        ("cloudrun-build-unavailable", "build"),
        ("targon-runtime-unavailable", "runtime_smoke"),
        ("executor-isolation-unavailable", "build"),
        ("unexpected-infrastructure", None),
        # Operator-retried and ambiguous about the lane: no evidence, no lane.
    ],
)
async def test_failed_attempt_reports_the_lane_its_reason_names(
    app: FastAPI,
    client: httpx.AsyncClient,
    maker: async_sessionmaker[AsyncSession],
    reason_code: str,
    lane: str | None,
) -> None:
    agent_id = await _seed_agent(
        maker, name=f"lane-{reason_code}", status=AgentStatus.SCREENING_FAILED
    )
    now = datetime.now(UTC)
    await _seed_failed_attempt(
        maker,
        agent_id=agent_id,
        finished_at=now - timedelta(minutes=1),
        deadline=now + timedelta(minutes=60),
        reason_code=reason_code,
    )
    _install(app, maker)

    response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert response.status_code == 200, response.text
    assert response.json()["admission_retry"]["lane"] == lane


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


def test_every_infrastructure_retry_code_names_a_lane() -> None:
    from ditto.api_server.endpoints.public import _ADMISSION_LANE_BY_REASON_CODE

    assert set(_ADMISSION_LANE_BY_REASON_CODE) == {
        *PROVIDER_BACKOFF_REASON_CODES,
        *INFRA_AUTO_RETRY_REASON_CODES,
        # Historical spelling of source-review-model-timeout (#2458).
        "source-review-retryable-infra",
    }


async def test_queued_submission_reports_no_lane(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id = await _seed_agent(
        maker, name="lane-requeued", status=AgentStatus.UPLOADED
    )
    await _seed_infra_failure(maker, agent_id)
    _install(app, maker)

    response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert response.status_code == 200, response.text
    retry = response.json()["admission_retry"]
    assert retry["state"] == "queued"
    assert retry["lane"] is None


async def test_executor_isolation_unavailable_retries_then_reports_stuck_at_cap(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id = await _seed_agent(
        maker, name="isolation-retry-cap", status=AgentStatus.SCREENING_FAILED
    )
    now = datetime.now(UTC)
    await _seed_failed_attempt(
        maker,
        agent_id=agent_id,
        finished_at=now - timedelta(minutes=1),
        deadline=now + timedelta(minutes=60),
        reason_code="executor-isolation-unavailable",
    )
    _install(app, maker)

    first = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert first.status_code == 200, first.text
    retry = first.json()["admission_retry"]
    assert retry["state"] == "retry_queued"
    assert retry["next_retry_at"] is not None
    assert retry["last_failure_infrastructure"] is True
    assert retry["lane"] == "build"

    from ditto.db.queries.screening_infra_retry import (
        INFRA_AUTO_RETRY_MAX_RETRIES_BY_CODE,
    )

    cap = INFRA_AUTO_RETRY_MAX_RETRIES_BY_CODE["executor-isolation-unavailable"]
    for index in range(1, cap):
        await _seed_failed_attempt(
            maker,
            agent_id=agent_id,
            finished_at=now - timedelta(seconds=60 - index),
            deadline=now + timedelta(minutes=60),
            reason_code="executor-isolation-unavailable",
        )
    third = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert third.status_code == 200, third.text
    assert third.json()["admission_retry"]["state"] == "retry_queued"

    await _seed_failed_attempt(
        maker,
        agent_id=agent_id,
        finished_at=now - timedelta(seconds=10),
        deadline=now + timedelta(minutes=60),
        reason_code="executor-isolation-unavailable",
    )
    capped = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
    assert capped.status_code == 200, capped.text
    terminal = capped.json()["admission_retry"]
    assert terminal["state"] == "stuck"
    assert terminal["next_retry_at"] is None
    assert terminal["last_failure_infrastructure"] is True
    assert terminal["lane"] == "build"
