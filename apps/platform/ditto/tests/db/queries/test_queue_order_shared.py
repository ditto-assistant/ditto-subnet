"""The preview and the allocator must rank the queue identically.

Three miner-visible divergences landed in one evening because the public queue
preview restated the allocator's ordering in Python instead of sharing it. The
tests here are the standing guarantee that a fourth cannot: over generated
fixture sets, the row :func:`ditto.db.queries.queue_order.preview_queue_order`
puts first is the row :func:`ditto.db.queries.tickets.issue_ticket` actually
leases.

Each historical divergence also has its own named regression below, seeded so
that the specific confusion that caused it (a coldkey that differs from its
hotkey; a stranded pre-rollout backlog) is present in the data.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.db.models import (
    Agent,
    BenchmarkDataset,
    BenchmarkRollout,
    DuelingSeason,
    EvaluationPayment,
    Score,
    SubmissionRetirement,
    ValidatorTicket,
)
from ditto.db.queries.attestation import record_attestation
from ditto.db.queries.benchmark_admission import activated_rollout_for_version
from ditto.db.queries.queue_order import (
    QueuePreviewEntry,
    owner_capacity_gate,
    owner_live_lease_agent_ids,
    preview_artifact_mode,
    preview_queue_order,
    queue_score_season_scope,
    resolve_owner_linkage,
    resolve_owner_linkage_batch,
    selected_owner_agent_id,
)
from ditto.db.queries.scores import SCORING_QUORUM
from ditto.db.queries.tickets import get_score_priority_floors, issue_ticket

pytestmark = pytest.mark.asyncio

_NOW = datetime(2026, 7, 25, 12, 0, 0, tzinfo=UTC)
_TTL = timedelta(minutes=90)
# The current scoreable era. This was v2 while v2 was still leasable; the
# bench-version floor now refuses to write a sub-7 ticket or score at all, and
# nothing here is about a particular benchmark -- the preview and the allocator
# have to agree on whatever era the fleet is on.
_BENCH = 7
_FRESH_VALIDATOR = "5FreshValidatorWithNoPriorTickets"


async def _seed_agent(
    session: AsyncSession,
    *,
    name: str,
    hotkey: str,
    coldkey: str | None,
    created_at: datetime,
    scores: tuple[float, ...] = (),
    live_lease_validator: str | None = None,
) -> UUID:
    """One waiting submission, with the ticket rows its scores imply.

    A recorded score always has an accepted ticket behind it in production --
    a validator cannot post one without holding a lease -- and the allocator's
    contender lane counts accepted tickets, so seeding scores alone would
    quietly disable the lane under test.

    The verified screened image and the dataset pin are here because ``_BENCH``
    is a post-v2 contract: ``queue_candidate_predicate`` filters out anything
    without them before ranking begins, so an agent seeded the v2 way is simply
    not in the queue and every ordering assertion below would pass vacuously.
    """
    agent_id = uuid4()
    async with session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=hotkey,
                name=name,
                sha256="ab" * 32,
                status=AgentStatus.EVALUATING,
                screening_policy_version=SCREENING_POLICY_VERSION,
                created_at=created_at,
                screened_image_sha256="12" * 32,
                screened_image_size_bytes=123,
                screened_image_id="sha256:" + "34" * 32,
                screened_image_ref=f"ditto-screen/{agent_id}:latest",
                screened_image_upload_id=uuid4(),
                screened_image_verified_at=created_at,
            )
        )
        await session.flush()
        session.add(
            BenchmarkDataset(
                agent_id=agent_id,
                bench_version=_BENCH,
                seed=1,
                sha256="cd" * 32,
                run_size="full",
            )
        )
        if coldkey is not None:
            session.add(
                EvaluationPayment(
                    block_hash=f"0x{uuid4().hex}",
                    extrinsic_index=0,
                    agent_id=agent_id,
                    miner_hotkey=hotkey,
                    miner_coldkey=coldkey,
                    amount_rao=1,
                    tao_usd_rate=Decimal("1"),
                    dest_address="5Destination",
                    timestamp=created_at,
                )
            )
        for index, composite in enumerate(scores):
            scorer = f"5Scorer{index}"
            session.add(
                Score(
                    agent_id=agent_id,
                    bench_version=_BENCH,
                    validator_hotkey=scorer,
                    run_id=f"run-{index}",
                    signature=None,
                    seed=index,
                    composite=composite,
                    tool_mean=composite,
                    memory_mean=composite,
                    median_ms=100,
                    n=114,
                    details={"bench_version": _BENCH},
                    generated_at=created_at + timedelta(minutes=index),
                )
            )
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    bench_version=_BENCH,
                    validator_hotkey=scorer,
                    slot_id="slot-0",
                    status=TicketStatus.SCORED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    purpose_revision=1,
                    issued_at=created_at + timedelta(minutes=index),
                    deadline=created_at + timedelta(minutes=index) + _TTL,
                    attempt_count=1,
                )
            )
        if live_lease_validator is not None:
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    bench_version=_BENCH,
                    validator_hotkey=live_lease_validator,
                    slot_id="slot-0",
                    status=TicketStatus.ISSUED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    purpose_revision=1,
                    issued_at=_NOW - timedelta(minutes=5),
                    deadline=_NOW + _TTL,
                    attempt_count=1,
                )
            )
    return agent_id


async def _preview_entries(
    session: AsyncSession,
    *,
    agent_ids: list[UUID],
    previous_generation: set[UUID] | None = None,
) -> dict[UUID, QueuePreviewEntry]:
    """The preview's verdict on ``agent_ids``: rank plus gate."""
    continuation, provisional = await get_score_priority_floors(
        session, bench_version=_BENCH
    )
    return await preview_queue_order(
        session,
        bench_version=_BENCH,
        now=_NOW,
        agent_ids=agent_ids,
        score_continuation_floor=continuation,
        provisional_contender_floor=provisional,
        rollout=await activated_rollout_for_version(session, bench_version=_BENCH),
        previous_generation_agent_ids=previous_generation or set(),
    )


async def _preview(
    session: AsyncSession,
    *,
    agent_ids: list[UUID],
    previous_generation: set[UUID] | None = None,
) -> list[UUID]:
    """The preview's ranking of ``agent_ids``, best first."""
    entries = await _preview_entries(
        session, agent_ids=agent_ids, previous_generation=previous_generation
    )
    return [entry.agent_id for entry in sorted(entries.values(), key=lambda e: e.rank)]


async def _allocator_pick(
    session: AsyncSession, *, validator_hotkey: str = _FRESH_VALIDATOR
) -> UUID | None:
    """What the allocator hands a validator holding no tickets at all.

    A fresh validator is deliberate: the per-validator terms the shared
    ordering cannot carry (``had_prior_ticket``, ``already_mine``, retry
    cooldowns) are all inert for it, so any disagreement with the preview is a
    real divergence rather than a rule the preview never claimed to model.
    """
    # The preview's reads leave an implicit transaction open on this session.
    await session.rollback()
    async with session.begin():
        ticket = await issue_ticket(
            session,
            validator_hotkey=validator_hotkey,
            now=_NOW,
            ttl=_TTL,
            bench_version=_BENCH,
            artifact_mode=preview_artifact_mode(_BENCH),
        )
        return None if ticket is None else ticket.agent_id


class TestPreviewMatchesAllocator:
    """The head of the preview is the row the allocator leases."""

    @pytest.mark.integration
    async def test_a_retired_submission_is_excluded_from_both(
        self, session: AsyncSession
    ) -> None:
        """Retirement is a real queue exclusion, not just a public label.

        The exclusion lives in ``queue_candidate_predicate`` rather than at
        ``issue_ticket``'s call site precisely so it cannot hold for one side
        and not the other: a row the allocator will never lease again must not
        be ranked by the preview as though it were next.
        """
        retired = await _seed_agent(
            session,
            name="retired",
            hotkey="5RetiredHotkey",
            coldkey="5RetiredColdkey",
            created_at=_NOW - timedelta(hours=10),
        )
        live = await _seed_agent(
            session,
            name="live",
            hotkey="5LiveHotkey",
            coldkey="5LiveColdkey",
            created_at=_NOW - timedelta(hours=1),
        )
        async with session.begin():
            session.add(
                SubmissionRetirement(
                    retirement_id=uuid4(),
                    agent_id=retired,
                    bench_version=_BENCH,
                    superseded_by_version=_BENCH + 1,
                    actor="operator",
                    reason="the generation this was queued against has closed",
                    expected_snapshot="waiting_validator",
                    score_count=0,
                    ticket_snapshot=[],
                )
            )

        entries = await _preview_entries(session, agent_ids=[retired, live])
        # The preview gates rather than drops, so the row still carries a
        # reason. ``/activity`` never even sends it here -- a retired row is not
        # in the waiting population -- but the two layers must agree if it does.
        assert entries[retired].gate == "not_leasable"
        assert entries[live].gate is None
        assert entries[retired].rank > entries[live].rank
        # The older row would otherwise be leased first; retirement is the only
        # reason the allocator skips it.
        assert await _allocator_pick(session) == live


class TestHistoricalDivergences:
    """One test per divergence that reached a miner."""

    @pytest.mark.integration
    async def test_previous_generation_never_holds_the_head_of_the_queue(
        self, session: AsyncSession
    ) -> None:
        """#448: stranded pre-rollout rows outranked every fresh submission.

        They are served only by the carryover and source-backfill lanes, which
        the operator policy holds strictly behind the whole desired era, so a
        preview that ranks them by arrival tells miners the opposite of what
        the fleet will do -- the report that named v6 work as being graded
        ahead of v7.
        """
        rollout_started = _NOW - timedelta(days=2)
        stranded = await _seed_agent(
            session,
            name="stranded",
            hotkey="5StrandedHotkey",
            coldkey="5ColdStranded",
            created_at=rollout_started - timedelta(days=5),
        )
        fresh = await _seed_agent(
            session,
            name="fresh",
            hotkey="5FreshHotkey",
            coldkey="5ColdFresh",
            created_at=rollout_started + timedelta(hours=6),
        )
        async with session.begin():
            session.add(
                BenchmarkRollout(
                    rollout_id=uuid4(),
                    from_version=_BENCH - 1,
                    desired_version=_BENCH,
                    status="collecting",
                    cohort_size=5,
                    created_at=rollout_started,
                )
            )

        entries = await _preview_entries(
            session,
            agent_ids=[stranded, fresh],
            previous_generation={stranded},
        )
        assert entries[fresh].rank == 1
        assert entries[stranded].rank == 2
        # And it must not be presentable as imminent at any rank.
        assert entries[stranded].gate == "previous_generation"
        assert entries[fresh].gate is None


class TestFleetWideOwnerReads:
    """The preview asks both owner questions once, not once per miner."""

    async def _seed_owners(self, session: AsyncSession, count: int) -> list[UUID]:
        """Per owner: one started, one waiting, one leased, or only legacy rows."""
        agent_ids: list[UUID] = []
        for index in range(count):
            shape = index % 4
            for generation in range(2):
                started = generation == 0
                agent_ids.append(
                    await _seed_agent(
                        session,
                        name=f"owner-{index}-{generation}",
                        # A paid owner rotates hotkeys; a legacy one cannot.
                        hotkey=f"5Hot{index}"
                        + ("" if shape == 3 else f"x{generation}"),
                        coldkey=None if shape == 3 else f"5Cold{index}",
                        created_at=_NOW - timedelta(hours=count * 2 - index),
                        scores=(0.6,) if started and shape in (0, 3) else (),
                        live_lease_validator=(
                            f"5Leaser{index}" if started and shape == 1 else None
                        ),
                    )
                )
        return agent_ids

    @pytest.mark.integration
    async def test_gates_match_the_allocators_per_owner_answers(
        self, session: AsyncSession
    ) -> None:
        agent_ids = await self._seed_owners(session, 8)
        entries = await _preview_entries(session, agent_ids=agent_ids)
        gates = set()
        for agent_id in agent_ids:
            linkage = await resolve_owner_linkage(session, agent_id=agent_id)
            expected = owner_capacity_gate(
                agent_id=agent_id,
                selected_agent_id=await selected_owner_agent_id(
                    session,
                    linkage=linkage,
                    bench_version=_BENCH,
                    now=_NOW,
                    provisional_contender_floor=None,
                    rollout=None,
                    capable_validator_hotkeys=(),
                ),
                live_lease_agent_ids=await owner_live_lease_agent_ids(
                    session, linkage=linkage, now=_NOW
                ),
            )
            assert entries[agent_id].gate == expected
            gates.add(expected)
        assert gates == {None, "owner_serialized"}

    @pytest.mark.integration
    async def test_statement_count_does_not_grow_with_owners(
        self, session: AsyncSession, engine: AsyncEngine
    ) -> None:
        agent_ids = await self._seed_owners(session, 12)
        statements: list[str] = []

        def _record(_conn, _cursor, statement, *_rest) -> None:
            statements.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", _record)
        try:
            await _preview_entries(session, agent_ids=agent_ids[:2])
            one_owner = len(statements)
            statements.clear()
            await _preview_entries(session, agent_ids=agent_ids)
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _record)
        assert len(statements) == one_owner


class TestOwnerLinkage:
    """The batch resolver the preview uses must match the allocator's."""

    @pytest.mark.integration
    async def test_batch_linkage_matches_the_per_candidate_resolver(
        self, session: AsyncSession
    ) -> None:
        """Two hops, resolved two ways, over a deliberately tangled ledger."""
        agent_ids = [
            await _seed_agent(
                session,
                name="one",
                hotkey="5Rotating",
                coldkey="5ColdOne",
                created_at=_NOW - timedelta(hours=3),
            ),
            await _seed_agent(
                session,
                name="two",
                hotkey="5Rotating",
                coldkey="5ColdTwo",
                created_at=_NOW - timedelta(hours=2),
            ),
            await _seed_agent(
                session,
                name="three",
                hotkey="5Other",
                coldkey="5ColdTwo",
                created_at=_NOW - timedelta(hours=1),
            ),
            # A legacy row with no payment at all.
            await _seed_agent(
                session,
                name="legacy",
                hotkey="5LegacyOnly",
                coldkey=None,
                created_at=_NOW,
            ),
        ]

        batch = await resolve_owner_linkage_batch(session, agent_ids=agent_ids)
        for agent_id in agent_ids:
            assert batch[agent_id] == await resolve_owner_linkage(
                session, agent_id=agent_id
            )

    @pytest.mark.integration
    async def test_attested_hotkeys_share_one_capacity_owner(
        self, session: AsyncSession
    ) -> None:
        """A proved cross-coldkey owner link also serializes queue capacity."""
        hotkey_a = "5AttestedOwnerA"
        hotkey_b = "5AttestedOwnerB"
        agent_a = await _seed_agent(
            session,
            name="linked-a",
            hotkey=hotkey_a,
            coldkey="5LinkedColdA",
            created_at=_NOW - timedelta(hours=1),
        )
        agent_b = await _seed_agent(
            session,
            name="linked-b",
            hotkey=hotkey_b,
            coldkey="5LinkedColdB",
            created_at=_NOW,
        )
        async with session.begin():
            await record_attestation(
                session,
                netuid=118,
                hotkey_lo=min(hotkey_a, hotkey_b),
                hotkey_hi=max(hotkey_a, hotkey_b),
                nonce=uuid4(),
                issued_at=_NOW,
                lo_key_kind="hotkey",
                lo_signer=min(hotkey_a, hotkey_b),
                lo_signature="ab" * 64,
                hi_key_kind="hotkey",
                hi_signer=max(hotkey_a, hotkey_b),
                hi_signature="cd" * 64,
            )

        linkage_a = await resolve_owner_linkage(session, agent_id=agent_a)
        linkage_b = await resolve_owner_linkage(session, agent_id=agent_b)
        assert linkage_a.hotkeys == linkage_b.hotkeys == frozenset({hotkey_a, hotkey_b})
        assert (
            linkage_a.coldkeys
            == linkage_b.coldkeys
            == frozenset({"5LinkedColdA", "5LinkedColdB"})
        )
        batch = await resolve_owner_linkage_batch(session, agent_ids=(agent_a, agent_b))
        assert batch[agent_a] == linkage_a
        assert batch[agent_b] == linkage_b


class TestOwnerCapacityGate:
    """The one predicate the preview and the allocator both ask.

    Exercised directly because its inputs -- a pin, a live-lease set, a ceiling
    and which pass is running -- are cheap to state exactly here and expensive
    to arrange as fixtures, and because every one of these cases is a rule
    somebody could plausibly "simplify" away.
    """

    def _ids(self, count: int) -> list[UUID]:
        return [UUID(int=index + 1) for index in range(count)]


async def _seed_finalized_floors(
    session: AsyncSession,
    *,
    composites: tuple[float, ...],
    bench_version: int = _BENCH,
    dueling_season_id: UUID | None = None,
) -> None:
    """Seed finalized SCORED agents to establish exact priority floors."""
    async with session.begin():
        for rank, composite in enumerate(composites):
            agent_id = uuid4()
            session.add(
                Agent(
                    agent_id=agent_id,
                    miner_hotkey=f"5FloorOwner-{bench_version}-{rank}",
                    name=f"floor-owner-{rank}",
                    sha256=f"{rank + 1000:064x}",
                    status=AgentStatus.SCORED,
                    screening_policy_version=SCREENING_POLICY_VERSION,
                    created_at=_NOW - timedelta(days=3, minutes=rank),
                )
            )
            for validator_index in range(SCORING_QUORUM):
                session.add(
                    Score(
                        agent_id=agent_id,
                        bench_version=bench_version,
                        dueling_season_id=dueling_season_id,
                        validator_hotkey=f"5FloorVal-{bench_version}-{rank}-{validator_index}",
                        run_id=f"floor-{bench_version}-{rank}-{validator_index}",
                        signature=None,
                        seed=validator_index,
                        composite=composite,
                        tool_mean=composite,
                        memory_mean=composite,
                        median_ms=100,
                        n=114,
                        details={"bench_version": bench_version},
                        generated_at=_NOW - timedelta(days=2),
                    )
                )


class TestBelowFloorOwnerUnpinning:
    """A 2-of-3 ``below_score_floor`` row must not hold the owner's pin.

    Regression for the live SN118 bug where an owner's demoted 2-of-3
    submission (first score >= ``provisional_contender_floor``, max of 2 scores
    < ``score_continuation_floor``) sat in ``below_floor_lane = 1`` while
    holding ``selected_owner_agent_id`` and trapping newer above-floor siblings
    at ``owner_serialized``.
    """

    # 5th finalized = 0.60 (score_continuation_floor),
    # 10th finalized = 0.52 (provisional_contender_floor).
    _FLOOR_COMPOSITES = (0.75, 0.70, 0.66, 0.63, 0.60, 0.58, 0.56, 0.55, 0.54, 0.52)

    @pytest.mark.integration
    async def test_below_floor_two_of_three_releases_pin_for_contender_siblings(
        self, session: AsyncSession
    ) -> None:
        await _seed_finalized_floors(session, composites=self._FLOOR_COMPOSITES)
        payer = "5ColdIcdi"
        # Matches the live ICDI v14/v15/v16 shape.
        v14 = await _seed_agent(
            session,
            name="icdi-v14",
            hotkey="5IcdiHotkey14",
            coldkey=payer,
            created_at=_NOW - timedelta(hours=6),
            scores=(0.57, 0.59),
        )
        v15 = await _seed_agent(
            session,
            name="icdi-v15",
            hotkey="5IcdiHotkey15",
            coldkey=payer,
            created_at=_NOW - timedelta(hours=3),
            scores=(0.68,),
        )
        v16 = await _seed_agent(
            session,
            name="icdi-v16",
            hotkey="5IcdiHotkey16",
            coldkey=payer,
            created_at=_NOW - timedelta(hours=1),
            scores=(0.67,),
        )

        continuation, provisional = await get_score_priority_floors(
            session, bench_version=_BENCH
        )
        assert continuation == pytest.approx(0.60)
        assert provisional == pytest.approx(0.52)

        linkage = await resolve_owner_linkage(session, agent_id=v15)
        pinned = await selected_owner_agent_id(
            session,
            linkage=linkage,
            bench_version=_BENCH,
            now=_NOW,
            provisional_contender_floor=provisional,
            rollout=None,
            capable_validator_hotkeys=(),
            score_continuation_floor=continuation,
        )
        assert pinned == v15

        entries = await _preview_entries(session, agent_ids=[v14, v15, v16])
        assert entries[v15].gate is None
        assert entries[v15].rank == 1
        assert entries[v16].gate == "owner_serialized"
        assert entries[v14].gate == "owner_serialized"

        await session.rollback()
        async with session.begin():
            ticket = await issue_ticket(
                session,
                validator_hotkey=_FRESH_VALIDATOR,
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
                artifact_mode=preview_artifact_mode(_BENCH),
                owner_concurrent_submission_limit=1,
            )
        assert ticket is not None
        assert ticket.agent_id == v15

    @pytest.mark.integration
    async def test_below_floor_two_of_three_releases_pin_for_zero_score_sibling(
        self, session: AsyncSession
    ) -> None:
        await _seed_finalized_floors(session, composites=self._FLOOR_COMPOSITES)
        payer = "5ColdFresh"
        below = await _seed_agent(
            session,
            name="below-2of3",
            hotkey="5FreshSiblingHotkeyA",
            coldkey=payer,
            created_at=_NOW - timedelta(hours=6),
            scores=(0.57, 0.59),
        )
        fresh = await _seed_agent(
            session,
            name="fresh-0of3",
            hotkey="5FreshSiblingHotkeyB",
            coldkey=payer,
            created_at=_NOW - timedelta(hours=1),
            scores=(),
        )

        continuation, provisional = await get_score_priority_floors(
            session, bench_version=_BENCH
        )
        linkage = await resolve_owner_linkage(session, agent_id=fresh)
        pinned = await selected_owner_agent_id(
            session,
            linkage=linkage,
            bench_version=_BENCH,
            now=_NOW,
            provisional_contender_floor=provisional,
            rollout=None,
            capable_validator_hotkeys=(),
            score_continuation_floor=continuation,
        )
        assert pinned is None

        entries = await _preview_entries(session, agent_ids=[below, fresh])
        assert entries[fresh].gate is None
        assert entries[fresh].rank == 1
        assert entries[below].gate is None
        assert entries[below].rank == 2

        await session.rollback()
        async with session.begin():
            ticket = await issue_ticket(
                session,
                validator_hotkey=_FRESH_VALIDATOR,
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
                artifact_mode=preview_artifact_mode(_BENCH),
                owner_concurrent_submission_limit=1,
            )
        assert ticket is not None
        assert ticket.agent_id == fresh

    @pytest.mark.integration
    async def test_two_of_three_at_or_above_continuation_floor_keeps_pin(
        self, session: AsyncSession
    ) -> None:
        await _seed_finalized_floors(session, composites=self._FLOOR_COMPOSITES)
        payer = "5ColdAbove"
        # Highest recorded score equals continuation floor (0.60): still viable.
        older = await _seed_agent(
            session,
            name="older-viable-2of3",
            hotkey="5AboveFloorHotkeyA",
            coldkey=payer,
            created_at=_NOW - timedelta(hours=6),
            scores=(0.57, 0.60),
        )
        newer = await _seed_agent(
            session,
            name="newer-1of3",
            hotkey="5AboveFloorHotkeyB",
            coldkey=payer,
            created_at=_NOW - timedelta(hours=1),
            scores=(0.72,),
        )

        continuation, provisional = await get_score_priority_floors(
            session, bench_version=_BENCH
        )
        linkage = await resolve_owner_linkage(session, agent_id=newer)
        pinned = await selected_owner_agent_id(
            session,
            linkage=linkage,
            bench_version=_BENCH,
            now=_NOW,
            provisional_contender_floor=provisional,
            rollout=None,
            capable_validator_hotkeys=(),
            score_continuation_floor=continuation,
        )
        assert pinned == older

        entries = await _preview_entries(session, agent_ids=[older, newer])
        assert entries[older].gate is None
        assert entries[newer].gate == "owner_serialized"

        await session.rollback()
        async with session.begin():
            ticket = await issue_ticket(
                session,
                validator_hotkey=_FRESH_VALIDATOR,
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
                artifact_mode=preview_artifact_mode(_BENCH),
                owner_concurrent_submission_limit=1,
            )
        assert ticket is not None
        assert ticket.agent_id == older

    @pytest.mark.integration
    async def test_one_of_three_between_floors_still_keeps_pin(
        self, session: AsyncSession
    ) -> None:
        """Median-of-3 cannot be bounded after 1 score, so 1-of-3 stays pinned."""
        await _seed_finalized_floors(session, composites=self._FLOOR_COMPOSITES)
        payer = "5ColdMid"
        older = await _seed_agent(
            session,
            name="older-1of3-mid",
            hotkey="5OneOfThreeHotkeyA",
            coldkey=payer,
            created_at=_NOW - timedelta(hours=6),
            scores=(0.55,),
        )
        newer = await _seed_agent(
            session,
            name="newer-0of3",
            hotkey="5OneOfThreeHotkeyB",
            coldkey=payer,
            created_at=_NOW - timedelta(hours=1),
            scores=(),
        )

        continuation, provisional = await get_score_priority_floors(
            session, bench_version=_BENCH
        )
        linkage = await resolve_owner_linkage(session, agent_id=newer)
        pinned = await selected_owner_agent_id(
            session,
            linkage=linkage,
            bench_version=_BENCH,
            now=_NOW,
            provisional_contender_floor=provisional,
            rollout=None,
            capable_validator_hotkeys=(),
            score_continuation_floor=continuation,
        )
        assert pinned == older

        entries = await _preview_entries(session, agent_ids=[older, newer])
        assert entries[older].gate is None
        assert entries[newer].gate == "owner_serialized"

        await session.rollback()
        async with session.begin():
            ticket = await issue_ticket(
                session,
                validator_hotkey=_FRESH_VALIDATOR,
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
                artifact_mode=preview_artifact_mode(_BENCH),
                owner_concurrent_submission_limit=1,
            )
        assert ticket is not None
        assert ticket.agent_id == older

    @pytest.mark.integration
    async def test_none_continuation_floor_leaves_pinning_unchanged(
        self, session: AsyncSession
    ) -> None:
        payer = "5ColdNone"
        older = await _seed_agent(
            session,
            name="older-2of3-no-floor",
            hotkey="5NoFloorHotkeyA",
            coldkey=payer,
            created_at=_NOW - timedelta(hours=6),
            scores=(0.10, 0.20),
        )
        newer = await _seed_agent(
            session,
            name="newer-0of3-no-floor",
            hotkey="5NoFloorHotkeyB",
            coldkey=payer,
            created_at=_NOW - timedelta(hours=1),
            scores=(),
        )

        continuation, provisional = await get_score_priority_floors(
            session, bench_version=_BENCH
        )
        assert continuation is None
        assert provisional is None

        linkage = await resolve_owner_linkage(session, agent_id=newer)
        pinned = await selected_owner_agent_id(
            session,
            linkage=linkage,
            bench_version=_BENCH,
            now=_NOW,
            provisional_contender_floor=None,
            rollout=None,
            capable_validator_hotkeys=(),
            score_continuation_floor=None,
        )
        assert pinned == older

        entries = await _preview_entries(session, agent_ids=[older, newer])
        assert entries[older].gate is None
        assert entries[newer].gate == "owner_serialized"

        await session.rollback()
        async with session.begin():
            ticket = await issue_ticket(
                session,
                validator_hotkey=_FRESH_VALIDATOR,
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
                artifact_mode=preview_artifact_mode(_BENCH),
                owner_concurrent_submission_limit=1,
            )
        assert ticket is not None
        assert ticket.agent_id == older

    @pytest.mark.integration
    async def test_below_floor_two_of_three_remains_leasable_when_queue_drains(
        self, session: AsyncSession
    ) -> None:
        await _seed_finalized_floors(session, composites=self._FLOOR_COMPOSITES)
        below = await _seed_agent(
            session,
            name="sole-below-floor",
            hotkey="5SoleBelowHotkey",
            coldkey="5SoleBelowColdkey",
            created_at=_NOW - timedelta(hours=6),
            scores=(0.57, 0.59),
        )

        entries = await _preview_entries(session, agent_ids=[below])
        assert entries[below].gate is None
        assert entries[below].leasable

        await session.rollback()
        async with session.begin():
            ticket = await issue_ticket(
                session,
                validator_hotkey=_FRESH_VALIDATOR,
                now=_NOW,
                ttl=_TTL,
                bench_version=_BENCH,
                artifact_mode=preview_artifact_mode(_BENCH),
                owner_concurrent_submission_limit=1,
            )
        assert ticket is not None
        assert ticket.agent_id == below

    async def _seed_dueling_seasons(
        self,
        session: AsyncSession,
        *,
        bench_version: int,
        season_indices: tuple[int, int, int] = (26312, 26314, 26315),
    ) -> tuple[UUID, UUID, UUID]:
        """Seed expired, previous, and current open dueling seasons."""
        season_expired, season_prev, season_curr = uuid4(), uuid4(), uuid4()
        async with session.begin():
            for order, (sid, idx, status) in enumerate(
                (
                    (season_expired, season_indices[0], "closed"),
                    (season_prev, season_indices[1], "closed"),
                    (season_curr, season_indices[2], "open"),
                ),
                start=1,
            ):
                session.add(
                    DuelingSeason(
                        id=sid,
                        bench_version=bench_version,
                        season_index=idx,
                        shadow=False,
                        status=status,
                        commitment=f"{idx:064x}",
                        secret=bytes([order]) * 32,
                        committed_at=_NOW - timedelta(days=10 - order),
                        rounds_per_season=4,
                        anchor_block=1000 + idx,
                        anchor_block_hash="0x" + f"{idx + 20:064x}",
                        season_seed=f"{idx + 30:064x}",
                        columns=[],
                        opened_at=_NOW - timedelta(days=10 - order),
                        detail={},
                    )
                )
        return season_expired, season_prev, season_curr

    async def _seed_dueling_agent(
        self,
        session: AsyncSession,
        *,
        bench_version: int,
        name: str,
        hotkey: str,
        coldkey: str,
        created_at: datetime,
        season_scores: tuple[tuple[UUID, float], ...],
    ) -> UUID:
        """Seed an EVALUATING dueling-bench agent with scored tickets for each score."""
        agent_id = uuid4()
        async with session.begin():
            session.add(
                Agent(
                    agent_id=agent_id,
                    miner_hotkey=hotkey,
                    name=name,
                    sha256=uuid4().hex * 2,
                    status=AgentStatus.EVALUATING,
                    screening_policy_version=SCREENING_POLICY_VERSION,
                    created_at=created_at,
                    screened_image_sha256="12" * 32,
                    screened_image_size_bytes=123,
                    screened_image_id="sha256:" + "34" * 32,
                    screened_image_ref=f"ditto-screen/{agent_id}:latest",
                    screened_image_upload_id=uuid4(),
                    screened_image_verified_at=created_at,
                )
            )
            await session.flush()
            session.add(
                BenchmarkDataset(
                    agent_id=agent_id,
                    bench_version=bench_version,
                    seed=1,
                    sha256="cd" * 32,
                    run_size="full",
                )
            )
            session.add(
                EvaluationPayment(
                    block_hash=f"0x{uuid4().hex}",
                    extrinsic_index=0,
                    agent_id=agent_id,
                    miner_hotkey=hotkey,
                    miner_coldkey=coldkey,
                    amount_rao=1,
                    tao_usd_rate=Decimal("1"),
                    dest_address="5Destination",
                    timestamp=created_at,
                )
            )
            for idx, (sid, composite) in enumerate(season_scores):
                scorer = f"5DuelScorer-{name}-{idx}"
                scored_at = created_at + timedelta(minutes=idx)
                session.add(
                    Score(
                        agent_id=agent_id,
                        bench_version=bench_version,
                        dueling_season_id=sid,
                        validator_hotkey=scorer,
                        run_id=f"duel-{name}-{idx}",
                        signature=None,
                        seed=idx,
                        composite=composite,
                        tool_mean=composite,
                        memory_mean=composite,
                        median_ms=100,
                        n=114,
                        details={"bench_version": bench_version},
                        created_at=scored_at,
                        generated_at=scored_at,
                    )
                )
                session.add(
                    ValidatorTicket(
                        agent_id=agent_id,
                        bench_version=bench_version,
                        validator_hotkey=scorer,
                        slot_id="slot-0",
                        status=TicketStatus.SCORED,
                        purpose=TicketPurpose.CANONICAL_QUORUM,
                        purpose_revision=1,
                        issued_at=scored_at,
                        deadline=scored_at + _TTL,
                        attempt_count=1,
                        dueling_season_id=sid,
                    )
                )
        return agent_id

    @pytest.mark.integration
    async def test_expired_season_below_floor_stays_demoted_and_releases_pin_bench_v20(
        self, session: AsyncSession
    ) -> None:
        """Live bench v20 regression: expired-season 2-of-3 below_score_floor rows
        stay in ``below_floor_lane = 1`` and never pin ``selected_owner_agent_id``."""
        dueling_bench = 20
        season_expired, season_prev, season_curr = await self._seed_dueling_seasons(
            session, bench_version=dueling_bench
        )
        # 5 finalized owners -> score_continuation_floor=0.60262, provisional=None
        # (matching live bench v20 with <10 finalized owners in the 2-season window).
        await _seed_finalized_floors(
            session,
            composites=(0.75, 0.70, 0.66, 0.63, 0.60262),
            bench_version=dueling_bench,
            dueling_season_id=season_curr,
        )

        # Matches live prod rows: snow111-mem v1 (oldest, 2/3 expired below floor),
        # ICDI v14 (2/3 in expired season 26312 below floor), ICDI v15/v16 (1/3 in
        # season 26314 above floor), plus a newer 0-of-3 submission.
        snow111 = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="snow111-mem-v1",
            hotkey="5Snow111Hotkey",
            coldkey="5Snow111Cold",
            created_at=_NOW - timedelta(hours=10),
            season_scores=((season_expired, 0.05), (season_expired, 0.052)),
        )
        icdi_v14 = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="icdi-v14",
            hotkey="5IcdiV20Hot14",
            coldkey="5IcdiV20Cold",
            created_at=_NOW - timedelta(hours=8),
            season_scores=((season_expired, 0.5761), (season_expired, 0.5908)),
        )
        icdi_v15 = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="icdi-v15",
            hotkey="5IcdiV20Hot15",
            coldkey="5IcdiV20Cold",
            created_at=_NOW - timedelta(hours=4),
            season_scores=((season_prev, 0.6877),),
        )
        icdi_v16 = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="icdi-v16",
            hotkey="5IcdiV20Hot16",
            coldkey="5IcdiV20Cold",
            created_at=_NOW - timedelta(hours=2),
            season_scores=((season_prev, 0.6805),),
        )
        fresh_other = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="fresh-other",
            hotkey="5FreshOtherHot",
            coldkey="5FreshCold",
            created_at=_NOW - timedelta(hours=1),
            season_scores=(),
        )

        continuation, provisional = await get_score_priority_floors(
            session, bench_version=dueling_bench
        )
        assert continuation == pytest.approx(0.60262)
        assert provisional is None

        season_scope = await queue_score_season_scope(
            session, bench_version=dueling_bench
        )
        assert season_scope is not None

        # ICDI v14 must NOT stay pinned even though its tickets are unscoped
        # and provisional_contender_floor is None.
        icdi_linkage = await resolve_owner_linkage(session, agent_id=icdi_v15)
        assert (
            await selected_owner_agent_id(
                session,
                linkage=icdi_linkage,
                bench_version=dueling_bench,
                now=_NOW,
                provisional_contender_floor=provisional,
                rollout=None,
                capable_validator_hotkeys=(),
                score_continuation_floor=continuation,
                score_season_scope=season_scope,
            )
            == icdi_v15
        )

        preview = await preview_queue_order(
            session,
            bench_version=dueling_bench,
            now=_NOW,
            agent_ids=[snow111, icdi_v14, icdi_v15, icdi_v16, fresh_other],
            score_continuation_floor=continuation,
            provisional_contender_floor=provisional,
            rollout=None,
        )
        # ICDI v15 is Rank #1 (contender lane); fresh_other is Rank #2;
        # snow111 stays demoted in below_floor_lane behind both (never Rank #1!).
        assert preview[icdi_v15].gate is None
        assert preview[icdi_v15].rank == 1
        assert preview[fresh_other].gate is None
        assert preview[fresh_other].rank == 2
        assert preview[snow111].gate is None
        assert preview[snow111].rank == 3
        assert preview[icdi_v16].gate == "owner_serialized"
        assert preview[icdi_v14].gate == "owner_serialized"
        assert preview[icdi_v16].rank < preview[icdi_v14].rank

        # Allocator agrees step-for-step with preview_queue_order:
        # icdi_v15 (1/3 contender) fills its remaining 2 quorum slots first,
        # then fresh_other (0/3) fills its 3 quorum slots, and snow111 (2/3
        # expired below_score_floor) is leased last once the queue drains.
        await session.rollback()
        async with session.begin():
            leases = [
                await issue_ticket(
                    session,
                    validator_hotkey=f"5V20FreshVal{i}",
                    now=_NOW,
                    ttl=_TTL,
                    bench_version=dueling_bench,
                    artifact_mode=preview_artifact_mode(dueling_bench),
                    owner_concurrent_submission_limit=1,
                )
                for i in range(6)
            ]
        assert [t.agent_id if t is not None else None for t in leases] == [
            icdi_v15,
            icdi_v15,
            fresh_other,
            fresh_other,
            fresh_other,
            snow111,
        ]

    @pytest.mark.integration
    async def test_expired_and_mixed_below_floor_release_pin_with_provisional_floor(
        self, session: AsyncSession
    ) -> None:
        """Both pure-expired and mixed-season 2-of-3 below-floor rows stay demoted
        and release the owner pin when both priority floors are active."""
        dueling_bench = 20
        season_expired, _season_prev, season_curr = await self._seed_dueling_seasons(
            session, bench_version=dueling_bench
        )
        await _seed_finalized_floors(
            session,
            composites=self._FLOOR_COMPOSITES,
            bench_version=dueling_bench,
            dueling_season_id=season_curr,
        )

        # Owner A: expired 2-of-3 below floor + fresh 0-of-3 sibling.
        expired_below = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="expired-below-2of3",
            hotkey="5V20OwnerA1",
            coldkey="5V20ColdA",
            created_at=_NOW - timedelta(hours=8),
            season_scores=((season_expired, 0.57), (season_expired, 0.59)),
        )
        fresh_sibling = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="fresh-0of3-sibling",
            hotkey="5V20OwnerA2",
            coldkey="5V20ColdA",
            created_at=_NOW - timedelta(hours=1),
            season_scores=(),
        )

        # Owner B: 1 expired + 1 current score, both below 0.60 continuation floor.
        mixed_below = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="mixed-below-2of3",
            hotkey="5V20OwnerB1",
            coldkey="5V20ColdB",
            created_at=_NOW - timedelta(hours=7),
            season_scores=((season_expired, 0.55), (season_curr, 0.58)),
        )
        curr_contender = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="curr-contender-1of3",
            hotkey="5V20OwnerB2",
            coldkey="5V20ColdB",
            created_at=_NOW - timedelta(hours=2),
            season_scores=((season_curr, 0.68),),
        )

        continuation, provisional = await get_score_priority_floors(
            session, bench_version=dueling_bench
        )
        assert continuation == pytest.approx(0.60)
        assert provisional == pytest.approx(0.52)
        season_scope = await queue_score_season_scope(
            session, bench_version=dueling_bench
        )
        assert season_scope is not None

        linkage_a = await resolve_owner_linkage(session, agent_id=fresh_sibling)
        assert (
            await selected_owner_agent_id(
                session,
                linkage=linkage_a,
                bench_version=dueling_bench,
                now=_NOW,
                provisional_contender_floor=provisional,
                rollout=None,
                capable_validator_hotkeys=(),
                score_continuation_floor=continuation,
                score_season_scope=season_scope,
            )
            is None
        )
        linkage_b = await resolve_owner_linkage(session, agent_id=curr_contender)
        assert (
            await selected_owner_agent_id(
                session,
                linkage=linkage_b,
                bench_version=dueling_bench,
                now=_NOW,
                provisional_contender_floor=provisional,
                rollout=None,
                capable_validator_hotkeys=(),
                score_continuation_floor=continuation,
                score_season_scope=season_scope,
            )
            == curr_contender
        )

        preview_a = await preview_queue_order(
            session,
            bench_version=dueling_bench,
            now=_NOW,
            agent_ids=[expired_below, fresh_sibling],
            score_continuation_floor=continuation,
            provisional_contender_floor=provisional,
            rollout=None,
        )
        assert preview_a[fresh_sibling].gate is None
        assert preview_a[fresh_sibling].rank == 1
        assert preview_a[expired_below].gate is None
        assert preview_a[expired_below].rank == 2

        preview_b = await preview_queue_order(
            session,
            bench_version=dueling_bench,
            now=_NOW,
            agent_ids=[mixed_below, curr_contender],
            score_continuation_floor=continuation,
            provisional_contender_floor=provisional,
            rollout=None,
        )
        assert preview_b[curr_contender].gate is None
        assert preview_b[curr_contender].rank == 1
        assert preview_b[mixed_below].gate == "owner_serialized"

        await session.rollback()
        async with session.begin():
            ticket_a = await issue_ticket(
                session,
                validator_hotkey="5V20FreshValA",
                now=_NOW,
                ttl=_TTL,
                bench_version=dueling_bench,
                artifact_mode=preview_artifact_mode(dueling_bench),
                only_agent_ids=(expired_below, fresh_sibling),
                owner_concurrent_submission_limit=1,
            )
            ticket_b = await issue_ticket(
                session,
                validator_hotkey="5V20FreshValB",
                now=_NOW,
                ttl=_TTL,
                bench_version=dueling_bench,
                artifact_mode=preview_artifact_mode(dueling_bench),
                only_agent_ids=(mixed_below, curr_contender),
                owner_concurrent_submission_limit=1,
            )
        assert ticket_a is not None and ticket_a.agent_id == fresh_sibling
        assert ticket_b is not None and ticket_b.agent_id == curr_contender

    @pytest.mark.integration
    async def test_expired_above_floor_overflows_and_first_score_is_season_scoped(
        self, session: AsyncSession
    ) -> None:
        """Expired-season 2-of-3 rows above floor do not inflate contenders or jump
        ahead of fresh work; ``owner_first_score`` remains season-scoped."""
        dueling_bench = 20
        season_expired, _season_prev, season_curr = await self._seed_dueling_seasons(
            session, bench_version=dueling_bench
        )
        await _seed_finalized_floors(
            session,
            composites=self._FLOOR_COMPOSITES,
            bench_version=dueling_bench,
            dueling_season_id=season_curr,
        )

        # Expired 2-of-3 with high scores (0.90, 0.92): must NOT enter the
        # season-scoped contender lane and must land in overflow_two_score_lane = 1
        # behind a newer untouched 0-of-3 row.
        expired_high = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="expired-high-2of3",
            hotkey="5V20ExpHighHot",
            coldkey="5ColdExp",
            created_at=_NOW - timedelta(hours=8),
            season_scores=((season_expired, 0.90), (season_expired, 0.92)),
        )
        fresh_untouched = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="fresh-untouched",
            hotkey="5V20FreshHot",
            coldkey="5ColdFresh",
            created_at=_NOW - timedelta(hours=1),
            season_scores=(),
        )
        curr_contender = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="curr-contender",
            hotkey="5V20ContenderHot",
            coldkey="5ColdTop",
            created_at=_NOW - timedelta(hours=2),
            season_scores=((season_curr, 0.65),),
        )

        # Owner D: 1 expired low score (0.40 < provisional floor 0.52) plus
        # 1 current viable score (0.62 >= continuation floor 0.60). Season-scoped
        # owner_first_score sees 0.62 >= 0.52 and max(0.40, 0.62) >= 0.60, so
        # the row keeps its pin.
        recovered = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="recovered-mixed-2of3",
            hotkey="5V20OwnerD1",
            coldkey="5V20ColdD",
            created_at=_NOW - timedelta(hours=5),
            season_scores=((season_expired, 0.40), (season_curr, 0.62)),
        )
        owner_d_newer = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="owner-d-newer",
            hotkey="5V20OwnerD2",
            coldkey="5V20ColdD",
            created_at=_NOW - timedelta(hours=1),
            season_scores=(),
        )

        # Owner E: a 1-of-3 row whose only score (0.70) is in an expired season
        # has NULL season-scoped owner_first_score, so it must NOT pin the owner
        # when provisional_contender_floor is active.
        expired_one = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="expired-one-1of3",
            hotkey="5V20OwnerE1",
            coldkey="5V20ColdE",
            created_at=_NOW - timedelta(hours=5),
            season_scores=((season_expired, 0.70),),
        )
        owner_e_newer = await self._seed_dueling_agent(
            session,
            bench_version=dueling_bench,
            name="owner-e-newer",
            hotkey="5V20OwnerE2",
            coldkey="5V20ColdE",
            created_at=_NOW - timedelta(hours=1),
            season_scores=((season_curr, 0.66),),
        )

        continuation, provisional = await get_score_priority_floors(
            session, bench_version=dueling_bench
        )
        assert continuation == pytest.approx(0.60)
        assert provisional == pytest.approx(0.52)
        season_scope = await queue_score_season_scope(
            session, bench_version=dueling_bench
        )
        assert season_scope is not None

        preview_rank = await preview_queue_order(
            session,
            bench_version=dueling_bench,
            now=_NOW,
            agent_ids=[expired_high, fresh_untouched, curr_contender],
            score_continuation_floor=continuation,
            provisional_contender_floor=provisional,
            rollout=None,
        )
        assert preview_rank[curr_contender].rank == 1
        assert preview_rank[fresh_untouched].rank == 2
        assert preview_rank[expired_high].rank == 3

        linkage_d = await resolve_owner_linkage(session, agent_id=owner_d_newer)
        assert (
            await selected_owner_agent_id(
                session,
                linkage=linkage_d,
                bench_version=dueling_bench,
                now=_NOW,
                provisional_contender_floor=provisional,
                rollout=None,
                capable_validator_hotkeys=(),
                score_continuation_floor=continuation,
                score_season_scope=season_scope,
            )
            == recovered
        )
        linkage_e = await resolve_owner_linkage(session, agent_id=owner_e_newer)
        assert (
            await selected_owner_agent_id(
                session,
                linkage=linkage_e,
                bench_version=dueling_bench,
                now=_NOW,
                provisional_contender_floor=provisional,
                rollout=None,
                capable_validator_hotkeys=(),
                score_continuation_floor=continuation,
                score_season_scope=season_scope,
            )
            == owner_e_newer
        )
        preview_d = await preview_queue_order(
            session,
            bench_version=dueling_bench,
            now=_NOW,
            agent_ids=[recovered, owner_d_newer],
            score_continuation_floor=continuation,
            provisional_contender_floor=provisional,
            rollout=None,
        )
        assert preview_d[recovered].gate is None
        assert preview_d[owner_d_newer].gate == "owner_serialized"
        preview_e = await preview_queue_order(
            session,
            bench_version=dueling_bench,
            now=_NOW,
            agent_ids=[expired_one, owner_e_newer],
            score_continuation_floor=continuation,
            provisional_contender_floor=provisional,
            rollout=None,
        )
        assert preview_e[owner_e_newer].gate is None
        assert preview_e[expired_one].gate == "owner_serialized"

        await session.rollback()
        async with session.begin():
            rank_leases = [
                await issue_ticket(
                    session,
                    validator_hotkey=f"5V20RankVal{i}",
                    now=_NOW,
                    ttl=_TTL,
                    bench_version=dueling_bench,
                    artifact_mode=preview_artifact_mode(dueling_bench),
                    only_agent_ids=(expired_high, fresh_untouched, curr_contender),
                    owner_concurrent_submission_limit=1,
                )
                for i in range(6)
            ]
            ticket_d = await issue_ticket(
                session,
                validator_hotkey="5V20RankValD",
                now=_NOW,
                ttl=_TTL,
                bench_version=dueling_bench,
                artifact_mode=preview_artifact_mode(dueling_bench),
                only_agent_ids=(recovered, owner_d_newer),
                owner_concurrent_submission_limit=1,
            )
            ticket_e = await issue_ticket(
                session,
                validator_hotkey="5V20RankValE",
                now=_NOW,
                ttl=_TTL,
                bench_version=dueling_bench,
                artifact_mode=preview_artifact_mode(dueling_bench),
                only_agent_ids=(expired_one, owner_e_newer),
                owner_concurrent_submission_limit=1,
            )
        assert [t.agent_id if t is not None else None for t in rank_leases] == [
            curr_contender,
            curr_contender,
            fresh_untouched,
            fresh_untouched,
            fresh_untouched,
            expired_high,
        ]
        assert ticket_d is not None and ticket_d.agent_id == recovered
        assert ticket_e is not None and ticket_e.agent_id == owner_e_newer
