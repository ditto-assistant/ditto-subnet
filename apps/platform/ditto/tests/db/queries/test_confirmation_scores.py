"""Unit tests for the append-only top-5 confirmation-score ledger queries."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.db.models import Agent
from ditto.db.queries.confirmation_scores import (
    ConfirmationSeedScore,
    append_confirmation_scores,
    confirmation_catchup_seeds,
    confirmation_efficiency_costs_by_agent,
    confirmation_history_by_agent,
    fold_eligible_seeds_by_agent,
    lane_seed_universe,
)

_NOW = datetime(2026, 7, 21, 12, 0, 0, tzinfo=UTC)
# The era these rows belong to. This ledger is version-scoped but none of the
# idempotence, median or seed-universe rules below care which version they run
# at; the literal used to be 2 because it was the oldest one there was.
# ``confirmation_scores_bench_version_floor`` refuses anything under
# MIN_SCOREABLE_BENCH_VERSION, so it is the live era, and the tests that need a
# second version to prove version scoping use the one after it.
_BENCH_VERSION = 7
_NEXT_BENCH_VERSION = 8


async def _seed_agent(session: AsyncSession, name: str = "a") -> UUID:
    aid = uuid4()
    async with session.begin():
        session.add(
            Agent(
                agent_id=aid,
                miner_hotkey="5Miner",
                name=name,
                sha256="ab" * 32,
                status=AgentStatus.SCORED,
                screening_policy_version=SCREENING_POLICY_VERSION,
                created_at=_NOW,
            )
        )
    return aid


def _row(
    agent_id: UUID,
    validator: str,
    seed: int,
    composite: float,
    *,
    token_total: int | None = None,
    cost_eligible: bool | None = None,
) -> ConfirmationSeedScore:
    return ConfirmationSeedScore(
        agent_id=agent_id,
        validator_hotkey=validator,
        seed=seed,
        composite=composite,
        run_id=f"run-{validator}-{seed}",
        signature="ab" * 64,
        v9_efficiency_token_total=token_total,
        v9_efficiency_cost_eligible=cost_eligible,
    )


class TestConfirmationAggregates:
    async def test_efficiency_costs_include_valid_v9_retests_and_fail_closed(
        self, session: AsyncSession
    ) -> None:
        valid = await _seed_agent(session, "valid-cost")
        invalid = await _seed_agent(session, "invalid-cost")
        async with session.begin():
            await append_confirmation_scores(
                session,
                rows=[
                    _row(
                        valid,
                        "5V1",
                        100,
                        0.80,
                        token_total=1_200,
                        cost_eligible=True,
                    ),
                    _row(
                        valid,
                        "5V2",
                        200,
                        0.82,
                        token_total=1_800,
                        cost_eligible=True,
                    ),
                    _row(valid, "5Legacy", 300, 0.81),
                    _row(invalid, "5V1", 100, 0.80, cost_eligible=False),
                ],
                bench_version=9,
                created_at=_NOW,
            )

        costs = await confirmation_efficiency_costs_by_agent(
            session, agent_ids=[valid, invalid], bench_version=9
        )

        assert costs[valid].seed_token_totals == (1_200, 1_800)
        assert costs[valid].evidence_valid is True
        assert costs[invalid].seed_token_totals == ()
        assert costs[invalid].evidence_valid is False

    def test_a_zero_depth_entrant_empties_the_strict_intersection(self) -> None:
        """The 03:56Z incident, as a unit test.

        ``dittoLife-v1`` finalized, displaced ``banblackycat`` from the top five,
        and brought no confirmation rows with it. Under ``strict`` that single
        arrival erases eight waves of accumulated evidence for every other agent
        -- and not only on the display: ``official_composite`` reverts to the
        three-score quorum median, so validator weights revert with it.
        """
        deep, mid, entrant = uuid4(), uuid4(), uuid4()
        seeds = {deep: [100, 200, 300], mid: [100, 200, 300], entrant: []}

        strict = fold_eligible_seeds_by_agent(
            member_ids=[deep, mid, entrant], seeds_by_agent=seeds, mode="strict"
        )

        assert strict[deep] == frozenset()
        assert strict[mid] == frozenset()

    def test_per_agent_gives_every_agent_its_own_depth(self) -> None:
        """Peyton's literal ask, and the comparability it costs.

        Each agent keeps everything it ran. The means are then taken over
        different seed sets, which is exactly the seed-composition confound the
        shared-seed design exists to cancel -- hence the operator gate.
        """
        deep, mid, entrant = uuid4(), uuid4(), uuid4()

        per_agent = fold_eligible_seeds_by_agent(
            member_ids=[deep, mid, entrant],
            seeds_by_agent={deep: [100, 200, 300], mid: [100], entrant: []},
            mode="per_agent",
        )

        assert per_agent[deep] == frozenset({100, 200, 300})
        assert per_agent[mid] == frozenset({100})
        assert per_agent[entrant] == frozenset()

    async def test_history_returns_raw_unaggregated_records(
        self, session: AsyncSession
    ) -> None:
        aid = await _seed_agent(session)
        async with session.begin():
            await append_confirmation_scores(
                session,
                rows=[_row(aid, "5V1", 100, 0.80), _row(aid, "5V2", 100, 0.84)],
                bench_version=_BENCH_VERSION,
                created_at=_NOW,
            )
        history = await confirmation_history_by_agent(
            session, agent_ids=[aid], bench_version=_BENCH_VERSION
        )
        rows = history[aid]
        # Raw per-(validator, seed) rows, NOT medianed: two rows for seed 100.
        assert len(rows) == 2
        assert {r.composite for r in rows} == {0.80, 0.84}
        assert all(r.bench_version == _BENCH_VERSION for r in rows)

    async def test_universe_is_every_recorded_seed_across_reigns(
        self, session: AsyncSession
    ) -> None:
        """The cumulative set the lane may lease, not one reign's anchor.

        Two agents carrying seeds from different champions: the universe is the
        union, deduplicated and seed-ordered, so an outgoing reign's coverage
        stays in scope as backlog. Version-scoped, because the anchor is keyed on
        the major bench version and seeds do not carry across one.
        """
        first = await _seed_agent(session, "first")
        second = await _seed_agent(session, "second")
        async with session.begin():
            await append_confirmation_scores(
                session,
                rows=[
                    _row(first, "5V1", 300, 0.80),
                    _row(first, "5V2", 300, 0.81),  # dedup across validators
                    _row(first, "5V1", 100, 0.82),
                    _row(second, "5V1", 200, 0.83),  # only the other agent has it
                ],
                bench_version=_BENCH_VERSION,
                created_at=_NOW,
            )
            await append_confirmation_scores(
                session,
                rows=[_row(first, "5V1", 999, 0.90)],
                bench_version=_NEXT_BENCH_VERSION,
                created_at=_NOW,
            )

        assert await lane_seed_universe(
            session, agent_ids=[first, second], bench_version=_BENCH_VERSION
        ) == (100, 200, 300)
        # A version the caller did not ask about contributes nothing.
        assert await lane_seed_universe(
            session, agent_ids=[first, second], bench_version=_NEXT_BENCH_VERSION
        ) == (999,)
        # And an agent outside the cohort contributes nothing.
        assert await lane_seed_universe(
            session, agent_ids=[second], bench_version=_BENCH_VERSION
        ) == (200,)

    async def test_universe_is_empty_without_agents(
        self, session: AsyncSession
    ) -> None:
        assert (
            await lane_seed_universe(
                session, agent_ids=[], bench_version=_BENCH_VERSION
            )
            == ()
        )


class TestConfirmationCatchupSeeds:
    """The coverage gap of one member measured against the rest of its wave."""

    _ANCHORED = [11, 22, 33, 44]

    def test_a_lone_member_has_nothing_to_catch_up_to(self) -> None:
        member = uuid4()

        assert (
            confirmation_catchup_seeds(
                member_id=member,
                peer_ids=[member],
                anchored_seeds=self._ANCHORED,
                seeds_by_agent={},
            )
            == ()
        )


async def test_duel_history_serves_the_newest_seasons_only(
    session: AsyncSession,
) -> None:
    """Protocol 35: the title duel reads the newest ``seasons`` dueling seasons
    of the version, nothing older, nothing below the dueling floor."""
    from ditto.db.models import DuelingSeason
    from ditto.db.queries.confirmation_scores import duel_history_by_agent

    aid = await _seed_agent(session)
    # Seasons 1-3 hold duel rows; season 4 is idle (opened, no duel ran) and
    # must not push season 2 out of a two-season window.
    season_ids = [uuid4() for _ in range(4)]
    async with session.begin():
        for index, season_id in enumerate(season_ids, start=1):
            session.add(
                DuelingSeason(
                    id=season_id,
                    bench_version=16,
                    season_index=index,
                    shadow=False,
                    status="closed" if index < 4 else "open",
                    commitment="ab" * 32,
                    secret=bytes(32),
                    committed_at=_NOW,
                    rounds_per_season=1,
                    anchor_block=index,
                    anchor_block_hash="0x" + "ef" * 32,
                    season_seed=f"{index:02x}" * 32,
                    columns=[],
                )
            )
    async with session.begin():
        await append_confirmation_scores(
            session,
            rows=[
                ConfirmationSeedScore(
                    agent_id=aid,
                    validator_hotkey="5V1",
                    seed=index * 10,
                    composite=0.7,
                    run_id=f"duel-{index}",
                    signature=None,
                    dueling_season_id=season_id,
                    dueling={"season_id": str(season_id)},
                )
                for index, season_id in enumerate(season_ids[:3], start=1)
            ],
            bench_version=16,
            created_at=_NOW,
        )
    async with session.begin():
        served = await duel_history_by_agent(
            session, agent_ids=[aid], bench_version=16, seasons=2
        )
        assert sorted(row.seed for row in served[aid]) == [20, 30]
        assert (
            await duel_history_by_agent(
                session, agent_ids=[aid], bench_version=15, seasons=5
            )
            == {}
        )
        assert (
            await duel_history_by_agent(
                session, agent_ids=[aid], bench_version=16, seasons=0
            )
            == {}
        )
