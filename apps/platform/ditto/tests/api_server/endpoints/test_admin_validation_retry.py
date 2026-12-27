"""Regression coverage for audited validator-infrastructure recovery."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
)

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.generator import GeneratorCompetitionSettings
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_server.dependencies import get_session
from ditto.api_server.generator_competition import settings_checksum
from ditto.db.models import (
    Agent,
    BenchmarkDataset,
    BenchmarkRollout,
    BenchmarkRolloutMember,
    ConfirmationBundle,
    ConfirmationBundleSettingsRevision,
    ConfirmationBundleTicket,
    GeneratorCompetitionSettingsRevision,
    ProviderOutageCircuit,
    Score,
    ScoreAuditEntry,
    ValidatorHeartbeat,
    ValidatorLeaseAudit,
    ValidatorQueueReinstatement,
    ValidatorQueueWithdrawal,
    ValidatorRetryRecovery,
    ValidatorSlotSettingsRevision,
    ValidatorTicket,
)
from ditto.db.queries.audit import (
    EVENT_SCORE_RETEST_RELEASED,
    EVENT_SCORE_RETEST_REQUESTED,
)
from ditto.db.queries.benchmark_rollout import MIN_SCOREABLE_BENCH_VERSION
from ditto.db.queries.score_retests import activate_next_score_retest
from ditto.db.queries.tickets import (
    MAX_ATTEMPTS_PER_VERSION,
    issue_ticket,
    ticket_attempt_cap,
)
from ditto.tests.legacy_era import retired_era_writes_allowed
from ditto_screening_protocol.bench_v9 import (
    V9_SCORE_CONTRACT_MANIFEST_SHA256,
    V9_SCORE_CONTRACT_REVISION,
)

_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_TOKEN}", "X-Admin-Actor": "operator"}
_T0 = datetime(2026, 7, 18, 12, tzinfo=UTC)
# Robust against the CI wall clock the endpoint reads via datetime.now(UTC):
# _PAST is always behind it, _FUTURE always ahead.
_PAST = _T0 - timedelta(hours=1)
_FUTURE = datetime(2099, 1, 1, tzinfo=UTC)
# The era the queue serves throughout this file. It used to be
# ``DEFAULT_BENCH_VERSION`` (2), which was never a statement about v2 -- it was
# "whatever era this fleet is on", and on an empty database that constant is
# also what ``active_bench_version`` answers, so the two lined up for free.
#
# They no longer can: v2 is retired, so no ticket may be issued and no score
# recorded under it. Every fixture here moves to the floor instead, and
# ``_activate_current_era`` below records the activation that makes the ledger
# agree -- the same pairing production has, just stated explicitly.
_BENCH_VERSION = MIN_SCOREABLE_BENCH_VERSION


@pytest.fixture
def retry_engine(engine: AsyncEngine) -> AsyncEngine:
    """Local alias for the root Postgres ``engine``."""
    return engine


@pytest.fixture
def retry_maker(
    retry_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(retry_engine, expire_on_commit=False)


def _install(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_TOKEN)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


async def _activate_current_era(session: AsyncSession) -> None:
    """Record the activation that puts the ledger's authority at ``_BENCH_VERSION``.

    With no rollout row at all, ``active_bench_version`` falls back to
    ``DEFAULT_BENCH_VERSION`` (2) -- an era nothing may be written under any
    more. Several answers here are computed against that authority: the
    reinstatement gate refuses a ticket whose era is no longer active, and the
    score-outlier scan reports only the era it scanned. Without this row those
    would compare live v7 fixtures against a v2 authority and refuse work that
    is in fact current.

    Idempotent, because a test seeds several submissions and only one rollout
    row may hold a given transition.
    """
    existing = await session.scalar(
        select(BenchmarkRollout.rollout_id).where(
            BenchmarkRollout.desired_version == _BENCH_VERSION
        )
    )
    if existing is not None:
        return
    session.add(
        BenchmarkRollout(
            rollout_id=uuid4(),
            from_version=_BENCH_VERSION - 1,
            desired_version=_BENCH_VERSION,
            status="activated",
            cohort_size=5,
            created_at=_T0 - timedelta(days=7),
            activated_at=_T0 - timedelta(days=6),
        )
    )


async def _seed(
    maker: async_sessionmaker[AsyncSession],
    *,
    score_count: int = 0,
    bench_version: int = _BENCH_VERSION,
    composites: list[float] | None = None,
    ticket_count: int = 4,
    miner_hotkey: str = "5Miner",
) -> UUID:
    agent_id = uuid4()
    # Each call seeds an *independent* submission, so it needs its own identity:
    # ``agents_hotkey_name_version_key`` makes (miner_hotkey, name, version)
    # unique, and several tests here seed two or three agents. The name used to
    # be the constant "valid-agent", which only worked because that constraint
    # used to carry ``.ddl_if(dialect="postgresql")`` in ditto/db/models.py and
    # so was never created under SQLite's ``create_all``. No assertion in this
    # file reads the name this helper generates.
    #
    # A ``bench_version`` under the floor is only ever asked for by the two
    # tests whose subject IS a closed era, and those rows are the grandfathered
    # kind production still holds, so the floor is lifted just long enough to
    # write them and restored immediately.
    async with maker() as session, AsyncExitStack() as stack:
        if bench_version < MIN_SCOREABLE_BENCH_VERSION:
            await stack.enter_async_context(retired_era_writes_allowed(session))
        async with session.begin():
            await _activate_current_era(session)
            session.add(
                Agent(
                    agent_id=agent_id,
                    miner_hotkey=miner_hotkey,
                    name=f"valid-agent-{agent_id.hex[:8]}",
                    version=1,
                    sha256=agent_id.hex * 2,
                    status=AgentStatus.EVALUATING,
                    screening_policy_version=SCREENING_POLICY_VERSION,
                    created_at=_T0 - timedelta(days=1),
                    # A leasable submission in the current era is a screened one.
                    # The v2 contract this file used to run under required neither a
                    # verified image nor a versioned dataset, so a bare agent row was
                    # enough; every contract from v3 on requires both, and without
                    # them ``issue_ticket`` correctly answers "no job for you" and
                    # the eviction/reinstatement tests below lose their subject.
                    screened_image_sha256="a" * 64,
                    screened_image_size_bytes=1024,
                    screened_image_id="sha256:" + "b" * 64,
                    screened_image_ref=f"ditto-screen/{agent_id}:latest",
                    screened_image_upload_id=uuid4(),
                    screened_image_verified_at=_T0 - timedelta(hours=6),
                )
            )
            session.add(
                BenchmarkDataset(
                    agent_id=agent_id,
                    bench_version=bench_version,
                    seed=7,
                    sha256="d" * 64,
                    run_size="full",
                )
            )
            for index in range(ticket_count):
                hotkey = f"validator-{index}"
                status = (
                    TicketStatus.SCORED if index < score_count else TicketStatus.EXPIRED
                )
                session.add(
                    ValidatorTicket(
                        agent_id=agent_id,
                        validator_hotkey=hotkey,
                        status=status,
                        issued_at=_T0 - timedelta(hours=3 - index / 10),
                        deadline=_T0 - timedelta(hours=2 - index / 10),
                        bench_version=bench_version,
                        attempt_count=(
                            1
                            if status == TicketStatus.SCORED
                            else MAX_ATTEMPTS_PER_VERSION
                        ),
                        manual_retry_grants=0,
                        retry_after=_T0 - timedelta(hours=1),
                    )
                )
                if status == TicketStatus.SCORED:
                    session.add(
                        Score(
                            agent_id=agent_id,
                            bench_version=bench_version,
                            validator_hotkey=hotkey,
                            run_id=f"run-{index}",
                            seed=7,
                            composite=(composites or [0.7] * score_count)[index],
                            tool_mean=0.7,
                            memory_mean=0.7,
                            median_ms=100,
                            n=114,
                            generated_at=_T0 - timedelta(hours=1),
                        )
                    )
    return agent_id


async def _set_v9_score_contract(
    maker: async_sessionmaker[AsyncSession],
    *,
    agent_id: UUID,
    validator_hotkey: str = "validator-0",
    revision: str | None,
    manifest_sha256: str | None,
    rollout_mode: str | None,
    factor_bps: int = 10_000,
    model_use: dict[str, object] | None = None,
) -> None:
    async with maker() as session, session.begin():
        score = await session.get(Score, (agent_id, 9, validator_hotkey))
        assert score is not None
        score.details = {
            "v9_base": {
                "score_contract": {
                    "revision": revision,
                    "manifest_sha256": manifest_sha256,
                },
                "score_gates": {
                    "rollout_mode": rollout_mode,
                    **({"model_use": model_use} if model_use is not None else {}),
                },
                "semantic_gate_factor_bps": factor_bps,
            }
        }


async def _seed_online_heartbeat(
    maker: async_sessionmaker[AsyncSession], *, hotkey: str
) -> None:
    now = datetime.now(UTC)
    async with maker() as session, session.begin():
        session.add(
            ValidatorHeartbeat(
                validator_hotkey=hotkey,
                software_version="0.42.15",
                protocol_version=16,
                code_digest="d" * 64,
                state="polling",
                first_seen_at=now,
                reported_at=now,
                seen_at=now,
                signature="ab" * 64,
            )
        )


async def test_untargeted_retry_cannot_replay_as_targeted(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    agent_id = await _seed(retry_maker, score_count=2)
    await _seed_online_heartbeat(retry_maker, hotkey="validator-2")
    _install(app, retry_maker)
    detail = await _detail(client, agent_id)
    payload = {
        "request_id": str(uuid4()),
        "expected_snapshot": detail["snapshot"],
        "reason": "Recover the final quorum slot after infrastructure correction",
    }
    response = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/retry",
        json=payload,
        headers=_HEADERS,
    )
    assert response.status_code == 200
    assert response.json()["recovery"]["granted_validator_hotkeys"] == ["validator-2"]
    replay = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/retry-targeted",
        json={**payload, "target_validator_hotkey": "validator-2"},
        headers=_HEADERS,
    )
    assert replay.status_code == 409


async def test_many_operator_grants_do_not_block_fresh_audited_recovery(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Audit history never becomes a lifetime ban on guarded recovery."""
    agent_id = await _seed(retry_maker, score_count=2)
    await _seed_online_heartbeat(retry_maker, hotkey="validator-2")
    _install(app, retry_maker)
    async with retry_maker() as session, session.begin():
        for index in range(20):
            session.add(
                ValidatorRetryRecovery(
                    recovery_id=uuid4(),
                    agent_id=agent_id,
                    actor="operator",
                    reason=f"prior verified infrastructure recovery {index}",
                    expected_snapshot=f"prior-snapshot-{index}",
                    score_count=2,
                    bench_version=_BENCH_VERSION,
                    ticket_snapshot=[],
                    granted_validator_hotkeys=["validator-2"],
                    created_at=_T0 - timedelta(days=20 - index),
                )
            )

    detail = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}", headers=_HEADERS
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["recovery_allowed"] is True

    granted = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/retry",
        headers=_HEADERS,
        json={
            "request_id": str(uuid4()),
            "expected_snapshot": detail.json()["snapshot"],
            "reason": "Fresh verified validator infrastructure recovery",
        },
    )
    assert granted.status_code == 200, granted.text
    assert granted.json()["recovery"]["granted_validator_hotkeys"] == ["validator-2"]

    after = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}", headers=_HEADERS
    )
    assert after.status_code == 200, after.text
    assert len(after.json()["recoveries"]) == 21
    assert after.json()["automatic_retry_available"] is True
    assert after.json()["recovery_allowed"] is False
    assert after.json()["blocking_reason"] == (
        "operator-authorized validator retry is queued"
    )
    by_hotkey = {
        ticket["validator_hotkey"]: ticket for ticket in after.json()["tickets"]
    }
    assert by_hotkey["validator-2"]["retry_budget_exhausted"] is False
    assert by_hotkey["validator-3"]["retry_budget_exhausted"] is True

    listing = await client.get("/api/v1/admin/validation-retries", headers=_HEADERS)
    assert listing.status_code == 200, listing.text
    listed = next(
        item
        for item in listing.json()["submissions"]
        if item["agent_id"] == str(agent_id)
    )
    assert listed["retry_state"] == "retry_available"

    async with retry_maker() as session, session.begin():
        ticket = await issue_ticket(
            session,
            validator_hotkey="validator-2",
            now=datetime.now(UTC) + timedelta(seconds=1),
            ttl=timedelta(minutes=90),
            bench_version=_BENCH_VERSION,
        )
    assert ticket is not None and ticket.agent_id == agent_id
    assert ticket.attempt_count == MAX_ATTEMPTS_PER_VERSION + 1
    assert ticket.manual_retry_grants == 1


async def test_withdraw_fails_closed_when_snapshot_moves_or_ticket_is_active(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    agent_id = await _seed(retry_maker)
    _install(app, retry_maker)
    stale = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/withdraw",
        headers=_HEADERS,
        json={
            "request_id": str(uuid4()),
            "expected_snapshot": "0" * 64,
            "reason": "Three validator scoring failures exhausted every retry budget",
            "confirmation": "REMOVE FROM VALIDATOR QUEUE",
        },
    )
    assert stale.status_code == 409

    async with retry_maker() as session, session.begin():
        ticket = await session.get(
            ValidatorTicket, (agent_id, _BENCH_VERSION, "validator-0")
        )
        assert ticket is not None
        ticket.status = TicketStatus.ISSUED
        ticket.deadline = _FUTURE
    detail = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}", headers=_HEADERS
    )
    assert detail.json()["withdrawal_allowed"] is False
    denied = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/withdraw",
        headers=_HEADERS,
        json={
            "request_id": str(uuid4()),
            "expected_snapshot": detail.json()["snapshot"],
            "reason": "Three validator scoring failures exhausted every retry budget",
            "confirmation": "REMOVE FROM VALIDATOR QUEUE",
        },
    )
    assert denied.status_code == 409


_EVICT_CONFIRMATION = "EVICT LIVE VALIDATOR LEASES"
_EVICT_REASON = "mnemox-v55 hangs every lease and reports nothing; freeing the fleet"


async def _seed_live_lease(
    maker: async_sessionmaker[AsyncSession],
    agent_id: UUID,
    *,
    validator_hotkey: str = "validator-0",
    slot_id: str = "slot-0",
    bench_version: int = _BENCH_VERSION,
    purpose: TicketPurpose = TicketPurpose.CANONICAL_QUORUM,
) -> datetime:
    """Seat the 2026-07-27 signature: a live 90-minute lease that never reported.

    No heartbeat, no progress, no ``fail_job`` — exactly the shape that the
    automatic liveness gate must (correctly) refuse to act on, and therefore
    exactly the shape an operator eviction has to be able to end anyway.
    """
    issued_at = datetime.now(UTC) - timedelta(minutes=20)
    deadline = issued_at + timedelta(minutes=90)
    async with maker() as session, AsyncExitStack() as stack:
        # A lease in a closed era can no longer be created -- that is the whole
        # point of the ticket trigger. One test below needs exactly that lease
        # to have existed before the floor landed, so it is written the same way
        # production's in-flight sub-v7 leases were: with the floor lifted, and
        # restored before anything under test runs.
        if bench_version < MIN_SCOREABLE_BENCH_VERSION:
            await stack.enter_async_context(retired_era_writes_allowed(session))
        async with session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    validator_hotkey=validator_hotkey,
                    slot_id=slot_id,
                    status=TicketStatus.ISSUED,
                    purpose=purpose,
                    purpose_revision=1,
                    issued_at=issued_at,
                    deadline=deadline,
                    bench_version=bench_version,
                    attempt_count=1,
                )
            )
    return deadline


async def _seed_capacity_heartbeat(
    maker: async_sessionmaker[AsyncSession],
    agent_id: UUID,
    *,
    progress: dict[str, object] | None,
    validator_hotkey: str = "validator-0",
    slot_id: str = "slot-0",
) -> None:
    """A protocol-16 heartbeat that announces the slot as claimed.

    ``progress=None`` is v16's honest negative — leased, nothing to report — the
    report that makes "occupied but not progressing" an observation instead of an
    inference (ditto-subnet#274 / ditto-platform#499).
    """
    now = datetime.now(UTC)
    async with maker() as session, session.begin():
        session.add(
            ValidatorHeartbeat(
                validator_hotkey=validator_hotkey,
                software_version="0.35.0",
                protocol_version=16,
                code_digest="d" * 64,
                state="running_benchmark",
                first_seen_at=now,
                reported_at=now,
                seen_at=now,
                signature="ab" * 64,
                benchmark_capacity={
                    "configured_slots": 1,
                    "healthy_slots": [slot_id],
                    "admission": "accepting",
                    "active": [
                        {
                            "slot_id": slot_id,
                            "agent_id": str(agent_id),
                            "bench_version": _BENCH_VERSION,
                            "progress": progress,
                            "healthy": True,
                        }
                    ],
                },
            )
        )


async def test_evict_records_what_the_platform_could_see_about_the_slot(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Protocol 16 turns "hung" from an inference into an observation.

    A v16 validator announces a claimed slot immediately and leaves ``progress``
    null until it has something to say, so the platform can now positively see
    *occupied and not progressing* — the shape a hang produces, and the shape the
    automatic gate still (correctly) refuses to act on for pre-v16 reporters.
    The eviction proceeds either way; what changes is what the audit row claims.
    """
    for index, (progress, expected) in enumerate(
        (
            (None, "operator_evicted_occupied_not_progressing"),
            (
                {
                    "stage": "running_benchmark",
                    "completed": 12,
                    "total": 114,
                    "ticket_deadline": _FUTURE.isoformat(),
                },
                "operator_evicted_occupied_progressing",
            ),
        )
    ):
        # Each iteration needs its own validator: a heartbeat row is keyed by
        # hotkey, and the two cases describe different fleet states.
        hotkey = f"validator-{index}"
        agent_id = await _seed(
            retry_maker, ticket_count=0, miner_hotkey=f"5Miner{index}"
        )
        await _seed_live_lease(retry_maker, agent_id, validator_hotkey=hotkey)
        await _seed_capacity_heartbeat(
            retry_maker, agent_id, progress=progress, validator_hotkey=hotkey
        )
        _install(app, retry_maker)

        detail = await client.get(
            f"/api/v1/admin/validation-retries/{agent_id}", headers=_HEADERS
        )
        response = await client.post(
            f"/api/v1/admin/validation-retries/{agent_id}/evict",
            headers=_HEADERS,
            json={
                "request_id": str(uuid4()),
                "expected_snapshot": detail.json()["snapshot"],
                "reason": _EVICT_REASON,
                "confirmation": _EVICT_CONFIRMATION,
            },
        )
        assert response.status_code == 200, response.text

        async with retry_maker() as session:
            audits = list(
                (
                    await session.scalars(
                        select(ValidatorLeaseAudit).where(
                            ValidatorLeaseAudit.agent_id == agent_id
                        )
                    )
                ).all()
            )
        assert len(audits) == 1
        assert audits[0].reason == expected
        assert audits[0].evidence["protocol_version"] == 16
        assert audits[0].evidence["reported_agent_id"] == str(agent_id)

        # The revocation is readable through the audit surface #498 shipped,
        # filtered by the action that distinguishes it from an inferred one.
        feed = await client.get(
            "/api/v1/admin/lease-revocations",
            headers=_HEADERS,
            params={"agent_id": str(agent_id), "action": "operator_evicted"},
        )
        assert feed.status_code == 200, feed.text
        assert feed.json()["total"] == 1
        assert feed.json()["revocations"][0]["reason"] == expected


async def test_evict_interlocks_reject_a_mismatched_or_malformed_call(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    agent_id = await _seed(retry_maker, ticket_count=0)
    await _seed_live_lease(retry_maker, agent_id)
    _install(app, retry_maker)
    detail = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}", headers=_HEADERS
    )
    snapshot = detail.json()["snapshot"]

    def _payload(**overrides: object) -> dict[str, object]:
        base: dict[str, object] = {
            "request_id": str(uuid4()),
            "expected_snapshot": snapshot,
            "reason": _EVICT_REASON,
            "confirmation": _EVICT_CONFIRMATION,
        }
        base.update(overrides)
        return base

    stale = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/evict",
        headers=_HEADERS,
        json=_payload(expected_snapshot="0" * 64),
    )
    assert stale.status_code == 409
    assert "validation state changed" in stale.text

    # The removal route's phrase must never authorize an eviction: it is the one
    # confusion that would let an operator destroy live runs believing they were
    # tidying up dead ones.
    wrong_phrase = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/evict",
        headers=_HEADERS,
        json=_payload(confirmation="REMOVE FROM VALIDATOR QUEUE"),
    )
    assert wrong_phrase.status_code == 422

    for malformed in (
        _payload(expected_snapshot="not-a-snapshot"),
        _payload(reason="short"),
    ):
        response = await client.post(
            f"/api/v1/admin/validation-retries/{agent_id}/evict",
            headers=_HEADERS,
            json=malformed,
        )
        assert response.status_code == 422, response.text

    no_actor = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/evict",
        headers={"Authorization": _HEADERS["Authorization"]},
        json=_payload(),
    )
    assert no_actor.status_code == 422
    unauthorized = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/evict", json=_payload()
    )
    assert unauthorized.status_code == 401

    # Nothing above may have touched the lease.
    async with retry_maker() as session:
        ticket = await session.get(
            ValidatorTicket, (agent_id, _BENCH_VERSION, "validator-0")
        )
    assert ticket is not None and ticket.status == TicketStatus.ISSUED


_REINSTATE_CONFIRMATION = "REINSTATE TO VALIDATOR QUEUE"
_REINSTATE_REASON = (
    "source review found no hang primitives; freeing the fleet was not a verdict"
)


async def _detail(client: httpx.AsyncClient, agent_id: UUID) -> dict:
    response = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}", headers=_HEADERS
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _evict(client: httpx.AsyncClient, agent_id: UUID) -> httpx.Response:
    body = await _detail(client, agent_id)
    return await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/evict",
        headers=_HEADERS,
        json={
            "request_id": str(uuid4()),
            "expected_snapshot": body["snapshot"],
            "reason": _EVICT_REASON,
            "confirmation": _EVICT_CONFIRMATION,
        },
    )


async def _reinstate(
    client: httpx.AsyncClient, agent_id: UUID, **overrides: object
) -> httpx.Response:
    body = await _detail(client, agent_id)
    payload: dict[str, object] = {
        "request_id": str(uuid4()),
        "expected_snapshot": body["snapshot"],
        "reason": _REINSTATE_REASON,
        "confirmation": _REINSTATE_CONFIRMATION,
    }
    payload.update(overrides)
    return await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/reinstate",
        headers=_HEADERS,
        json=payload,
    )


async def test_reinstatement_interlocks_reject_a_wrong_phrase_or_stale_snapshot(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Symmetric with the eviction route, including the phrase confusion.

    Three operator actions now write this table and each rejects the others'
    confirmation phrase, so no operator can reverse an eviction while believing
    they are taking one, or the other way round.
    """
    agent_id = await _seed(retry_maker, ticket_count=0)
    await _seed_live_lease(retry_maker, agent_id)
    _install(app, retry_maker)
    assert (await _evict(client, agent_id)).status_code == 200

    stale = await _reinstate(client, agent_id, expected_snapshot="0" * 64)
    assert stale.status_code == 409
    assert "validation state changed" in stale.text

    for phrase in (_EVICT_CONFIRMATION, "REMOVE FROM VALIDATOR QUEUE"):
        wrong = await _reinstate(client, agent_id, confirmation=phrase)
        assert wrong.status_code == 422, wrong.text

    for malformed in (
        {"expected_snapshot": "not-a-snapshot"},
        {"reason": "short"},
    ):
        response = await _reinstate(client, agent_id, **malformed)
        assert response.status_code == 422, response.text

    body = await _detail(client, agent_id)
    payload = {
        "request_id": str(uuid4()),
        "expected_snapshot": body["snapshot"],
        "reason": _REINSTATE_REASON,
        "confirmation": _REINSTATE_CONFIRMATION,
    }
    no_actor = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/reinstate",
        headers={"Authorization": _HEADERS["Authorization"]},
        json=payload,
    )
    assert no_actor.status_code == 422
    unauthorized = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/reinstate", json=payload
    )
    assert unauthorized.status_code == 401

    # Nothing above may have reversed the eviction.
    async with retry_maker() as session:
        removals = list(
            (
                await session.scalars(
                    select(ValidatorQueueWithdrawal).where(
                        ValidatorQueueWithdrawal.agent_id == agent_id
                    )
                )
            ).all()
        )
        reinstatements = list(
            (
                await session.scalars(
                    select(ValidatorQueueReinstatement).where(
                        ValidatorQueueReinstatement.agent_id == agent_id
                    )
                )
            ).all()
        )
    assert len(removals) == 1 and removals[0].reinstated_at is None
    assert reinstatements == []


async def test_reinstatement_replays_idempotently_and_refuses_a_second_reversal(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    agent_id = await _seed(retry_maker, ticket_count=0)
    await _seed_live_lease(retry_maker, agent_id)
    _install(app, retry_maker)
    assert (await _evict(client, agent_id)).status_code == 200

    body = await _detail(client, agent_id)
    payload = {
        "request_id": str(uuid4()),
        "expected_snapshot": body["snapshot"],
        "reason": _REINSTATE_REASON,
        "confirmation": _REINSTATE_CONFIRMATION,
    }
    first = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/reinstate",
        headers=_HEADERS,
        json=payload,
    )
    assert first.status_code == 200, first.text
    replay = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/reinstate",
        headers=_HEADERS,
        json=payload,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["idempotent"] is True
    assert replay.json()["reinstatement"] == first.json()["reinstatement"]

    # A fresh request id against an already-reversed removal is a conflict, and
    # a reused id carrying different evidence is refused outright.
    again = await _reinstate(client, agent_id)
    assert again.status_code == 409
    assert "removal has already been reinstated" in again.text
    forged = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/reinstate",
        headers=_HEADERS,
        json={**payload, "reason": "a different reason entirely, same request id"},
    )
    assert forged.status_code == 409
    assert "request id already used" in forged.text

    async with retry_maker() as session:
        reinstatements = list(
            (
                await session.scalars(
                    select(ValidatorQueueReinstatement).where(
                        ValidatorQueueReinstatement.agent_id == agent_id
                    )
                )
            ).all()
        )
    assert len(reinstatements) == 1


async def test_reinstatement_allows_a_withdrawal_but_refuses_a_closed_era(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A withdrawal is reversible, but a closed-era removal remains inert.

    Reinstating a withdrawal restores eligibility without attempt budget; the
    ordinary retry route remains the separately audited way to make its
    exhausted ticket leaseable. No validator is ever issued a ticket for a
    closed era, so that case is still refused rather than accepted as a no-op.
    """
    withdrawn = await _seed(retry_maker)
    _install(app, retry_maker)
    body = await _detail(client, withdrawn)
    removed = await client.post(
        f"/api/v1/admin/validation-retries/{withdrawn}/withdraw",
        headers=_HEADERS,
        json={
            "request_id": str(uuid4()),
            "expected_snapshot": body["snapshot"],
            "reason": "Three validator scoring failures exhausted every retry budget",
            "confirmation": "REMOVE FROM VALIDATOR QUEUE",
        },
    )
    assert removed.status_code == 200, removed.text
    body = await _detail(client, withdrawn)
    assert body["reinstatement_allowed"] is True
    assert body["reinstatement_blocking_reason"] is None
    restored = await _reinstate(client, withdrawn)
    assert restored.status_code == 200, restored.text
    assert restored.json()["eviction"]["evicted_validator_hotkeys"] == []
    body = await _detail(client, withdrawn)
    assert body["withdrawal"]["reinstated_at"] is not None
    assert body["recovery_allowed"] is True
    retried = await client.post(
        f"/api/v1/admin/validation-retries/{withdrawn}/retry",
        headers=_HEADERS,
        json={
            "request_id": str(uuid4()),
            "expected_snapshot": body["snapshot"],
            "reason": "Verified validator infrastructure failure after withdrawal",
        },
    )
    assert retried.status_code == 200, retried.text

    # An eviction taken in a superseded era: the queue has moved on, so there is
    # nothing to come back to.
    old_era = _BENCH_VERSION - 1
    stale = await _seed(
        retry_maker, ticket_count=0, bench_version=old_era, miner_hotkey="5StaleMiner"
    )
    await _seed_live_lease(retry_maker, stale, bench_version=old_era)
    assert (await _evict(client, stale)).status_code == 200
    body = await _detail(client, stale)
    assert body["reinstatement_allowed"] is False
    assert body["reinstatement_blocking_reason"] == (
        f"benchmark era v{old_era} is no longer active "
        f"(the queue is now serving v{_BENCH_VERSION})"
    )
    closed = await _reinstate(client, stale)
    assert closed.status_code == 409
    assert "no longer active" in closed.text

    async with retry_maker() as session:
        record = await session.scalar(
            select(ValidatorQueueWithdrawal).where(
                ValidatorQueueWithdrawal.agent_id == stale
            )
        )
    assert record is not None and record.reinstated_at is None


async def test_replace_one_validators_score_and_reissue_same_ticket(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    agent_id = await _seed(retry_maker, score_count=3)
    _install(app, retry_maker)
    async with retry_maker() as session, session.begin():
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        agent.status = AgentStatus.SCORED
        ticket = await session.get(
            ValidatorTicket, (agent_id, _BENCH_VERSION, "validator-1")
        )
        assert ticket is not None
        ticket.purpose = TicketPurpose.CONTINUAL_RETEST

    detail = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-1",
        headers=_HEADERS,
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["replacement_allowed"] is True
    request_id = uuid4()
    payload = {
        "request_id": str(request_id),
        "expected_snapshot": detail.json()["snapshot"],
        "expected_run_id": "run-1",
        "reason": "Validator relay failure made this accepted score untrustworthy",
    }
    response = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-1/replace-score",
        headers=_HEADERS,
        json=payload,
    )
    assert response.status_code == 200, response.text
    assert response.json()["preserved_score_count"] == 3
    assert response.json()["original_run_id"] == "run-1"

    replay = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-1/replace-score",
        headers=_HEADERS,
        json=payload,
    )
    assert replay.status_code == 200
    assert replay.json()["idempotent"] is True

    async with retry_maker() as session:
        agent = await session.get(Agent, agent_id)
        scores = list(
            (
                await session.scalars(select(Score).where(Score.agent_id == agent_id))
            ).all()
        )
        ticket = await session.get(
            ValidatorTicket, (agent_id, _BENCH_VERSION, "validator-1")
        )
        audit = await session.scalar(
            select(ScoreAuditEntry).where(
                ScoreAuditEntry.agent_id == agent_id,
                ScoreAuditEntry.event == EVENT_SCORE_RETEST_REQUESTED,
            )
        )
    assert agent is not None and agent.status == AgentStatus.SCORED
    assert {score.validator_hotkey for score in scores} == {
        "validator-0",
        "validator-1",
        "validator-2",
    }
    assert ticket is not None and ticket.status == TicketStatus.ISSUED
    assert ticket.purpose == TicketPurpose.CANONICAL_QUORUM
    assert ticket.attempt_count == 2
    assert audit is not None
    assert audit.payload["actor"] == "operator"
    assert audit.payload["reason"] == payload["reason"]
    assert audit.payload["run_id"] == "run-1"
    assert audit.payload["preserved_score"]["composite"] == 0.7
    assert audit.payload["preserved_score"]["bench_version"] == (_BENCH_VERSION)

    pending = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-1",
        headers=_HEADERS,
    )
    assert pending.json()["replacement_pending"] is True
    assert pending.json()["replacement_allowed"] is False

    release = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-1/release-ticket",
        headers=_HEADERS,
        json={
            "request_id": str(uuid4()),
            "expected_snapshot": pending.json()["snapshot"],
            "expected_deadline": pending.json()["ticket_deadline"],
            "reason": "Operator released the re-test after validator evidence cleared",
        },
    )
    assert release.status_code == 200, release.text
    assert release.json()["status"] == "scored"
    async with retry_maker() as session:
        ticket = await session.get(
            ValidatorTicket, (agent_id, _BENCH_VERSION, "validator-1")
        )
        released = await session.scalar(
            select(ScoreAuditEntry).where(
                ScoreAuditEntry.agent_id == agent_id,
                ScoreAuditEntry.event == EVENT_SCORE_RETEST_RELEASED,
            )
        )
    assert ticket is not None and ticket.status == TicketStatus.SCORED
    assert released is not None


async def test_replace_score_fails_closed_on_run_change_or_busy_validator(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    agent_id = await _seed(retry_maker, score_count=1)
    other_agent_id = await _seed(retry_maker)
    _install(app, retry_maker)
    detail = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-0",
        headers=_HEADERS,
    )
    wrong_run = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-0/replace-score",
        headers=_HEADERS,
        json={
            "request_id": str(uuid4()),
            "expected_snapshot": detail.json()["snapshot"],
            "expected_run_id": "different-run",
            "reason": "Verified validator infrastructure failure changed the result",
        },
    )
    assert wrong_run.status_code == 409

    async with retry_maker() as session, session.begin():
        other = await session.get(
            ValidatorTicket,
            (other_agent_id, _BENCH_VERSION, "validator-0"),
        )
        assert other is not None
        other.status = TicketStatus.ISSUED
        other.deadline = datetime.now(UTC) + timedelta(minutes=30)
    blocked = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-0",
        headers=_HEADERS,
    )
    assert blocked.status_code == 200
    assert blocked.json()["replacement_allowed"] is False
    assert blocked.json()["blocking_reason"] == (
        "validator is currently assigned to another submission"
    )


async def test_replacement_detail_reports_queued_and_active_retests_consistently(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A queued re-test must not read as "no request" while also blocking one."""
    agent_id = await _seed(retry_maker, score_count=3, composites=[0.12, 0.81, 0.83])
    busy_agent = await _seed(retry_maker)
    async with retry_maker() as session, session.begin():
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        agent.status = AgentStatus.SCORED
        busy = await session.get(
            ValidatorTicket, (busy_agent, _BENCH_VERSION, "validator-0")
        )
        assert busy is not None
        busy.status = TicketStatus.ISSUED
        busy.deadline = datetime.now(UTC) + timedelta(minutes=30)
    await _seed_capable_heartbeat(retry_maker, hotkey="validator-0")
    _install(app, retry_maker)
    url = f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-0"

    none = (await client.get(url, headers=_HEADERS)).json()
    assert none["replacement_pending"] is False
    assert none["replacement_queued"] is False
    assert none["replacement_request_id"] is None
    assert none["blocking_reason"] == (
        "validator is currently assigned to another submission"
    )

    request_id = uuid4()
    reason = "Validator relay failure made this accepted score untrustworthy"
    queued_response = await client.post(
        "/api/v1/admin/validation-retries/validators/validator-0/queue-score-retests",
        headers=_HEADERS,
        json={
            "reason": reason,
            "items": [
                {
                    "agent_id": str(agent_id),
                    "request_id": str(request_id),
                    "expected_snapshot": none["snapshot"],
                    "expected_run_id": "run-0",
                }
            ],
        },
    )
    assert queued_response.status_code == 200, queued_response.text
    assert queued_response.json()["queued"] == 1

    queued = (await client.get(url, headers=_HEADERS)).json()
    assert queued["replacement_pending"] is False
    assert queued["replacement_queued"] is True
    assert queued["replacement_request_id"] == str(request_id)
    assert queued["replacement_reason"] == reason
    assert queued["replacement_actor"] == "operator"
    assert queued["replacement_allowed"] is False
    assert queued["blocking_reason"] == (
        "replacement re-test is already queued behind current validator work"
    )

    async with retry_maker() as session, session.begin():
        busy = await session.get(
            ValidatorTicket, (busy_agent, _BENCH_VERSION, "validator-0")
        )
        assert busy is not None
        busy.status = TicketStatus.SCORED
        promoted = await activate_next_score_retest(
            session,
            validator_hotkey="validator-0",
            now=datetime.now(UTC),
            supports_version=lambda version: version == _BENCH_VERSION,
        )
        assert promoted is not None and promoted.agent_id == agent_id

    active = (await client.get(url, headers=_HEADERS)).json()
    assert active["replacement_pending"] is True
    assert active["replacement_queued"] is False
    assert active["replacement_request_id"] == str(request_id)
    assert active["replacement_reason"] == reason
    assert active["replacement_actor"] == "operator"
    assert active["replacement_allowed"] is False
    assert active["blocking_reason"] == (
        "replacement ticket is already issued and pending a score"
    )


async def test_v9_contract_retest_preview_is_exact_and_includes_evaluating_agents(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    shadow = await _seed(retry_maker, score_count=2, bench_version=9, ticket_count=2)
    missing = await _seed(retry_maker, score_count=1, bench_version=9, ticket_count=1)
    current = await _seed(retry_maker, score_count=1, bench_version=9, ticket_count=1)
    await _set_v9_score_contract(
        retry_maker,
        agent_id=shadow,
        revision="v9-base-shadow-calibration-v1",
        manifest_sha256="5" * 64,
        rollout_mode="shadow",
        factor_bps=0,
    )
    await _set_v9_score_contract(
        retry_maker,
        agent_id=shadow,
        validator_hotkey="validator-1",
        revision=V9_SCORE_CONTRACT_REVISION,
        manifest_sha256=V9_SCORE_CONTRACT_MANIFEST_SHA256,
        rollout_mode="enforce",
    )
    # A score with no v9_base at all is also a mismatch; it cannot be treated
    # as current merely because its ordinary composite is positive.
    await _set_v9_score_contract(
        retry_maker,
        agent_id=current,
        revision=V9_SCORE_CONTRACT_REVISION,
        manifest_sha256=V9_SCORE_CONTRACT_MANIFEST_SHA256,
        rollout_mode="enforce",
        factor_bps=0,
    )
    async with retry_maker() as session, session.begin():
        missing_agent = await session.get(Agent, missing)
        assert missing_agent is not None
        missing_agent.status = AgentStatus.SCORED
    _install(app, retry_maker)

    response = await client.get("/api/v1/admin/v9-contract-retests", headers=_HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["required_revision"] == V9_SCORE_CONTRACT_REVISION
    assert body["required_manifest_sha256"] == V9_SCORE_CONTRACT_MANIFEST_SHA256
    assert body["required_rollout_mode"] == "enforce"
    assert body["count"] == 2
    by_agent = {item["agent_id"]: item for item in body["items"]}
    assert set(by_agent) == {str(shadow), str(missing)}
    assert by_agent[str(shadow)]["agent_status"] == "evaluating"
    assert by_agent[str(shadow)]["observed_rollout_mode"] == "shadow"
    assert by_agent[str(shadow)]["semantic_gate_factor_bps"] == 0
    assert by_agent[str(shadow)]["queue_allowed"] is True
    assert by_agent[str(missing)]["observed_revision"] is None
    assert str(current) not in by_agent


async def test_lists_only_unambiguous_finalized_score_outliers(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    low_id = await _seed(retry_maker, score_count=3, composites=[0.12, 0.81, 0.83])
    high_id = await _seed(retry_maker, score_count=3, composites=[0.68, 0.70, 0.96])
    broad_id = await _seed(retry_maker, score_count=3, composites=[0.20, 0.50, 0.80])
    async with retry_maker() as session, session.begin():
        for agent_id in (low_id, high_id, broad_id):
            agent = await session.get(Agent, agent_id)
            assert agent is not None
            agent.status = AgentStatus.SCORED
    _install(app, retry_maker)

    response = await client.get("/api/v1/admin/score-outliers", headers=_HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] == 2
    by_agent = {item["agent_id"]: item for item in body["items"]}
    assert by_agent[str(low_id)]["direction"] == "low"
    assert by_agent[str(low_id)]["outlier"]["validator_hotkey"] == "validator-0"
    assert by_agent[str(high_id)]["direction"] == "high"
    assert by_agent[str(high_id)]["outlier"]["validator_hotkey"] == "validator-2"
    assert str(broad_id) not in by_agent


async def test_score_outlier_scan_reads_the_fleet_in_bulk(
    app: FastAPI,
    retry_engine: AsyncEngine,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Doubling the finalized fleet must not cost a single extra statement.

    The scan used to load each finalized submission on its own — seven round
    trips per agent, including a canonical version that cannot change inside
    one request. At the production fleet size that is thousands of sequential
    queries, and Backroom's score-outlier page gave up before the platform
    answered. Only a statement count catches the regression: a per-agent scan
    returns exactly the same body, just far too late.
    """

    def _record(
        _connection: Any,
        _cursor: Any,
        statement: str,
        _parameters: Any,
        _context: Any,
        _executemany: bool,
    ) -> None:
        statements.append(statement)

    async def _finalize(count: int, composites: list[float]) -> None:
        for _ in range(count):
            agent_id = await _seed(retry_maker, score_count=3, composites=composites)
            async with retry_maker() as session, session.begin():
                agent = await session.get(Agent, agent_id)
                assert agent is not None
                agent.status = AgentStatus.SCORED

    async def _scan() -> tuple[int, int]:
        """Statements the handler runs, and the outliers it reported."""
        statements.clear()
        event.listen(retry_engine.sync_engine, "before_cursor_execute", _record)
        try:
            response = await client.get(
                "/api/v1/admin/score-outliers", headers=_HEADERS
            )
        finally:
            event.remove(retry_engine.sync_engine, "before_cursor_execute", _record)
        assert response.status_code == 200, response.text
        return len(statements), response.json()["count"]

    statements: list[str] = []
    _install(app, retry_maker)
    # One outlier throughout, so the finalized fleet around it is the only
    # thing growing: the per-outlier gate checks are meant to scale with the
    # outliers an operator has to act on, not with every submission ever
    # scored.
    await _finalize(1, [0.12, 0.81, 0.83])
    await _finalize(3, [0.20, 0.50, 0.80])
    small_fleet, small_count = await _scan()
    await _finalize(8, [0.20, 0.50, 0.80])
    large_fleet, large_count = await _scan()

    assert small_count == large_count == 1
    assert large_fleet == small_fleet, (
        f"{small_fleet} statements across 4 finalized agents but {large_fleet} "
        f"across 12: the scan is loading the fleet one submission at a time"
    )


async def _seed_capable_heartbeat(
    maker: async_sessionmaker[AsyncSession], *, hotkey: str
) -> None:
    now = datetime.now(UTC)
    revision = "a" * 40
    components = {
        name: {
            "source_revision": revision if name == "dittobench_api" else "b" * 40,
            "version": "1.3.0" if name == "dittobench_api" else "1.2.0",
            "provenance": "committed_pin",
        }
        for name in (
            "ditto_subnet",
            "dittobench_api",
            "sandbox_docker",
            "model_relay",
            "pylon",
            "ollama",
        )
    }
    async with maker() as session, session.begin():
        session.add(
            ValidatorHeartbeat(
                validator_hotkey=hotkey,
                software_version="1.3.0",
                protocol_version=8,
                code_digest="d" * 64,
                state="polling",
                first_seen_at=now,
                reported_at=now,
                seen_at=now,
                signature="ab" * 64,
                capabilities={
                    "screened_images": True,
                    "require_screened_image": False,
                    "source_build_fallback": True,
                    "full_stack_managed": False,
                    "stack_updater": False,
                    "sandbox_egress_restricted": True,
                    "executor_isolation": "privileged_dind",
                    "scorer_benchmarks": {
                        "status": "fresh_verified",
                        "supported_bench_versions": [_BENCH_VERSION],
                        "observed_at": int(now.timestamp()),
                        "software_version": "1.3.0",
                        "source_revision": revision,
                    },
                },
                stack={
                    "mode": "source",
                    "compose_schema": 1,
                    "release_descriptor_digest": None,
                    "components": components,
                },
            )
        )


# --- fleet-wide stuck list ------------------------------------------------


async def _seed_states(
    maker: async_sessionmaker[AsyncSession],
    *,
    name: str,
    tickets: list[tuple[str, TicketStatus, int, datetime | None]],
    created_offset_hours: float = 24.0,
    agent_status: AgentStatus = AgentStatus.EVALUATING,
    bench_version: int = _BENCH_VERSION,
) -> UUID:
    """Seed one agent with explicit (hotkey, status, attempt_count, retry_after)
    tickets; a SCORED ticket gets a matching score row."""
    agent_id = uuid4()
    async with maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey="5Miner",
                name=name,
                version=1,
                sha256=agent_id.hex * 2,
                status=agent_status,
                screening_policy_version=SCREENING_POLICY_VERSION,
                created_at=_T0 - timedelta(hours=created_offset_hours),
            )
        )
        for index, (hotkey, status, attempt, retry_after) in enumerate(tickets):
            deadline = (
                _T0 + timedelta(hours=1)
                if status == TicketStatus.ISSUED
                else _T0 - timedelta(hours=2, minutes=index)
            )
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    validator_hotkey=hotkey,
                    status=status,
                    issued_at=_T0 - timedelta(hours=3, minutes=index),
                    deadline=deadline,
                    bench_version=bench_version,
                    attempt_count=attempt,
                    manual_retry_grants=0,
                    retry_after=retry_after,
                )
            )
            if status == TicketStatus.SCORED:
                session.add(
                    Score(
                        agent_id=agent_id,
                        bench_version=bench_version,
                        validator_hotkey=hotkey,
                        run_id=f"run-{hotkey}",
                        seed=7,
                        composite=0.7,
                        tool_mean=0.7,
                        memory_mean=0.7,
                        median_ms=100,
                        n=114,
                        generated_at=_T0 - timedelta(hours=1),
                    )
                )
    return agent_id


async def test_list_defaults_to_current_generation_but_can_audit_history(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    current = await _seed(retry_maker, ticket_count=3)
    historical = await _seed(
        retry_maker,
        bench_version=_BENCH_VERSION - 1,
        ticket_count=3,
    )
    _install(app, retry_maker)

    active = await client.get("/api/v1/admin/validation-retries", headers=_HEADERS)
    all_generations = await client.get(
        "/api/v1/admin/validation-retries?generation=all", headers=_HEADERS
    )

    assert active.status_code == 200, active.text
    assert active.json()["generation"] == "active"
    assert active.json()["active_bench_version"] == _BENCH_VERSION
    assert {row["agent_id"] for row in active.json()["submissions"]} == {str(current)}
    assert all_generations.status_code == 200, all_generations.text
    assert all_generations.json()["generation"] == "all"
    assert all_generations.json()["active_bench_version"] == _BENCH_VERSION
    assert {row["agent_id"] for row in all_generations.json()["submissions"]} == {
        str(current),
        str(historical),
    }


async def test_rollout_cohort_recovery_keeps_settled_status_and_history(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A settled rollout agent recovers even after legacy retry-counter churn."""
    agent_id = uuid4()
    rollout_id = uuid4()
    desired_version = _BENCH_VERSION + 1
    async with retry_maker() as session, session.begin():
        await _activate_current_era(session)
        session.add(
            BenchmarkRollout(
                rollout_id=rollout_id,
                from_version=_BENCH_VERSION,
                desired_version=desired_version,
                status="collecting",
                cohort_size=5,
                rescore_cohort_target=5,
                priority_cohort_target=5,
                created_at=_T0,
            )
        )
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey="5RolloutMiner",
                name="settled-rollout-member",
                version=1,
                sha256=agent_id.hex * 2,
                status=AgentStatus.SCORED,
                screening_policy_version=SCREENING_POLICY_VERSION,
                created_at=_T0 - timedelta(days=1),
            )
        )
        session.add(
            BenchmarkRolloutMember(
                rollout_id=rollout_id,
                agent_id=agent_id,
                position=1,
                frozen_miner_hotkey="5RolloutMiner",
                frozen_composite=0.9,
            )
        )
        attempts = [47, 48, 61, 38]
        infra_grants = [3, 5, 4, 0]
        for index in range(4):
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    validator_hotkey=f"rollout-validator-{index}",
                    status=TicketStatus.EXPIRED,
                    issued_at=_T0 - timedelta(hours=3),
                    deadline=_T0 - timedelta(hours=2),
                    bench_version=desired_version,
                    attempt_count=attempts[index],
                    infra_retry_grants=infra_grants[index],
                    retry_after=_PAST,
                )
            )
    _install(app, retry_maker)

    listing = await client.get("/api/v1/admin/validation-retries", headers=_HEADERS)
    assert listing.status_code == 200, listing.text
    item = next(
        row for row in listing.json()["submissions"] if row["agent_id"] == str(agent_id)
    )
    assert item["bench_version"] == desired_version
    assert item["retry_state"] == "exhausted"
    assert item["recovery_allowed"] is True

    response = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/retry",
        headers=_HEADERS,
        json={
            "request_id": str(uuid4()),
            "expected_snapshot": item["snapshot"],
            "reason": "repaired rollout validator infrastructure is serving again",
        },
    )

    assert response.status_code == 200, response.text
    async with retry_maker() as session:
        agent = await session.get(Agent, agent_id)
        tickets = list(
            await session.scalars(
                select(ValidatorTicket)
                .where(ValidatorTicket.agent_id == agent_id)
                .order_by(ValidatorTicket.validator_hotkey)
            )
        )
    assert agent is not None and agent.status == AgentStatus.SCORED
    assert [ticket.manual_retry_grants for ticket in tickets] == [47, 48, 61, 0]
    assert all(
        ticket.attempt_count < ticket_attempt_cap(ticket) for ticket in tickets[:3]
    )
    assert tickets[3].attempt_count >= ticket_attempt_cap(tickets[3])

    async with retry_maker() as session, session.begin():
        rollout = await session.get(BenchmarkRollout, rollout_id)
        assert rollout is not None
        rollout.status = "activated"
        rollout.activated_at = _T0 + timedelta(hours=1)

    closed_detail = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}", headers=_HEADERS
    )
    assert closed_detail.status_code == 200
    assert closed_detail.json()["recovery_allowed"] is False
    assert (
        closed_detail.json()["blocking_reason"]
        == "submission is not waiting for validator scores"
    )
    closed_listing = await client.get(
        "/api/v1/admin/validation-retries", headers=_HEADERS
    )
    assert all(
        row["agent_id"] != str(agent_id) for row in closed_listing.json()["submissions"]
    )


async def _seed_provider_parked_submission(
    maker: async_sessionmaker[AsyncSession], *, circuit_state: str
) -> UUID:
    """ditto-subnet#2087: two accepted scores, third slot parked by the circuit.

    The remaining ticket already spent its one no-fault outage resume, so the
    park charged its budget and left it exhausted with ``provider_outage_parked``.
    """
    agent_id = await _seed_states(
        maker,
        name=f"provider-parked-{circuit_state}",
        tickets=[
            ("val-0", TicketStatus.SCORED, 1, None),
            ("val-1", TicketStatus.SCORED, 1, None),
            ("val-2", TicketStatus.EXPIRED, 3, _PAST),
        ],
    )
    now = datetime.now(UTC)
    async with maker() as session, session.begin():
        ticket = await session.scalar(
            select(ValidatorTicket).where(
                ValidatorTicket.agent_id == agent_id,
                ValidatorTicket.validator_hotkey == "val-2",
            )
        )
        assert ticket is not None
        ticket.manual_retry_grants = 2
        ticket.provider_outage_epoch = None
        ticket.provider_outage_attempted_epoch = uuid4()
        ticket.failure_reason = "infrastructure"
        ticket.failure_detail = "provider_outage_parked"
        ticket.failed_at = ticket.issued_at + timedelta(minutes=4)
        session.add(
            ProviderOutageCircuit(
                provider="openrouter",
                state=circuit_state,
                epoch=uuid4(),
                opened_at=now - timedelta(hours=6),
                retry_at=now + timedelta(minutes=2),
                last_failure_at=(
                    now - timedelta(hours=1)
                    if circuit_state == "closed"
                    else now - timedelta(minutes=1)
                ),
                closed_at=(
                    now - timedelta(minutes=5) if circuit_state == "closed" else None
                ),
                failure_count=41,
                last_status=503,
                last_error_code="upstream_http_503",
                updated_at=now,
            )
        )
    return agent_id


# --- batch retry-grant ----------------------------------------------------


async def _snapshot_of(client: httpx.AsyncClient, agent_id: UUID) -> str:
    detail = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}", headers=_HEADERS
    )
    return detail.json()["snapshot"]


async def test_batch_retry_is_idempotent(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    agent_id = await _seed(retry_maker)
    _install(app, retry_maker)
    payload = {
        "reason": "outage recovery, replayed",
        "items": [
            {
                "agent_id": str(agent_id),
                "request_id": str(uuid4()),
                "expected_snapshot": await _snapshot_of(client, agent_id),
            }
        ],
    }
    first = await client.post(
        "/api/v1/admin/validation-retries/batch-retry", headers=_HEADERS, json=payload
    )
    assert first.json()["results"][0]["status"] == "granted"

    second = await client.post(
        "/api/v1/admin/validation-retries/batch-retry", headers=_HEADERS, json=payload
    )
    assert second.status_code == 200, second.text
    assert second.json()["granted"] == 0
    assert second.json()["results"][0]["status"] == "idempotent"


async def test_batch_retry_rejects_duplicate_agent_ids(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    agent_id = await _seed(retry_maker)
    _install(app, retry_maker)
    snapshot = await _snapshot_of(client, agent_id)
    payload = {
        "reason": "duplicate agents in one batch",
        "items": [
            {
                "agent_id": str(agent_id),
                "request_id": str(uuid4()),
                "expected_snapshot": snapshot,
            },
            {
                "agent_id": str(agent_id),
                "request_id": str(uuid4()),
                "expected_snapshot": snapshot,
            },
        ],
    }
    resp = await client.post(
        "/api/v1/admin/validation-retries/batch-retry", headers=_HEADERS, json=payload
    )
    assert resp.status_code == 422


async def _mark_provider_outage_exhausted(
    maker: async_sessionmaker[AsyncSession],
    *,
    agent_id: UUID,
    validator_hotkey: str,
    attempted_epoch: UUID,
) -> None:
    """Shape a slot the way a second outage park leaves it (ditto-subnet#2087).

    The lease already spent its single no-fault resume in ``attempted_epoch``,
    so the next park charged it: expired, infrastructure-classified, and at its
    attempt cap with no parked epoch left to resume from.
    """
    async with maker() as session, session.begin():
        ticket = await session.get(
            ValidatorTicket, (agent_id, _BENCH_VERSION, validator_hotkey)
        )
        assert ticket is not None
        ticket.failure_reason = "infrastructure"
        ticket.failure_detail = "provider_outage_parked"
        ticket.failed_at = ticket.deadline
        ticket.provider_outage_epoch = None
        ticket.provider_outage_attempted_epoch = attempted_epoch


async def _set_provider_circuit(
    maker: async_sessionmaker[AsyncSession],
    *,
    state: str,
    epoch: UUID,
    last_failure_at: datetime,
) -> None:
    async with maker() as session, session.begin():
        circuit = await session.get(ProviderOutageCircuit, "openrouter")
        if circuit is None:
            circuit = ProviderOutageCircuit(
                provider="openrouter",
                state=state,
                epoch=epoch,
                opened_at=last_failure_at,
                retry_at=last_failure_at + timedelta(minutes=2),
                last_failure_at=last_failure_at,
                failure_count=1,
                last_status=429,
                last_error_code="upstream_http_429",
                updated_at=last_failure_at,
            )
            session.add(circuit)
        circuit.state = state
        circuit.epoch = epoch
        circuit.opened_at = min(circuit.opened_at, last_failure_at)
        circuit.retry_at = last_failure_at + timedelta(minutes=2)
        circuit.last_failure_at = last_failure_at
        circuit.closed_at = (
            last_failure_at + timedelta(minutes=3) if state == "closed" else None
        )
        circuit.probe_kind = None
        circuit.probe_key = None
        circuit.probe_expires_at = None
        circuit.updated_at = last_failure_at


async def test_open_provider_circuit_withholds_retry_whatever_exhausted_the_slot(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    """An open circuit parks the next lease no matter what killed the last one.

    ``park_scoring_leases`` expires every issued ticket and revokes its grant,
    filtering on nothing but the live half-open probe, so while the circuit is
    open a grant cannot be spent safely on any exhausted slot. Once it closes,
    the recovery-window rule narrows back to the slots the outage itself parked.
    """
    agent_id = await _seed(retry_maker, score_count=2, ticket_count=3)
    async with retry_maker() as session, session.begin():
        ticket = await session.get(
            ValidatorTicket, (agent_id, _BENCH_VERSION, "validator-2")
        )
        assert ticket is not None
        ticket.failure_reason = "scoring_error"
        ticket.failure_detail = "harness_timeout"
        ticket.failed_at = ticket.deadline
    _install(app, retry_maker)
    now = datetime.now(UTC)

    await _set_provider_circuit(
        retry_maker, state="open", epoch=uuid4(), last_failure_at=now
    )
    detail = await _detail(client, agent_id)
    assert detail["recovery_allowed"] is False
    assert detail["recommended_action"] is None
    assert detail["provider_outage_blocks_retry"] is True
    assert detail["provider_outage"]["state"] == "open"

    # Closed but still inside the recovery window: this slot was not parked by
    # the circuit and no park is in force, so the ordinary retry path returns.
    await _set_provider_circuit(
        retry_maker,
        state="closed",
        epoch=uuid4(),
        last_failure_at=now - timedelta(minutes=5),
    )
    detail = await _detail(client, agent_id)
    assert detail["provider_outage_blocks_retry"] is False
    assert detail["recommended_action"] == "retry"


async def test_provider_outage_exhaustion_withholds_retry_until_provider_recovers(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Triage must not advertise ``retry`` into a still-failing provider.

    ditto-subnet#2087: Backroom kept returning ``recommended_action=retry`` for
    a slot the provider circuit had just parked, so each grant re-leased into
    the same outage. Operator authority is unchanged (``recovery_allowed``);
    only the recommendation waits, and the outage evidence is on the row.
    """
    agent_id = await _seed(retry_maker, score_count=2, ticket_count=3)
    await _mark_provider_outage_exhausted(
        retry_maker,
        agent_id=agent_id,
        validator_hotkey="validator-2",
        attempted_epoch=uuid4(),
    )
    _install(app, retry_maker)
    epoch = uuid4()
    now = datetime.now(UTC)

    await _set_provider_circuit(
        retry_maker, state="open", epoch=epoch, last_failure_at=now
    )
    detail = await _detail(client, agent_id)
    assert detail["recovery_allowed"] is False
    assert detail["recommended_action"] is None
    assert detail["dominant_failure_code"] is None
    assert detail["provider_outage_blocks_retry"] is True
    assert detail["provider_outage"]["state"] == "open"
    assert detail["provider_outage"]["epoch"] == str(epoch)

    listed = await client.get(
        "/api/v1/admin/validation-retries",
        params={"state": "exhausted"},
        headers=_HEADERS,
    )
    assert listed.status_code == 200, listed.text
    body = listed.json()
    (row,) = [item for item in body["submissions"] if item["agent_id"] == str(agent_id)]
    assert row["retry_state"] == "exhausted"
    assert row["recovery_allowed"] is False
    assert row["recommended_action"] is None
    assert row["provider_outage_blocks_retry"] is True
    assert row["provider_outage"]["state"] == "open"

    # A circuit that just closed after a recent failure is still flapping.
    await _set_provider_circuit(
        retry_maker,
        state="closed",
        epoch=epoch,
        last_failure_at=now - timedelta(minutes=5),
    )
    detail = await _detail(client, agent_id)
    assert detail["provider_outage_blocks_retry"] is True
    assert detail["recommended_action"] is None
    assert detail["recovery_allowed"] is False

    # A provider that has stayed quiet is healthy again: retry is the remedy.
    await _set_provider_circuit(
        retry_maker,
        state="closed",
        epoch=epoch,
        last_failure_at=now - timedelta(hours=6),
    )
    detail = await _detail(client, agent_id)
    assert detail["provider_outage_blocks_retry"] is False
    assert detail["provider_outage"]["state"] == "closed"
    assert detail["recovery_allowed"] is True
    assert detail["recommended_action"] == "retry"


async def test_targeted_final_quorum_retry_is_guarded_audited_and_idempotent(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    agent_id = await _seed(retry_maker, score_count=2)
    await _seed_online_heartbeat(retry_maker, hotkey="validator-2")
    await _seed_online_heartbeat(retry_maker, hotkey="validator-3")
    _install(app, retry_maker)
    detail = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}", headers=_HEADERS
    )
    payload = {
        "request_id": str(uuid4()),
        "expected_snapshot": detail.json()["snapshot"],
        "reason": "Use the compatible validator after verified resource correction",
        "target_validator_hotkey": "validator-3",
    }
    targeted = f"/api/v1/admin/validation-retries/{agent_id}/retry-targeted"
    stale = await client.post(
        targeted, json={**payload, "expected_snapshot": "0" * 64}, headers=_HEADERS
    )
    assert stale.status_code == 409
    bad = await client.post(
        targeted,
        json={**payload, "target_validator_hotkey": "validator-0"},
        headers=_HEADERS,
    )
    assert bad.status_code == 409
    missing = await client.post(
        targeted,
        json={
            key: value
            for key, value in payload.items()
            if key != "target_validator_hotkey"
        },
        headers=_HEADERS,
    )
    assert missing.status_code == 422
    response = await client.post(targeted, json=payload, headers=_HEADERS)
    assert response.status_code == 200
    assert response.json()["recovery"]["granted_validator_hotkeys"] == ["validator-3"]
    replay = await client.post(targeted, json=payload, headers=_HEADERS)
    assert replay.status_code == 200 and replay.json()["idempotent"] is True
    mismatch = await client.post(
        targeted,
        json={**payload, "target_validator_hotkey": "validator-2"},
        headers=_HEADERS,
    )
    assert mismatch.status_code == 409
    untargeted_replay = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/retry",
        json={
            key: value
            for key, value in payload.items()
            if key != "target_validator_hotkey"
        },
        headers=_HEADERS,
    )
    assert untargeted_replay.status_code == 409
    async with retry_maker() as session:
        tickets = list(
            (
                await session.scalars(
                    select(ValidatorTicket)
                    .where(ValidatorTicket.agent_id == agent_id)
                    .order_by(ValidatorTicket.validator_hotkey)
                )
            ).all()
        )
        recoveries = list(
            (
                await session.scalars(
                    select(ValidatorRetryRecovery).where(
                        ValidatorRetryRecovery.agent_id == agent_id
                    )
                )
            ).all()
        )
    assert [ticket.manual_retry_grants for ticket in tickets] == [0, 0, 0, 1]
    assert len(recoveries) == 1 and recoveries[0].actor == "operator"
    assert len(recoveries[0].ticket_snapshot) == 4
    assert recoveries[0].target_validator_hotkey == "validator-3"


@pytest.mark.parametrize(
    ("historical_slot", "occupy_slot0_with_confirmation", "expected_slot"),
    [
        # 3 healthy slots (slot-0..2) with reserved_round_slots=1: slot-2 is
        # reserved for generator rounds, so replace-score must rebind onto slot-0.
        ("slot-2", False, "slot-0"),
        # Historical slot-5 is outside host-memory admission and slot-0 holds a
        # live confirmation bundle: replace-score must pick free non-reserved slot-1.
        ("slot-5", True, "slot-1"),
    ],
)
async def test_replace_score_reassigns_historical_reserved_or_unusable_slot(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
    historical_slot: str,
    occupy_slot0_with_confirmation: bool,
    expected_slot: str,
) -> None:
    agent_id = await _seed(retry_maker, score_count=3)
    _install(app, retry_maker)
    app.state.session_maker = retry_maker
    now = datetime.now(UTC)
    gen_settings = GeneratorCompetitionSettings(
        mode="shadow", validator_rounds_enabled=True
    )

    async with retry_maker() as session, session.begin():
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        agent.status = AgentStatus.SCORED
        ticket = await session.get(
            ValidatorTicket, (agent_id, _BENCH_VERSION, "validator-1")
        )
        assert ticket is not None
        ticket.slot_id = historical_slot
        session.add(
            ValidatorSlotSettingsRevision(
                parent_revision=0,
                scope="*",
                settings={
                    "max_concurrent_slots": 3,
                    "generator_round_reserved_slots": 1,
                    "disk_percent_ceiling": 90,
                    "memory_percent_ceiling": 90,
                    "cpu_percent_ceiling": 0,
                    "resource_block_percent_ceiling": 95,
                    "paused_validator_hotkeys": [],
                },
                checksum="3" * 64,
                reason="3-slot validator with 1 reserved round slot",
                actor="backroom:test",
            )
        )
        session.add(
            GeneratorCompetitionSettingsRevision(
                parent_revision=0,
                scope="*",
                settings=gen_settings.model_dump(mode="json"),
                checksum=settings_checksum(gen_settings),
                reason="enable generator rounds",
                actor="backroom:test",
            )
        )
        session.add(
            ValidatorHeartbeat(
                validator_hotkey="validator-1",
                software_version="0.40.0",
                protocol_version=32,
                code_digest="a" * 64,
                state="idle",
                capabilities={
                    "screened_images": True,
                    "require_screened_image": True,
                    "source_build_fallback": False,
                    "full_stack_managed": True,
                    "stack_updater": True,
                    "sandbox_egress_restricted": True,
                    "executor_isolation": "rootless_dind",
                    "scorer_benchmarks": {
                        "status": "fresh_verified",
                        "supported_bench_versions": [_BENCH_VERSION],
                        "observed_at": 1,
                        "software_version": "1.2.3",
                        "source_revision": "a" * 40,
                        "generator_rounds": True,
                    },
                },
                system_metrics={
                    "cpu_percent": 20,
                    "memory_percent": 30,
                    "disk_percent": 25,
                },
                benchmark_capacity={
                    "configured_slots": 8,
                    "healthy_slots": ["slot-0", "slot-1", "slot-2"],
                    "admission": "accepting",
                    "active": [],
                },
                reported_at=now,
                seen_at=now,
                signature="b" * 128,
            )
        )
        if occupy_slot0_with_confirmation:
            rev = ConfirmationBundleSettingsRevision(
                parent_revision=0,
                scope="*",
                settings={},
                checksum="c" * 64,
                reason="occupy slot-0 for replacement slot selection test",
                actor="backroom:test",
            )
            session.add(rev)
            await session.flush()
            bundle_id = uuid4()
            session.add(
                ConfirmationBundle(
                    bundle_id=bundle_id,
                    artifact_sha256="ef" * 32,
                    bench_version=9,
                    profile_revision="longmemeval-s-native-memory-tools-v2",
                    profile_checksum="d" * 64,
                    settings_revision=rev.revision,
                    settings_checksum=rev.checksum,
                    state="leased",
                )
            )
            await session.flush()
            session.add(
                ConfirmationBundleTicket(
                    ticket_id=uuid4(),
                    bundle_id=bundle_id,
                    validator_hotkey="validator-1",
                    slot_id="slot-0",
                    status="issued",
                    attempt=1,
                    issued_at=now - timedelta(minutes=2),
                    deadline=now + timedelta(minutes=60),
                )
            )
    app.state.validator_slot_settings.invalidate()
    app.state.generator_round_reservation.invalidate()

    detail = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-1",
        headers=_HEADERS,
    )
    assert detail.status_code == 200, detail.text
    response = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-1/replace-score",
        headers=_HEADERS,
        json={
            "request_id": str(uuid4()),
            "expected_snapshot": detail.json()["snapshot"],
            "expected_run_id": "run-1",
            "reason": "Re-test after infra failure without stranding on reserved slot",
        },
    )
    assert response.status_code == 200, response.text

    async with retry_maker() as session:
        reissued = await session.get(
            ValidatorTicket, (agent_id, _BENCH_VERSION, "validator-1")
        )
    assert reissued is not None
    assert reissued.status == TicketStatus.ISSUED
    assert reissued.first_reported_at is None
    assert reissued.slot_id == expected_slot


async def test_replace_score_refuses_reserved_slot_when_non_reserved_slots_occupied(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
) -> None:
    agent_id = await _seed(retry_maker, score_count=3, composites=[0.81, 0.12, 0.83])
    _install(app, retry_maker)
    app.state.session_maker = retry_maker
    now = datetime.now(UTC)
    gen_settings = GeneratorCompetitionSettings(
        mode="shadow", validator_rounds_enabled=True
    )

    async with retry_maker() as session, session.begin():
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        agent.status = AgentStatus.SCORED
        session.add(
            ValidatorSlotSettingsRevision(
                parent_revision=0,
                scope="*",
                settings={
                    "max_concurrent_slots": 3,
                    "generator_round_reserved_slots": 1,
                    "disk_percent_ceiling": 90,
                    "memory_percent_ceiling": 90,
                    "cpu_percent_ceiling": 0,
                    "resource_block_percent_ceiling": 95,
                    "paused_validator_hotkeys": [],
                },
                checksum="4" * 64,
                reason="3-slot validator with 1 reserved round slot",
                actor="backroom:test",
            )
        )
        session.add(
            GeneratorCompetitionSettingsRevision(
                parent_revision=0,
                scope="*",
                settings=gen_settings.model_dump(mode="json"),
                checksum=settings_checksum(gen_settings),
                reason="enable generator rounds",
                actor="backroom:test",
            )
        )
        session.add(
            ValidatorHeartbeat(
                validator_hotkey="validator-1",
                software_version="0.40.0",
                protocol_version=32,
                code_digest="a" * 64,
                state="idle",
                capabilities={
                    "screened_images": True,
                    "require_screened_image": True,
                    "source_build_fallback": False,
                    "full_stack_managed": True,
                    "stack_updater": True,
                    "sandbox_egress_restricted": True,
                    "executor_isolation": "rootless_dind",
                    "scorer_benchmarks": {
                        "status": "fresh_verified",
                        "supported_bench_versions": [_BENCH_VERSION],
                        "observed_at": 1,
                        "software_version": "1.2.3",
                        "source_revision": "a" * 40,
                        "generator_rounds": True,
                    },
                },
                system_metrics={
                    "cpu_percent": 20,
                    "memory_percent": 30,
                    "disk_percent": 25,
                },
                benchmark_capacity={
                    "configured_slots": 8,
                    "healthy_slots": ["slot-0", "slot-1", "slot-2"],
                    "admission": "accepting",
                    "active": [],
                },
                reported_at=now,
                seen_at=now,
                signature="b" * 128,
            )
        )
        rev = ConfirmationBundleSettingsRevision(
            parent_revision=0,
            scope="*",
            settings={},
            checksum="e" * 64,
            reason="occupy both non-reserved slots",
            actor="backroom:test",
        )
        session.add(rev)
        await session.flush()
        for occupied_slot in ("slot-0", "slot-1"):
            bundle_id = uuid4()
            session.add(
                ConfirmationBundle(
                    bundle_id=bundle_id,
                    artifact_sha256=(
                        "11" * 32 if occupied_slot == "slot-0" else "22" * 32
                    ),
                    bench_version=9,
                    profile_revision="longmemeval-s-native-memory-tools-v2",
                    profile_checksum="d" * 64,
                    settings_revision=rev.revision,
                    settings_checksum=rev.checksum,
                    state="leased",
                )
            )
            await session.flush()
            session.add(
                ConfirmationBundleTicket(
                    ticket_id=uuid4(),
                    bundle_id=bundle_id,
                    validator_hotkey="validator-1",
                    slot_id=occupied_slot,
                    status="issued",
                    attempt=1,
                    issued_at=now - timedelta(minutes=2),
                    deadline=now + timedelta(minutes=60),
                )
            )
    app.state.validator_slot_settings.invalidate()
    app.state.generator_round_reservation.invalidate()

    detail = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-1",
        headers=_HEADERS,
    )
    assert detail.status_code == 200, detail.text
    # Even though reserved slot-2 is free, replace-score must return 409 rather
    # than consuming the reserved round slot or colliding with an occupied slot.
    conflict = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-1/replace-score",
        headers=_HEADERS,
        json={
            "request_id": str(uuid4()),
            "expected_snapshot": detail.json()["snapshot"],
            "expected_run_id": "run-1",
            "reason": (
                "Must not steal reserved round slot when non-reserved slots are full"
            ),
        },
    )
    assert conflict.status_code == 409, conflict.text
    assert "no free non-reserved slot" in conflict.json()["message"]

    # Queueing leaves the retest queued instead of activating onto slot-2 or
    # an occupied slot.
    queued = await client.post(
        "/api/v1/admin/validation-retries/validators/validator-1/queue-score-retests",
        headers=_HEADERS,
        json={
            "reason": "Queue while both non-reserved slots are busy",
            "items": [
                {
                    "agent_id": str(agent_id),
                    "request_id": str(uuid4()),
                    "expected_snapshot": detail.json()["snapshot"],
                    "expected_run_id": "run-1",
                }
            ],
        },
    )
    assert queued.status_code == 200, queued.text
    assert queued.json()["activated"] == 0
    assert queued.json()["queued"] == 1


async def test_replace_score_fails_closed_when_slot_lock_is_contended(
    app: FastAPI,
    client: httpx.AsyncClient,
    retry_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent_id = await _seed(retry_maker, score_count=3)
    _install(app, retry_maker)
    async with retry_maker() as session, session.begin():
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        agent.status = AgentStatus.SCORED

    async def _always_contended(*_args: Any, **_kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(
        "ditto.api_server.endpoints.admin_validation_retry.try_lock_validator_slot",
        _always_contended,
    )
    detail = await client.get(
        f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-1",
        headers=_HEADERS,
    )
    assert detail.status_code == 200, detail.text
    conflict = await client.post(
        f"/api/v1/admin/validation-retries/{agent_id}/validators/validator-1/replace-score",
        headers=_HEADERS,
        json={
            "request_id": str(uuid4()),
            "expected_snapshot": detail.json()["snapshot"],
            "expected_run_id": "run-1",
            "reason": "Must fail closed when slot lock cannot be acquired",
        },
    )
    assert conflict.status_code == 409, conflict.text
    assert "no free non-reserved slot" in conflict.json()["message"]
