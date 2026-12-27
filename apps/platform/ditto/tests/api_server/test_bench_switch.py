"""Unfinished uploads at a bench switch: carried, closed, or owed a credit."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_server import bench_switch
from ditto.api_server.benchmark_rollout import refresh_rolling_qualification
from ditto.api_server.dependencies import get_session
from ditto.api_server.submission_status import closed_submission_statuses
from ditto.db.models import (
    Agent,
    BenchmarkDataset,
    BenchmarkRollout,
    BenchmarkRolloutAudit,
    BenchmarkRolloutCarryover,
    BenchSwitchDecision,
    BenchSwitchSettlement,
    EvaluationPayment,
    Score,
    ValidatorTicket,
)
from ditto.db.queries import bench_switch as switch_queries
from ditto.db.queries.benchmark_rollout import _activate_earned_rollout
from ditto.db.queries.tickets import issue_ticket
from ditto.db.queries.upload_credit_grants import grant_upload_credit
from ditto_screening_protocol import SCREENING_FLOOR_POLICY_VERSION

OLD, NEW = 7, 8
START = datetime(2026, 12, 20, 12, tzinfo=UTC)
NOW = START + timedelta(days=2)
TOKEN = "test-admin-token-at-least-32-characters"


def generator() -> AsyncMock:
    mock = AsyncMock()
    mock.run_size = "full"
    mock.generate.return_value = "e" * 64
    return mock


async def seed_switch(session, *, waiting: bool = True) -> BenchmarkRollout:
    """Bench OLD was active for a month, then the switch to NEW activated."""
    rows = [
        BenchmarkRollout(
            rollout_id=uuid4(),
            from_version=old,
            desired_version=new,
            status="activated",
            cohort_size=10,
            created_at=at,
            activated_at=at + timedelta(days=1),
            rescore_cohort_target=10,
            priority_cohort_target=5,
        )
        for old, new, at in (
            (OLD - 1, OLD, START - timedelta(days=30)),
            (OLD, NEW, START),
        )
    ]
    session.add_all(rows)
    await session.flush()
    if waiting:
        session.add(
            BenchSwitchSettlement(rollout_id=rows[1].rollout_id, created_at=NOW)
        )
        await session.flush()
    return rows[1]


async def seed_upload(
    session,
    name: str,
    *,
    scores: int = 0,
    failures: tuple[str | None, ...] = (),
    age_days: float = 5,
    owner: str | None = None,
    status: AgentStatus = AgentStatus.EVALUATING,
    image: bool = True,
    seed: int | None = 11,
) -> UUID:
    agent_id = uuid4()
    created_at = START - timedelta(days=age_days)
    agent = Agent(
        agent_id=agent_id,
        miner_hotkey=f"5Hotkey-{name}",
        name=name,
        sha256=agent_id.hex * 2,
        status=status,
        screening_policy_version=SCREENING_FLOOR_POLICY_VERSION,
        created_at=created_at,
        dataset_seed=seed,
        dataset_sha256="d" * 64 if seed is not None else None,
        dataset_run_size="full" if seed is not None else None,
    )
    if image:
        agent.screened_image_sha256 = "12" * 32
        agent.screened_image_size_bytes = 123
        agent.screened_image_id = "sha256:" + "34" * 32
        agent.screened_image_ref = f"ditto-screen/{agent_id}:latest"
        agent.screened_image_upload_id = uuid4()
        agent.screened_image_verified_at = created_at
    session.add(agent)
    await session.flush()
    session.add(
        EvaluationPayment(
            block_hash=f"0x{agent_id.hex * 2}",
            extrinsic_index=0,
            agent_id=agent_id,
            miner_hotkey=agent.miner_hotkey,
            miner_coldkey=owner or f"5Owner-{name}",
            amount_rao=75_000_000,
            tao_usd_rate=Decimal("300"),
            dest_address="5Destination",
            timestamp=created_at,
        )
    )
    for index in range(scores):
        session.add(
            Score(
                agent_id=agent_id,
                bench_version=OLD,
                validator_hotkey=f"5Scorer-{index}",
                run_id=f"{name}-{index}",
                seed=11,
                composite=0.5,
                tool_mean=0.5,
                memory_mean=0.5,
                median_ms=1,
                n=114,
                details={"bench_version": OLD},
                generated_at=created_at,
            )
        )
    for index, detail in enumerate(failures):
        await seed_ticket(session, agent_id, index, detail=detail)
    await session.flush()
    return agent_id


async def seed_ticket(
    session,
    agent_id: UUID,
    index: int,
    *,
    detail: str | None = None,
    status: TicketStatus = TicketStatus.EXPIRED,
    deadline: datetime = START,
) -> None:
    session.add(
        ValidatorTicket(
            agent_id=agent_id,
            validator_hotkey=f"5Failed-{index}",
            slot_id="slot-0",
            bench_version=OLD,
            status=status,
            purpose=TicketPurpose.CANONICAL_QUORUM,
            purpose_revision=1,
            issued_at=START - timedelta(days=1),
            deadline=deadline,
            attempt_count=1,
            failure_detail=detail,
            failed_at=START - timedelta(hours=1) if detail else None,
        )
    )
    await session.flush()


async def decisions(session) -> dict[UUID, tuple[str, str]]:
    return {
        row.agent_id: (row.outcome, row.reason)
        for row in await session.scalars(select(BenchSwitchDecision))
    }


async def settle(session, *, now: datetime = NOW, gen: AsyncMock | None = None) -> None:
    """Through the same call every validator poll makes."""
    await refresh_rolling_qualification(session, generator=gen or generator(), now=now)


CARRIED = ("carried", "no_fair_try")


async def test_each_upload_gets_the_right_outcome(session) -> None:
    async with session.begin():
        await seed_switch(session)
        never_run = await seed_upload(session, "never-run")
        one_score = await seed_upload(session, "one-score", scores=1)
        two_scores = await seed_upload(session, "two-scores", scores=2)
        our_fault = await seed_upload(
            session, "our-fault", failures=("provider_outage_parked", None, None)
        )
        own_fault = await seed_upload(
            session, "own-fault", scores=1, failures=(None, "harness_oom")
        )
        killed_once = await seed_upload(
            session, "killed-once", failures=("harness_killed_137",)
        )
        killed_twice = await seed_upload(
            session, "killed-twice", failures=("harness_killed_137",) * 2
        )
        replaced = await seed_upload(session, "v1", owner="5Same")
        newer = await seed_upload(session, "v2", owner="5Same", age_days=1)
        rejected_newer = await seed_upload(session, "w1", owner="5Other")
        await seed_upload(
            session,
            "w2",
            owner="5Other",
            age_days=1,
            status=AgentStatus.REJECTED,
        )
        no_image = await seed_upload(session, "no-image", image=False)
        no_seed = await seed_upload(session, "no-seed", seed=None)
        # Not this switch's business: older than the closed bench, or finished.
        older_bench = await seed_upload(session, "older-bench", age_days=60)
        finished = await seed_upload(
            session, "finished", scores=3, status=AgentStatus.SCORED
        )
    await settle(session)

    async with session.begin():
        assert await decisions(session) == {
            never_run: CARRIED,
            one_score: CARRIED,
            two_scores: CARRIED,
            our_fault: CARRIED,
            killed_once: CARRIED,
            newer: CARRIED,
            rejected_newer: CARRIED,
            own_fault: ("closed", "agent_failure"),
            killed_twice: ("closed", "agent_failure"),
            replaced: ("closed", "replaced_by_newer_upload"),
            no_image: ("needs_credit", "cannot_run_on_new_bench"),
            no_seed: ("needs_credit", "cannot_run_on_new_bench"),
        }
        assert older_bench not in await decisions(session)
        assert finished not in await decisions(session)
        audit = await session.scalar(
            select(BenchmarkRolloutAudit).where(
                BenchmarkRolloutAudit.event == bench_switch.EVENT_BENCH_SWITCH_SETTLED
            )
        )
        assert audit.payload == {"carried": 7, "closed": 3, "needs_credit": 2}


async def test_one_of_three_scores_gets_three_new_runs_and_keeps_its_score(
    session,
) -> None:
    async with session.begin():
        await seed_switch(session)
        agent_id = await seed_upload(session, "one-score", scores=1)
    await settle(session)

    # The ordinary lane now leases it to three validators on the new bench,
    # including the one that already scored it on the old bench.
    for index in range(4):
        async with session.begin():
            ticket = await issue_ticket(
                session,
                validator_hotkey=f"5Scorer-{index}",
                now=NOW + timedelta(minutes=index),
                ttl=timedelta(minutes=90),
                bench_version=NEW,
                artifact_mode="screened_only",
            )
            if index < 3:
                assert ticket is not None
                assert (ticket.agent_id, ticket.bench_version) == (agent_id, NEW)
            else:
                assert ticket is None
    async with session.begin():
        kept = (await session.scalars(select(Score))).all()
        assert [(s.bench_version, s.composite) for s in kept] == [(OLD, 0.5)]
        paid = (await session.scalars(select(EvaluationPayment))).all()
        assert [row.amount_rao for row in paid] == [75_000_000]
        dataset = await session.get(BenchmarkDataset, (agent_id, NEW))
        assert dataset is not None and dataset.sha256 == "e" * 64


async def test_the_uploads_over_the_limit_are_listed_not_dropped(session) -> None:
    limit = switch_queries.BENCH_SWITCH_CARRYOVER_LIMIT
    assert limit == 25
    async with session.begin():
        rollout = await seed_switch(session)
        by_age = [
            await seed_upload(session, f"a{n}", age_days=20 - n / 2) for n in range(26)
        ]
        progress = await seed_upload(session, "progress", scores=1, age_days=1)
    gen = generator()
    await settle(session, gen=gen)
    async with session.begin():
        result = await decisions(session)
        # The most scores first, then the oldest.
        carried = {key for key, value in result.items() if value == CARRIED}
        assert carried == {progress, *by_age[:24]}
        assert {key: result[key] for key in by_age[24:]} == dict.fromkeys(
            by_age[24:], ("needs_credit", "carryover_full")
        )
        count = await session.scalar(
            select(func.count())
            .select_from(BenchmarkRolloutCarryover)
            .where(BenchmarkRolloutCarryover.rollout_id == rollout.rollout_id)
        )
        assert count == limit == gen.generate.await_count


async def test_it_runs_once(session) -> None:
    async with session.begin():
        await seed_switch(session)
        await seed_upload(session, "first")
    await settle(session)
    async with session.begin():
        await seed_upload(session, "later")
    gen = generator()
    await settle(session, now=NOW + timedelta(hours=1), gen=gen)
    gen.generate.assert_not_awaited()
    async with session.begin():
        assert len(await decisions(session)) == 1


async def test_it_waits_for_leases_on_the_closed_bench(session) -> None:
    async with session.begin():
        await seed_switch(session)
        agent_id = await seed_upload(session, "running", scores=2)
        await seed_ticket(
            session,
            agent_id,
            9,
            status=TicketStatus.ISSUED,
            deadline=NOW + timedelta(minutes=30),
        )
    await settle(session)
    async with session.begin():
        assert await decisions(session) == {}
    await settle(session, now=NOW + timedelta(minutes=31))
    async with session.begin():
        assert await decisions(session) == {agent_id: CARRIED}


async def test_a_switch_that_was_already_active_is_never_settled(session) -> None:
    async with session.begin():
        await seed_switch(session, waiting=False)
        await seed_upload(session, "old-case")
    await settle(session)
    async with session.begin():
        assert await decisions(session) == {}


async def test_activation_queues_the_settlement(session) -> None:
    async with session.begin():
        rollout = await seed_switch(session, waiting=False)
        rollout.status, rollout.activated_at = "collecting", None
        await session.flush()
        assert await _activate_earned_rollout(session, rollout, now=NOW)
        queued = await session.get(BenchSwitchSettlement, rollout.rollout_id)
        assert queued is not None and queued.settled_at is None


async def test_a_failed_render_decides_nothing_and_is_retried(session) -> None:
    async with session.begin():
        await seed_switch(session)
        agent_id = await seed_upload(session, "waiting")
    broken = generator()
    broken.generate.side_effect = RuntimeError("generator down")
    with pytest.raises(RuntimeError):
        await settle(session, gen=broken)
    async with session.begin():
        assert await decisions(session) == {}
    # Another process does not render the same datasets at the same time.
    gen = generator()
    await settle(session, now=NOW + timedelta(minutes=1), gen=gen)
    gen.generate.assert_not_awaited()
    await settle(session, now=NOW + timedelta(minutes=16), gen=gen)
    async with session.begin():
        assert await decisions(session) == {agent_id: CARRIED}


async def test_a_change_during_the_render_is_planned_again(
    session, session_maker
) -> None:
    async with session.begin():
        await seed_switch(session)
        agent_id = await seed_upload(session, "waiting")
    gen = generator()

    async def reject(*_args, **_kwargs) -> str:
        async with session_maker() as other, other.begin():
            (await other.get_one(Agent, agent_id)).status = AgentStatus.REJECTED
        return "e" * 64

    gen.generate.side_effect = reject
    await settle(session, gen=gen)
    async with session.begin():
        assert await decisions(session) == {}
    await settle(session)
    async with session.begin():
        assert await decisions(session) == {}
        assert await session.scalar(select(BenchmarkRolloutCarryover)) is None
        settlement = (await session.scalars(select(BenchSwitchSettlement))).one()
        assert settlement.settled_at is not None


async def test_the_miner_sees_why_until_a_credit_is_granted(
    session, monkeypatch
) -> None:
    monkeypatch.setattr(bench_switch, "bench_switch_verdicts", _limited(1))
    async with session.begin():
        await seed_switch(session)
        carried = await seed_upload(session, "carried", age_days=9)
        own = await seed_upload(session, "own", failures=("harness_oom",))
        replaced = await seed_upload(session, "v1", owner="5Same")
        full = await seed_upload(session, "v2", owner="5Same", age_days=1)
    await settle(session)

    async def shown() -> dict[UUID, tuple[str, str, str]]:
        agents = (await session.scalars(select(Agent))).all()
        closed = await closed_submission_statuses(
            session, agents=agents, active_version=NEW, now=NOW
        )
        return {
            key: (row.status, row.era_change.reason, row.era_change.next_step)
            for key, row in closed.items()
            if row.era_change is not None
        }

    async with session.begin():
        expected = {
            own: ("era_changed", "agent_failure", "resubmit"),
            replaced: ("era_changed", "replaced_by_newer_upload", "resubmit"),
            full: ("era_changed", "carryover_full", "wait_for_review"),
        }
        assert await shown() == expected
        assert carried not in expected
        await grant_upload_credit(
            session,
            agent_id=full,
            reason="No free place was left at the switch.",
            granted_by="operator",
            operator_proof="missing",
            now=NOW,
        )
        assert (await shown())[full] == (
            "era_changed",
            "not_admitted_to_active_bench",
            "resubmit",
        )


def _limited(limit: int):
    async def verdicts(session, **kwargs):
        return await switch_queries.bench_switch_verdicts(
            session, limit=limit, **kwargs
        )

    return verdicts


async def test_the_operator_sees_the_lists_before_and_after(
    app, client, session_maker
) -> None:
    app.state.config = replace(app.state.config, admin_api_token=TOKEN)

    async def _session() -> AsyncIterator:
        async with session_maker() as value:
            yield value

    app.dependency_overrides[get_session] = _session
    async with session_maker() as session, session.begin():
        rollout = await seed_switch(session)
        waiting = await seed_upload(session, "waiting", scores=1)
        broken = await seed_upload(session, "no-image", image=False)
        rollout_id = rollout.rollout_id

    async def read() -> dict:
        response = await client.get(
            "/api/v1/admin/benchmark-rollout/switch-carryover",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert response.status_code == 200, response.text
        return response.json()

    before = await read()
    assert (before["state"], before["carryover_limit"]) == ("pending", 25)
    assert before["counts"] == {"carried": 1, "closed": 0, "needs_credit": 1}
    owed = next(row for row in before["uploads"] if row["agent_id"] == str(broken))
    assert owed["miner_coldkey"] == "5Owner-no-image"
    assert owed["fee_paid_rao"] == 75_000_000
    assert owed["credit_granted"] is False

    async with session_maker() as session:
        await settle(session)
    after = await read()
    assert after["state"] == "settled"
    assert after["uploads"] == before["uploads"]
    assert after["uploads"][0]["agent_id"] == str(waiting)

    async with session_maker() as session, session.begin():
        await session.delete(await session.get_one(BenchSwitchSettlement, rollout_id))
    untracked = await read()
    assert (untracked["state"], untracked["uploads"]) == ("not_tracked", [])
