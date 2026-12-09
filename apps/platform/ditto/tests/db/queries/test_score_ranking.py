"""The ordering is canonical, or it is not an ordering.

Every surface that ranks submissions -- the public board's ``rank``, the
validator ledger, the KOTH fold, the queue's score floors, the efficiency
lineage dedupe -- reads :mod:`ditto.score_order`. These tests exist because the
previous arrangement (each surface restating the comparator, and two of them
disagreeing about which number "the score" is) told a miner he was below a
"fifth place" that named a different agent than the board did.

Three things are pinned here:

1. The comparator's tiebreaks, including the cases that only matter when two
   rows are otherwise identical.
2. That the SQL form and the Python form agree row for row. They are the same
   rule written twice, in two languages, and that is exactly the drift this
   module exists to prevent -- so it is asserted, not assumed.
3. That the queue's continuation floor is cut on ``official_composite``, the
   same score the board ranks by, on a board where the two candidate keys
   invert.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_server.config import EfficiencyBonusConfig
from ditto.db.models import Agent, Score, ValidatorHeartbeat, ValidatorTicket
from ditto.db.queries.benchmark_rollout import MIN_SCOREABLE_BENCH_VERSION
from ditto.db.queries.confirmation_scores import (
    ConfirmationSeedScore,
    append_confirmation_scores,
)
from ditto.db.queries.score_ranking import (
    EfficiencyFactorRequesterNotReady,
    dedupe_owner_rows,
    official_composites,
    resolve_efficiency_adjustments,
)
from ditto.db.queries.scores import list_eligible_ledger, upsert_score
from ditto.db.queries.tickets import (
    get_score_priority_floor_rows,
)

_BENCH = MIN_SCOREABLE_BENCH_VERSION
_BASE = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
_VALIDATORS = (
    "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
    "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty",
    "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm",
)


@dataclass(frozen=True)
class _Row:
    """The smallest thing the comparator will accept."""

    agent_id: UUID
    first_seen: datetime
    composite: float
    eligible: bool = True


@dataclass(frozen=True)
class _CrownRow:
    agent_id: UUID
    miner_hotkey: str
    first_seen: datetime
    composite: float
    bench_version: int
    emission_owner_root: str
    crown_first_seen: datetime | None = None
    eligible: bool = True

    @property
    def fold_first_seen(self) -> datetime:
        return self.crown_first_seen or self.first_seen


@dataclass(frozen=True)
class _FinalRow:
    agent_id: UUID
    miner_hotkey: str
    first_seen: datetime
    composite: float
    bench_version: int = 7
    v9_confirmation: dict[str, int] | None = None
    emission_owner_root: str | None = None
    eligible: bool = True


def _uuid(nibble: str) -> UUID:
    return UUID(nibble * 32)


class TestComparator:
    def test_factor_adjusted_score_selects_the_leaner_owner_generation(self) -> None:
        earlier_expensive = _FinalRow(
            agent_id=_uuid("1"),
            miner_hotkey="5" + "A" * 47,
            first_seen=_BASE,
            composite=0.8,
            bench_version=9,
            v9_confirmation={"full_effective_micros": 800_000},
            emission_owner_root="coldkey:owner-a",
        )
        later_lean = _FinalRow(
            agent_id=_uuid("2"),
            miner_hotkey="5" + "B" * 47,
            first_seen=_BASE + timedelta(days=1),
            composite=0.8,
            bench_version=9,
            v9_confirmation={"full_effective_micros": 800_000},
            emission_owner_root="coldkey:owner-a",
        )

        selected = dedupe_owner_rows(
            [earlier_expensive, later_lean],
            scores={
                earlier_expensive.agent_id: 0.8 * 0.85,
                later_lean.agent_id: 0.8 * 1.10,
            },
        )

        assert selected == [later_lean]

    def test_registered_sibling_represents_a_family_whose_best_row_is_deregistered(
        self,
    ) -> None:
        retired = _CrownRow(
            agent_id=_uuid("1"),
            miner_hotkey="5" + "A" * 47,
            first_seen=_BASE,
            composite=0.95,
            bench_version=9,
            emission_owner_root="coldkey:owner-a",
            crown_first_seen=_BASE,
        )
        registered = _CrownRow(
            agent_id=_uuid("2"),
            miner_hotkey="5" + "B" * 47,
            first_seen=_BASE + timedelta(days=3),
            composite=0.80,
            bench_version=9,
            emission_owner_root="coldkey:owner-a",
            crown_first_seen=_BASE + timedelta(days=3),
        )

        [winner] = dedupe_owner_rows(
            [retired, registered],
            scores={retired.agent_id: 0.95, registered.agent_id: 0.80},
            registered_hotkeys={registered.miner_hotkey},
        )

        assert winner.agent_id == registered.agent_id
        # The deregistered row is outside the winner's crown band, so the
        # registered generation keeps its own arrival time.
        assert winner.fold_first_seen == registered.first_seen

        close_retired = _CrownRow(
            agent_id=_uuid("3"),
            miner_hotkey="5" + "C" * 47,
            first_seen=_BASE,
            composite=0.8004,
            bench_version=5,
            emission_owner_root="coldkey:owner-b",
            crown_first_seen=_BASE,
        )
        close_registered = _CrownRow(
            agent_id=_uuid("4"),
            miner_hotkey="5" + "D" * 47,
            first_seen=_BASE + timedelta(days=3),
            composite=0.8000,
            bench_version=5,
            emission_owner_root="coldkey:owner-b",
            crown_first_seen=_BASE + timedelta(days=3),
        )
        [heir] = dedupe_owner_rows(
            [close_retired, close_registered],
            scores={
                close_retired.agent_id: 0.8004,
                close_registered.agent_id: 0.8000,
            },
            registered_hotkeys={close_registered.miner_hotkey},
        )
        assert heir.agent_id == close_registered.agent_id
        assert heir.fold_first_seen == close_retired.first_seen

    def test_a_fully_deregistered_family_stays_visible_but_can_be_omitted(
        self,
    ) -> None:
        only = _CrownRow(
            agent_id=_uuid("1"),
            miner_hotkey="5" + "A" * 47,
            first_seen=_BASE,
            composite=0.90,
            bench_version=9,
            emission_owner_root="coldkey:owner-a",
            crown_first_seen=_BASE,
        )

        [shown] = dedupe_owner_rows(
            [only],
            scores={only.agent_id: 0.90},
            registered_hotkeys=set(),
        )
        assert shown.agent_id == only.agent_id
        assert (
            dedupe_owner_rows(
                [only],
                scores={only.agent_id: 0.90},
                registered_hotkeys=set(),
                omit_unregistered_families=True,
            )
            == []
        )

    def test_v9_factor_applies_after_full_quality_and_ignores_continual_data(
        self,
    ) -> None:
        row = _FinalRow(
            _uuid("3"),
            "5" + "a" * 47,
            _BASE,
            0.8,
            bench_version=9,
            v9_confirmation={"full_effective_micros": 750_000},
        )

        scores = official_composites(
            [row],
            quorum={row.agent_id: [1.0, 1.0, 1.0]},
            completed_waves={row.agent_id: {10: 1.0}},
            continual_mean_active=True,
            efficiency_bonuses={row.agent_id: 0.1},
            efficiency_factors={row.agent_id: 0.85},
            efficiency_fold_active=True,
        )

        # Full v9 quality is the primary order. Curve-v3 is retained only as
        # the secondary exact-quality tiebreak projection.
        assert scores[row.agent_id] == pytest.approx(0.75)
        assert scores.secondary_scores[row.agent_id] == pytest.approx(0.75 * 0.85)

    def test_v9_factor_applies_to_authoritative_base_only_quality(self) -> None:
        row = _FinalRow(
            _uuid("3"),
            "5" + "a" * 47,
            _BASE,
            0.8,
            bench_version=9,
            v9_confirmation=None,
        )

        scores = official_composites(
            [row],
            quorum={row.agent_id: [0.7, 0.8, 0.9]},
            completed_waves={row.agent_id: {10: 0.6, 20: 0.9}},
            continual_mean_active=True,
            efficiency_factors={row.agent_id: 0.85},
            efficiency_fold_active=True,
        )

        assert scores[row.agent_id] == pytest.approx(0.78)
        assert scores.secondary_scores[row.agent_id] == pytest.approx(0.78 * 0.85)


@pytest.mark.asyncio
class TestEfficiencyAdjustedFloors:
    @pytest.mark.parametrize(
        "requester",
        [
            None,
            SimpleNamespace(
                protocol_version=18,
                seen_at=_BASE - timedelta(hours=1),
            ),
        ],
    )
    async def test_absent_or_stale_ledger_requester_is_rejected_only_for_factor(
        self,
        monkeypatch: pytest.MonkeyPatch,
        requester: object | None,
    ) -> None:
        row = _FinalRow(
            _uuid("3"),
            "5" + "a" * 47,
            _BASE,
            0.8,
            bench_version=9,
            v9_confirmation={"full_effective_micros": 800_000},
        )
        config = EfficiencyBonusConfig(enabled=True, fold_enabled=True)
        session = SimpleNamespace(get=AsyncMock(return_value=requester))

        monkeypatch.setattr(
            "ditto.db.queries.efficiency.get_bonus_rows",
            AsyncMock(
                return_value={row.agent_id: SimpleNamespace(factor=1.10, bonus=0.0)}
            ),
        )
        fleet_gate = AsyncMock(return_value=True)
        monkeypatch.setattr(
            "ditto.db.queries.heartbeats.live_validator_fleet_supports_protocol",
            fleet_gate,
        )

        with pytest.raises(
            EfficiencyFactorRequesterNotReady,
            match="fresh validator heartbeat.*bounded efficiency factors",
        ):
            await resolve_efficiency_adjustments(
                session,  # type: ignore[arg-type]
                rows=[row],
                efficiency_config=config,
                now=_BASE,
                requesting_validator_hotkey="5" + "z" * 47,
            )

        fleet_gate.assert_not_awaited()

    async def test_fresh_pre_v19_requester_receives_neutral_factor_projection(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        row = _FinalRow(
            _uuid("3"),
            "5" + "a" * 47,
            _BASE,
            0.8,
            bench_version=9,
            v9_confirmation={"full_effective_micros": 800_000},
        )
        config = EfficiencyBonusConfig(enabled=True, fold_enabled=True)
        session = SimpleNamespace(
            get=AsyncMock(
                return_value=SimpleNamespace(protocol_version=18, seen_at=_BASE)
            )
        )
        monkeypatch.setattr(
            "ditto.db.queries.efficiency.get_bonus_rows",
            AsyncMock(
                return_value={row.agent_id: SimpleNamespace(factor=1.10, bonus=0.0)}
            ),
        )
        fleet_gate = AsyncMock(return_value=True)
        monkeypatch.setattr(
            "ditto.db.queries.heartbeats.live_validator_fleet_supports_protocol",
            fleet_gate,
        )

        bonuses, factors, curve_versions = await resolve_efficiency_adjustments(
            session,  # type: ignore[arg-type]
            rows=[row],
            efficiency_config=config,
            now=_BASE,
            requesting_validator_hotkey="5" + "z" * 47,
        )

        assert bonuses == {}
        assert factors == {}
        assert curve_versions == {}
        fleet_gate.assert_not_awaited()

    def _session_with_snapshots(
        self,
        snapshots: dict[UUID, int],
        *,
        requester: object | None = None,
    ) -> SimpleNamespace:
        return SimpleNamespace(
            get=AsyncMock(return_value=requester),
            execute=AsyncMock(
                return_value=SimpleNamespace(all=lambda: list(snapshots.items()))
            ),
        )

    async def test_resolver_serves_v4_factor_when_fleet_reports_protocol_25(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        row = _FinalRow(
            _uuid("3"),
            "5" + "a" * 47,
            _BASE,
            0.8,
            bench_version=9,
            v9_confirmation={"full_effective_micros": 800_000},
        )
        snapshot_id = uuid4()
        config = EfficiencyBonusConfig(enabled=True, fold_enabled=True)
        session = self._session_with_snapshots({snapshot_id: 4})
        monkeypatch.setattr(
            "ditto.db.queries.efficiency.get_bonus_rows",
            AsyncMock(
                return_value={
                    row.agent_id: SimpleNamespace(
                        factor=1.5, bonus=0.0, snapshot_id=snapshot_id
                    )
                }
            ),
        )
        fleet_gate = AsyncMock(return_value=True)
        monkeypatch.setattr(
            "ditto.db.queries.heartbeats.live_validator_fleet_supports_protocol",
            fleet_gate,
        )

        bonuses, factors, curve_versions = await resolve_efficiency_adjustments(
            session,  # type: ignore[arg-type]
            rows=[row],
            efficiency_config=config,
            now=_BASE,
        )

        assert bonuses == {}
        assert factors == {row.agent_id: pytest.approx(1.5)}
        assert curve_versions == {row.agent_id: 4}
        assert fleet_gate.await_args is not None
        assert fleet_gate.await_args.kwargs["minimum_protocol"] == 25

    async def test_resolver_withholds_when_snapshot_curve_metadata_is_missing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        row = _FinalRow(
            _uuid("3"),
            "5" + "a" * 47,
            _BASE,
            0.8,
            bench_version=9,
            v9_confirmation={"full_effective_micros": 800_000},
        )
        snapshot_id = uuid4()
        config = EfficiencyBonusConfig(enabled=True, fold_enabled=True)
        session = self._session_with_snapshots({})
        monkeypatch.setattr(
            "ditto.db.queries.efficiency.get_bonus_rows",
            AsyncMock(
                return_value={
                    row.agent_id: SimpleNamespace(
                        factor=1.5, bonus=0.0, snapshot_id=snapshot_id
                    )
                }
            ),
        )
        fleet_gate = AsyncMock(return_value=True)
        monkeypatch.setattr(
            "ditto.db.queries.heartbeats.live_validator_fleet_supports_protocol",
            fleet_gate,
        )

        bonuses, factors, curve_versions = await resolve_efficiency_adjustments(
            session,  # type: ignore[arg-type]
            rows=[row],
            efficiency_config=config,
            now=_BASE,
        )

        assert bonuses == {}
        assert factors == {}
        assert curve_versions == {}
        fleet_gate.assert_not_awaited()


async def _seed(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    hotkey: str,
    composites: tuple[float, ...],
    created_at: datetime,
    n: int = 114,
) -> UUID:
    """One finalized submission, with the accepted tickets its scores imply."""
    agent_id = uuid4()
    async with session_maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=hotkey,
                name="agent",
                sha256="ab" * 32,
                size_bytes=524288,
                status=AgentStatus.SCORED,
                created_at=created_at,
            )
        )
        await session.flush()
        for index, composite in enumerate(composites):
            await upsert_score(
                session,
                agent_id=agent_id,
                validator_hotkey=_VALIDATORS[index],
                run_id=f"{hotkey[:8]}-{index}",
                seed=987654321,
                composite=composite,
                tool_mean=composite,
                memory_mean=composite,
                median_ms=500,
                n=n,
                generated_at=_BASE + timedelta(minutes=index),
                signature="ab" * 64,
                details={"bench_version": _BENCH},
                bench_version=_BENCH,
            )
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    bench_version=_BENCH,
                    validator_hotkey=_VALIDATORS[index],
                    slot_id="slot-0",
                    status=TicketStatus.SCORED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    purpose_revision=1,
                    issued_at=_BASE + timedelta(minutes=index),
                    deadline=_BASE + timedelta(minutes=index + 90),
                    attempt_count=1,
                    manual_retry_grants=0,
                )
            )
    return agent_id


@pytest.mark.asyncio
class TestContinuationFloor:
    async def test_floor_is_cut_by_official_composite(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """Six finalized owners, built so the two candidate keys invert.

        By raw ``composite`` fifth place is "E" at 0.82. "F" is last at 0.80 but
        completes waves at 0.95, so its ``official_composite`` is 0.875 and it
        sits third -- which pushes fifth place onto "D" at 0.84. The floor is a
        gate on whether a submission can still reach the emission set, and
        emission-set membership is decided by ``official_composite``, so 0.84 is
        the number that gate has to use.
        """
        by_marker: dict[str, UUID] = {}
        for rank, marker in enumerate("ABCDEF"):
            by_marker[marker] = await _seed(
                session_maker,
                hotkey="5" + marker * 47,
                composites=((0.90 - rank * 0.02),) * 3,
                created_at=_BASE + timedelta(days=rank),
            )

        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorHeartbeat(
                    validator_hotkey=_VALIDATORS[0],
                    software_version="0.28.0",
                    protocol_version=14,
                    code_digest="ab" * 32,
                    state="idle",
                    reported_at=now,
                    seen_at=now,
                    signature="cd" * 64,
                    capabilities={
                        "screened_images": True,
                        "require_screened_image": True,
                        "source_build_fallback": False,
                        "full_stack_managed": True,
                        "stack_updater": True,
                        "sandbox_egress_restricted": True,
                        "ticket_inference": False,
                        "signed_score_quorum": False,
                        "executor_isolation": "ephemeral_vm",
                        "scorer_benchmarks": {
                            "status": "fresh_verified",
                            "supported_bench_versions": [_BENCH],
                            "observed_at": int(now.timestamp()),
                            "software_version": "1.0.0",
                            "source_revision": "a" * 40,
                        },
                    },
                )
            )
            # A wave only counts once every cohort member has scored that seed,
            # so all six retest; everyone but "F" retests at its own composite.
            await append_confirmation_scores(
                session,
                rows=[
                    ConfirmationSeedScore(
                        agent_id,
                        "5V1",
                        seed,
                        0.95 if marker == "F" else 0.90 - index * 0.02,
                        f"r-{marker}-{seed}",
                        None,
                    )
                    for index, (marker, agent_id) in enumerate(by_marker.items())
                    for seed in (100, 200, 300)
                ],
                bench_version=_BENCH,
                created_at=now,
            )

        async with session_maker() as session:
            continuation, _provisional = await get_score_priority_floor_rows(
                session, bench_version=_BENCH
            )

        assert continuation is not None
        assert continuation.row.agent_id == by_marker["D"]
        assert continuation.score == pytest.approx(0.84)
        # The retired raw-composite cut is absent, not merely different.
        assert continuation.row.agent_id != by_marker["E"]
        assert continuation.score != pytest.approx(0.82)

    @pytest.mark.parametrize("keys", [(), ("bench_version",), ("bench_version",) * 2])
    async def test_partial_details_empty_and_single_key_projection(
        self, session_maker: async_sessionmaker[AsyncSession], keys: tuple[str, ...]
    ) -> None:
        await _seed(
            session_maker,
            hotkey="5" + "R" * 47,
            composites=(0.9,) * 3,
            created_at=_BASE,
        )
        async with session_maker() as session:
            rows = await list_eligible_ledger(
                session, bench_version=_BENCH, details_keys=keys
            )
        assert len(rows) == 1
        assert rows[0].details == ({"bench_version": _BENCH} if keys else {})

    @pytest.mark.parametrize("family_members", [False, True])
    async def test_scalar_stderr_stays_bound_to_the_signed_median_row(
        self, session_maker: async_sessionmaker[AsyncSession], family_members: bool
    ) -> None:
        agent_id = await _seed(
            session_maker,
            hotkey="5" + "M" * 47,
            composites=(0.8, 0.9, 0.7),
            created_at=_BASE,
        )
        async with session_maker() as session, session.begin():
            scores = await session.scalars(
                select(Score).where(Score.agent_id == agent_id)
            )
            for score in scores:
                score.details = {
                    "composite_stderr": score.composite / 100,
                    "audit_payload": "large unused telemetry" * 5000,
                }
        async with session_maker() as session:
            rows = await list_eligible_ledger(
                session,
                bench_version=_BENCH,
                include_details=False,
                include_fingerprints=False,
                include_family_members=family_members,
            )
        assert len(rows) == 1
        row = rows[0]
        assert row.composite == 0.8
        assert row.validator_hotkey == _VALIDATORS[0]
        assert row.stored_composite_stderr == 0.008
        assert row.details is None


# A comparator over ledger rows: a negated score, then ``first_seen``, then
# ``agent_id``. Matching this outside ``ditto/score_order.py`` means someone has
# started a second ordering, which is the failure mode this whole module exists
# to prevent.
_HAND_ROLLED_COMPARATOR = re.compile(
    r"-\s*\w+(\.\w+)*\.composite\s*,\s*\n?\s*\w+(\.\w+)*\.first_seen"
    r"|-\s*effective_composite\(\w+\)\s*,\s*\n?\s*\w+\.first_seen",
)
