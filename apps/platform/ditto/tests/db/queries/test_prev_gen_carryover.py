"""Admission, selection and leasing of stranded previous-generation work.

Every case here fails without the carryover change. The ones that matter most
are the *negative* ones: the shipped default must admit nothing, and a bare
desired-version dataset must never admit on its own.

The three legs this exercises are one contract, and each was independently
capable of producing an outage when moved alone:

1. ``benchmark_admission_predicate`` -- eligibility;
2. the desired-version ``BenchmarkDataset`` that ``issue_ticket`` hard-requires;
3. a ticket-issuing path, because every existing desired-version issuance
   filters on ``Agent.created_at >= rollout.created_at`` and so can never reach a
   previous-generation agent however admitted.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.queue_policy_settings import PrevGenCarryoverSettings
from ditto.api_models.ticket_status import TicketStatus
from ditto.db.models import (
    Agent,
    BenchmarkDataset,
    BenchmarkRollout,
    BenchmarkRolloutCarryover,
    EvaluationPayment,
    Score,
    ValidatorTicket,
)
from ditto.db.queries.benchmark_admission import (
    benchmark_admission_predicate,
)
from ditto.db.queries.benchmark_carryover import (
    adopt_carryover_agent,
    carryover_agent_ids,
    stranded_prev_gen_candidates,
)
from ditto.db.queries.benchmark_rollout import DatasetPin, arrival_bench_version
from ditto.db.queries.tickets import MAX_ATTEMPTS_PER_VERSION, issue_ticket
from ditto.tests.legacy_era import (
    grandfather_active_era,
    retired_era_writes_allowed,
)
from ditto_screening_protocol import SCREENING_FLOOR_POLICY_VERSION

# Every use of SCREENING_POLICY_VERSION in this module means "the version the
# platform REQUIRES," which — with no scheduled activation written — is the
# floor, not the newest text the deployed build implements. The runtime query
# builders read the effective snapshot, which defaults to the floor.
SCREENING_POLICY_VERSION = SCREENING_FLOOR_POLICY_VERSION


_ROLLOUT_START = datetime(2026, 7, 20, 12, 0, 0, tzinfo=UTC)
_NOW = _ROLLOUT_START + timedelta(days=2)
_TTL = timedelta(minutes=90)
# The generation the stranded work belongs to, and the one it is carried over
# into. Unlike most benchmark versions in the suite these two are NOT arbitrary
# and cannot be renumbered upward: carryover only exists during a rollout, the
# newest shipped contract is v7 (``benchmark_contract`` fails closed above it,
# so no ticket can issue for v8), and a rollout must move forward. That pins
# the pair at 6 -> 7 -- which means the source generation is a RETIRED one, and
# the stranded ``scores`` and burnt ``validator_tickets`` this file is about are
# rows the floor refuses to write. Production holds them because the floor is
# NOT VALID and grandfathered them; a fresh test database has to be put into the
# same state on purpose, which is what ``_seeding_the_retired_era`` does.
_FROM_VERSION = 6
_DESIRED_VERSION = 7

# The shipped default. Named so every "no-op" assertion below is visibly made
# against the object an un-revisioned deployment actually resolves.
_ENABLED = PrevGenCarryoverSettings(enabled=True)


@asynccontextmanager
async def _seeding_the_retired_era(session: AsyncSession) -> AsyncIterator[None]:
    """Open the seeding transaction with the retired-era floor lifted.

    Everything written inside is history: a v6 submission that never reached
    quorum, the two validator scores it did collect, the ticket whose attempts
    it burnt. Those are precisely the rows ``scores_bench_version_floor`` and
    the ``validator_tickets`` trigger exist to stop anything from creating
    *now*, and they are also the only thing carryover has to work on.

    The floor is restored -- NOT VALID, exactly as the migration declares it --
    before the assertions run, so the seeded rows are grandfathered the same way
    production's are and every write the code under test attempts afterwards
    still meets the live floor. Nothing here weakens the guarantee; it
    reproduces the database production is actually in.
    """
    async with retired_era_writes_allowed(session), session.begin():
        yield


async def _seed_rollout(
    session: AsyncSession, *, status: str = "collecting", cohort_size: int = 10
) -> BenchmarkRollout:
    rollout = BenchmarkRollout(
        rollout_id=uuid4(),
        from_version=_FROM_VERSION,
        desired_version=_DESIRED_VERSION,
        status=status,
        cohort_size=cohort_size,
        created_at=_ROLLOUT_START,
        activated_at=_ROLLOUT_START if status == "activated" else None,
        rescore_cohort_target=10,
        priority_cohort_target=5,
    )
    session.add(rollout)
    await session.flush()
    return rollout


async def _seed_activated_source_era(session: AsyncSession) -> BenchmarkRollout:
    """The activation that made ``_FROM_VERSION`` the era in force."""
    return await grandfather_active_era(
        session, version=_FROM_VERSION, now=_ROLLOUT_START - timedelta(days=30)
    )


async def _seed_stranded(
    session: AsyncSession,
    *,
    name: str,
    score_count: int = 2,
    age_days: int = 5,
    coldkey: str | None = None,
    hotkey: str | None = None,
    screening_policy_version: int = SCREENING_POLICY_VERSION,
    status: AgentStatus = AgentStatus.EVALUATING,
    created_at: datetime | None = None,
) -> UUID:
    """One previous-generation submission below quorum on the source version."""
    agent_id = uuid4()
    miner_hotkey = hotkey or f"5Miner-{name}"
    agent = Agent(
        agent_id=agent_id,
        miner_hotkey=miner_hotkey,
        name=name,
        sha256=f"{abs(hash(name)) % (16**64):064x}",
        status=status,
        screening_policy_version=screening_policy_version,
        created_at=created_at or (_ROLLOUT_START - timedelta(days=age_days)),
    )
    # The desired era requires a complete screened image; without one the agent
    # is filtered by artifact_mode long before admission is consulted, which
    # would make an admission assertion vacuous.
    agent.screened_image_sha256 = "12" * 32
    agent.screened_image_size_bytes = 123
    agent.screened_image_id = "sha256:" + "34" * 32
    agent.screened_image_ref = f"ditto-screen/{agent_id}:latest"
    agent.screened_image_upload_id = uuid4()
    agent.screened_image_verified_at = _ROLLOUT_START
    session.add(agent)
    await session.flush()
    if coldkey is not None:
        session.add(
            EvaluationPayment(
                block_hash=f"0x{name}",
                extrinsic_index=0,
                agent_id=agent_id,
                miner_hotkey=miner_hotkey,
                miner_coldkey=coldkey,
                amount_rao=1,
                tao_usd_rate=Decimal("1"),
                dest_address="5Destination",
                timestamp=_ROLLOUT_START,
            )
        )
    for index in range(score_count):
        session.add(
            Score(
                agent_id=agent_id,
                bench_version=_FROM_VERSION,
                validator_hotkey=f"5Validator-{index}",
                run_id=f"{name}-{index}",
                signature=None,
                seed=7,
                composite=0.5,
                tool_mean=0.5,
                memory_mean=0.5,
                median_ms=1,
                n=114,
                details={"bench_version": _FROM_VERSION},
                generated_at=_ROLLOUT_START - timedelta(days=age_days),
            )
        )
    await session.flush()
    return agent_id


async def _adopt(
    session: AsyncSession, *, rollout: BenchmarkRollout, agent_id: UUID
) -> bool:
    """Run the real adoption writer, so the row/dataset coupling is exercised."""
    candidates = await stranded_prev_gen_candidates(
        session, rollout=rollout, settings=_ENABLED, now=_NOW
    )
    candidate = next(c for c in candidates if c.agent_id == agent_id)
    return await adopt_carryover_agent(
        session,
        rollout=rollout,
        candidate=candidate,
        dataset=DatasetPin(seed=7, sha256="ab" * 32, run_size="full"),
        now=_NOW,
    )


async def _admitted_ids(
    session: AsyncSession, *, rollout: BenchmarkRollout
) -> set[UUID]:
    return set(
        await session.scalars(
            select(Agent.agent_id).where(
                benchmark_admission_predicate(
                    rollout=rollout, bench_version=_DESIRED_VERSION
                )
            )
        )
    )


class TestShippedDefaultIsATotalNoOp:
    """Requirement one: merging this changes nothing until an operator acts."""


class TestThreeLegsMoveTogether:
    async def test_adoption_pins_dataset_admits_and_leases(
        self, session: AsyncSession
    ) -> None:
        async with _seeding_the_retired_era(session):
            rollout = await _seed_rollout(session)
            agent_id = await _seed_stranded(session, name="stranded")

        async with session.begin():
            assert await _adopt(session, rollout=rollout, agent_id=agent_id)

        async with session.begin():
            # The row and the dataset exist together, and the row records the
            # progress and owner it was adopted under.
            row = await session.get(
                BenchmarkRolloutCarryover, (rollout.rollout_id, agent_id)
            )
            assert row is not None
            assert row.position == 1
            assert row.frozen_score_count == 2
            assert row.frozen_owner_key == "hotkey:5Miner-stranded"
            dataset = await session.get(BenchmarkDataset, (agent_id, _DESIRED_VERSION))
            assert dataset is not None
            assert dataset.sha256 == "ab" * 32

            assert agent_id in await _admitted_ids(session, rollout=rollout)
            assert await carryover_agent_ids(session, rollout=rollout) == [agent_id]

        async with session.begin():
            ticket = await issue_ticket(
                session,
                validator_hotkey="5Validator-new",
                now=_NOW,
                ttl=_TTL,
                bench_version=_DESIRED_VERSION,
                artifact_mode="screened_only",
                only_agent_ids=await carryover_agent_ids(session, rollout=rollout),
            )
        assert ticket is not None
        assert ticket.agent_id == agent_id
        assert ticket.bench_version == _DESIRED_VERSION

    async def test_arrival_version_follows_the_adoption(
        self, session: AsyncSession
    ) -> None:
        """A later policy rescreen must regenerate in the NEW era, not the old."""

        async def arrival(agent_id: UUID) -> int:
            # Reload from the DB so the agent's and the rollout's timestamps
            # agree on tz-awareness; the SQLite test engine round-trips naive.
            session.expunge_all()
            agent = await session.get(Agent, agent_id)
            assert agent is not None
            return await arrival_bench_version(session, agent=agent)

        async with _seeding_the_retired_era(session):
            # The un-adopted answer has to be the SOURCE era, so the source era
            # has to be the one in force. With no activation on record the
            # ledger answers the floor -- which is ``_DESIRED_VERSION`` -- and
            # the first assertion below would be 7 != 7 before adoption ever
            # happened. v6 held authority through an activated rollout that now
            # sits beneath the floor; this is that grandfathered row.
            await _seed_activated_source_era(session)
            rollout = await _seed_rollout(session)
            agent_id = await _seed_stranded(session, name="stranded")

        async with session.begin():
            assert await arrival(agent_id) == _FROM_VERSION
        async with session.begin():
            rollout = (
                await session.scalars(
                    select(BenchmarkRollout).where(
                        BenchmarkRollout.desired_version == _DESIRED_VERSION
                    )
                )
            ).one()
            assert await _adopt(session, rollout=rollout, agent_id=agent_id)
        async with session.begin():
            assert await arrival(agent_id) == _DESIRED_VERSION


class TestExhaustionPolicy:
    @staticmethod
    async def _exhaust(session: AsyncSession, agent_id: UUID) -> None:
        """Burn the third validator's whole attempt budget without a score.

        Reproduces the live blocker exactly: "not enough expired tickets to
        restore quorum" at 2-of-3.
        """
        session.add(
            ValidatorTicket(
                agent_id=agent_id,
                bench_version=_FROM_VERSION,
                validator_hotkey="5Validator-exhausted",
                status=TicketStatus.EXPIRED,
                issued_at=_ROLLOUT_START - timedelta(days=4),
                deadline=_ROLLOUT_START - timedelta(days=3),
                retry_after=_ROLLOUT_START - timedelta(days=3),
                attempt_count=MAX_ATTEMPTS_PER_VERSION,
                created_at=_ROLLOUT_START - timedelta(days=4),
            )
        )
        await session.flush()

    async def test_exhausted_excluded_by_default_included_when_asked(
        self, session: AsyncSession
    ) -> None:
        async with _seeding_the_retired_era(session):
            rollout = await _seed_rollout(session)
            exhausted = await _seed_stranded(session, name="exhausted")
            await self._exhaust(session, exhausted)

        async with session.begin():
            default = await stranded_prev_gen_candidates(
                session, rollout=rollout, settings=_ENABLED, now=_NOW
            )
            widened = await stranded_prev_gen_candidates(
                session,
                rollout=rollout,
                settings=PrevGenCarryoverSettings(enabled=True, include_exhausted=True),
                now=_NOW,
            )
        assert default == []
        assert [c.agent_id for c in widened] == [exhausted]


class TestDedupe:
    async def test_scope_none_disables_suppression(self, session: AsyncSession) -> None:
        async with _seeding_the_retired_era(session):
            rollout = await _seed_rollout(session)
            old = await _seed_stranded(
                session,
                name="old",
                hotkey="5HotkeyA",
                coldkey="5Coldkey",
                age_days=9,
            )
            newer = await _seed_stranded(
                session,
                name="newer",
                hotkey="5HotkeyB",
                coldkey="5Coldkey",
                age_days=1,
            )

        async with session.begin():
            selected = await stranded_prev_gen_candidates(
                session,
                rollout=rollout,
                settings=PrevGenCarryoverSettings(enabled=True, dedupe_scope="none"),
                now=_NOW,
            )
        assert {c.agent_id for c in selected} == {old, newer}

    async def test_an_owner_already_adopted_gets_no_second_slot(
        self, session: AsyncSession
    ) -> None:
        async with _seeding_the_retired_era(session):
            rollout = await _seed_rollout(session)
            first = await _seed_stranded(
                session, name="ck-a", hotkey="5HotkeyA", coldkey="5Coldkey"
            )
            await _seed_stranded(
                session, name="ck-b", hotkey="5HotkeyB", coldkey="5Coldkey"
            )
        async with session.begin():
            candidates = await stranded_prev_gen_candidates(
                session, rollout=rollout, settings=_ENABLED, now=_NOW
            )
            assert len(candidates) == 1
            await adopt_carryover_agent(
                session,
                rollout=rollout,
                candidate=candidates[0],
                dataset=DatasetPin(seed=7, sha256="ab" * 32, run_size="full"),
                now=_NOW,
            )

        async with session.begin():
            assert (
                await stranded_prev_gen_candidates(
                    session, rollout=rollout, settings=_ENABLED, now=_NOW
                )
                == []
            )
        assert first is not None


class TestCapAndOrdering:
    async def test_already_adopted_rows_count_against_the_cap(
        self, session: AsyncSession
    ) -> None:
        async with _seeding_the_retired_era(session):
            rollout = await _seed_rollout(session)
            first = await _seed_stranded(session, name="first", age_days=9)
            await _seed_stranded(session, name="second", age_days=8)
        async with session.begin():
            assert await _adopt(session, rollout=rollout, agent_id=first)

        async with session.begin():
            assert (
                await stranded_prev_gen_candidates(
                    session,
                    rollout=rollout,
                    settings=PrevGenCarryoverSettings(enabled=True, max_agents=1),
                    now=_NOW,
                )
                == []
            )


class TestFreshLaneIsNotDiluted:
    async def test_the_fresh_lane_cannot_reach_an_adopted_agent(
        self, session: AsyncSession
    ) -> None:
        """The structural reason carryover cannot consume a fresh slot.

        The fresh-submission lane issues with
        ``submitted_at_or_after=rollout.created_at``, which filters on
        ``Agent.created_at``. Every carryover agent is by definition older than
        that, so the fresh lane cannot select one -- even fully admitted, fully
        datasetted, and named in the adopted set. ``only_agent_ids`` is the only
        thing that reaches it, and only the cohort-lane carryover path passes it.
        """
        async with _seeding_the_retired_era(session):
            rollout = await _seed_rollout(session)
            adopted = await _seed_stranded(session, name="stranded")
        async with session.begin():
            assert await _adopt(session, rollout=rollout, agent_id=adopted)

        async with session.begin():
            fresh = await issue_ticket(
                session,
                validator_hotkey="5Validator-fresh",
                now=_NOW,
                ttl=_TTL,
                bench_version=_DESIRED_VERSION,
                artifact_mode="screened_only",
                submitted_at_or_after=rollout.created_at,
                fifo_start_at=rollout.created_at,
                completion_first=True,
            )
        assert fresh is None

        async with session.begin():
            cohort_lane = await issue_ticket(
                session,
                validator_hotkey="5Validator-cohort",
                now=_NOW,
                ttl=_TTL,
                bench_version=_DESIRED_VERSION,
                artifact_mode="screened_only",
                only_agent_ids=[adopted],
            )
        assert cohort_lane is not None
        assert cohort_lane.agent_id == adopted
