"""Tests for the cap that parks repeatedly-inconclusive agents for review.

Exercises the real ORM + SQLite-in-memory engine (same as the sibling query
tests) so the attempt/quarantine rows and the agent transition are real.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.screener_review_settings import (
    INTEGRITY_DOUBLE_CHECK_SCOPE,
    ScreenerReviewSettings,
    review_settings_checksum,
)
from ditto.db.models import (
    Agent,
    AgentStatus,
    AthReview,
    BenchmarkRollout,
    ScoredPolicyRescreenRelease,
    ScreenerHeartbeat,
    ScreenerPolicyActivation,
    ScreenerReviewSettingsRevision,
    ScreeningAttempt,
    ScreeningQuarantine,
    ScreeningRetryOverride,
    SubmissionImageBuild,
)
from ditto.db.queries.screening import (
    LEASE_EXPIRED_REASON_CODE,
    MAX_SCREENING_EXPIRIES,
    POLICY_ONLY_RESCREEN_REASON,
    _inconclusive_attempt_count,
    claim_screening_attempts,
    expire_screening_attempts,
    fail_orphaned_screening_attempts,
    has_claimable_screening_work,
    sweep_screening_leases,
    try_acquire_screening_claim_lock,
)
from ditto.db.queries.screening_infra_retry import plan_infra_retries
from ditto.screener_policy_state import update_effective_screener_policy
from ditto_screening_protocol import SCREENING_FLOOR_POLICY_VERSION

# Seeded versions mean "the version the platform REQUIRES" — the floor in the
# default no-scheduled-activation state, since these tests call the query
# builders directly and no resolver refreshes the global snapshot.
SCREENING_POLICY_VERSION = SCREENING_FLOOR_POLICY_VERSION

_SCREENER = "5GScreenerHotkeyForClaimTests000000000000000000000"
# The era that has activated, and the one a rollout would be collecting toward.
# Screening only cares that an agent holds a dataset for whichever era is
# authoritative, so these were the arbitrary v4 and v6. The floor pins them to
# real ones: nothing at or below v6 can be a rollout target any more.
_ACTIVE_VERSION = 7
_DESIRED_VERSION = 8


async def test_busy_claim_gate_returns_without_waiting(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with (
        session_maker() as owner,
        session_maker() as contender,
        owner.begin(),
        contender.begin(),
    ):
        assert await try_acquire_screening_claim_lock(owner) is True
        assert (
            await asyncio.wait_for(
                try_acquire_screening_claim_lock(contender), timeout=0.5
            )
            is False
        )


async def test_attempt_maintenance_skips_rows_owned_by_verdicts(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    expired_agent = Agent(
        agent_id=uuid4(),
        miner_hotkey="5HK-expired-locked",
        name="expired-locked",
        sha256="c1" * 32,
        status=AgentStatus.SCREENING,
    )
    orphan_agent = Agent(
        agent_id=uuid4(),
        miner_hotkey="5HK-orphan-locked",
        name="orphan-locked",
        sha256="d2" * 32,
        status=AgentStatus.SCREENING,
    )
    expired_attempt = ScreeningAttempt(
        attempt_id=uuid4(),
        agent_id=expired_agent.agent_id,
        screener_hotkey=_SCREENER,
        policy_version=SCREENING_POLICY_VERSION,
        status="running",
        started_at=now - timedelta(minutes=60),
        deadline=now - timedelta(minutes=1),
    )
    orphan_attempt = ScreeningAttempt(
        attempt_id=uuid4(),
        agent_id=orphan_agent.agent_id,
        screener_hotkey=_SCREENER,
        policy_version=SCREENING_POLICY_VERSION,
        status="running",
        started_at=now - timedelta(minutes=10),
        deadline=now + timedelta(minutes=35),
    )
    async with session_maker() as session, session.begin():
        session.add_all(
            [
                expired_agent,
                orphan_agent,
                expired_attempt,
                orphan_attempt,
                _heartbeat(instance_id="maintenance-worker", now=now),
            ]
        )

    async with (
        session_maker() as verdict,
        session_maker() as maintenance,
        verdict.begin(),
        maintenance.begin(),
    ):
        await verdict.execute(
            select(ScreeningAttempt)
            .where(
                ScreeningAttempt.attempt_id.in_(
                    (expired_attempt.attempt_id, orphan_attempt.attempt_id)
                )
            )
            .with_for_update()
        )
        expired = await asyncio.wait_for(
            expire_screening_attempts(maintenance, now=now), timeout=0.5
        )
        orphaned = await asyncio.wait_for(
            fail_orphaned_screening_attempts(
                maintenance, screener_hotkey=_SCREENER, now=now
            ),
            timeout=0.5,
        )

    assert expired == 0
    assert orphaned == 0


async def _seed_failed_agent(session: AsyncSession) -> Agent:
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey="5HKMinerHotkey",
        name="inconclusive-agent",
        sha256="de" * 32,
        status=AgentStatus.SCREENING_FAILED,
    )
    agent.screening_policy_version = SCREENING_POLICY_VERSION
    async with session.begin():
        session.add(agent)
    return agent


async def _seed_failed_agent_with_age(
    session: AsyncSession, *, name: str, age: timedelta
) -> Agent:
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey=f"5HK-{name}",
        name=name,
        sha256=uuid4().hex * 2,
        status=AgentStatus.SCREENING_FAILED,
        created_at=datetime.now(UTC) - age,
    )
    agent.screening_policy_version = SCREENING_POLICY_VERSION
    async with session.begin():
        session.add(agent)
    return agent


async def _add_expired_attempts(
    session: AsyncSession,
    agent: Agent,
    count: int,
    *,
    policy_version: int = SCREENING_POLICY_VERSION,
    base: datetime | None = None,
) -> None:
    base = base or datetime.now(UTC) - timedelta(hours=6)
    async with session.begin():
        for index in range(count):
            started = base + timedelta(minutes=45 * index)
            session.add(
                ScreeningAttempt(
                    attempt_id=uuid4(),
                    agent_id=agent.agent_id,
                    screener_hotkey=_SCREENER,
                    policy_version=policy_version,
                    status="expired",
                    started_at=started,
                    deadline=started + timedelta(minutes=45),
                    finished_at=started + timedelta(minutes=45),
                    public_reason="Screening lease expired",
                )
            )


async def _authorize_latest_retry(
    session: AsyncSession,
    agent: Agent,
    *,
    reason: str = "operator retry",
    force_full_review: bool = False,
    review_settings_revision: int | None = None,
) -> ScreeningRetryOverride:
    async with session.begin():
        attempt = await session.scalar(
            select(ScreeningAttempt)
            .where(ScreeningAttempt.agent_id == agent.agent_id)
            .order_by(
                ScreeningAttempt.started_at.desc(), ScreeningAttempt.attempt_id.desc()
            )
            .limit(1)
        )
        assert attempt is not None
        override = ScreeningRetryOverride(
            override_id=uuid4(),
            agent_id=agent.agent_id,
            attempt_id=attempt.attempt_id,
            artifact_sha256=agent.sha256,
            expected_score_count=0,
            force_full_review=force_full_review,
            review_settings_revision=review_settings_revision,
            reason=reason,
            actor="operator@example.com",
            created_at=datetime.now(UTC),
        )
        session.add(override)
    return override


async def _seed_owner_and_duplicate(
    session: AsyncSession,
    *,
    owner_status: AgentStatus,
) -> tuple[Agent, Agent]:
    """Seed an earlier owner and a later, different-miner copy of the SAME bytes.

    The copy is a fresh UPLOADED submission, so it is claimable and the claim
    runs the cross-miner duplicate precheck against the owner.
    """
    sha256 = uuid4().hex * 2
    created = datetime.now(UTC) - timedelta(days=2)
    owner = Agent(
        agent_id=uuid4(),
        miner_hotkey="5HK-owner",
        name="original",
        sha256=sha256,
        status=owner_status,
        created_at=created,
    )
    owner.screening_policy_version = SCREENING_POLICY_VERSION
    duplicate = Agent(
        agent_id=uuid4(),
        miner_hotkey="5HK-copycat",
        name="copy",
        sha256=sha256,
        status=AgentStatus.UPLOADED,
        created_at=created + timedelta(days=1),
    )
    async with session.begin():
        session.add(owner)
        session.add(duplicate)
    return owner, duplicate


# A real screener finding, as opposed to the platform-raised exhaustion
# sentinel. The two are NOT interchangeable: only a screener finding is "for
# cause", so every for-cause test must state which one it seeds.
_SCREENER_FINDING_REASON_CODE = "source-review"


async def _add_quarantine(
    session: AsyncSession,
    agent: Agent,
    *,
    status: str,
    resolution: str | None = None,
    reason_code: str = _SCREENER_FINDING_REASON_CODE,
) -> None:
    """Attach one quarantine row (plus the attempt its FK requires) to an agent."""
    at = datetime.now(UTC) - timedelta(days=1)
    async with session.begin():
        attempt = ScreeningAttempt(
            attempt_id=uuid4(),
            agent_id=agent.agent_id,
            screener_hotkey=_SCREENER,
            policy_version=SCREENING_POLICY_VERSION,
            status="quarantined",
            started_at=at,
            deadline=at,
            finished_at=at,
            public_reason="held for review",
            reason_code=reason_code,
        )
        session.add(attempt)
        await session.flush()
        session.add(
            ScreeningQuarantine(
                quarantine_id=uuid4(),
                agent_id=agent.agent_id,
                attempt_id=attempt.attempt_id,
                screener_hotkey=_SCREENER,
                policy_version=SCREENING_POLICY_VERSION,
                manifest_digest="a" * 64,
                finding_digest=None,
                reason_code=reason_code,
                evidence=None,
                finding=None,
                status=status,
                resolved_at=None if resolution is None else at,
                resolved_by=None if resolution is None else "operator",
                resolution=resolution,
                resolution_reason=None if resolution is None else "operator decision",
            )
        )


async def _add_operator_clear(
    session: AsyncSession,
    agent: Agent,
    *,
    resolution: str,
    resolved_at: datetime,
) -> None:
    """Record the successful operator decision that grants a fresh budget."""
    async with session.begin():
        attempt = ScreeningAttempt(
            attempt_id=uuid4(),
            agent_id=agent.agent_id,
            screener_hotkey=_SCREENER,
            policy_version=SCREENING_POLICY_VERSION,
            status="quarantined",
            started_at=resolved_at - timedelta(minutes=1),
            deadline=resolved_at - timedelta(minutes=1),
            finished_at=resolved_at - timedelta(minutes=1),
            public_reason="Screening was inconclusive repeatedly",
            reason_code="repeatedly-inconclusive",
        )
        session.add(attempt)
        await session.flush()
        session.add(
            ScreeningQuarantine(
                quarantine_id=uuid4(),
                agent_id=agent.agent_id,
                attempt_id=attempt.attempt_id,
                screener_hotkey=_SCREENER,
                policy_version=SCREENING_POLICY_VERSION,
                manifest_digest="d" * 64,
                finding_digest=None,
                reason_code="repeatedly-inconclusive",
                evidence=None,
                finding=None,
                status="resolved",
                created_at=resolved_at - timedelta(minutes=1),
                resolved_at=resolved_at,
                resolved_by="operator",
                resolution=resolution,
                resolution_reason="operator cleared the hold",
            )
        )


def _claimed_duplicate(
    claimed: list[tuple[Agent, ScreeningAttempt, object]], agent: Agent
) -> tuple[ScreeningAttempt, object]:
    """Return the (attempt, duplicate_of) the claim produced for ``agent``."""
    for claimed_agent, attempt, duplicate_of in claimed:
        if claimed_agent.agent_id == agent.agent_id:
            return attempt, duplicate_of
    raise AssertionError("agent was not claimed")


async def _claim(
    session: AsyncSession,
    *,
    limit: int = 10,
    review_settings_binding: tuple[int, str, str, str] | None = None,
    now: datetime | None = None,
) -> list:
    async with session.begin():
        return await claim_screening_attempts(
            session,
            screener_hotkey=_SCREENER,
            now=now or datetime.now(UTC),
            ttl=timedelta(minutes=45),
            limit=limit,
            review_settings_binding=review_settings_binding,
        )


def _heartbeat(
    *,
    instance_id: str,
    now: datetime,
    state: str = "polling",
    active_agent_id=None,
    screener_hotkey: str = _SCREENER,
) -> ScreenerHeartbeat:
    return ScreenerHeartbeat(
        screener_hotkey=screener_hotkey,
        instance_id=instance_id,
        software_version="0.21.0",
        protocol_version=4,
        policy_version=SCREENING_POLICY_VERSION,
        state=state,
        active_agent_id=active_agent_id,
        first_seen_at=now - timedelta(days=1),
        reported_at=now - timedelta(seconds=5),
        seen_at=now - timedelta(seconds=5),
        signature="ab" * 64,
    )


def _targon_build(
    *,
    agent: Agent,
    attempt: ScreeningAttempt,
    status: str = "running",
) -> SubmissionImageBuild:
    return SubmissionImageBuild(
        build_id=uuid4(),
        agent_id=agent.agent_id,
        attempt_id=attempt.attempt_id,
        environment="prod",
        artifact_sha256=agent.sha256,
        image_ref=f"ditto-screen/{agent.agent_id}-{attempt.attempt_id}:latest",
        output_key=f"remote-builds/{attempt.attempt_id}/image.tar",
        status=status,
        provider="targon",
        runtime_status="pending",
    )


async def test_orphaned_attempt_parks_for_an_operator_retry(
    session: AsyncSession,
) -> None:
    """A worker can drop an attempt for artifact-reachable reasons (#2449)."""
    now = datetime.now(UTC)
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey="5HK-orphan-parks",
        name="orphan-parks",
        sha256=uuid4().hex * 2,
        status=AgentStatus.SCREENING,
    )
    agent.screening_policy_version = SCREENING_POLICY_VERSION
    orphan = ScreeningAttempt(
        attempt_id=uuid4(),
        agent_id=agent.agent_id,
        screener_hotkey=_SCREENER,
        policy_version=SCREENING_POLICY_VERSION,
        status="running",
        started_at=now - timedelta(minutes=10),
        deadline=now + timedelta(minutes=35),
    )
    async with session.begin():
        session.add_all([agent, orphan, _heartbeat(instance_id="screener-a", now=now)])

    assert await _claim(session, now=now) == []
    assert orphan.status == "failed"
    assert orphan.reason_code == "worker-lease-orphaned"
    assert orphan.public_reason is not None
    assert "manual retry required" in orphan.public_reason
    assert agent.status == AgentStatus.SCREENING_FAILED

    later = now + timedelta(hours=2)
    assert await _claim(session, now=later) == []
    assert agent.status == AgentStatus.SCREENING_FAILED
    assert (
        agent.agent_id not in (await plan_infra_retries(session, now=later)).decisions
    )


def _sweep_candidate(
    *, name: str, now: datetime, deadline: datetime, screener_hotkey: str = _SCREENER
) -> tuple[Agent, ScreeningAttempt]:
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey=f"5HK-{name}",
        name=name,
        sha256=uuid4().hex * 2,
        status=AgentStatus.SCREENING,
    )
    attempt = ScreeningAttempt(
        attempt_id=uuid4(),
        agent_id=agent.agent_id,
        screener_hotkey=screener_hotkey,
        policy_version=SCREENING_POLICY_VERSION,
        status="running",
        started_at=now - timedelta(minutes=20),
        deadline=deadline,
    )
    return agent, attempt


async def test_lease_sweep_fails_overdue_orphans_before_expiring_the_rest(
    session: AsyncSession,
) -> None:
    now = datetime.now(UTC)
    orphan_agent, orphan = _sweep_candidate(
        name="overdue-orphan", now=now, deadline=now - timedelta(minutes=1)
    )
    active_agent, active = _sweep_candidate(
        name="overdue-active", now=now, deadline=now - timedelta(minutes=1)
    )
    async with session.begin():
        session.add_all(
            [
                orphan_agent,
                active_agent,
                orphan,
                active,
                _heartbeat(instance_id="idle-worker", now=now),
                _heartbeat(
                    instance_id="busy-worker",
                    now=now,
                    state="screening",
                    active_agent_id=active_agent.agent_id,
                ),
            ]
        )

    async with session.begin():
        assert await sweep_screening_leases(
            session, now=now, screener_hotkey=_SCREENER
        ) == (1, 1)

    assert orphan.status == "failed"
    assert orphan.reason_code == "worker-lease-orphaned"
    # Positive liveness evidence never orphans an attempt; once overdue it
    # still fails closed as an expiry.
    assert active.status == "expired"
    assert orphan_agent.status == AgentStatus.SCREENING_FAILED
    assert active_agent.status == AgentStatus.SCREENING_FAILED


@pytest.mark.parametrize(
    ("screener_hotkey", "expected"), [(_SCREENER, (1, 0)), (None, (2, 0))]
)
async def test_lease_sweep_orphans_one_hotkey_or_every_running_hotkey(
    session: AsyncSession,
    screener_hotkey: str | None,
    expected: tuple[int, int],
) -> None:
    now = datetime.now(UTC)
    other = "5GOtherScreenerHotkeyForSweepTests000000000000000"
    own_agent, own = _sweep_candidate(
        name="own-orphan", now=now, deadline=now + timedelta(minutes=30)
    )
    other_agent, foreign = _sweep_candidate(
        name="other-orphan",
        now=now,
        deadline=now + timedelta(minutes=30),
        screener_hotkey=other,
    )
    async with session.begin():
        session.add_all(
            [
                own_agent,
                other_agent,
                own,
                foreign,
                _heartbeat(instance_id="own-worker", now=now),
                _heartbeat(instance_id="other-worker", now=now, screener_hotkey=other),
            ]
        )

    async with session.begin():
        assert (
            await sweep_screening_leases(
                session, now=now, screener_hotkey=screener_hotkey
            )
            == expected
        )

    assert own.status == "failed"
    assert foreign.status == ("failed" if screener_hotkey is None else "running")


async def test_polling_pet_does_not_orphan_in_flight_targon_kaniko(
    session: AsyncSession,
) -> None:
    """Platform-attested Targon screens must survive leftover GCE heartbeats.

    ``ditto-screener-prod`` is slated for deletion. Until then it still
    heartbeats ``polling`` on the shared hotkey and would otherwise fail
    Kaniko leases every five minutes.
    """
    now = datetime.now(UTC)
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey="5HK-targon-kaniko",
        name="targon-kaniko",
        sha256=uuid4().hex * 2,
        status=AgentStatus.SCREENING,
    )
    attempt = ScreeningAttempt(
        attempt_id=uuid4(),
        agent_id=agent.agent_id,
        screener_hotkey=_SCREENER,
        policy_version=SCREENING_POLICY_VERSION,
        status="running",
        started_at=now - timedelta(minutes=10),
        deadline=now + timedelta(minutes=60),
        build_only=True,
    )
    async with session.begin():
        session.add_all(
            [
                agent,
                attempt,
                _targon_build(agent=agent, attempt=attempt),
                _heartbeat(instance_id="ditto-screener-prod", now=now),
            ]
        )

    claimed = await _claim(session, limit=4, now=now)

    assert claimed == []
    assert attempt.status == "running"


async def _add_provider_backoff_attempts(
    session: AsyncSession,
    agent: Agent,
    count: int,
    *,
    base: datetime,
    reason_code: str = "targon-runtime-unavailable",
) -> None:
    """Seed terminal ``failed`` provider-backoff attempts, one per lease cycle."""
    async with session.begin():
        for index in range(count):
            started = base + timedelta(minutes=70 * index)
            session.add(
                ScreeningAttempt(
                    attempt_id=uuid4(),
                    agent_id=agent.agent_id,
                    screener_hotkey=_SCREENER,
                    policy_version=SCREENING_POLICY_VERSION,
                    status="failed",
                    started_at=started,
                    deadline=started + timedelta(minutes=70),
                    finished_at=started + timedelta(minutes=13),
                    public_reason=("Targon runtime smoke did not admit this archive"),
                    reason_code=reason_code,
                )
            )


async def _add_peer_pass(session: AsyncSession, *, finished_at: datetime) -> None:
    """Seed a different agent whose attempt PASSED at ``finished_at``."""
    peer = Agent(
        agent_id=uuid4(),
        miner_hotkey=f"5HK-peer-{uuid4().hex[:8]}",
        name=f"peer-{uuid4().hex[:8]}",
        sha256=uuid4().hex * 2,
        status=AgentStatus.SCORED,
    )
    peer.screening_policy_version = SCREENING_POLICY_VERSION
    async with session.begin():
        session.add(peer)
        session.add(
            ScreeningAttempt(
                attempt_id=uuid4(),
                agent_id=peer.agent_id,
                screener_hotkey=_SCREENER,
                policy_version=SCREENING_POLICY_VERSION,
                status="passed",
                started_at=finished_at - timedelta(minutes=12),
                deadline=finished_at + timedelta(minutes=58),
                finished_at=finished_at,
            )
        )


async def _seed_agent_at_policy(
    session: AsyncSession, *, status: AgentStatus, policy_version: int
) -> Agent:
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey="5HK-requeue",
        name="stale-policy-agent",
        sha256=uuid4().hex * 2,
        status=status,
    )
    agent.screening_policy_version = policy_version
    async with session.begin():
        session.add(agent)
    return agent


async def _activate_current_era(session: AsyncSession) -> None:
    """The durable authority: the era screening asks agents to hold a dataset for.

    Nothing below is about a particular benchmark -- these tests ask whether a
    stuck EVALUATING agent is re-claimed -- so the transition used to be the
    arbitrary v2 -> v4. ``benchmark_rollout_desired_floor`` refuses a rollout
    aimed under MIN_SCOREABLE_BENCH_VERSION now, so it is the real v6 -> v7 one.
    """
    now = datetime.now(UTC)
    async with session.begin():
        session.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=_ACTIVE_VERSION - 1,
                desired_version=_ACTIVE_VERSION,
                status="activated",
                cohort_size=5,
                created_at=now - timedelta(hours=1),
                activated_at=now,
            )
        )


def _complete_screened_image(agent: Agent) -> None:
    agent.screened_image_sha256 = "ab" * 32
    agent.screened_image_size_bytes = 4096
    agent.screened_image_id = "sha256:" + "cd" * 32
    agent.screened_image_ref = "registry/agent:screened"
    agent.screened_image_upload_id = uuid4()
    agent.screened_image_verified_at = datetime.now(UTC)


async def test_policy_bump_still_requeues_current_era_agent(
    session: AsyncSession,
) -> None:
    """An agent submitted inside the active era still rescreens after a bump."""
    await _activate_current_era(session)
    # created_at defaults to now, after the activated rollout's boundary.
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey="5HK-stale-current-era",
        name="stale-current-era",
        sha256=uuid4().hex * 2,
        status=AgentStatus.EVALUATING,
    )
    agent.screening_policy_version = SCREENING_POLICY_VERSION - 1
    _complete_screened_image(agent)
    async with session.begin():
        session.add(agent)

    claimed = await _claim(session)

    assert agent.agent_id in {claimed_agent.agent_id for claimed_agent, _, _ in claimed}
    refreshed = await session.get(Agent, agent.agent_id)
    assert refreshed is not None and refreshed.status == AgentStatus.SCREENING


async def test_expiries_after_release_still_exhaust(session: AsyncSession) -> None:
    """Release resets historical failures, but it is not a permanent bypass."""
    await _activate_current_era(session)
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey="5HK-new-expiries-after-release",
        name="new-expiries-after-release",
        sha256=uuid4().hex * 2,
        status=AgentStatus.EVALUATING,
    )
    agent.screening_policy_version = SCREENING_POLICY_VERSION
    async with session.begin():
        session.add(agent)

    released_at = datetime.now(UTC) - timedelta(hours=5)
    await _add_operator_clear(
        session,
        agent,
        resolution="release",
        resolved_at=released_at,
    )
    await _add_expired_attempts(
        session,
        agent,
        MAX_SCREENING_EXPIRIES,
        base=released_at + timedelta(minutes=5),
    )

    claimed = await _claim(session)

    assert agent.agent_id not in {a.agent_id for a, _, _ in claimed}
    refreshed = await session.get(Agent, agent.agent_id)
    assert refreshed is not None
    # An infrastructure park, not a hold: no quarantine row, no review event.
    assert refreshed.status == AgentStatus.SCREENING_FAILED
    assert refreshed.screening_reason_code == "repeatedly-inconclusive"
    parked = await session.scalar(
        select(ScreeningAttempt).where(
            ScreeningAttempt.agent_id == agent.agent_id,
            ScreeningAttempt.reason_code == "repeatedly-inconclusive",
            ScreeningAttempt.status == "failed",
        )
    )
    assert parked is not None and parked.artifact_sha256 is None
    assert (
        await session.scalar(
            select(ScreeningQuarantine).where(
                ScreeningQuarantine.agent_id == agent.agent_id,
                ScreeningQuarantine.status == "active",
            )
        )
        is None
    )


@contextmanager
def _due_activation(*, rescreen_scored: bool):
    """Publish a due activation to the process-global snapshot, then restore it.

    These tests call the query builders directly, so nothing refreshes the
    snapshot that ``claim_screening_attempts`` reads. Set it by hand and always
    put the floor back: it is module state shared by every later test.
    """
    update_effective_screener_policy(
        SCREENING_FLOOR_POLICY_VERSION + 1, rescreen_scored=rescreen_scored
    )
    try:
        yield
    finally:
        update_effective_screener_policy(
            SCREENING_FLOOR_POLICY_VERSION, rescreen_scored=False
        )


def _scored_agent(*, hotkey: str, name: str, created_at: datetime | None = None):
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey=hotkey,
        name=name,
        sha256=uuid4().hex * 2,
        status=AgentStatus.SCORED,
        **({"created_at": created_at} if created_at is not None else {}),
    )
    agent.screening_policy_version = SCREENING_FLOOR_POLICY_VERSION
    _complete_screened_image(agent)
    return agent


async def test_expired_scored_policy_release_pauses_without_removing_the_score(
    session: AsyncSession,
) -> None:
    """An expired canary is a checkpoint pause, not a board-wide retry."""
    now = datetime.now(UTC)
    agent = _scored_agent(hotkey="5HK-scored-expired", name="scored-expired")
    async with session.begin():
        activation = ScreenerPolicyActivation(
            parent_revision=0,
            target_policy_version=SCREENING_FLOOR_POLICY_VERSION + 1,
            activate_at=now - timedelta(minutes=2),
            rescreen_scored=True,
            reason="release one scored policy canary that will expire",
            actor="test",
        )
        session.add_all((agent, activation))
        await session.flush()
        attempt = ScreeningAttempt(
            attempt_id=uuid4(),
            agent_id=agent.agent_id,
            screener_hotkey=_SCREENER,
            policy_version=SCREENING_FLOOR_POLICY_VERSION + 1,
            status="running",
            started_at=now - timedelta(minutes=50),
            deadline=now - timedelta(minutes=5),
        )
        session.add(attempt)
        await session.flush()
        session.add(
            ScoredPolicyRescreenRelease(
                release_id=uuid4(),
                activation_revision=activation.revision,
                target_policy_version=SCREENING_FLOOR_POLICY_VERSION + 1,
                agent_id=agent.agent_id,
                position=1,
                state="running",
                attempt_id=attempt.attempt_id,
                actor="test",
                reason="release one scored policy canary that will expire",
            )
        )

    async with session.begin():
        assert await expire_screening_attempts(session, now=now) == 1

    refreshed = await session.get(Agent, agent.agent_id)
    assert refreshed is not None and refreshed.status == AgentStatus.SCORED
    release = await session.scalar(
        select(ScoredPolicyRescreenRelease).where(
            ScoredPolicyRescreenRelease.agent_id == agent.agent_id
        )
    )
    assert release is not None and release.state == "paused"


async def test_expired_lease_is_typed_without_changing_the_expiry_count(
    session: AsyncSession,
) -> None:
    now = datetime.now(UTC)
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey="5HK-lease-expired",
        name="lease-expired",
        sha256=uuid4().hex * 2,
        status=AgentStatus.SCREENING,
    )
    canary = _scored_agent(hotkey="5HK-canary-expired", name="canary-expired")
    attempt, canary_attempt = (
        ScreeningAttempt(
            attempt_id=uuid4(),
            agent_id=owner.agent_id,
            screener_hotkey=_SCREENER,
            policy_version=SCREENING_POLICY_VERSION,
            status="running",
            started_at=now - timedelta(minutes=75),
            deadline=now - timedelta(minutes=5),
            reason_code=reason_code,
        )
        for owner, reason_code in ((agent, None), (canary, POLICY_ONLY_RESCREEN_REASON))
    )
    async with session.begin():
        session.add_all((agent, canary))
        await session.flush()
        session.add_all((attempt, canary_attempt))

    async with session.begin():
        assert await expire_screening_attempts(session, now=now) == 2

    assert attempt.status == "expired"
    assert attempt.public_reason == "Screening lease expired"
    assert attempt.reason_code == LEASE_EXPIRED_REASON_CODE
    assert agent.status == AgentStatus.SCREENING_FAILED
    assert agent.screening_reason == "Screening lease expired"
    assert agent.screening_reason_code == LEASE_EXPIRED_REASON_CODE
    # A claim-time execution mode survives the expiry.
    assert canary_attempt.status == "expired"
    assert canary_attempt.reason_code == POLICY_ONLY_RESCREEN_REASON
    assert canary.status == AgentStatus.SCORED
    assert canary.screening_reason_code is None
    async with session.begin():
        assert await _inconclusive_attempt_count(session, agent_id=agent.agent_id) == 1


async def test_scheduled_rescreen_does_not_requeue_unadmitted_historical_scored(
    session: AsyncSession,
) -> None:
    """The scored rescreen lane honours the same era boundary as the stale lane.

    At activation the entire scored field goes stale in one step. Without the
    admission gate that is every historical row on the board enqueued at once,
    for a rescreen the validator allocator would never lease anyway — the
    failure ``test_policy_bump_does_not_requeue_unadmitted_historical_agent``
    already pins for EVALUATING.
    """
    now = datetime.now(UTC)
    agent = _scored_agent(
        hotkey="5HK-scored-historical",
        name="scored-historical",
        created_at=now - timedelta(days=30),
    )
    async with session.begin():
        session.add(agent)
    await _activate_current_era(session)

    with _due_activation(rescreen_scored=True):
        claimed = await _claim(session)

    assert agent.agent_id not in {a.agent_id for a, _, _ in claimed}
    refreshed = await session.get(Agent, agent.agent_id)
    assert refreshed is not None and refreshed.status == AgentStatus.SCORED


_NORMAL_BINDING = (1, "worker-instance-1", "*", "a" * 64)


async def _seed_canary_posture(
    session: AsyncSession,
    *,
    scope: str = "*",
    settings: ScreenerReviewSettings | None = None,
    omit_legacy_l3_field: bool = False,
) -> ScreenerReviewSettingsRevision:
    settings = settings or ScreenerReviewSettings(
        mode="enforce", l3_enabled=True, adjudicator_mode="enforce"
    )
    stored = settings.model_dump(mode="json")
    if omit_legacy_l3_field:
        stored.pop("l3_enabled")
    row = ScreenerReviewSettingsRevision(
        parent_revision=0,
        scope=scope,
        settings=stored,
        checksum=review_settings_checksum(settings),
        reason="claim a pinned adjudicator canary without blocking other work",
        actor="test",
    )
    async with session.begin():
        session.add(row)
    return row


async def _seed_canary_retry_and_fresh_upload(
    session: AsyncSession, revision: int
) -> tuple[Agent, ScreeningRetryOverride, Agent]:
    held = await _seed_failed_agent_with_age(
        session, name="pinned-canary", age=timedelta(days=1)
    )
    await _add_expired_attempts(session, held, 1)
    override = await _authorize_latest_retry(
        session, held, force_full_review=True, review_settings_revision=revision
    )
    fresh = Agent(
        agent_id=uuid4(),
        miner_hotkey="5HK-fresh-behind-canary",
        name="fresh-behind-canary",
        sha256=uuid4().hex * 2,
        status=AgentStatus.UPLOADED,
    )
    async with session.begin():
        session.add(fresh)
    return held, override, fresh


async def test_legacy_canary_posture_uses_the_l3_model_default(
    session: AsyncSession,
) -> None:
    posture = await _seed_canary_posture(session, omit_legacy_l3_field=True)
    held, _, _ = await _seed_canary_retry_and_fresh_upload(session, posture.revision)

    claimed = await _claim(session, limit=1, review_settings_binding=_NORMAL_BINDING)

    assert [agent.agent_id for agent, _, _ in claimed] == [held.agent_id]


async def _seed_double_check_posture(
    session: AsyncSession, *, mode: str = "enforce"
) -> ScreenerReviewSettingsRevision:
    settings = ScreenerReviewSettings(
        mode=mode,  # type: ignore[arg-type]
        l2_model="openai/gpt-5.6-sol",
        l2_fallback_models=("openai/gpt-5.6-terra",),
        l2_always_escalate=True,
        timeout_seconds=900,
        max_steps=20,
        policy_manifest_profile="l1_l2",
    )
    row = ScreenerReviewSettingsRevision(
        parent_revision=0,
        scope=INTEGRITY_DOUBLE_CHECK_SCOPE,
        settings=settings.model_dump(mode="json"),
        checksum=review_settings_checksum(settings),
        reason="stronger top-five posture",
        actor="test",
    )
    async with session.begin():
        session.add(row)
    return row


async def _seed_double_check_hold(
    session: AsyncSession, *, name: str, trigger: str | None = "integrity_double_check"
) -> Agent:
    """A top-five row that already passed its full pre-score deep screen."""
    now = datetime.now(UTC)
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey=f"5HK-{name}",
        name=name,
        sha256=uuid4().hex * 2,
        status=AgentStatus.ATH_PENDING_REVIEW,
    )
    provenance: dict[str, object] = {"review_kind": "deferred_source_review"}
    if trigger is not None:
        provenance["trigger"] = trigger
    async with session.begin():
        session.add(agent)
        await session.flush()
        session.add(
            ScreeningAttempt(
                attempt_id=uuid4(),
                agent_id=agent.agent_id,
                screener_hotkey=_SCREENER,
                policy_version=SCREENING_POLICY_VERSION,
                status="passed",
                started_at=now - timedelta(days=1),
                deadline=now - timedelta(days=1) + timedelta(minutes=45),
                finished_at=now - timedelta(days=1) + timedelta(minutes=20),
                build_only=trigger is None,
                reason_code=(
                    "deferred-mechanical-admission" if trigger is None else None
                ),
            )
        )
        session.add(
            AthReview(
                review_id=uuid4(),
                agent_id=agent.agent_id,
                status="pending",
                opened_at=now - timedelta(minutes=1),
                original_reason="integrity double-check",
                original_policy_version=SCREENING_POLICY_VERSION,
                original_evidence={"previous_status": AgentStatus.SCORED.value},
                algorithm_provenance=provenance,
            )
        )
    return agent


async def test_double_check_hold_is_not_claimed_without_a_worker_binding(
    session: AsyncSession,
) -> None:
    """Lanes that cannot bind a posture (legacy workers, Targon) leave it alone."""
    await _seed_double_check_posture(session)
    held = await _seed_double_check_hold(session, name="unbound")

    assert held.agent_id not in {
        claimed_agent.agent_id for claimed_agent, _, _ in await _claim(session)
    }


# has_claimable_screening_work is the advisory read report-only canaries yield
# to. It must never report work a production claim from the same worker would
# not select, or an open node holds its canaries indefinitely. Each case asks
# the read, then dry-runs the real claim and rolls it back.
async def _claimable_and_claimed(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    review_settings_binding: tuple[int, str, str, str] | None = None,
) -> tuple[bool, list[UUID]]:
    now = datetime.now(UTC)
    async with session_maker() as reader:
        claimable = await has_claimable_screening_work(
            reader,
            now=now,
            netuid=118,
        )
    async with session_maker() as claimer:
        transaction = await claimer.begin()
        try:
            claimed = await claim_screening_attempts(
                claimer,
                screener_hotkey=_SCREENER,
                now=now,
                ttl=timedelta(minutes=45),
                limit=10,
                review_settings_binding=review_settings_binding,
            )
            claimed_ids = [agent.agent_id for agent, _, _ in claimed]
        finally:
            await transaction.rollback()
    return claimable, claimed_ids
