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
from sqlalchemy.ext.asyncio import AsyncSession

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
        owner_coldkey = "5IcdiColdkey"
        # Matches the live ICDI v14/v15/v16 shape.
        v14 = await _seed_agent(
            session,
            name="icdi-v14",
            hotkey="5IcdiHotkey14",
            coldkey=owner_coldkey,
            created_at=_NOW - timedelta(hours=6),
            scores=(0.57, 0.59),
        )
        v15 = await _seed_agent(
            session,
            name="icdi-v15",
            hotkey="5IcdiHotkey15",
            coldkey=owner_coldkey,
            created_at=_NOW - timedelta(hours=3),
            scores=(0.68,),
        )
        v16 = await _seed_agent(
            session,
            name="icdi-v16",
            hotkey="5IcdiHotkey16",
            coldkey=owner_coldkey,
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
        owner_coldkey = "5FreshSiblingColdkey"
        below = await _seed_agent(
            session,
            name="below-2of3",
            hotkey="5FreshSiblingHotkeyA",
            coldkey=owner_coldkey,
            created_at=_NOW - timedelta(hours=6),
            scores=(0.57, 0.59),
        )
        fresh = await _seed_agent(
            session,
            name="fresh-0of3",
            hotkey="5FreshSiblingHotkeyB",
            coldkey=owner_coldkey,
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
        owner_coldkey = "5AboveFloorColdkey"
        # Highest recorded score equals continuation floor (0.60): still viable.
        older = await _seed_agent(
            session,
            name="older-viable-2of3",
            hotkey="5AboveFloorHotkeyA",
            coldkey=owner_coldkey,
            created_at=_NOW - timedelta(hours=6),
            scores=(0.57, 0.60),
        )
        newer = await _seed_agent(
            session,
            name="newer-1of3",
            hotkey="5AboveFloorHotkeyB",
            coldkey=owner_coldkey,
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
        owner_coldkey = "5OneOfThreeColdkey"
        older = await _seed_agent(
            session,
            name="older-1of3-mid",
            hotkey="5OneOfThreeHotkeyA",
            coldkey=owner_coldkey,
            created_at=_NOW - timedelta(hours=6),
            scores=(0.55,),
        )
        newer = await _seed_agent(
            session,
            name="newer-0of3",
            hotkey="5OneOfThreeHotkeyB",
            coldkey=owner_coldkey,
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
        owner_coldkey = "5NoFloorColdkey"
        older = await _seed_agent(
            session,
            name="older-2of3-no-floor",
            hotkey="5NoFloorHotkeyA",
            coldkey=owner_coldkey,
            created_at=_NOW - timedelta(hours=6),
            scores=(0.10, 0.20),
        )
        newer = await _seed_agent(
            session,
            name="newer-0of3-no-floor",
            hotkey="5NoFloorHotkeyB",
            coldkey=owner_coldkey,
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

    @pytest.mark.integration
    async def test_dueling_season_scope_applies_to_below_floor_and_first_score_pinning(
        self, session: AsyncSession
    ) -> None:
        """At bench v16+, expired-season scores must neither keep nor break a pin."""
        dueling_bench = 16
        season_expired = uuid4()
        season_prev = uuid4()
        season_curr = uuid4()
        async with session.begin():
            for sid, idx, status in (
                (season_expired, 1, "closed"),
                (season_prev, 2, "closed"),
                (season_curr, 3, "open"),
            ):
                session.add(
                    DuelingSeason(
                        id=sid,
                        bench_version=dueling_bench,
                        season_index=idx,
                        shadow=False,
                        status=status,
                        commitment=f"{idx:064x}",
                        secret=bytes([idx]) * 32,
                        committed_at=_NOW - timedelta(days=10 - idx),
                        rounds_per_season=4,
                        anchor_block=1000 + idx,
                        anchor_block_hash="0x" + f"{idx + 20:064x}",
                        season_seed=f"{idx + 30:064x}",
                        columns=[],
                        opened_at=_NOW - timedelta(days=10 - idx),
                        detail={},
                    )
                )

        await _seed_finalized_floors(
            session,
            composites=self._FLOOR_COMPOSITES,
            bench_version=dueling_bench,
            dueling_season_id=season_curr,
        )

        async def _seed_dueling_agent(
            *,
            name: str,
            hotkey: str,
            coldkey: str,
            created_at: datetime,
            season_scores: tuple[tuple[UUID, float], ...],
        ) -> UUID:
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
                        bench_version=dueling_bench,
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
                            bench_version=dueling_bench,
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
                            details={"bench_version": dueling_bench},
                            created_at=scored_at,
                            generated_at=scored_at,
                        )
                    )
                    if sid == season_curr:
                        session.add(
                            ValidatorTicket(
                                agent_id=agent_id,
                                bench_version=dueling_bench,
                                validator_hotkey=scorer,
                                slot_id="slot-0",
                                status=TicketStatus.SCORED,
                                purpose=TicketPurpose.CANONICAL_QUORUM,
                                purpose_revision=1,
                                issued_at=scored_at,
                                deadline=scored_at + _TTL,
                                attempt_count=1,
                            )
                        )
            return agent_id

        # Owner A: an expired season-1 score of 0.90 must NOT mask two
        # current-season scores (0.57, 0.59) that are below the 0.60 floor.
        stale_high_below = await _seed_dueling_agent(
            name="stale-high-below",
            hotkey="5DuelOwnerA1",
            coldkey="5DuelColdA",
            created_at=_NOW - timedelta(hours=6),
            season_scores=(
                (season_expired, 0.90),
                (season_curr, 0.57),
                (season_curr, 0.59),
            ),
        )
        fresh_contender = await _seed_dueling_agent(
            name="fresh-contender",
            hotkey="5DuelOwnerA2",
            coldkey="5DuelColdA",
            created_at=_NOW - timedelta(hours=2),
            season_scores=((season_curr, 0.68),),
        )

        # Owner B: two expired season-1 low scores (0.40, 0.45) must NOT cause
        # a single current-season score (0.56, between 0.52 and 0.60) to fail
        # owner_first_score or look like a 2-of-3 below-floor row.
        recovered_one = await _seed_dueling_agent(
            name="recovered-one",
            hotkey="5DuelOwnerB1",
            coldkey="5DuelColdB",
            created_at=_NOW - timedelta(hours=5),
            season_scores=(
                (season_expired, 0.40),
                (season_expired, 0.45),
                (season_curr, 0.56),
            ),
        )
        owner_b_newer = await _seed_dueling_agent(
            name="owner-b-newer",
            hotkey="5DuelOwnerB2",
            coldkey="5DuelColdB",
            created_at=_NOW - timedelta(hours=1),
            season_scores=(),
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

        linkage_a = await resolve_owner_linkage(session, agent_id=fresh_contender)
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
            == fresh_contender
        )

        linkage_b = await resolve_owner_linkage(session, agent_id=owner_b_newer)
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
            == recovered_one
        )

        preview_a = await preview_queue_order(
            session,
            bench_version=dueling_bench,
            now=_NOW,
            agent_ids=[stale_high_below, fresh_contender],
            score_continuation_floor=continuation,
            provisional_contender_floor=provisional,
            rollout=None,
        )
        assert preview_a[fresh_contender].gate is None
        assert preview_a[stale_high_below].gate == "owner_serialized"

        preview_b = await preview_queue_order(
            session,
            bench_version=dueling_bench,
            now=_NOW,
            agent_ids=[recovered_one, owner_b_newer],
            score_continuation_floor=continuation,
            provisional_contender_floor=provisional,
            rollout=None,
        )
        assert preview_b[recovered_one].gate is None
        assert preview_b[owner_b_newer].gate == "owner_serialized"

        # Allocator agrees for both owners under strict serialization.
        await session.rollback()
        async with session.begin():
            ticket_a = await issue_ticket(
                session,
                validator_hotkey="5DuelFreshValA",
                now=_NOW,
                ttl=_TTL,
                bench_version=dueling_bench,
                artifact_mode=preview_artifact_mode(dueling_bench),
                only_agent_ids=(stale_high_below, fresh_contender),
                owner_concurrent_submission_limit=1,
            )
            ticket_b = await issue_ticket(
                session,
                validator_hotkey="5DuelFreshValB",
                now=_NOW,
                ttl=_TTL,
                bench_version=dueling_bench,
                artifact_mode=preview_artifact_mode(dueling_bench),
                only_agent_ids=(recovered_one, owner_b_newer),
                owner_concurrent_submission_limit=1,
            )
        assert ticket_a is not None
        assert ticket_a.agent_id == fresh_contender
        assert ticket_b is not None
        assert ticket_b.agent_id == recovered_one
