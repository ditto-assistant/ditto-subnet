"""Unit tests for :mod:`ditto.db.queries.scores` against SQLite-in-memory."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.koth import (
    KOTH_BAND_DECAY_RATE,
    KOTH_BAND_DECAY_START_COMPOSITE,
    KOTH_MARGIN,
)
from ditto.db.errors import IntegrityError as DbIntegrityError
from ditto.db.models import (
    Agent,
    BenchmarkRollout,
    BenchmarkRolloutMember,
    DuelingSeason,
    EvaluationPayment,
    Score,
)
from ditto.db.queries.scores import (
    CROWN_ANCHOR_MARGIN,
    MIN_ELIGIBLE_CASES,
    MIN_RESOLVABLE_COMPOSITE_STEP,
    get_submission_scores,
    list_eligible_ledger,
    list_provisional_ledger,
    list_public_submissions,
    upsert_score,
)

_MINER = "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"
_MINER_B = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
_VALIDATOR = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
# SS58-shaped witnesses that sort below and above every fixture hotkey, so the
# fixture validator stays the lower-median row of a full quorum.
_QUORUM_WITNESSES = ("5" + "1" * 47, "5" + "z" * 47)

_GEN_AT = datetime(2026, 6, 8, 12, 0, 0, tzinfo=UTC)
_FIRST_SEEN = datetime(2026, 6, 8, 9, 0, 0, tzinfo=UTC)
# The generic "a benchmark version" fixture value. Nothing about the median,
# dedupe or ranking rules below depends on which era they run in; the value used
# to be 2 only because 2 was the oldest number available. The retired-era floor
# makes that choice load-bearing -- ``scores_bench_version_floor`` refuses
# anything under MIN_SCOREABLE_BENCH_VERSION -- so the arbitrary value is now the
# live era. Tests that need two distinct versions count up from here.
_BENCH_VERSION = 7


@pytest.fixture(autouse=True)
async def _live_era_has_activated(session: AsyncSession) -> None:
    """Put the database in the state production is in: v7 is the active era.

    A freshly migrated, empty database answers ``active_bench_version`` with
    ``DEFAULT_BENCH_VERSION`` (2), because no rollout has ever activated in it.
    That was invisible while the fixtures wrote v2 scores and it is fatal now:
    the floor means no v2 row can exist, so every default ledger read would
    resolve to an era with nothing in it and return an empty list for reasons
    that have nothing to do with what these tests assert.

    Production has never been in that state -- the v6 -> v7 transition activated
    long ago -- so plant that activated row and let the reads resolve the era the
    fleet is actually on. ``from_version`` of 6 is below the floor and stays
    writable on purpose: only ``desired_version`` is constrained, because a
    rollout records where the fleet came FROM.
    """
    async with session.begin():
        session.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=_BENCH_VERSION - 1,
                desired_version=_BENCH_VERSION,
                status="activated",
                cohort_size=5,
                created_at=_FIRST_SEEN - timedelta(days=1),
                activated_at=_FIRST_SEEN - timedelta(hours=12),
            )
        )


async def _seed_agent(session: AsyncSession) -> Agent:
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey=_MINER,
        name="alpha",
        sha256="ab" * 32,
        status=AgentStatus.EVALUATING,
        created_at=datetime.now(UTC),
    )
    async with session.begin():
        session.add(agent)
    return agent


async def _upsert(session: AsyncSession, agent_id: object, **overrides: object) -> None:
    kwargs: dict = {
        "agent_id": agent_id,
        "validator_hotkey": _VALIDATOR,
        "bench_version": _BENCH_VERSION,
        "run_id": "run_1",
        "seed": 42,
        "composite": 0.7,
        "tool_mean": 0.8,
        "memory_mean": 0.6,
        "median_ms": 500,
        "n": 20,
        "generated_at": _GEN_AT,
        "details": None,
    }
    kwargs.update(overrides)
    async with session.begin():
        await upsert_score(session, **kwargs)


class TestUpsertScore:
    async def test_database_rejects_a_composite_above_one(
        self, session: AsyncSession
    ) -> None:
        # ``scores_composite_range_check`` is era-independent, so this used to
        # say v5 for no reason other than that v5 was available. Written at the
        # live era it still proves the range check, and only the range check --
        # at v5 it would now be indistinguishable from the floor rejecting the
        # row before the composite was ever looked at.
        agent = await _seed_agent(session)
        with pytest.raises(DbIntegrityError):
            await _upsert(session, agent.agent_id, composite=1.001)


async def _seed_scored(
    session: AsyncSession,
    *,
    miner: str,
    composite: float,
    created_at: datetime,
    size_bytes: int = 524288,
    status: AgentStatus = AgentStatus.SCORED,
    n: int = 20,
    normalized_source_hash: str | None = None,
    prompt_fingerprint: dict | None = None,
    code_embedding: list | None = None,
    code_embed_model: str | None = None,
    coldkey: str | None = None,
    name: str = "agent",
    shadow: bool = False,
    sha256: str | None = None,
) -> Agent:
    """Seed one agent + its score row, in the given lifecycle state.

    Each agent gets its own artifact unless ``sha256`` is given: two seeded
    generations are distinct versions, and only an explicit shared hash
    models an ``--allow-identical-rescore`` rerun of the same bytes.
    """
    agent_id = uuid4()
    agent = Agent(
        agent_id=agent_id,
        miner_hotkey=miner,
        name=name,
        sha256=sha256 if sha256 is not None else agent_id.hex * 2,
        size_bytes=size_bytes,
        status=status,
        created_at=created_at,
        normalized_source_hash=normalized_source_hash,
        prompt_fingerprint=prompt_fingerprint,
        code_embedding=code_embedding,
        code_embed_model=code_embed_model,
        shadow=shadow,
    )
    async with session.begin():
        session.add(agent)
        await session.flush()
        if coldkey is not None:
            session.add(
                EvaluationPayment(
                    block_hash=f"0x{agent.agent_id.hex}",
                    extrinsic_index=0,
                    agent_id=agent.agent_id,
                    miner_hotkey=miner,
                    miner_coldkey=coldkey,
                    amount_rao=1,
                    dest_address="5Destination",
                    timestamp=created_at,
                )
            )
        # A full quorum: authority ledger reads omit sub-quorum rows.
        for quorum_hotkey in (_VALIDATOR, *_QUORUM_WITNESSES):
            await upsert_score(
                session,
                agent_id=agent.agent_id,
                validator_hotkey=quorum_hotkey,
                bench_version=_BENCH_VERSION,
                run_id="run_1",
                seed=42,
                composite=composite,
                tool_mean=composite,
                memory_mean=composite,
                median_ms=500,
                n=n,
                generated_at=_GEN_AT,
                signature="ab" * 64,
            )
    return agent


# Band arithmetic for the era these tests run in (_BENCH_VERSION >= 6, so the
# high-score decay applies): at a 0.90 winner the fold's flat indifference band
# is 0.007 * exp(-2 * (0.90 - 0.60)) ~= 0.00384 composite points. The crown
# *improvement* floor is the undecayed dethrone margin (0.007), so a 0.004
# gain keeps seniority and a 0.010 gain does not.
_WINNER_COMPOSITE = 0.90
_WITHIN_BAND = 0.8999
# 0.010 behind the winner: outside the 0.007 improvement floor, so this
# ancestor never held the score now being defended. Used for "never led" and
# regression cases that must not inherit the earlier clock.
_BEHIND_A_RIVAL = 0.89
# 2026-08-22 goal v10 -> v11: official 0.889 -> 0.893, a 0.004 gain inside
# KOTH_MARGIN. Resetting the clock on this handed champion to a rival that
# arrived in between with a lower official score.
_SUB_MARGIN_PREV = 0.889
_SUB_MARGIN_NEW = 0.893
# One real bench-v9 step behind the winner: 251 memory cases in half-point
# steps, halved by the tool mean, is 0.25/251 = 0.000996 of composite. Spelled
# as a literal rather than derived from MIN_RESOLVABLE_COMPOSITE_STEP so the
# test asserts against the benchmark's actual resolution and keeps failing if
# that constant is ever tuned below it.
_ONE_STEP_BACK = 0.90 - 0.000996
_OUTSIDE_BAND = 0.88


class TestLedgerSketchProjection:
    async def test_source_hash_is_returned_without_the_sketches(
        self, session: AsyncSession
    ) -> None:
        """The efficiency cohort dedupes on the hash and must not load sketches."""
        from ditto.api_server.efficiency import _finalized_ranked_rows

        await _seed_scored(
            session,
            miner=_miner(1),
            composite=0.8,
            created_at=datetime(2026, 6, 8, 12, 0, 0, tzinfo=UTC),
            n=100,
            normalized_source_hash="a" * 64,
            prompt_fingerprint={"v": "p1", "k": 256, "card": 1, "m": [1]},
            code_embedding=[1.0, 0.0],
            code_embed_model="embedder@1",
        )

        [bare] = await list_eligible_ledger(session, include_fingerprints=False)
        [full] = await list_eligible_ledger(session, include_fingerprints=True)
        [cohort] = await _finalized_ranked_rows(session)

        for row in (bare, cohort):
            assert row.normalized_source_hash == "a" * 64
            assert row.prompt_fingerprint is None
            assert row.code_embedding is None
        assert full.normalized_source_hash == "a" * 64
        assert full.prompt_fingerprint is not None
        assert full.code_embedding == [1.0, 0.0]


class TestListProvisionalLedger:
    async def test_unpaid_legacy_rows_stay_separate_owners(
        self, session: AsyncSession
    ) -> None:
        """The hotkey fallback must not collapse every payment-less row into one."""
        first = await _seed_scored(
            session,
            miner=_MINER,
            composite=0.90,
            created_at=_FIRST_SEEN,
            status=AgentStatus.EVALUATING,
            n=MIN_ELIGIBLE_CASES,
        )
        second = await _seed_scored(
            session,
            miner=_MINER_B,
            composite=0.89,
            created_at=_FIRST_SEEN + timedelta(minutes=1),
            status=AgentStatus.EVALUATING,
            n=MIN_ELIGIBLE_CASES,
        )

        rows = await list_provisional_ledger(session)

        assert {row.agent_id for row, _count in rows} == {
            first.agent_id,
            second.agent_id,
        }


class TestCrownAnchor:
    """``crown_first_seen`` is resolved per row, against that row's own score."""

    @staticmethod
    def _expected(row, family) -> datetime | None:
        """The rule itself, restated without SQL."""
        decayed = min(max(row.composite, KOTH_BAND_DECAY_START_COMPOSITE), 1.0)
        above = CROWN_ANCHOR_MARGIN * math.exp(
            -KOTH_BAND_DECAY_RATE * (decayed - KOTH_BAND_DECAY_START_COMPOSITE)
        )
        below = max(above, KOTH_MARGIN, MIN_RESOLVABLE_COMPOSITE_STEP)
        return min(
            (
                other.first_seen
                for other in family
                if other.eligible
                and row.composite - below <= other.composite <= row.composite + above
            ),
            default=None,
        )

    async def test_every_generation_keeps_its_own_familys_earliest_equal(
        self, session: AsyncSession
    ) -> None:
        rng = random.Random(118)
        for index in range(36):
            owner = index % 4
            await _seed_scored(
                session,
                miner=f"5Miner{owner}",
                coldkey=f"5Cold{owner}",
                composite=round(rng.uniform(0.80, 0.90), 3),
                created_at=_FIRST_SEEN + timedelta(minutes=rng.randrange(10_000)),
                # A smoke run is never an ancestor and may have none of its own.
                n=20 if index % 9 else 5,
            )
        # Alone in its family and unranked: no anchor, but still served.
        lonely = await _seed_scored(
            session,
            miner="5Lonely",
            coldkey="5ColdLonely",
            composite=0.5,
            created_at=_FIRST_SEEN,
            n=5,
        )

        rows = await list_eligible_ledger(session, dedupe_owners=False)

        assert len(rows) == 37
        by_id = {row.agent_id: row for row in rows}
        assert by_id[lonely.agent_id].crown_first_seen is None
        for row in rows:
            family = [r for r in rows if r.miner_hotkey == row.miner_hotkey]
            assert row.crown_first_seen == self._expected(row, family)
        representatives = await list_eligible_ledger(session)
        assert len(representatives) == 5
        for row in representatives:
            assert row.crown_first_seen == by_id[row.agent_id].crown_first_seen


class TestListScoresForBenchVersion:
    async def test_filters_by_first_class_version_not_advisory_details(
        self, session: AsyncSession
    ) -> None:
        from ditto.db.queries.scores import list_scores_for_bench_version

        agent = await _seed_agent(session)
        # The first-class column wins even when other rows' advisory details say
        # the next version, or say nothing. The pair used to be v1 against v2;
        # both are beneath the floor now, so the same two-era shape is expressed
        # one era up.
        await _upsert(
            session,
            agent.agent_id,
            validator_hotkey="5V1",
            run_id="r1",
            details={
                "bench_version": _BENCH_VERSION,
                "per_case": [{"expected": ["x"]}],
            },
        )
        await _upsert(
            session,
            agent.agent_id,
            validator_hotkey="5V2",
            run_id="r2",
            bench_version=_BENCH_VERSION + 1,
            details={"bench_version": _BENCH_VERSION + 1},
        )
        await _upsert(
            session,
            agent.agent_id,
            validator_hotkey="5V3",
            run_id="r3",
            bench_version=_BENCH_VERSION + 1,
            details=None,
        )

        rows, total = await list_scores_for_bench_version(
            session, version=_BENCH_VERSION
        )
        assert total == 1
        assert len(rows) == 1
        score, miner = rows[0]
        assert score.run_id == "r1"
        assert miner == _MINER
        # The unredacted answer key rides along for the (retired) corpus.
        assert score.details is not None
        assert score.details["per_case"][0]["expected"] == ["x"]


# The transition under test. It used to be v2 -> v4, chosen as two arbitrary
# adjacent-ish numbers. Both legs have to clear the floor now: the source leg
# because these tests write a full quorum of ``from_version`` scores, and the
# target leg because ``benchmark_rollout_desired_floor`` refuses a rollout that
# aims below v7. So the same shape sits one era up, on the live version and the
# one after it.
_ROLLOUT_FROM = _BENCH_VERSION
_ROLLOUT_DESIRED = _BENCH_VERSION + 1
_QUORUM_VALIDATORS = ("5Va", "5Vb", "5Vc")


async def _open_rollout(session: AsyncSession) -> None:
    """A collecting v7 -> v8 rollout, the state the threshold rule governs."""
    async with session.begin():
        session.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=_ROLLOUT_FROM,
                desired_version=_ROLLOUT_DESIRED,
                status="collecting",
                cohort_size=5,
                created_at=datetime.now(UTC),
            )
        )


async def _seed_versioned_agent(
    session: AsyncSession,
    *,
    miner: str,
    created_at: datetime,
    source_composite: float,
    desired_composite: float | None = None,
    desired_samples: int = 3,
    desired_n: int = MIN_ELIGIBLE_CASES,
    status: AgentStatus = AgentStatus.SCORED,
    coldkey: str | None = None,
    shadow: bool = False,
) -> Agent:
    """One agent with a full source-era quorum and an optional target-era one."""
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey=miner,
        name="agent",
        sha256="ab" * 32,
        size_bytes=524288,
        status=status,
        created_at=created_at,
        shadow=shadow,
    )
    async with session.begin():
        session.add(agent)
        await session.flush()
        rollout = await session.scalar(
            select(BenchmarkRollout).where(BenchmarkRollout.status == "collecting")
        )
        if rollout is not None:
            member_count = int(
                await session.scalar(
                    select(func.count(BenchmarkRolloutMember.agent_id)).where(
                        BenchmarkRolloutMember.rollout_id == rollout.rollout_id
                    )
                )
                or 0
            )
            if member_count < rollout.cohort_size:
                session.add(
                    BenchmarkRolloutMember(
                        rollout_id=rollout.rollout_id,
                        agent_id=agent.agent_id,
                        position=member_count + 1,
                        frozen_miner_hotkey=agent.miner_hotkey,
                        frozen_composite=source_composite,
                    )
                )
        if coldkey is not None:
            session.add(
                EvaluationPayment(
                    block_hash=f"0x{agent.agent_id.hex}",
                    extrinsic_index=0,
                    agent_id=agent.agent_id,
                    miner_hotkey=miner,
                    miner_coldkey=coldkey,
                    amount_rao=1,
                    dest_address="5Destination",
                    timestamp=created_at,
                )
            )
        for index, validator in enumerate(_QUORUM_VALIDATORS):
            await upsert_score(
                session,
                agent_id=agent.agent_id,
                validator_hotkey=validator,
                bench_version=_ROLLOUT_FROM,
                run_id=f"source-{miner}-{index}",
                seed=index,
                composite=source_composite,
                tool_mean=source_composite,
                memory_mean=source_composite,
                median_ms=500,
                n=MIN_ELIGIBLE_CASES,
                generated_at=_GEN_AT,
                signature="ab" * 64,
            )
        if desired_composite is not None:
            for index, validator in enumerate(_QUORUM_VALIDATORS[:desired_samples]):
                await upsert_score(
                    session,
                    agent_id=agent.agent_id,
                    validator_hotkey=validator,
                    bench_version=_ROLLOUT_DESIRED,
                    run_id=f"desired-{miner}-{index}",
                    seed=index,
                    composite=desired_composite,
                    tool_mean=desired_composite,
                    memory_mean=desired_composite,
                    median_ms=500,
                    n=desired_n,
                    generated_at=_GEN_AT,
                    signature="cd" * 64,
                )
    return agent


def _miner(index: int) -> str:
    return f"5Miner{index:048d}"


class TestThresholdGatedAuthority:
    """Ledger authority flips to the desired version only past the threshold.

    The whole ledger is on ONE version at a time; the flip point is
    ``MIN_DESIRED_AUTHORITY_AGENTS`` (the KOTH champion + tail), so the emission
    set never loses recipients mid-rollout.
    """

    @staticmethod
    def _assert_single_version(ledger: list, expected: int) -> None:
        versions = {row.bench_version for row in ledger}
        assert versions == {expected}, f"mixed authority versions: {versions}"

    async def test_duplicate_coldkey_cannot_tip_rollout_threshold(
        self, session: AsyncSession
    ) -> None:
        from ditto.db.queries.benchmark_rollout import MIN_DESIRED_AUTHORITY_AGENTS

        t0 = datetime(2026, 6, 8, 12, 0, 0, tzinfo=UTC)
        await _open_rollout(session)
        for index in range(MIN_DESIRED_AUTHORITY_AGENTS):
            await _seed_versioned_agent(
                session,
                miner=_miner(index),
                coldkey=("5SharedColdkey" if index < 2 else f"5Coldkey{index:048d}"),
                created_at=t0,
                source_composite=0.50 + index / 100,
                desired_composite=0.70 + index / 100,
            )

        ledger = await list_eligible_ledger(session)

        self._assert_single_version(ledger, _ROLLOUT_FROM)
        assert len(ledger) == MIN_DESIRED_AUTHORITY_AGENTS - 1


_DIGEST = "d" * 64
_FULL_CASE = {
    "category": "tool",
    "kind": "single",
    "score": 1.0,
    "correct": True,
    "latency_ms": 12,
    "notes": ["wrong_tool"],
    "expected": "ANSWER-KEY",
    "case_id": "seed-derived-id",
    "called": ["lookup"],
    "catalog": [{"name": f"tool_{i}", "schema": "x" * 64} for i in range(40)],
}


async def _seed_public_agent(session: AsyncSession) -> Agent:
    agent = await _seed_agent(session)
    async with session.begin():
        await session.execute(
            update(Agent)
            .where(Agent.agent_id == agent.agent_id)
            .values(status=AgentStatus.SCORED)
        )
    return agent


class TestPublicScoreProjection:
    """Public score reads never ship the per-case answer key or tool catalog."""

    async def test_cases_keep_only_published_fields_in_order(
        self,
        session: AsyncSession,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent = await _seed_public_agent(session)
        details = {
            "bench_version": _BENCH_VERSION,
            "transcript_sha256": _DIGEST,
            "token_usage": {"prompt_tokens": 10, "completion_tokens": 2},
            "raw_composite": 0.71,
            "per_case": [
                _FULL_CASE,
                "not-a-case",
                {"category": "memory", "score": 0.5},
            ],
        }
        await _upsert(session, agent.agent_id, details=details)

        async with session_maker() as fresh:
            row = await get_submission_scores(fresh, agent_id=agent.agent_id)
            assert row is not None
            (score,) = row.scores
            projected = score.details
            # A loaded value, not a pending change: nothing is written back.
            assert not fresh.dirty
            await fresh.commit()

        assert projected == {
            **{k: v for k, v in details.items() if k != "per_case"},
            "per_case": [
                {
                    "category": "tool",
                    "kind": "single",
                    "score": 1.0,
                    "correct": True,
                    "latency_ms": 12,
                    "notes": ["wrong_tool"],
                },
                "not-a-case",
                {
                    "category": "memory",
                    "kind": None,
                    "score": 0.5,
                    "correct": None,
                    "latency_ms": None,
                    "notes": None,
                },
            ],
        }
        async with session_maker() as fresh:
            stored = await fresh.scalar(
                select(Score.details).where(Score.agent_id == agent.agent_id)
            )
        assert stored == details

    async def test_submission_index_never_loads_score_details(
        self,
        session: AsyncSession,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent = await _seed_public_agent(session)
        await _upsert(
            session,
            agent.agent_id,
            details={"bench_version": _BENCH_VERSION, "per_case": [_FULL_CASE]},
        )

        async with session_maker() as fresh:
            (row,) = await list_public_submissions(fresh, limit=10)
            (score,) = row.scores
            assert score.composite == pytest.approx(0.7)
            with pytest.raises(InvalidRequestError):
                _ = score.details


async def test_expired_season_rows_are_opt_in_for_the_ledger(
    session: AsyncSession,
) -> None:
    """Ranking drops a score after its season; copy moderation asks for it back."""
    seasons = [uuid4() for _ in range(3)]
    async with session.begin():
        for index, season_id in enumerate(seasons, start=1):
            session.add(
                DuelingSeason(
                    id=season_id,
                    bench_version=18,
                    season_index=index,
                    shadow=False,
                    status="closed" if index < 3 else "open",
                    commitment="ab" * 32,
                    secret=bytes(32),
                    committed_at=_GEN_AT,
                    rounds_per_season=1,
                    anchor_block=index,
                    anchor_block_hash="0x" + "ef" * 32,
                    season_seed=f"{index:02x}" * 32,
                    columns=[],
                )
            )
    agents: list[UUID] = []
    for season_id in seasons:
        agent = Agent(
            agent_id=uuid4(),
            miner_hotkey=f"5Season{len(agents)}",
            name="alpha",
            sha256=f"{len(agents):02x}" * 32,
            status=AgentStatus.SCORED,
            created_at=datetime.now(UTC),
        )
        async with session.begin():
            session.add(agent)
        for validator in range(3):
            await _upsert(
                session,
                agent.agent_id,
                validator_hotkey=f"5Validator{validator}",
                bench_version=18,
                dueling_season_id=season_id,
                n=350,
            )
        agents.append(agent.agent_id)

    async def pool(*, expired: bool) -> set[UUID]:
        rows = await list_eligible_ledger(
            session, bench_version=18, include_expired_seasons=expired
        )
        return {row.agent_id for row in rows}

    assert await pool(expired=False) == set(agents[1:])
    assert await pool(expired=True) == set(agents)
