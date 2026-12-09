"""Automatic bounded retry and the fleet breaker for infrastructure build failures.

Real Postgres, real claim transaction: the assertions are about what
``claim_screening_attempts`` does with persisted attempt history, never about
in-memory state, because the derivation must be identical on every worker and
after a restart (issue #475).
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.db.models import (
    Agent,
    AgentStatus,
    ScreenedImageUpload,
    ScreenerNode,
    ScreeningAttempt,
    ScreeningQuarantine,
    ScreeningRetryOverride,
    SubmissionImageBuild,
)
from ditto.db.queries.screening import (
    _inconclusive_attempt_count,
    claim_screening_attempts,
)
from ditto.db.queries.screening_infra_retry import (
    BREAKER_DISTINCT_AGENTS,
    BREAKER_HISTORY_LOOKBACK,
    BREAKER_OPEN_DURATION,
    BREAKER_PROBE_INTERVAL,
    BREAKER_WINDOW,
    INFRA_AUTO_RETRY_MAX_RETRIES_BY_CODE,
    INFRA_AUTO_RETRY_MAX_STREAK,
    INFRA_AUTO_RETRY_REASON_CODES,
    INFRA_RETRY_BASE_BACKOFF,
    INFRA_RETRY_JITTER_FRACTION,
    INFRA_RETRY_MAX_BACKOFF,
    infra_retry_delay,
    plan_infra_retries,
)
from ditto_screening_protocol import SCREENING_FLOOR_POLICY_VERSION

_SCREENER = "5GScreenerHotkeyForInfraRetryTests00000000000000000"
_CODE = INFRA_AUTO_RETRY_REASON_CODES[0]
_KEY_CODE = "source-review-adjudicator-key-unavailable"
_UPLOAD_CODE = "image-upload-platform-unavailable"
# Retried automatically, but only once (INFRA_AUTO_RETRY_MAX_RETRIES_BY_CODE).
_LATE_CODE = "l2-late-result"
_SECOND = timedelta(seconds=1)
_PROVIDER = "gcp"
_LANE = "buildkit"
# Budget-exhaustion outcomes and outcomes an artifact can provoke stay on the
# operator retry, or a hostile archive could loop the fleet. The last four were
# proposed for automatic retry in #2449, but each has a producer the artifact can
# reach: a worker drops an attempt whose verdict Platform rejected or dies
# mid-screen (orphaned lease); the worker raises PlatformError on its own checks
# of the gate's decision (Platform request failed); the L2 cache lock is keyed on
# the artifact and held by another review of it, which may overrun its deadline;
# reviewer and model failures (source-review retryable infra). The generic
# ``source-review-unavailable`` also stays: a court that could not open or read
# the archive and a screen whose source reviewer never started both produce it;
# only the node key failure has its own automatic code.
_MANUAL_RETRY_CODES = (
    "lease-budget-exhausted",
    "worker-verdict-rejected",
    "worker-result-processing-failed",
    "unexpected-infrastructure",
    "l2-model-inconclusive",
    "l2-model-total-budget",
    "l2-model-step-budget",
    "l2-model-tool-budget",
    "worker-lease-orphaned",
    "worker-platform-request-failed",
    "l2-cache-lock-timeout",
    "source-review-model-timeout",
    "source-review-unavailable",
    # A 4xx (an oversized or mismatched image) or a failed completion, whose
    # cost scales with the image; only a submission-independent upload outage
    # has its own automatic code.
    "image-upload-failed",
)


def _id_with_jitter_unit(*, at_most: float) -> UUID:
    """A random attempt id whose jitter factor sits in the lowest ``at_most``."""
    while True:
        candidate = uuid4()
        low = 1 - INFRA_RETRY_JITTER_FRACTION
        span = 2 * INFRA_RETRY_JITTER_FRACTION
        factor = infra_retry_delay(1, candidate) / INFRA_RETRY_BASE_BACKOFF
        if (factor - low) / span <= at_most:
            return candidate


async def _seed_agent(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    status: AgentStatus = AgentStatus.SCREENING_FAILED,
    created_at: datetime | None = None,
) -> UUID:
    agent_id = uuid4()
    async with session_maker() as session, session.begin():
        agent = Agent(
            agent_id=agent_id,
            miner_hotkey=f"5HK-infra-{agent_id.hex[:12]}",
            name=f"infra-{agent_id.hex[:8]}",
            sha256=uuid4().hex * 2,
            status=status,
            created_at=created_at or datetime.now(UTC) - timedelta(days=2),
        )
        agent.screening_policy_version = SCREENING_FLOOR_POLICY_VERSION
        session.add(agent)
    return agent_id


async def _add_attempt(
    session_maker: async_sessionmaker[AsyncSession],
    agent_id: UUID,
    *,
    status: str,
    started_at: datetime,
    finished_at: datetime | None,
    reason_code: str | None = None,
    attempt_id: UUID | None = None,
    provider: str | None = _PROVIDER,
    lane: str | None = _LANE,
    deadline: datetime | None = None,
    screener_hotkey: str = _SCREENER,
) -> UUID:
    attempt_id = attempt_id or uuid4()
    async with session_maker() as session, session.begin():
        session.add(
            ScreeningAttempt(
                attempt_id=attempt_id,
                agent_id=agent_id,
                screener_hotkey=screener_hotkey,
                policy_version=SCREENING_FLOOR_POLICY_VERSION,
                status=status,
                started_at=started_at,
                deadline=deadline or started_at + timedelta(minutes=70),
                finished_at=finished_at,
                reason_code=reason_code,
                failure_provider=provider if status == "failed" else None,
                failure_lane=lane if status == "failed" else None,
                public_reason="attempt",
            )
        )
    return attempt_id


async def _infra_failure(
    session_maker: async_sessionmaker[AsyncSession],
    agent_id: UUID,
    *,
    finished_at: datetime,
    attempt_id: UUID | None = None,
    provider: str | None = _PROVIDER,
    lane: str | None = _LANE,
    reason_code: str = _CODE,
) -> UUID:
    return await _add_attempt(
        session_maker,
        agent_id,
        status="failed",
        started_at=finished_at - timedelta(minutes=2),
        finished_at=finished_at,
        reason_code=reason_code,
        attempt_id=attempt_id,
        provider=provider,
        lane=lane,
    )


async def _failing_agent(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    finished_at: datetime,
    attempt_id: UUID | None = None,
    provider: str | None = _PROVIDER,
    lane: str | None = _LANE,
    reason_code: str = _CODE,
) -> UUID:
    agent_id = await _seed_agent(session_maker)
    await _infra_failure(
        session_maker,
        agent_id,
        finished_at=finished_at,
        attempt_id=attempt_id,
        provider=provider,
        lane=lane,
        reason_code=reason_code,
    )
    return agent_id


async def _claim(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    now: datetime,
    limit: int = 10,
    hotkey: str = _SCREENER,
) -> list[UUID]:
    async with session_maker() as session, session.begin():
        claimed = await claim_screening_attempts(
            session,
            screener_hotkey=hotkey,
            now=now,
            ttl=timedelta(minutes=45),
            limit=limit,
        )
        return [agent.agent_id for agent, _, _ in claimed]


async def _plan(session_maker: async_sessionmaker[AsyncSession], *, now: datetime):
    async with session_maker() as session:
        return await plan_infra_retries(session, now=now)


async def _running(session_maker: async_sessionmaker[AsyncSession]) -> list[UUID]:
    async with session_maker() as session:
        return list(
            await session.scalars(
                select(ScreeningAttempt.agent_id).where(
                    ScreeningAttempt.status == "running"
                )
            )
        )


async def _verify_image(
    session_maker: async_sessionmaker[AsyncSession],
    agent_id: UUID,
    attempt_id: UUID,
    *,
    hotkey: str = _SCREENER,
) -> None:
    """The verified screened-image upload a worker-built passing verdict carries."""
    async with session_maker() as session, session.begin():
        session.add(
            ScreenedImageUpload(
                image_upload_id=uuid4(),
                agent_id=agent_id,
                attempt_id=attempt_id,
                screener_hotkey=hotkey,
                storage_upload_id="upload",
                sha256="f" * 64,
                size_bytes=1,
                image_id="sha256:" + "f" * 64,
                image_ref="registry/agent:screened",
                status="verified",
                expires_at=datetime.now(UTC) + timedelta(days=1),
                verified_at=datetime.now(UTC),
            )
        )


async def _settle_probe(
    session_maker: async_sessionmaker[AsyncSession],
    agent_id: UUID,
    *,
    status: str,
    at: datetime,
    reason_code: str | None = None,
) -> None:
    """Finish the running attempt for ``agent_id`` the way a worker verdict would."""
    async with session_maker() as session, session.begin():
        attempt = await session.scalar(
            select(ScreeningAttempt).where(
                ScreeningAttempt.agent_id == agent_id,
                ScreeningAttempt.status == "running",
            )
        )
        assert attempt is not None
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        attempt.status = status
        attempt.finished_at = at
        attempt.reason_code = reason_code
        if status == "failed":
            attempt.failure_provider = _PROVIDER
            attempt.failure_lane = _LANE
        agent.status = (
            AgentStatus.SCREENING_FAILED
            if status == "failed"
            else AgentStatus.EVALUATING
        )
        attempt_id = attempt.attempt_id
    if status == "passed":
        await _verify_image(session_maker, agent_id, attempt_id)


# --- backoff policy -------------------------------------------------------


# --- per-artifact retry ---------------------------------------------------


async def test_late_result_retries_once_then_parks_for_the_operator(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Our deep-review timeout never needs a manual retry the first time.

    A second consecutive late result is ``capped``: an artifact that makes the
    review slow can cost at most one extra screen.
    """
    assert INFRA_AUTO_RETRY_MAX_RETRIES_BY_CODE == {
        _LATE_CODE: 1,
        "executor-isolation-unavailable": 3,
    }
    now = datetime.now(UTC)
    first = uuid4()
    failed_at = now - timedelta(hours=2)
    agent_id = await _failing_agent(
        session_maker,
        finished_at=failed_at,
        attempt_id=first,
        reason_code=_LATE_CODE,
        lane="screening",
    )
    decision = (await _plan(session_maker, now=now)).decisions[agent_id]
    assert decision.streak == 1
    assert decision.state == "due"
    assert await _claim(session_maker, now=now) == [agent_id]

    await _settle_probe(
        session_maker,
        agent_id,
        status="failed",
        at=now + timedelta(minutes=40),
        reason_code=_LATE_CODE,
    )
    later = now + timedelta(hours=3)
    decision = (await _plan(session_maker, now=later)).decisions[agent_id]
    assert decision.streak == 2
    assert decision.state == "capped"
    assert await _claim(session_maker, now=later) == []


async def test_late_result_cap_counts_only_late_results_in_the_run(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """An earlier build-infrastructure failure does not spend the late retry."""
    now = datetime.now(UTC)
    agent_id = await _seed_agent(session_maker)
    await _infra_failure(session_maker, agent_id, finished_at=now - timedelta(hours=3))
    await _infra_failure(
        session_maker,
        agent_id,
        finished_at=now - timedelta(hours=2),
        reason_code=_LATE_CODE,
        lane="screening",
    )
    decision = (await _plan(session_maker, now=now)).decisions[agent_id]
    assert decision.streak == 2
    assert decision.state == "due"


async def test_two_concurrent_claimers_start_exactly_one_attempt(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    agent_id = await _failing_agent(
        session_maker, finished_at=now - INFRA_RETRY_MAX_BACKOFF * 2
    )

    results = await asyncio.gather(
        _claim(session_maker, now=now), _claim(session_maker, now=now)
    )

    assert sorted(results) == [[], [agent_id]]
    assert await _running(session_maker) == [agent_id]


async def test_expired_probe_lease_stays_parked_for_the_operator(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A stale lease is the existing expiry path, not an infrastructure retry."""
    now = datetime.now(UTC)
    agent_id = await _failing_agent(session_maker, finished_at=now - timedelta(hours=3))
    # The auto-retry started, then its worker vanished and the lease ran out.
    stale = await _add_attempt(
        session_maker,
        agent_id,
        status="running",
        started_at=now - timedelta(hours=2),
        finished_at=None,
        deadline=now - timedelta(hours=1),
    )
    async with session_maker() as session, session.begin():
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        agent.status = AgentStatus.SCREENING

    assert await _claim(session_maker, now=now) == []

    async with session_maker() as session:
        attempt = await session.get(ScreeningAttempt, stale)
        agent = await session.get(Agent, agent_id)
        assert attempt is not None and agent is not None
        assert attempt.status == "expired"
        assert agent.status == AgentStatus.SCREENING_FAILED
    # No second active attempt was created and nothing auto-retries an expiry.
    assert await _running(session_maker) == []
    assert agent_id not in (await _plan(session_maker, now=now)).decisions


# --- fleet breaker --------------------------------------------------------


async def _tripped_fleet(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    t0: datetime,
    provider: str | None = _PROVIDER,
    lane: str | None = _LANE,
    reason_code: str = _CODE,
) -> list[UUID]:
    """``BREAKER_DISTINCT_AGENTS`` agents failing one minute apart from ``t0``.

    Short jitter draws keep every per-artifact backoff shorter than the open
    period, so the breaker (not the backoff) is what holds them.
    """
    agents = []
    step = BREAKER_WINDOW / (BREAKER_DISTINCT_AGENTS + 1)
    for index in range(BREAKER_DISTINCT_AGENTS):
        agents.append(
            await _failing_agent(
                session_maker,
                finished_at=t0 + step * index,
                attempt_id=_id_with_jitter_unit(at_most=0.25),
                provider=provider,
                lane=lane,
                reason_code=reason_code,
            )
        )
    return agents


def _opened_at(t0: datetime) -> datetime:
    return t0 + BREAKER_WINDOW / (BREAKER_DISTINCT_AGENTS + 1) * (
        BREAKER_DISTINCT_AGENTS - 1
    )


async def test_breaker_holds_retries_then_admits_one_probe_per_interval(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    t0 = datetime.now(UTC) - timedelta(hours=1)
    agents = await _tripped_fleet(session_maker, t0=t0)
    opened = _opened_at(t0)
    open_until = opened + BREAKER_OPEN_DURATION
    # Per-artifact backoffs are over, so only the breaker can hold them.
    held_at = open_until - _SECOND
    plan = await _plan(session_maker, now=held_at)
    assert {d.state for d in plan.decisions.values()} == {"breaker_held"}
    assert all(d.backoff_until < held_at for d in plan.decisions.values())
    assert await _claim(session_maker, now=held_at) == []

    probe_at = open_until + _SECOND
    probed = await _claim(session_maker, now=probe_at)
    assert len(probed) == 1 and probed[0] in agents
    # Same instant, later, and just short of the interval: still one probe.
    assert await _claim(session_maker, now=probe_at + _SECOND) == []
    assert (
        await _claim(session_maker, now=probe_at + BREAKER_PROBE_INTERVAL - _SECOND)
        == []
    )

    # The probe fails on the same signature: the breaker stays open and the next
    # probe is admitted one interval after the previous one started.
    failed_at = probe_at + timedelta(minutes=1)
    await _settle_probe(
        session_maker, probed[0], status="failed", at=failed_at, reason_code=_CODE
    )
    assert (
        await _claim(session_maker, now=probe_at + BREAKER_PROBE_INTERVAL - _SECOND)
        == []
    )
    second = await _claim(
        session_maker, now=probe_at + BREAKER_PROBE_INTERVAL + _SECOND
    )
    assert len(second) == 1 and second[0] != probed[0]


async def test_court_key_breaker_on_the_screening_lane_drains_without_recovery(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """The court-key signature production records throttles, never stalls (#2449).

    Platform stamps ``failure_lane='screening'`` on a non-build failure that
    carried private detail, and the worker attaches detail to every retryable
    verdict. Recovery needs proof that the local build worked on the
    signature's lane, which a screening lane never has, so a probe that passes
    does not close the breaker. It still admits one probe per interval until
    the tripping failures leave ``BREAKER_HISTORY_LOOKBACK``.
    """
    t0 = datetime.now(UTC) - timedelta(hours=1)
    agents = await _tripped_fleet(
        session_maker, t0=t0, lane="screening", reason_code=_KEY_CODE
    )
    probe_at = _opened_at(t0) + BREAKER_OPEN_DURATION + _SECOND
    (probe,) = await _claim(session_maker, now=probe_at)
    await _settle_probe(
        session_maker, probe, status="passed", at=probe_at + timedelta(minutes=1)
    )

    after = probe_at + timedelta(minutes=2)
    (breaker,) = (await _plan(session_maker, now=after)).breakers.values()
    assert breaker.signature == (_KEY_CODE, _PROVIDER, "screening")
    assert breaker.open
    assert await _claim(session_maker, now=after) == []
    (second,) = await _claim(
        session_maker, now=probe_at + BREAKER_PROBE_INTERVAL + _SECOND
    )
    assert second in set(agents) - {probe}

    aged = t0 + BREAKER_HISTORY_LOOKBACK + BREAKER_OPEN_DURATION
    async with session_maker() as session:
        plan = await plan_infra_retries(session, now=aged, fleet_breakers=True)
    assert not any(breaker.open for breaker in plan.breakers.values())


async def test_image_upload_breaker_closes_on_a_verified_upload(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A Platform deploy that fails several uploads at once must not stall.

    The upload signature is recorded on the ``screening`` lane, which a build
    proof never matches, so it closes on the proof of its own fault instead: a
    probe on its provider that finished with a verified screened-image upload.
    """
    t0 = datetime.now(UTC) - timedelta(hours=1)
    agents = await _tripped_fleet(
        session_maker, t0=t0, lane="screening", reason_code=_UPLOAD_CODE
    )
    probe_at = _opened_at(t0) + BREAKER_OPEN_DURATION + _SECOND
    (probe,) = await _claim(session_maker, now=probe_at)
    await _settle_probe(
        session_maker, probe, status="passed", at=probe_at + timedelta(minutes=1)
    )

    after = probe_at + timedelta(minutes=2)
    (breaker,) = (await _plan(session_maker, now=after)).breakers.values()
    assert breaker.signature == (_UPLOAD_CODE, _PROVIDER, "screening")
    assert not breaker.open
    remaining = sorted(set(agents) - {probe})
    assert sorted(await _claim(session_maker, now=after)) == remaining


async def test_late_result_breaker_closes_on_a_review_confirmed_reject(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A review-provider outage that makes several reviews late must not stall.

    A build proof says nothing about the review provider, so the late-result
    signature closes on a probe on its provider whose review finished.
    """
    t0 = datetime.now(UTC) - timedelta(hours=1)
    agents = await _tripped_fleet(
        session_maker, t0=t0, lane="screening", reason_code=_LATE_CODE
    )
    probe_at = _opened_at(t0) + BREAKER_OPEN_DURATION + _SECOND
    (probe,) = await _claim(session_maker, now=probe_at)
    await _settle_probe(
        session_maker,
        probe,
        status="rejected",
        at=probe_at + timedelta(minutes=1),
        reason_code="source-review-confirmed-violation",
    )

    after = probe_at + timedelta(minutes=2)
    (breaker,) = (await _plan(session_maker, now=after)).breakers.values()
    assert breaker.signature == (_LATE_CODE, _PROVIDER, "screening")
    assert not breaker.open
    remaining = sorted(set(agents) - {probe})
    assert sorted(await _claim(session_maker, now=after)) == remaining


@pytest.mark.parametrize(
    "outcome",
    [
        # The build ran but no image was stored: says nothing about uploads.
        {"status": "rejected", "reason_code": "docker-build", "with_image": False},
        {"status": "passed", "with_image": False},
    ],
)
async def test_image_upload_breaker_needs_an_upload_to_close(
    session_maker: async_sessionmaker[AsyncSession], outcome: dict
) -> None:
    t0 = datetime.now(UTC) - timedelta(hours=1)
    agents = await _tripped_fleet(
        session_maker, t0=t0, lane="screening", reason_code=_UPLOAD_CODE
    )
    opened = _opened_at(t0)
    await _follow_up(
        session_maker, agents[0], at=opened + _SECOND, hotkey=_SCREENER, **outcome
    )
    state = await _probe_state(
        session_maker,
        now=opened + BREAKER_OPEN_DURATION,
        signature=(_UPLOAD_CODE, _PROVIDER, "screening"),
    )
    assert state.open


async def test_concurrent_claimers_select_exactly_one_probe(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    t0 = datetime.now(UTC) - timedelta(hours=1)
    await _tripped_fleet(session_maker, t0=t0)
    probe_at = _opened_at(t0) + BREAKER_OPEN_DURATION + _SECOND

    results = await asyncio.gather(
        *(_claim(session_maker, now=probe_at) for _ in range(4))
    )

    assert sorted(len(rows) for rows in results) == [0, 0, 0, 1]
    assert len(await _running(session_maker)) == 1


@pytest.mark.parametrize("reason_code", [_KEY_CODE, _UPLOAD_CODE])
async def test_breaker_keys_on_reason_code_alone_without_metadata(
    session_maker: async_sessionmaker[AsyncSession], reason_code: str
) -> None:
    now = datetime.now(UTC)
    at = now - timedelta(hours=1)
    for _ in range(BREAKER_DISTINCT_AGENTS):
        await _failing_agent(
            session_maker,
            finished_at=at,
            provider=None,
            lane=None,
            reason_code=reason_code,
        )

    plan = await _plan(session_maker, now=now)

    (breaker,) = plan.breakers.values()
    assert breaker.open
    assert breaker.signature == (reason_code, None, None)
    # Past the open window, the breaker still admits one probe at a time.
    assert {decision.state for decision in plan.decisions.values()} == {"probe_due"}
    assert len(await _claim(session_maker, now=now, limit=BREAKER_DISTINCT_AGENTS)) == 1


# --- bounds on automatic retries -------------------------------------------


async def _capped_agent(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    now: datetime,
    reason_code: str = _CODE,
) -> UUID:
    agent_id = await _seed_agent(session_maker)
    for index in range(INFRA_AUTO_RETRY_MAX_STREAK):
        await _infra_failure(
            session_maker,
            agent_id,
            finished_at=now - timedelta(hours=6) + timedelta(minutes=30 * index),
            reason_code=reason_code,
        )
    return agent_id


@pytest.mark.parametrize("reason_code", ["docker-build-infrastructure"])
async def test_streak_cap_hands_the_agent_to_the_operator_without_a_verdict(
    session_maker: async_sessionmaker[AsyncSession], reason_code: str
) -> None:
    now = datetime.now(UTC)
    agent_id = await _capped_agent(session_maker, now=now, reason_code=reason_code)

    decision = (await _plan(session_maker, now=now)).decisions[agent_id]
    assert decision.streak == INFRA_AUTO_RETRY_MAX_STREAK
    assert decision.state == "capped"
    # Long after any backoff, it is still not claimed.
    assert await _claim(session_maker, now=now + timedelta(hours=3)) == []

    async with session_maker() as session:
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        assert agent.status == AgentStatus.SCREENING_FAILED
        assert (
            await session.scalar(select(func.count()).select_from(ScreeningQuarantine))
            == 0
        )
        assert await _inconclusive_attempt_count(session, agent_id=agent_id) == 0
        statuses = set(
            await session.scalars(
                select(ScreeningAttempt.status).where(
                    ScreeningAttempt.agent_id == agent_id
                )
            )
        )
        assert statuses == {"failed"}


@pytest.mark.parametrize("reason_code", ["docker-build-infrastructure"])
async def test_operator_retry_lifts_the_streak_cap(
    session_maker: async_sessionmaker[AsyncSession], reason_code: str
) -> None:
    now = datetime.now(UTC)
    agent_id = await _capped_agent(session_maker, now=now, reason_code=reason_code)
    async with session_maker() as session, session.begin():
        latest = await session.scalar(
            select(ScreeningAttempt.attempt_id)
            .where(ScreeningAttempt.agent_id == agent_id)
            .order_by(ScreeningAttempt.started_at.desc())
            .limit(1)
        )
        assert latest is not None
        session.add(
            ScreeningRetryOverride(
                override_id=uuid4(),
                agent_id=agent_id,
                attempt_id=latest,
                artifact_sha256="c" * 64,
                expected_score_count=0,
                force_full_review=False,
                reason="operator retry",
                actor="operator@example.com",
                created_at=now - timedelta(minutes=30),
            )
        )

    assert await _claim(session_maker, now=now) == [agent_id]
    await _settle_probe(
        session_maker,
        agent_id,
        status="failed",
        at=now + timedelta(minutes=5),
        reason_code=reason_code,
    )
    # The streak started over, so the agent is auto-retried again, not capped.
    decision = (await _plan(session_maker, now=now + timedelta(minutes=6))).decisions[
        agent_id
    ]
    assert decision.streak == 1
    assert decision.state == "backoff"


async def test_quarantine_release_lifts_the_streak_cap(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    agent_id = await _capped_agent(session_maker, now=now)
    old = await _add_attempt(
        session_maker,
        agent_id,
        status="quarantined",
        started_at=now - timedelta(days=3),
        finished_at=now - timedelta(days=3),
        reason_code="agentic-source-review-tripwire",
    )
    async with session_maker() as session, session.begin():
        session.add(
            ScreeningQuarantine(
                quarantine_id=uuid4(),
                agent_id=agent_id,
                attempt_id=old,
                screener_hotkey=_SCREENER,
                policy_version=SCREENING_FLOOR_POLICY_VERSION,
                manifest_digest="d" * 64,
                reason_code="agentic-source-review-tripwire",
                status="resolved",
                resolved_at=now - timedelta(minutes=5),
                resolved_by="operator",
                resolution="release",
                resolution_reason="operator cleared the hold",
            )
        )

    decision = (await _plan(session_maker, now=now)).decisions[agent_id]
    assert decision.streak == 0
    assert decision.state != "capped"
    assert await _claim(session_maker, now=now + timedelta(hours=1)) == [agent_id]


def _predicate_reason_codes(predicate: str) -> set[str]:
    return set(re.findall(r"'([a-z0-9-]+)'", predicate)) - {"failed"}


# --- lane-aware breaker ------------------------------------------------------

_HETZNER_HOTKEY = "5GHetznerNodeHotkeyForInfraRetryTests000000000000"
_HETZNER = "hetzner"


async def _enroll_node(
    session_maker: async_sessionmaker[AsyncSession], *, hotkey: str, provider: str
) -> None:
    async with session_maker() as session, session.begin():
        session.add(
            ScreenerNode(
                environment="prod",
                node_id=f"node-{provider}",
                provider=provider,
                provider_resource_id=f"resource-{provider}",
                screener_hotkey=hotkey,
                token_hash="a" * 64,
                token_expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )


async def _follow_up(
    session_maker: async_sessionmaker[AsyncSession],
    agent_id: UUID,
    *,
    status: str,
    at: datetime,
    hotkey: str,
    provider: str | None = None,
    lane: str | None = None,
    reason_code: str | None = None,
    with_image: bool = True,
) -> UUID:
    """A retry of ``agent_id`` that started at ``at`` on the worker ``hotkey``."""
    attempt_id = await _add_attempt(
        session_maker,
        agent_id,
        status=status,
        started_at=at,
        finished_at=at + timedelta(minutes=1),
        reason_code=reason_code or (_CODE if status == "failed" else None),
        provider=provider,
        lane=lane,
        screener_hotkey=hotkey,
    )
    if status == "passed" and with_image:
        await _verify_image(session_maker, agent_id, attempt_id, hotkey=hotkey)
    return attempt_id


async def _gcp_breaker(session_maker, *, now: datetime):
    plan = await _plan(session_maker, now=now)
    return plan.breakers[(_CODE, _PROVIDER, _LANE)]


async def test_same_lane_success_closes_and_other_lane_success_does_not(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    await _enroll_node(session_maker, hotkey=_HETZNER_HOTKEY, provider=_HETZNER)
    t0 = datetime.now(UTC) - timedelta(hours=1)
    agents = await _tripped_fleet(session_maker, t0=t0, provider=_HETZNER, lane=_LANE)
    opened = _opened_at(t0)
    # A pass on the legacy (GCE) fleet says nothing about the Hetzner lane.
    await _follow_up(
        session_maker, agents[0], status="passed", at=opened + _SECOND, hotkey=_SCREENER
    )
    now = opened + BREAKER_OPEN_DURATION + _SECOND
    plan = await _plan(session_maker, now=now)
    assert plan.breakers[(_CODE, _HETZNER, _LANE)].open

    # A pass on the Hetzner node closes it.
    await _follow_up(
        session_maker,
        agents[1],
        status="passed",
        at=now,
        hotkey=_HETZNER_HOTKEY,
    )
    plan = await _plan(session_maker, now=now + timedelta(minutes=2))
    assert not plan.breakers[(_CODE, _HETZNER, _LANE)].open


async def _probe_state(session_maker, *, now, signature=(_CODE, _PROVIDER, _LANE)):
    return (await _plan(session_maker, now=now)).breakers[signature]


async def test_claimant_rule_holds_the_failing_provider_and_frees_others(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    gcp_node = "5GGcpNodeHotkeyForInfraRetryTests0000000000000000000"
    await _enroll_node(session_maker, hotkey=gcp_node, provider="gcp")
    await _enroll_node(session_maker, hotkey=_HETZNER_HOTKEY, provider=_HETZNER)
    t0 = datetime.now(UTC) - timedelta(hours=1)
    await _tripped_fleet(session_maker, t0=t0)
    held_at = _opened_at(t0) + BREAKER_OPEN_DURATION - _SECOND

    # Both flavours of GCE worker (legacy fleet and an enrolled node) are held...
    assert await _claim(session_maker, now=held_at) == []
    assert await _claim(session_maker, now=held_at, hotkey=gcp_node) == []
    # ...while a worker on another provider is not.
    assert len(await _claim(session_maker, now=held_at, hotkey=_HETZNER_HOTKEY)) > 0


@pytest.mark.parametrize("failure_lane", ["buildkit", "screening"])
async def test_executor_isolation_breaker_closes_on_local_build_proof(
    session_maker: async_sessionmaker[AsyncSession],
    failure_lane: str,
) -> None:
    """New (buildkit) and legacy (screening) isolation breakers close on local build."""
    code = "executor-isolation-unavailable"
    t0 = datetime.now(UTC) - timedelta(hours=1)
    agents = await _tripped_fleet(
        session_maker, t0=t0, reason_code=code, lane=failure_lane
    )
    opened = _opened_at(t0)
    sig = (code, _PROVIDER, failure_lane)

    # A remote Platform image build does not prove the worker's local rootless
    # daemon is healthy, so it must not close the breaker.
    remote_attempt = await _follow_up(
        session_maker,
        agents[0],
        status="passed",
        at=opened + _SECOND,
        hotkey=_SCREENER,
        with_image=True,
    )
    async with session_maker() as session, session.begin():
        session.add(
            SubmissionImageBuild(
                build_id=uuid4(),
                agent_id=agents[0],
                attempt_id=remote_attempt,
                environment="prod",
                artifact_sha256="e" * 64,
                image_ref=f"ditto-screen/{agents[0]}-{remote_attempt}:latest",
                output_key="builds/x",
            )
        )
    mid_plan = await _plan(session_maker, now=opened + BREAKER_OPEN_DURATION)
    assert mid_plan.breakers[sig].open

    # A local worker build with a verified screened image proves _verify_executor
    # succeeded and closes the breaker.
    await _follow_up(
        session_maker,
        agents[1],
        status="passed",
        at=opened + timedelta(seconds=10),
        hotkey=_SCREENER,
        with_image=True,
    )
    closed_plan = await _plan(session_maker, now=opened + BREAKER_OPEN_DURATION)
    assert not closed_plan.breakers[sig].open
