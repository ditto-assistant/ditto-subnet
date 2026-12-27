"""Unit tests for :mod:`ditto.db.queries.tickets` against SQLite-in-memory."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.db.models import (
    Agent,
    BenchmarkDataset,
    BenchmarkRollout,
    EvaluationPayment,
    InferenceGrant,
    Score,
    ValidatorHeartbeat,
    ValidatorTicket,
)
from ditto.db.queries.audit import (
    EVENT_SCORE_RETEST_REQUESTED,
    append_audit_entry,
)
from ditto.db.queries.lease_liveness import (
    LEASE_REPORTING_GRACE,
)
from ditto.db.queries.scores import SCORING_QUORUM
from ditto.db.queries.tickets import (
    EMISSION_CONTENDER_COUNT,
    MAX_ATTEMPTS_PER_VERSION,
    PROVISIONAL_CONTENDER_LANE_SIZE,
    counts_toward_scoring_retry,
    get_open_ticket,
    issue_confirmation_ticket,
    issue_ticket,
    mark_ticket_scored,
    scoring_retry_ticket,
)
from ditto.tests.legacy_era import retired_era_writes_allowed

_NOW = datetime(2026, 7, 9, 12, 0, 0, tzinfo=UTC)
_TTL = timedelta(minutes=30)
_LATER = _NOW + timedelta(hours=1)
_AFTER_COOLDOWN = _NOW + timedelta(hours=7)
# Long enough after issuance that a heartbeat reporting an empty slot is real
# evidence of idleness rather than a run that has not announced itself yet.
_AFTER_REPORTING_GRACE = _NOW + LEASE_REPORTING_GRACE + timedelta(minutes=1)
# The era the fleet is actually leasing. Most of this file used v2 as an
# arbitrary version; the bench-version floor now refuses to write a ticket or a
# score below 7, so "some benchmark" has to be a benchmark that still exists.
_BENCH = 7
# The era it came from. Nothing at or below this may be leased again, so it only
# ever appears as a rollout's ``from_version`` or as history written through
# ``retired_era_writes_allowed``.
_RETIRED_BENCH = 6


async def _seed_heartbeat(
    session: AsyncSession,
    *,
    validator_hotkey: str,
    seen_at: datetime,
    active: tuple[dict, ...] = (),
    protocol_version: int = 10,
    state: str = "polling",
) -> None:
    """Store the signed snapshot that is the platform's only evidence of what a
    validator's slots are doing. Must be called inside a transaction."""
    session.add(
        ValidatorHeartbeat(
            validator_hotkey=validator_hotkey,
            software_version="1.0.0",
            protocol_version=protocol_version,
            code_digest="d" * 64,
            state=state,
            first_seen_at=seen_at,
            reported_at=seen_at,
            seen_at=seen_at,
            signature="ab" * 64,
            benchmark_capacity={
                "configured_slots": 1,
                "healthy_slots": ["slot-0"],
                "admission": "accepting",
                "active": list(active),
            },
        )
    )
    await session.flush()


def _mark_lease_reported(ticket: ValidatorTicket, *, at: datetime) -> None:
    """Say that this lease was observed running at least once.

    The liveness gate will not revoke a lease that has never reported: a slot
    that never announced itself is silent because it is still starting up, not
    because it is idle. So a test about reclaiming an *idle* lease has to first
    establish that the run began -- otherwise it is exercising the never-reported
    refusal instead of the case it was written for. Call inside the transaction
    that owns *ticket*.
    """
    ticket.first_reported_at = at


async def _seed_retired_era_lease(
    session: AsyncSession,
    *,
    agent_id: UUID,
    validator_hotkey: str,
    issued_at: datetime,
    deadline: datetime,
    reported_at: datetime | None = None,
    slot_id: str = "slot-0",
    status: TicketStatus = TicketStatus.ISSUED,
    purpose: TicketPurpose = TicketPurpose.CANONICAL_QUORUM,
    attempt_count: int = 1,
    retry_after: datetime | None = None,
) -> None:
    """One ticket left behind on the era the fleet has moved off.

    Everything below that needs *two* eras needs this, because there is only
    one era left that a validator may be handed work on. ``issue_ticket`` scopes
    both halves of its decision to the era it was asked for -- it resumes only a
    lease from that era, and it counts only that era's attempts against the
    retry budget -- so a same-era row proves nothing about either rule. The
    older row is what puts the poll on the incompatible-lease branch, and what
    makes a reset budget mean something.

    The allocator cannot mint one of these any more: the bench-version floor
    refuses a sub-7 ticket outright. It does not have to, either. Slots are
    holding retired-era leases in production right now, written before the floor
    and grandfathered by it, and that is exactly the state a validator is in
    when it polls for the era after them. ``retired_era_writes_allowed`` writes
    that history and puts the floor back, so what the poll sees is a row
    production actually has rather than one the allocator would be refused if it
    tried to create it today.
    """
    async with retired_era_writes_allowed(session), session.begin():
        session.add(
            ValidatorTicket(
                agent_id=agent_id,
                validator_hotkey=validator_hotkey,
                slot_id=slot_id,
                bench_version=_RETIRED_BENCH,
                status=status,
                purpose=purpose,
                purpose_revision=1,
                issued_at=issued_at,
                deadline=deadline,
                first_reported_at=reported_at,
                attempt_count=attempt_count,
                retry_after=retry_after,
            )
        )


# Exactly the shape of the live v7 fleet the owner-pin defect was found on:
# three version-capable validators against a quorum of three, so a single
# retry-exhausted validator already puts a submission out of reach.
_CAPABLE_FLEET = ("5CapableA", "5CapableB", "5CapableC")
_OWNER_COLDKEY = "5SharedOwnerColdkey"
_OWNER_ROLLOUT_STARTED = _NOW - timedelta(hours=6)


async def _seed_capable_heartbeat(
    session: AsyncSession, *, validator_hotkey: str, bench_version: int = _BENCH
) -> None:
    """A fresh signed heartbeat that advertises ``bench_version``.

    Only a validator the platform can see as capable counts toward the quorum
    ceiling, so reachability tests must publish a real capability payload
    rather than the bare slot snapshot :func:`_seed_heartbeat` stores.
    """
    revision = "a" * 40
    session.add(
        ValidatorHeartbeat(
            validator_hotkey=validator_hotkey,
            software_version="1.3.0",
            protocol_version=12,
            code_digest="d" * 64,
            state="polling",
            first_seen_at=_NOW,
            reported_at=_NOW,
            seen_at=_NOW,
            signature="ab" * 64,
            capabilities={
                "screened_images": True,
                "require_screened_image": False,
                "source_build_fallback": True,
                "full_stack_managed": False,
                "stack_updater": False,
                "sandbox_egress_restricted": True,
                "ticket_inference": False,
                "signed_score_quorum": False,
                "executor_isolation": "privileged_dind",
                "scorer_benchmarks": {
                    "status": "fresh_verified",
                    "supported_bench_versions": [_RETIRED_BENCH, bench_version],
                    "observed_at": int(_NOW.timestamp()),
                    "software_version": "1.3.0",
                    "source_revision": revision,
                },
            },
            stack={
                "mode": "source",
                "compose_schema": 1,
                "release_descriptor_digest": None,
                "components": {
                    name: {
                        "source_revision": (
                            revision if name == "dittobench_api" else "b" * 40
                        ),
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
                },
            },
        )
    )
    await session.flush()


def _owner_ticket(
    agent_id: UUID,
    validator_hotkey: str,
    *,
    status: TicketStatus,
    attempt_count: int = MAX_ATTEMPTS_PER_VERSION,
    retry_after: datetime | None = None,
    deadline: datetime | None = None,
    started_after: timedelta = timedelta(minutes=10),
) -> ValidatorTicket:
    """One validator's history on an owner generation.

    Defaults to a spent retry budget, the only state that permanently costs a
    submission a quorum slot. ``started_after`` sets ``issued_at``, which is
    what the pin orders generations by.
    """
    return ValidatorTicket(
        agent_id=agent_id,
        validator_hotkey=validator_hotkey,
        bench_version=_BENCH,
        status=status,
        issued_at=_OWNER_ROLLOUT_STARTED + started_after,
        deadline=deadline or (_NOW - timedelta(hours=1)),
        retry_after=retry_after,
        attempt_count=attempt_count,
    )


async def _seed_owner_generations(
    session: AsyncSession, *, older: str, newer: str
) -> tuple[UUID, UUID]:
    """Two admitted same-owner generations on an activated v3 era.

    Linked by a shared payment coldkey rather than a shared hotkey, matching
    the live case where one miner submitted from two hotkeys.
    """
    older_id = await _seed_evaluating(
        session,
        created_at=_OWNER_ROLLOUT_STARTED + timedelta(minutes=5),
        name=older,
        screened=True,
        dataset_version=None,
    )
    newer_id = await _seed_evaluating(
        session,
        created_at=_OWNER_ROLLOUT_STARTED + timedelta(hours=4),
        name=newer,
        screened=True,
        dataset_version=None,
    )
    async with session.begin():
        session.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=_RETIRED_BENCH,
                desired_version=_BENCH,
                status="activated",
                cohort_size=5,
                created_at=_OWNER_ROLLOUT_STARTED,
                activated_at=_OWNER_ROLLOUT_STARTED,
            )
        )
        for index, agent_id in enumerate((older_id, newer_id)):
            agent = await session.get(Agent, agent_id)
            assert agent is not None
            session.add_all(
                [
                    BenchmarkDataset(
                        agent_id=agent_id,
                        bench_version=_BENCH,
                        seed=321 + index,
                        sha256=f"{index + 7:02x}" * 32,
                        run_size="full",
                    ),
                    EvaluationPayment(
                        block_hash=f"0xowner-reach-{index}",
                        extrinsic_index=index,
                        agent_id=agent_id,
                        miner_hotkey=agent.miner_hotkey,
                        miner_coldkey=_OWNER_COLDKEY,
                        amount_rao=1,
                        tao_usd_rate=Decimal("1"),
                        dest_address="5Destination",
                        timestamp=_OWNER_ROLLOUT_STARTED,
                    ),
                ]
            )
    return older_id, newer_id


def _active_slot(
    agent_id: UUID,
    *,
    ticket_deadline: datetime,
    bench_version: int = _BENCH,
    slot_id: str = "slot-0",
) -> dict:
    """One in-flight benchmark as a validator advertises it."""
    return {
        "slot_id": slot_id,
        "agent_id": str(agent_id),
        "bench_version": bench_version,
        "progress": {
            "stage": "running_benchmark",
            "completed": 143,
            "total": 281,
            "ticket_deadline": ticket_deadline.isoformat(),
        },
    }


async def _seed_evaluating(
    session: AsyncSession,
    *,
    created_at: datetime = _NOW,
    name: str = "a",
    screened: bool = True,
    dataset_version: int | None = _BENCH,
) -> UUID:
    """One waiting submission that the live contract will actually consider.

    The verified screened image and the dataset pin are on by default because
    ``_BENCH`` is a post-v2 contract: ``queue_candidate_predicate`` drops any
    agent missing either one before the allocator ranks anything, so a
    submission seeded the v2 way is not in the queue at all and every
    "which row got leased" assertion below would pass vacuously against
    ``None``. Pass ``screened=False`` only when a source-only submission is the
    point, and ``dataset_version=None`` when the test pins the dataset itself.
    """
    aid = uuid4()
    async with session.begin():
        agent = Agent(
            agent_id=aid,
            miner_hotkey=f"5Miner-{name}",
            name=name,
            sha256="ab" * 32,
            status=AgentStatus.EVALUATING,
            screening_policy_version=SCREENING_POLICY_VERSION,
            created_at=created_at,
        )
        if screened:
            agent.screened_image_sha256 = "12" * 32
            agent.screened_image_size_bytes = 123
            agent.screened_image_id = "sha256:" + "34" * 32
            agent.screened_image_ref = f"ditto-screen/{aid}:latest"
            agent.screened_image_upload_id = uuid4()
            agent.screened_image_verified_at = _NOW
        session.add(agent)
        await session.flush()
        if dataset_version is not None:
            session.add(
                BenchmarkDataset(
                    agent_id=aid,
                    bench_version=dataset_version,
                    seed=42,
                    sha256="cd" * 32,
                    run_size="full",
                )
            )
    return aid


async def _seed_scored(session: AsyncSession) -> UUID:
    aid = await _seed_evaluating(session)
    async with session.begin():
        agent = await session.get(Agent, aid)
        assert agent is not None
        agent.status = AgentStatus.SCORED
        session.add(
            Score(
                agent_id=aid,
                validator_hotkey="5V1",
                run_id="prior",
                signature=None,
                seed=1,
                composite=0.8,
                tool_mean=0.8,
                memory_mean=0.8,
                median_ms=100,
                n=114,
                details={"bench_version": _BENCH},
                generated_at=_NOW,
            )
        )
    return aid


async def test_provider_outage_reissue_reuses_attempt_number(
    session: AsyncSession,
) -> None:
    agent_id = await _seed_evaluating(session, name="outage-park")
    async with session.begin():
        first = await issue_ticket(
            session,
            validator_hotkey="5OutageValidator",
            now=_NOW,
            ttl=_TTL,
            bench_version=_BENCH,
            artifact_mode="screened_only",
        )
        assert first is not None
        session.add(
            InferenceGrant(
                grant_id=uuid4(),
                agent_id=agent_id,
                bench_version=_BENCH,
                validator_hotkey="5OutageValidator",
                slot_id="slot-0",
                ticket_deadline=first.deadline,
                status="active",
                bearer_digest="ab" * 32,
                broker_public_key="broker",
                generation=2,
                allowed_models=["test-model"],
                request_budget=100,
                token_budget=1000,
                embedding_model="test-embedding",
                embedding_profile="test-profile",
                embedding_provider="test-provider",
                embedding_dimensions=768,
                embedding_request_budget=50,
                embedding_token_budget=500,
                embedding_request_count=7,
                embedding_tokens=70,
                embedding_cost_microusd=700,
                request_count=11,
                prompt_tokens=110,
                completion_tokens=22,
                cost_microusd=1320,
                expires_at=first.deadline,
            )
        )
        first.status = TicketStatus.EXPIRED
        first.deadline = _NOW
        first.retry_after = _NOW
        first.provider_outage_epoch = uuid4()

    async with session.begin():
        resumed = await issue_ticket(
            session,
            validator_hotkey="5OutageValidator",
            now=_NOW + timedelta(seconds=1),
            ttl=_TTL,
            bench_version=_BENCH,
            artifact_mode="screened_only",
        )
        assert resumed is not None
        assert resumed.agent_id == agent_id
        assert resumed.attempt_count == 1
        assert resumed.infra_retry_grants == 0
        assert resumed.provider_outage_epoch is None
        assert resumed.provider_outage_attempted_epoch is not None

        grant = await session.scalar(
            select(InferenceGrant).where(
                InferenceGrant.agent_id == agent_id,
                InferenceGrant.validator_hotkey == "5OutageValidator",
            )
        )
        assert grant is not None
        assert grant.ticket_deadline == resumed.deadline
        assert grant.expires_at == resumed.deadline
        assert grant.status == "pending"
        assert grant.bearer_digest is None
        assert grant.broker_public_key is None
        assert grant.generation == 2
        assert grant.request_count == 11
        assert grant.prompt_tokens == 110
        assert grant.completion_tokens == 22
        assert grant.cost_microusd == 1320
        assert grant.embedding_request_count == 7
        assert grant.embedding_tokens == 70
        assert grant.embedding_cost_microusd == 700

        resumed.status = TicketStatus.EXPIRED
        resumed.deadline = _NOW
        resumed.retry_after = _NOW

    async with session.begin():
        bounded_retry = await issue_ticket(
            session,
            validator_hotkey="5OutageValidator",
            now=_NOW + timedelta(seconds=2),
            ttl=_TTL,
            bench_version=_BENCH,
            artifact_mode="screened_only",
        )
        assert bounded_retry is None


async def _seed_finalized_top_five(
    session: AsyncSession, *, fifth_place: float = 0.80
) -> None:
    """Establish five ranked miners with ``fifth_place`` as the live floor."""
    async with session.begin():
        for rank in range(EMISSION_CONTENDER_COUNT):
            agent_id = uuid4()
            composite = fifth_place + (EMISSION_CONTENDER_COUNT - rank - 1) * 0.01
            session.add(
                Agent(
                    agent_id=agent_id,
                    miner_hotkey=f"5Ranked-{rank}",
                    name=f"ranked-{rank}",
                    sha256=f"{rank + 100:064x}",
                    status=AgentStatus.SCORED,
                    screening_policy_version=SCREENING_POLICY_VERSION,
                    created_at=_NOW - timedelta(days=1, minutes=rank),
                )
            )
            for validator_index in range(SCORING_QUORUM):
                validator = f"5Ranked-{rank}-{validator_index}"
                session.add(
                    Score(
                        agent_id=agent_id,
                        validator_hotkey=validator,
                        run_id=f"ranked-{rank}-{validator_index}",
                        signature=None,
                        seed=123,
                        composite=composite,
                        tool_mean=composite,
                        memory_mean=composite,
                        median_ms=100,
                        n=114,
                        details=None,
                        generated_at=_NOW,
                    )
                )


async def _seed_finalized_top_ten(
    session: AsyncSession, *, tenth_place: float = 0.80
) -> None:
    """Establish ten ranked owners with ``tenth_place`` as the fast-lane floor."""
    async with session.begin():
        for rank in range(PROVISIONAL_CONTENDER_LANE_SIZE):
            agent_id = uuid4()
            composite = (
                tenth_place + (PROVISIONAL_CONTENDER_LANE_SIZE - rank - 1) * 0.01
            )
            session.add(
                Agent(
                    agent_id=agent_id,
                    miner_hotkey=f"5TopTen-{rank}",
                    name=f"top-ten-{rank}",
                    sha256=f"{rank + 200:064x}",
                    status=AgentStatus.SCORED,
                    screening_policy_version=SCREENING_POLICY_VERSION,
                    created_at=_NOW - timedelta(days=2, minutes=rank),
                )
            )
            for validator_index in range(SCORING_QUORUM):
                session.add(
                    Score(
                        agent_id=agent_id,
                        validator_hotkey=f"5TopTen-{rank}-{validator_index}",
                        run_id=f"top-ten-{rank}-{validator_index}",
                        signature=None,
                        seed=123,
                        composite=composite,
                        tool_mean=composite,
                        memory_mean=composite,
                        median_ms=100,
                        n=114,
                        details=None,
                        generated_at=_NOW,
                    )
                )


async def _seed_two_scores_below_floor(
    session: AsyncSession, *, bench_version: int = _BENCH
) -> UUID:
    """An ``evaluating`` agent whose best-case median cannot reach the floor."""
    aid = await _seed_evaluating(session)
    async with session.begin():
        for index, composite in enumerate((0.10, 0.20)):
            validator = f"5Scored-{index}"
            session.add(
                ValidatorTicket(
                    agent_id=aid,
                    validator_hotkey=validator,
                    status=TicketStatus.SCORED,
                    issued_at=_NOW,
                    deadline=_NOW + _TTL,
                    bench_version=bench_version,
                    attempt_count=1,
                )
            )
            session.add(
                Score(
                    agent_id=aid,
                    validator_hotkey=validator,
                    run_id=f"below-top-five-{index}",
                    signature=None,
                    seed=123,
                    composite=composite,
                    tool_mean=composite,
                    memory_mean=composite,
                    median_ms=100,
                    n=114,
                    details=None,
                    bench_version=bench_version,
                    generated_at=_NOW,
                )
            )
    return aid


class TestIssueTicket:
    @pytest.mark.parametrize(
        "purpose",
        [
            TicketPurpose.CONTINUAL_RETEST,
        ],
    )
    async def test_does_not_resume_or_expire_noncanonical_live_lease(
        self, session: AsyncSession, purpose: TicketPurpose
    ) -> None:
        aid = await _seed_evaluating(session)
        async with session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=aid,
                    validator_hotkey="5V1",
                    status=TicketStatus.ISSUED,
                    purpose=purpose,
                    purpose_revision=(
                        0 if purpose == TicketPurpose.LEGACY_UNCLASSIFIED else 1
                    ),
                    issued_at=_NOW,
                    deadline=_NOW + _TTL,
                    bench_version=_BENCH,
                )
            )

        async with session.begin():
            ticket = await issue_ticket(
                session,
                validator_hotkey="5V1",
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
            )

        assert ticket is None
        stored = await session.get(ValidatorTicket, (aid, _BENCH, "5V1"))
        assert stored is not None
        assert stored.status == TicketStatus.ISSUED
        assert stored.purpose == purpose

    async def test_same_coldkey_finishes_one_generation_before_next(
        self, session: AsyncSession
    ) -> None:
        first = await _seed_evaluating(session, created_at=_NOW, name="owner-first")
        second = await _seed_evaluating(
            session,
            created_at=_NOW + timedelta(minutes=1),
            name="owner-second",
        )
        async with session.begin():
            for index, agent_id in enumerate((first, second)):
                agent = await session.get(Agent, agent_id)
                assert agent is not None
                session.add(
                    EvaluationPayment(
                        block_hash=f"0xowner-{index}",
                        extrinsic_index=index,
                        agent_id=agent_id,
                        miner_hotkey=agent.miner_hotkey,
                        miner_coldkey="5SharedColdkey",
                        amount_rao=1,
                        tao_usd_rate=Decimal("1"),
                        dest_address="5Destination",
                        timestamp=_NOW,
                    )
                )

        claimed: list[UUID] = []
        async with session.begin():
            for index in range(SCORING_QUORUM):
                ticket = await issue_ticket(
                    session,
                    validator_hotkey=f"5OwnerValidator-{index}",
                    now=_NOW,
                    ttl=_TTL,
                    bench_version=_BENCH,
                )
                assert ticket is not None
                claimed.append(ticket.agent_id)
            last_resort = await issue_ticket(
                session,
                validator_hotkey="5OwnerValidator-blocked",
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
            )

        assert claimed == [first] * SCORING_QUORUM
        # Every quorum slot on ``first`` is taken and this world contains no
        # other owner, so a fourth validator's only alternative to the owner's
        # second generation is an idle slot. The ordinary pass still refused it
        # -- that is what the three claims above prove -- and it is leased here
        # only because the pass came back empty. See
        # ``test_second_generation_waits_while_another_owner_has_work`` for the
        # same fixture with a competitor in it.
        assert last_resort is not None
        assert last_resort.agent_id == second

        async with session.begin():
            first_agent = await session.get(Agent, first)
            assert first_agent is not None
            first_agent.status = AgentStatus.SCORED
            for index in range(SCORING_QUORUM):
                completed = await session.get(
                    ValidatorTicket,
                    (first, _BENCH, f"5OwnerValidator-{index}"),
                )
                assert completed is not None
                completed.status = TicketStatus.SCORED
            next_ticket = await issue_ticket(
                session,
                validator_hotkey="5OwnerValidator-next",
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
            )

        assert next_ticket is not None
        assert next_ticket.agent_id == second

    async def _seed_owner_pair_and_rival(
        self, session: AsyncSession, *, coldkey: str = "5RelaxColdkey"
    ) -> tuple[UUID, UUID, UUID]:
        """One owner with two generations, plus an unrelated owner's submission.

        The rival is a legacy (unpaid) row, so it falls back to its own hotkey
        and is a genuinely separate owner from the shared-coldkey pair.
        """
        first = await _seed_evaluating(session, created_at=_NOW, name="relax-first")
        second = await _seed_evaluating(
            session, created_at=_NOW + timedelta(minutes=1), name="relax-second"
        )
        rival = await _seed_evaluating(
            session, created_at=_NOW + timedelta(minutes=2), name="relax-rival"
        )
        async with session.begin():
            for index, agent_id in enumerate((first, second)):
                agent = await session.get(Agent, agent_id)
                assert agent is not None
                session.add(
                    EvaluationPayment(
                        block_hash=f"0xrelax-{index}",
                        extrinsic_index=index,
                        agent_id=agent_id,
                        miner_hotkey=agent.miner_hotkey,
                        miner_coldkey=coldkey,
                        amount_rao=1,
                        tao_usd_rate=Decimal("1"),
                        dest_address="5Destination",
                        timestamp=_NOW,
                    )
                )
        return first, second, rival

    async def test_owner_ceiling_bounds_the_last_resort_pass(
        self, session: AsyncSession
    ) -> None:
        """Even with the fleet otherwise idle, one owner does not take every slot.

        Three generations, one owner, nothing else in the world. The ceiling of
        two lets the second generation start and refuses the third, so headroom
        survives for a submission that becomes eligible a moment later.

        The unit is *submissions*, not leases: once ``second`` is open, further
        spare validators may join it -- that is how it reaches quorum and how
        the owner stops holding two slots -- but no poll may ever open
        ``third``. Draining the whole fleet at it is what proves the bound.
        """
        first, second, rival = await self._seed_owner_pair_and_rival(session)
        third = await _seed_evaluating(
            session, created_at=_NOW + timedelta(minutes=3), name="relax-third"
        )
        async with session.begin():
            agent = await session.get(Agent, third)
            assert agent is not None
            session.add(
                EvaluationPayment(
                    block_hash="0xrelax-3",
                    extrinsic_index=3,
                    agent_id=third,
                    miner_hotkey=agent.miner_hotkey,
                    miner_coldkey="5RelaxColdkey",
                    amount_rao=1,
                    tao_usd_rate=Decimal("1"),
                    dest_address="5Destination",
                    timestamp=_NOW,
                )
            )
            # Retire the rival so this owner is genuinely the only work left.
            rival_agent = await session.get(Agent, rival)
            assert rival_agent is not None
            rival_agent.status = AgentStatus.SCORED
            for index in range(SCORING_QUORUM):
                session.add(
                    ValidatorTicket(
                        agent_id=first,
                        validator_hotkey=f"5Holder-{index}",
                        status=TicketStatus.ISSUED,
                        issued_at=_NOW,
                        deadline=_NOW + _TTL,
                        bench_version=_BENCH,
                        attempt_count=1,
                    )
                )

        async with session.begin():
            opened_second = await issue_ticket(
                session,
                validator_hotkey="5Spare-a",
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
            )
        assert opened_second is not None
        assert opened_second.agent_id == second

        # Drain the rest of the fleet at it. Every one of these polls has the
        # same choice the one above had, and none of them may take ``third``.
        for index in range(SCORING_QUORUM + 2):
            async with session.begin():
                spare = await issue_ticket(
                    session,
                    validator_hotkey=f"5Spare-drain-{index}",
                    now=_NOW,
                    ttl=_TTL,
                    bench_version=_BENCH,
                )
            assert spare is None or spare.agent_id in {first, second}, (
                "the per-owner ceiling did not hold: a third concurrent "
                "submission from one owner was leased even though the limit is "
                "two"
            )

        async with session.begin():
            assert (
                await session.scalar(
                    select(func.count()).where(ValidatorTicket.agent_id == third)
                )
            ) == 0
            live_submissions = (
                await session.scalars(
                    select(ValidatorTicket.agent_id)
                    .where(
                        ValidatorTicket.status == TicketStatus.ISSUED,
                        ValidatorTicket.deadline > _NOW,
                    )
                    .distinct()
                )
            ).all()
        assert set(live_submissions) == {first, second}

    async def test_unreachable_pinned_generation_falls_through_to_sibling(
        self, session: AsyncSession
    ) -> None:
        """The pin asks "can this still finish?", not "did it start first?".

        The live incident: an owner's oldest generation had burned every
        capable validator's retry budget, so it could never collect
        ``SCORING_QUORUM`` scores -- yet its first-started progress kept it
        pinned, and the owner's healthy newer submission was never leased while
        fleet slots sat idle.
        """
        dead, healthy = await _seed_owner_generations(
            session, older="dead-generation", newer="healthy-generation"
        )
        async with session.begin():
            for hotkey in _CAPABLE_FLEET:
                await _seed_capable_heartbeat(session, validator_hotkey=hotkey)
            # One score banked, then both remaining capable validators spent
            # their whole budget on it. Ceiling is 1 of a required 3.
            session.add(
                _owner_ticket(dead, _CAPABLE_FLEET[0], status=TicketStatus.SCORED)
            )
            for hotkey in _CAPABLE_FLEET[1:]:
                session.add(_owner_ticket(dead, hotkey, status=TicketStatus.EXPIRED))
            # The sibling started progress later, so it loses the pin on
            # ``min(issued_at)`` and can only win it by being the reachable
            # one. Ceiling is 3 of a required 3.
            session.add(
                _owner_ticket(
                    healthy,
                    _CAPABLE_FLEET[0],
                    status=TicketStatus.SCORED,
                    started_after=timedelta(hours=3),
                )
            )

        async with session.begin():
            ticket = await issue_ticket(
                session,
                validator_hotkey=_CAPABLE_FLEET[1],
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
            )

        assert ticket is not None
        assert ticket.agent_id == healthy

    async def test_screened_only_preserves_actively_running_incompatible_lease(
        self, session: AsyncSession
    ) -> None:
        source_id = await _seed_evaluating(
            session, screened=False, dataset_version=_RETIRED_BENCH
        )
        await _seed_retired_era_lease(
            session,
            agent_id=source_id,
            validator_hotkey="5Running",
            issued_at=_NOW,
            deadline=_NOW + _TTL,
        )
        async with session.begin():
            replacement = await issue_ticket(
                session,
                validator_hotkey="5Running",
                now=_NOW + timedelta(seconds=1),
                ttl=_TTL,
                artifact_mode="screened_only",
                validator_running_benchmark=True,
                bench_version=_BENCH,
            )
        assert replacement is None
        async with session.begin():
            preserved = await session.get(
                ValidatorTicket, (source_id, _RETIRED_BENCH, "5Running")
            )
            assert preserved is not None
            assert preserved.status == TicketStatus.ISSUED

    async def test_two_scores_below_top_five_bound_finalize_once_queue_drains(
        self, session: AsyncSession
    ) -> None:
        """Deferred, not withheld: the third score still lands eventually."""
        await _seed_finalized_top_five(session, fifth_place=0.80)
        below_floor = await _seed_two_scores_below_floor(session)

        async with session.begin():
            ticket = await issue_ticket(
                session,
                validator_hotkey="5Next",
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
            )

        assert ticket is not None
        assert ticket.agent_id == below_floor

    async def test_new_benchmark_era_expires_idle_legacy_ticket(
        self, session: AsyncSession
    ) -> None:
        legacy_agent = await _seed_evaluating(
            session,
            name="legacy",
            created_at=_NOW - timedelta(minutes=1),
            screened=False,
            dataset_version=_RETIRED_BENCH,
        )
        current_agent = await _seed_evaluating(session, name="current", created_at=_NOW)
        # The stranded lease belongs to the era the fleet has moved off, which
        # the allocator can no longer mint -- the floor refuses a sub-7 ticket
        # outright -- but which slots are genuinely still holding.
        await _seed_retired_era_lease(
            session,
            agent_id=legacy_agent,
            validator_hotkey="5V1",
            issued_at=_NOW,
            deadline=_NOW + timedelta(hours=2),
            # It announced itself once, so the later silence is evidence the
            # slot is free rather than a run that has not started yet.
            reported_at=_NOW + timedelta(minutes=1),
        )
        async with session.begin():
            await _seed_heartbeat(
                session,
                validator_hotkey="5V1",
                seen_at=_AFTER_REPORTING_GRACE - timedelta(seconds=30),
            )

        async with session.begin():
            current = await issue_ticket(
                session,
                validator_hotkey="5V1",
                now=_AFTER_REPORTING_GRACE,
                ttl=_TTL,
                bench_version=_BENCH,
                artifact_mode="screened_only",
            )

        assert current is not None
        assert current.agent_id == current_agent
        assert current.bench_version == _BENCH
        legacy = await session.get(
            ValidatorTicket, (legacy_agent, _RETIRED_BENCH, "5V1")
        )
        assert legacy is not None
        assert legacy.status == TicketStatus.EXPIRED

    async def test_weak_first_score_does_not_precede_uncovered_work(
        self, session: AsyncSession
    ) -> None:
        await _seed_finalized_top_ten(session, tenth_place=0.80)
        zero_scores = await _seed_evaluating(
            session, created_at=_NOW - timedelta(hours=1), name="zero-scores"
        )
        one_score = await _seed_evaluating(session, created_at=_NOW, name="one-score")
        async with session.begin():
            session.add_all(
                [
                    ValidatorTicket(
                        agent_id=one_score,
                        validator_hotkey="5Weak",
                        status=TicketStatus.SCORED,
                        issued_at=_NOW,
                        deadline=_NOW + _TTL,
                        bench_version=_BENCH,
                        attempt_count=1,
                    ),
                    Score(
                        agent_id=one_score,
                        validator_hotkey="5Weak",
                        run_id="weak-first-score",
                        signature=None,
                        seed=123,
                        composite=0.05,
                        tool_mean=0.05,
                        memory_mean=0.05,
                        median_ms=100,
                        n=114,
                        details=None,
                        generated_at=_NOW,
                    ),
                ]
            )

        async with session.begin():
            ticket = await issue_ticket(
                session,
                validator_hotkey="5New",
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
            )

        assert ticket is not None
        assert ticket.agent_id == zero_scores


class TestExpiry:
    async def test_expired_ticket_frees_slot(self, session: AsyncSession) -> None:
        aid = await _seed_evaluating(session)
        async with session.begin():
            for i in range(SCORING_QUORUM):
                await issue_ticket(
                    session,
                    validator_hotkey=f"5V{i}",
                    now=_NOW,
                    ttl=_TTL,
                    bench_version=_BENCH,
                )
        # After the deadline the three lapse, so a new validator can seat.
        async with session.begin():
            t = await issue_ticket(
                session,
                validator_hotkey="5Vnew",
                now=_LATER,
                ttl=_TTL,
                bench_version=_BENCH,
            )
        assert t is not None and t.agent_id == aid


class TestIssueConfirmationTicket:
    @pytest.mark.parametrize(
        "first_reported_at",
        [None, _NOW + timedelta(minutes=1)],
        ids=["before-progress", "after-progress"],
    )
    async def test_refuses_duplicate_live_confirmation_claim(
        self, session: AsyncSession, first_reported_at: datetime | None
    ) -> None:
        """A second task must not rotate the grant under an active scorer."""
        aid = await _seed_scored(session)
        original_deadline = _NOW + _TTL
        async with session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=aid,
                    validator_hotkey="5V1",
                    slot_id="slot-0",
                    status=TicketStatus.ISSUED,
                    purpose=TicketPurpose.CONTINUAL_RETEST,
                    purpose_revision=4,
                    issued_at=_NOW,
                    deadline=original_deadline,
                    bench_version=_BENCH,
                    seed=123,
                    dataset_sha256="ab" * 32,
                    attempt_count=7,
                    infra_retry_grants=2,
                    first_reported_at=first_reported_at,
                )
            )

        async with session.begin():
            ticket = await issue_confirmation_ticket(
                session,
                agent_id=aid,
                validator_hotkey="5V1",
                now=_NOW + timedelta(minutes=10),
                ttl=_TTL,
                bench_version=_BENCH,
                seed=123,
                dataset_sha256="ab" * 32,
                slot_id="slot-1",
            )

        assert ticket is None
        stored = await session.get(ValidatorTicket, (aid, _BENCH, "5V1"))
        assert stored is not None
        assert stored.deadline == original_deadline
        assert stored.slot_id == "slot-0"
        assert stored.attempt_count == 7
        assert stored.infra_retry_grants == 2
        assert stored.first_reported_at == first_reported_at

    async def test_resumes_same_slot_live_confirmation_claim(
        self, session: AsyncSession
    ) -> None:
        aid = await _seed_scored(session)
        original_deadline = _NOW + _TTL
        async with session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=aid,
                    validator_hotkey="5V1",
                    slot_id="slot-0",
                    status=TicketStatus.ISSUED,
                    purpose=TicketPurpose.CONTINUAL_RETEST,
                    purpose_revision=4,
                    issued_at=_NOW,
                    deadline=original_deadline,
                    bench_version=_BENCH,
                    seed=123,
                    dataset_sha256="ab" * 32,
                    attempt_count=7,
                    first_reported_at=None,
                )
            )

        async with session.begin():
            ticket = await issue_confirmation_ticket(
                session,
                agent_id=aid,
                validator_hotkey="5V1",
                now=_NOW + timedelta(minutes=10),
                ttl=_TTL,
                bench_version=_BENCH,
                seed=123,
                dataset_sha256="ab" * 32,
                slot_id="slot-0",
            )

        assert ticket is not None
        assert ticket.deadline == original_deadline
        assert ticket.attempt_count == 7
        assert ticket.first_reported_at is None
        assert ticket.slot_id == "slot-0"

    async def test_does_not_resume_a_canonical_live_lease_as_confirmation(
        self, session: AsyncSession
    ) -> None:
        aid = await _seed_scored(session)
        async with session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=aid,
                    validator_hotkey="5V1",
                    status=TicketStatus.ISSUED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    issued_at=_NOW,
                    deadline=_NOW + _TTL,
                    bench_version=_BENCH,
                    attempt_count=1,
                )
            )
        async with session.begin():
            ticket = await issue_confirmation_ticket(
                session,
                agent_id=aid,
                validator_hotkey="5V1",
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
            )

        assert ticket is None

    async def test_does_not_resume_old_version_continual_lease(
        self, session: AsyncSession
    ) -> None:
        aid = await _seed_scored(session)
        # A continual-retest lease left behind on the era the fleet moved off.
        # It has to be written as history: the floor refuses to mint a sub-7
        # ticket, and a lease on the era being asked for would be resumable,
        # which is the opposite of the case under test.
        await _seed_retired_era_lease(
            session,
            agent_id=aid,
            validator_hotkey="5V1",
            issued_at=_NOW,
            deadline=_NOW + _TTL,
            purpose=TicketPurpose.CONTINUAL_RETEST,
        )
        async with session.begin():
            ticket = await issue_confirmation_ticket(
                session,
                agent_id=aid,
                validator_hotkey="5V1",
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
            )

        assert ticket is None

    async def test_does_not_take_over_expired_operator_replacement(
        self, session: AsyncSession
    ) -> None:
        aid = await _seed_scored(session)
        async with session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=aid,
                    validator_hotkey="5V1",
                    status=TicketStatus.ISSUED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    issued_at=_NOW - _TTL,
                    deadline=_NOW,
                    bench_version=_BENCH,
                    attempt_count=2,
                )
            )
            await append_audit_entry(
                session,
                agent_id=aid,
                validator_hotkey="5V1",
                event=EVENT_SCORE_RETEST_REQUESTED,
                payload={"bench_version": _BENCH, "run_id": "accepted-5V1"},
                recorded_at=_NOW - _TTL,
            )
        async with session.begin():
            ticket = await issue_confirmation_ticket(
                session,
                agent_id=aid,
                validator_hotkey="5V1",
                now=_NOW + timedelta(seconds=1),
                ttl=_TTL,
                bench_version=_BENCH,
            )

        assert ticket is None
        stored = await session.get(ValidatorTicket, (aid, _BENCH, "5V1"))
        assert stored is not None
        assert stored.status == TicketStatus.EXPIRED
        assert stored.purpose == TicketPurpose.CANONICAL_QUORUM


class TestTicketLifecycle:
    async def test_mark_scored_makes_ticket_not_open(
        self, session: AsyncSession
    ) -> None:
        aid = await _seed_evaluating(session)
        async with session.begin():
            await issue_ticket(
                session,
                validator_hotkey="5V1",
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
            )
        async with session.begin():
            await mark_ticket_scored(
                session,
                agent_id=aid,
                validator_hotkey="5V1",
                bench_version=_BENCH,
            )
        async with session.begin():
            t = await get_open_ticket(
                session,
                agent_id=aid,
                validator_hotkey="5V1",
                now=_NOW,
                deadline=_NOW + _TTL,
                bench_version=_BENCH,
            )
        assert t is None  # spent, no longer open

    @staticmethod
    async def _seed_issued(
        session: AsyncSession,
        *,
        agent_id: UUID,
        bench_version: int,
        slot_id: str,
        deadline: datetime,
    ) -> None:
        async with session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    bench_version=bench_version,
                    validator_hotkey="5V1",
                    slot_id=slot_id,
                    status=TicketStatus.ISSUED,
                    issued_at=_NOW - timedelta(hours=2),
                    deadline=deadline,
                )
            )

    async def test_cross_version_lookup_refuses_two_leases_on_one_deadline(
        self, session: AsyncSession
    ) -> None:
        """Two issued rows that the signed lease cannot tell apart resolve to
        nothing: a no-op for ``fail_job`` and dropped heartbeat progress,
        never an action against an arbitrary one of them."""
        aid = await _seed_evaluating(session)
        deadline = _NOW + _TTL
        for version, slot in ((_BENCH, "slot-0"), (_BENCH + 1, "slot-1")):
            await self._seed_issued(
                session,
                agent_id=aid,
                bench_version=version,
                slot_id=slot,
                deadline=deadline,
            )
        async with session.begin():
            ambiguous = await get_open_ticket(
                session,
                agent_id=aid,
                validator_hotkey="5V1",
                now=_NOW,
                deadline=deadline,
                bench_version=None,
            )
            pinned = await get_open_ticket(
                session,
                agent_id=aid,
                validator_hotkey="5V1",
                now=_NOW,
                deadline=deadline,
                bench_version=_BENCH + 1,
            )
        assert ambiguous is None
        assert pinned is not None
        assert pinned.bench_version == _BENCH + 1


# SN-334: a generator round's lease shares the canonical ticket row. The round
# lane creates that row with no scoring lease on it; a scoring lane that reuses
# it must start from the first attempt and run its own dataset.


async def _seed_round_only_row(
    session: AsyncSession,
    *,
    agent_id: UUID,
    validator_hotkey: str,
    live: bool = False,
) -> None:
    """A round-created row: finished by default, or with its lease still live."""
    async with session.begin():
        session.add(
            ValidatorTicket(
                agent_id=agent_id,
                validator_hotkey=validator_hotkey,
                slot_id="slot-3",
                status=TicketStatus.ISSUED if live else TicketStatus.EXPIRED,
                purpose=TicketPurpose.GENERATOR_ROUND,
                purpose_revision=2,
                issued_at=_NOW - timedelta(hours=2),
                deadline=(
                    _NOW + timedelta(hours=1) if live else _NOW - timedelta(minutes=30)
                ),
                bench_version=_BENCH,
                seed=987654321,
                dataset_sha256="ef" * 32,
                attempt_count=0,
                manual_retry_grants=0,
                retry_after=None,
                legacy_completion_allowed=False,
            )
        )


async def test_scoring_retry_ticket_sql_matches_python(
    session: AsyncSession,
) -> None:
    agent_id = await _seed_evaluating(session, name="round-predicate")
    cases = {
        # (purpose, status, attempt_count): counts toward scoring retries
        "5PredCanonical": (TicketPurpose.CANONICAL_QUORUM, TicketStatus.EXPIRED, 1),
        "5PredRetest": (TicketPurpose.CONTINUAL_RETEST, TicketStatus.SCORED, 1),
        "5PredCanary": (TicketPurpose.BENCHMARK_CANARY, TicketStatus.EXPIRED, 1),
        "5PredRoundLive": (TicketPurpose.GENERATOR_ROUND, TicketStatus.ISSUED, 1),
        "5PredRoundOnly": (TicketPurpose.GENERATOR_ROUND, TicketStatus.EXPIRED, 0),
        "5PredRoundHistory": (TicketPurpose.GENERATOR_ROUND, TicketStatus.SCORED, 1),
    }
    async with session.begin():
        for slot, (hotkey, (purpose, status, attempts)) in enumerate(cases.items()):
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    validator_hotkey=hotkey,
                    slot_id=f"slot-{slot}",
                    status=status,
                    purpose=purpose,
                    purpose_revision=1,
                    issued_at=_NOW,
                    deadline=_NOW + _TTL,
                    bench_version=_BENCH,
                    attempt_count=attempts,
                    manual_retry_grants=0,
                    legacy_completion_allowed=False,
                )
            )
    async with session.begin():
        rows = list(
            await session.scalars(
                select(ValidatorTicket).where(ValidatorTicket.agent_id == agent_id)
            )
        )
        in_sql = set(
            await session.scalars(
                select(ValidatorTicket.validator_hotkey).where(
                    ValidatorTicket.agent_id == agent_id, scoring_retry_ticket()
                )
            )
        )
    assert {r.validator_hotkey for r in rows if counts_toward_scoring_retry(r)} == (
        in_sql
    )
    assert in_sql == {"5PredCanonical", "5PredRetest", "5PredRoundHistory"}


async def test_canonical_lease_skips_an_agent_live_at_another_version(
    session: AsyncSession,
) -> None:
    """A v13 round lease beside a v14 scoring lease made the artifact fetch
    ambiguous (2026-10-27, canary b5d1c2b0...0004). Identity is
    (agent, version, validator), so the guard must ignore the version."""
    agent_id = await _seed_evaluating(session, name="cross-version-live")
    async with session.begin():
        session.add(
            ValidatorTicket(
                agent_id=agent_id,
                validator_hotkey="5CrossVersion",
                slot_id="slot-1",
                status=TicketStatus.ISSUED,
                purpose=TicketPurpose.GENERATOR_ROUND,
                purpose_revision=1,
                issued_at=_NOW - timedelta(minutes=1),
                deadline=_NOW + timedelta(minutes=89),
                bench_version=_BENCH + 1,
                attempt_count=0,
                manual_retry_grants=0,
                legacy_completion_allowed=False,
            )
        )
    async with session.begin():
        blocked = await issue_ticket(
            session,
            validator_hotkey="5CrossVersion",
            now=_NOW,
            ttl=_TTL,
            bench_version=_BENCH,
            artifact_mode="screened_only",
        )
        assert blocked is None
    async with session.begin():
        # Another validator holds nothing on the agent and is served normally.
        other = await issue_ticket(
            session,
            validator_hotkey="5OtherValidator",
            now=_NOW,
            ttl=_TTL,
            bench_version=_BENCH,
            artifact_mode="screened_only",
        )
        assert other is not None
        assert other.agent_id == agent_id


async def test_issue_ticket_empty_queue_skips_priority_floors_and_fleet_reads(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Empty-queue polls must fast-exit before ledger/floor/fleet reads.

    ``issue_ticket`` runs inside the global rollout-dispatch lock; computing
    priority floors (full ledger + ranking fold) or scanning fleet heartbeats
    when ``eligible_candidates()`` has zero matching rows stalls the allocator
    on every idle poll.
    """
    import ditto.db.queries.tickets as tickets_mod

    # Seed finalized history so a real ledger exists in the DB, with no
    # eligible EVALUATING candidate for this validator.
    await _seed_scored(session)

    async def _fail_if_called(*_args: object, **_kwargs: object) -> object:
        raise AssertionError(
            "expensive read must not run when candidate queue is empty"
        )

    monkeypatch.setattr(tickets_mod, "get_score_priority_floors", _fail_if_called)
    monkeypatch.setattr(tickets_mod, "queue_score_season_scope", _fail_if_called)
    monkeypatch.setattr(
        tickets_mod, "quorum_capable_validator_hotkeys", _fail_if_called
    )
    monkeypatch.setattr(tickets_mod, "dueling_slice_states_for_agents", _fail_if_called)

    # 1. Truly empty EVALUATING queue (ordinary, completion_first, and dueling
    #    only_ready_dueling_slices).
    async with session.begin():
        assert (
            await issue_ticket(
                session,
                validator_hotkey="5IdleEmpty",
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
                artifact_mode="screened_only",
            )
            is None
        )
        assert (
            await issue_ticket(
                session,
                validator_hotkey="5IdleEmpty",
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
                artifact_mode="screened_only",
                completion_first=True,
            )
            is None
        )
        assert (
            await issue_ticket(
                session,
                validator_hotkey="5IdleEmpty",
                now=_NOW,
                ttl=_TTL,
                bench_version=16,
                artifact_mode="screened_only",
                only_ready_dueling_slices=True,
            )
            is None
        )

    # 2. One EVALUATING agent exists, but this validator already scored it
    #    (excluded by ``already_mine``). Ordinary issuance must still fast-exit
    #    before touching priority floors or fleet reads.
    scored_by_me = await _seed_evaluating(session, name="already-scored-by-me")
    async with session.begin():
        session.add(
            ValidatorTicket(
                agent_id=scored_by_me,
                validator_hotkey="5IdleEmpty",
                slot_id="slot-0",
                status=TicketStatus.SCORED,
                purpose=TicketPurpose.CANONICAL_QUORUM,
                purpose_revision=1,
                issued_at=_NOW - timedelta(hours=1),
                deadline=_NOW - timedelta(minutes=30),
                bench_version=_BENCH,
                attempt_count=1,
            )
        )
    async with session.begin():
        assert (
            await issue_ticket(
                session,
                validator_hotkey="5IdleEmpty",
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
                artifact_mode="screened_only",
            )
            is None
        )


async def test_issue_ticket_nonempty_queue_runs_floors_and_preserves_modes(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When an eligible candidate exists, floors, ordering, completion_first,
    and only_ready_dueling_slices still execute identically."""
    import ditto.db.queries.tickets as tickets_mod

    floor_calls: list[int | None] = []
    capable_calls: list[int | None] = []
    orig_floors = tickets_mod.get_score_priority_floors
    orig_capable = tickets_mod.quorum_capable_validator_hotkeys

    async def _spy_floors(
        *args: object, **kwargs: object
    ) -> tuple[float | None, float | None]:
        floor_calls.append(kwargs.get("bench_version"))  # type: ignore[arg-type]
        return await orig_floors(*args, **kwargs)  # type: ignore[arg-type]

    async def _spy_capable(*args: object, **kwargs: object) -> set[str]:
        capable_calls.append(kwargs.get("bench_version"))  # type: ignore[arg-type]
        return await orig_capable(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(tickets_mod, "get_score_priority_floors", _spy_floors)
    monkeypatch.setattr(tickets_mod, "quorum_capable_validator_hotkeys", _spy_capable)

    older = await _seed_evaluating(
        session, created_at=_NOW - timedelta(minutes=10), name="older"
    )
    newer = await _seed_evaluating(
        session, created_at=_NOW - timedelta(minutes=5), name="newer"
    )

    # Ordinary mode: computes priority floors and capable fleet, serves older.
    async with session.begin():
        ticket = await issue_ticket(
            session,
            validator_hotkey="5ValOrdinary",
            now=_NOW,
            ttl=_TTL,
            bench_version=_BENCH,
            artifact_mode="screened_only",
        )
    assert ticket is not None
    assert ticket.agent_id == older
    assert floor_calls == [_BENCH]
    assert capable_calls == [_BENCH]

    # completion_first mode: skips get_score_priority_floors, walks past
    # ``older`` (already held by this validator via same_validator_blocking_status)
    # and leases ``newer`` on a second slot.
    floor_calls.clear()
    capable_calls.clear()
    async with session.begin():
        second = await issue_ticket(
            session,
            validator_hotkey="5ValOrdinary",
            slot_id="slot-1",
            now=_NOW,
            ttl=_TTL,
            bench_version=_BENCH,
            artifact_mode="screened_only",
            completion_first=True,
        )
    assert second is not None
    assert second.agent_id == newer
    assert floor_calls == []
    assert capable_calls == [_BENCH]

    # Dueling v16 with only_ready_dueling_slices=True: probes slice states when
    # a candidate exists, returning None if none are ready and issuing the
    # ready candidate once one is ready.
    dueling_a = await _seed_evaluating(
        session,
        created_at=_NOW - timedelta(minutes=2),
        name="dueling-a",
        dataset_version=16,
    )
    dueling_b = await _seed_evaluating(
        session,
        created_at=_NOW - timedelta(minutes=1),
        name="dueling-b",
        dataset_version=16,
    )
    slice_states: tuple[set[UUID], set[UUID]] = (set(), {dueling_a, dueling_b})
    slice_probe_calls: list[list[UUID]] = []

    async def _fake_slice_states(
        _session: AsyncSession,
        *,
        bench_version: int,
        validator_hotkey: str,
        agent_ids: list[UUID],
    ) -> tuple[set[UUID], set[UUID]]:
        assert bench_version == 16
        assert validator_hotkey == "5ValDueling"
        slice_probe_calls.append(list(agent_ids))
        return slice_states

    monkeypatch.setattr(
        tickets_mod, "dueling_slice_states_for_agents", _fake_slice_states
    )

    async with session.begin():
        none_ready = await issue_ticket(
            session,
            validator_hotkey="5ValDueling",
            now=_NOW,
            ttl=_TTL,
            bench_version=16,
            artifact_mode="screened_only",
            only_ready_dueling_slices=True,
        )
    assert none_ready is None
    assert len(slice_probe_calls) == 1
    assert set(slice_probe_calls[0]) == {dueling_a, dueling_b}

    slice_states = ({dueling_b}, {dueling_a})
    async with session.begin():
        ready_ticket = await issue_ticket(
            session,
            validator_hotkey="5ValDueling",
            now=_NOW,
            ttl=_TTL,
            bench_version=16,
            artifact_mode="screened_only",
            only_ready_dueling_slices=True,
        )
    assert ready_ticket is not None
    assert ready_ticket.agent_id == dueling_b
    assert len(slice_probe_calls) == 2
