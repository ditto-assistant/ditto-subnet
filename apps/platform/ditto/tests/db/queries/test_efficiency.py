"""Unit tests for :mod:`ditto.db.queries.efficiency` against SQLite-in-memory.

The two tables are append-only by contract: snapshots are unique per
``(bench_version, run_size, epoch)`` and bonus rows insert-once per
``(agent_id, bench_version)`` — a duplicate insert must fail loudly rather
than silently mutate frozen history.
"""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError as SAIntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.config import EfficiencyBonusConfig
from ditto.api_server.efficiency import (
    CohortMember,
    CohortReference,
    ensure_efficiency_state,
    epoch_index_for,
    reference_from_snapshot,
)
from ditto.api_server.efficiency_projection import (
    EfficiencyProjectionUnavailable,
    project_frozen_efficiency,
)
from ditto.db.models import Agent, EfficiencyCohortSnapshot
from ditto.db.queries.efficiency import (
    get_bonus_rows,
    get_snapshot,
    get_snapshot_by_id,
    insert_bonus,
    insert_snapshot,
    promote_v3_compatibility_placeholder,
)
from ditto.db.queries.score_ranking import resolve_efficiency_adjustments
from ditto.db.queries.scores import LedgerRow
from ditto_screening_protocol.bench_v9 import V9BaseEvidence, V9ScoreGateEvidence

_MINER = "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"
_V9_VECTOR = (
    Path(__file__).resolve().parents[6]
    / "services/dittobench-api/testdata/v9_base_contract_vectors.json"
)


def _v9_details(total: int) -> dict:
    raw = copy.deepcopy(json.loads(_V9_VECTOR.read_text())["vectors"][0]["details"])
    # The vector has three eligible cases and four successful requests, so
    # callers use totals >=1,200 to satisfy the frozen v3 integrity floors.
    raw["score_gates"]["model_use"]["prompt_tokens"] = total
    raw["score_gates"]["model_use"]["completion_tokens"] = 0
    gates = V9ScoreGateEvidence.model_validate(raw["score_gates"])
    raw["score_gates_sha256"] = gates.digest_hex()
    evidence = V9BaseEvidence.model_validate(raw)
    return {
        "v9_base": raw,
        "base_evidence_sha256": evidence.digest_hex(),
    }


def _reference(
    *,
    epoch_index: int = 1000,
    active: bool = True,
    members: tuple[CohortMember, ...] = (),
) -> CohortReference:
    return CohortReference(
        bench_version=7,
        run_size="full",
        epoch_index=epoch_index,
        active=active,
        cohort_limit=25,
        n_min=8,
        bonus_cap=0.05,
        quality_floor=0.5,
        memory_floor=0.4,
        reference_p25_tokens=100.0 if active else None,
        reference_median_tokens=200.0 if active else None,
        members=members,
    )


def _member(
    n: int,
    *,
    collapsed: tuple[UUID, ...] = (),
    composite: float = 0.8,
    memory_mean: float = 0.7,
) -> CohortMember:
    return CohortMember(
        agent_id=UUID(int=n),
        miner_hotkey=_MINER,
        lineage_key=f"sha:{n:064x}",
        composite=composite,
        memory_mean=memory_mean,
        token_total=100.0 + n,
        collapsed_agent_ids=collapsed,
        first_seen=datetime(2026, 7, 24, 12, n, tzinfo=UTC),
    )


async def _seed_agent(session: AsyncSession) -> Agent:
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey=_MINER,
        name="alpha",
        sha256="ab" * 32,
        status=AgentStatus.SCORED,
        created_at=datetime.now(UTC),
    )
    async with session.begin():
        session.add(agent)
    return agent


async def _insert_historical_snapshot(
    session: AsyncSession, reference: CohortReference
) -> EfficiencyCohortSnapshot:
    """Seed a pre-migration v9 snapshot while preserving the live write guard."""
    await session.execute(
        text(
            "ALTER TABLE efficiency_cohort_snapshots DISABLE TRIGGER "
            "efficiency_cohort_snapshots_curve_guard"
        )
    )
    try:
        return await insert_snapshot(session, reference)
    finally:
        await session.execute(
            text(
                "ALTER TABLE efficiency_cohort_snapshots ENABLE TRIGGER "
                "efficiency_cohort_snapshots_curve_guard"
            )
        )


class TestSnapshots:
    async def test_roundtrip_including_members_json(self, session: AsyncSession):
        reference = _reference(
            members=(_member(1, collapsed=(UUID(int=9),)), _member(2))
        )
        async with session.begin():
            inserted = await insert_snapshot(session, reference)

        read = await get_snapshot(
            session, bench_version=7, run_size="full", epoch_index=1000
        )
        assert read is not None
        assert read.snapshot_id == inserted.snapshot_id
        assert read.active is True
        assert read.reference_p25_tokens == 100.0
        assert read.reference_median_tokens == 200.0
        assert read.members is not None and len(read.members) == 2
        assert read.members[0]["agent_id"] == str(UUID(int=1))
        assert read.members[0]["collapsed_agent_ids"] == [str(UUID(int=9))]
        assert read.members[0]["first_seen"] == "2026-07-24T12:01:00+00:00"
        # Default reference = the single-tier legacy policy.
        assert read.curve_version == 1
        assert read.deep_bonus_cap is None
        assert read.deep_frontier_ratio is None
        assert read.factor_alpha is None
        assert read.minimum_factor is None
        assert read.maximum_factor is None
        assert await get_snapshot_by_id(session, inserted.snapshot_id) is not None

    async def test_legacy_member_without_first_seen_still_rehydrates(
        self, session: AsyncSession
    ) -> None:
        async with session.begin():
            await insert_snapshot(session, _reference(members=(_member(1),)))
        stored = await get_snapshot(
            session, bench_version=7, run_size="full", epoch_index=1000
        )
        assert stored is not None and stored.members is not None
        legacy_members = copy.deepcopy(stored.members)
        legacy_members[0].pop("first_seen")
        stored.members = legacy_members

        rehydrated = reference_from_snapshot(stored)
        assert rehydrated.members[0].agent_id == UUID(int=1)
        assert rehydrated.members[0].first_seen is None

    async def test_epoch_key_is_unique(self, session: AsyncSession):
        async with session.begin():
            await insert_snapshot(session, _reference())
        with pytest.raises(SAIntegrityError):
            async with session.begin():
                await insert_snapshot(session, _reference())


class TestBonuses:
    async def test_previous_binary_write_is_neutral_then_promotable(
        self, session: AsyncSession
    ) -> None:
        from dataclasses import replace

        agent = await _seed_agent(session)
        reference = replace(
            _reference(),
            bench_version=9,
            curve_version=3,
            factor_alpha=0.25,
            minimum_factor=0.85,
            maximum_factor=1.10,
        )
        agent_id = agent.agent_id
        async with session.begin():
            snapshot = await insert_snapshot(session, reference)
            placeholder = await insert_bonus(
                session,
                agent_id=agent.agent_id,
                bench_version=9,
                epoch_index=1000,
                snapshot_id=snapshot.snapshot_id,
                token_total=90.0,
                # Exact previous-binary shape: it omits factor and may compute
                # a positive v2 bonus. The DB must force it neutral.
                bonus=0.05,
                factor=None,
            )
            await session.refresh(placeholder)
            assert placeholder.bonus == 0.0
            assert placeholder.factor is None

            await promote_v3_compatibility_placeholder(
                session, placeholder, token_total=80.0, factor=1.10
            )
            assert placeholder.token_total == 80.0
            assert placeholder.factor == 1.10

        with pytest.raises(SAIntegrityError):
            async with session.begin():
                await session.execute(
                    text(
                        "UPDATE efficiency_cohort_snapshots "
                        "SET reference_p25_tokens = 1 "
                        "WHERE snapshot_id = :snapshot_id"
                    ),
                    {"snapshot_id": snapshot.snapshot_id},
                )

        # Promotion is the only compatibility UPDATE. Once scoring authority
        # exists, neither the factor nor the evidence it was derived from may
        # drift, even through raw SQL outside the insert-only query layer.
        with pytest.raises(SAIntegrityError):
            async with session.begin():
                await session.execute(
                    text(
                        "UPDATE efficiency_bonuses "
                        "SET factor = 0.85, token_total = 999 "
                        "WHERE agent_id = :agent_id "
                        "AND bench_version = 9 AND epoch_index = 1000"
                    ),
                    {"agent_id": agent_id},
                )

        rows = await get_bonus_rows(
            session,
            [agent_id],
            bench_versions={agent_id: 9},
            epoch_index=1000,
        )
        assert rows[agent_id].factor == 1.10
        assert rows[agent_id].token_total == 80.0

    async def test_assignment_must_match_snapshot_benchmark_and_epoch(
        self, session: AsyncSession
    ) -> None:
        from dataclasses import replace

        agent = await _seed_agent(session)
        reference = replace(
            _reference(),
            bench_version=9,
            curve_version=3,
            factor_alpha=0.25,
            minimum_factor=0.85,
            maximum_factor=1.10,
        )
        with pytest.raises(SAIntegrityError):
            async with session.begin():
                snapshot = await insert_snapshot(session, reference)
                await insert_bonus(
                    session,
                    agent_id=agent.agent_id,
                    bench_version=9,
                    epoch_index=1001,
                    snapshot_id=snapshot.snapshot_id,
                    token_total=90.0,
                    bonus=0.0,
                    factor=1.10,
                )

    async def test_version_scoped_read(self, session: AsyncSession):
        agent = await _seed_agent(session)
        async with session.begin():
            snapshot = await insert_snapshot(session, _reference(epoch_index=1))
            await insert_bonus(
                session,
                agent_id=agent.agent_id,
                bench_version=7,
                epoch_index=1,
                snapshot_id=snapshot.snapshot_id,
                token_total=90.0,
                bonus=0.02,
            )
        assert (
            await get_bonus_rows(
                session, [agent.agent_id], bench_versions={agent.agent_id: 8}
            )
            == {}
        )
        assert await get_bonus_rows(session, [], bench_versions={}) == {}


class TestBoundedFactorMaterialization:
    @staticmethod
    def _patch_v9_board(
        monkeypatch: pytest.MonkeyPatch,
        agents: list[Agent],
        *,
        now: datetime,
        quality: float = 0.8,
        memory_mean: float = 0.8,
        cost: int = 10_000,
        confirmed: bool = True,
    ) -> None:
        rows = [
            SimpleNamespace(
                agent_id=agent.agent_id,
                miner_hotkey=agent.miner_hotkey,
                normalized_source_hash=None,
                sha256=f"{index + 1:064x}",
                composite=quality,
                memory_mean=memory_mean,
                first_seen=now,
                bench_version=9,
                official_composite=quality,
                v9_confirmation=(
                    {"full_effective_micros": int(quality * 1_000_000)}
                    if confirmed
                    else None
                ),
            )
            for index, agent in enumerate(agents)
        ]
        score_rows = {
            agent.agent_id: [
                SimpleNamespace(details=_v9_details(cost)),
                SimpleNamespace(details=_v9_details(cost)),
                SimpleNamespace(details=_v9_details(cost)),
            ]
            for agent in agents
        }

        async def finalized(_session: AsyncSession):
            return rows

        async def quorum(_session, agent_ids, *, bench_versions, details_keys=None):
            del agent_ids, bench_versions, details_keys
            return score_rows

        monkeypatch.setattr(
            "ditto.api_server.efficiency._finalized_ranked_rows", finalized
        )
        monkeypatch.setattr("ditto.db.queries.scores.quorum_score_rows", quorum)

    @staticmethod
    def _legacy_v2_reference(*, epoch: int) -> CohortReference:
        from dataclasses import replace

        return replace(
            _reference(
                epoch_index=epoch,
                members=tuple(
                    _member(n, composite=0.95, memory_mean=0.95) for n in range(1, 6)
                ),
            ),
            bench_version=9,
            n_min=5,
            curve_version=2,
            deep_bonus_cap=0.10,
            deep_frontier_ratio=0.5,
        )

    async def test_complete_epoch_skips_score_details_but_materializes_new_agent(
        self, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
        agents = [await _seed_agent(session) for _ in range(6)]

        def ledger_row(agent: Agent, index: int) -> SimpleNamespace:
            return SimpleNamespace(
                agent_id=agent.agent_id,
                miner_hotkey=agent.miner_hotkey,
                normalized_source_hash=None,
                sha256=f"{index + 1:064x}",
                composite=0.8,
                memory_mean=0.8,
                first_seen=now,
                bench_version=9,
                v9_confirmation={"full_effective_micros": 800_000},
            )

        rows = [ledger_row(agent, index) for index, agent in enumerate(agents[:5])]
        score_rows = {
            agent.agent_id: [
                SimpleNamespace(details=_v9_details(10_000)),
                SimpleNamespace(details=_v9_details(10_000)),
                SimpleNamespace(details=_v9_details(10_000)),
            ]
            for agent in agents
        }
        quorum_calls: list[list[UUID]] = []
        continual_calls: list[list[UUID]] = []

        async def finalized(_session: AsyncSession):
            return rows

        async def quorum(_session, agent_ids, *, bench_versions, details_keys=None):
            del details_keys
            ids = list(agent_ids)
            assert bench_versions == dict.fromkeys(ids, 9)
            quorum_calls.append(ids)
            return {agent_id: score_rows[agent_id] for agent_id in ids}

        async def continual(_session, *, agent_ids, bench_version):
            ids = list(agent_ids)
            assert bench_version == 9
            continual_calls.append(ids)
            return {}

        monkeypatch.setattr(
            "ditto.api_server.efficiency._finalized_ranked_rows", finalized
        )
        monkeypatch.setattr("ditto.db.queries.scores.quorum_score_rows", quorum)
        monkeypatch.setattr(
            "ditto.db.queries.confirmation_scores."
            "confirmation_efficiency_costs_by_agent",
            continual,
        )
        config = EfficiencyBonusConfig(enabled=True, min_cohort=5)

        await ensure_efficiency_state(session, config, now=now)
        assert quorum_calls == [[agent.agent_id for agent in agents[:5]]]
        assert continual_calls == [[agent.agent_id for agent in agents[:5]]]

        # Polling a fully assigned frozen epoch must stay on the scalar ledger
        # and assignment indexes; it must not decode score or confirmation JSON.
        await ensure_efficiency_state(session, config, now=now)
        assert len(quorum_calls) == 1
        assert len(continual_calls) == 1

        rows.append(ledger_row(agents[5], 5))
        await ensure_efficiency_state(session, config, now=now)
        assert quorum_calls[-1] == [agents[5].agent_id]
        assert continual_calls[-1] == [agents[5].agent_id]

        assignments = await get_bonus_rows(
            session,
            [agent.agent_id for agent in agents],
            bench_versions={agent.agent_id: 9 for agent in agents},
            epoch_index=epoch_index_for(now, 24),
        )
        assert len(assignments) == 6


class TestFrozenCourtProjection:
    @staticmethod
    async def _board(session: AsyncSession, monkeypatch: pytest.MonkeyPatch):
        now = datetime(2026, 8, 13, 12, tzinfo=UTC)
        agents = [await _seed_agent(session) for _ in range(6)]
        rows = [
            LedgerRow(
                agent_id=agent.agent_id,
                miner_hotkey=agent.miner_hotkey,
                sha256=f"{index + 1:064x}",
                composite=0.8,
                tool_mean=0.8,
                memory_mean=0.8,
                first_seen=now,
                bench_version=9,
                eligible=True,
                official_composite=0.8,
                size_bytes=1,
                run_id=str(uuid4()),
                seed=1,
                validator_hotkey="validator",
                signature=None,
                status=AgentStatus.SCORED,
                v9_confirmation={"full_effective_micros": 800_000},
            )
            for index, agent in enumerate(agents)
        ]
        finalized = rows[:5]
        costs = {row.agent_id: 10_000 * (index + 1) for index, row in enumerate(rows)}
        reads: list[list[UUID]] = []

        async def quorum(_session, agent_ids, *, bench_versions, details_keys=None):
            del details_keys
            ids = list(agent_ids)
            assert bench_versions == dict.fromkeys(ids, 9)
            reads.append(ids)
            return {
                agent_id: [SimpleNamespace(details=_v9_details(costs[agent_id]))] * 3
                for agent_id in ids
                if agent_id in costs
            }

        async def current(_session):
            return finalized

        monkeypatch.setattr(
            "ditto.api_server.efficiency._finalized_ranked_rows", current
        )
        monkeypatch.setattr("ditto.db.queries.scores.quorum_score_rows", quorum)
        return now, rows, finalized, costs, reads

    async def test_restoration_is_read_only_and_matches_later_canonical_assignment(
        self, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now, rows, finalized, costs, reads = await self._board(session, monkeypatch)
        config = EfficiencyBonusConfig(enabled=True, fold_enabled=True, min_cohort=5)
        await ensure_efficiency_state(session, config, now=now)
        restored = rows[-1].agent_id
        with pytest.raises(
            EfficiencyProjectionUnavailable, match="current efficiency assignments"
        ):
            await project_frozen_efficiency(
                session,
                config=config,
                rows=rows,
                bench_version=9,
                now=now,
                restored_ids=frozenset(),
            )
        statements: list[str] = []

        def read_only(_conn, _cursor, statement, _parameters, _context, _many):
            statements.append(statement)
            assert (
                not statement.lstrip()
                .upper()
                .startswith(("INSERT", "UPDATE", "DELETE", "TRUNCATE"))
            )

        bind = session.bind
        assert bind is not None
        event.listen(bind.sync_engine, "before_cursor_execute", read_only)
        try:
            projected = await project_frozen_efficiency(
                session,
                config=config,
                rows=rows,
                bench_version=9,
                now=now,
                restored_ids=frozenset({restored}),
            )
            assert projected is not None
            expected = await resolve_efficiency_adjustments(
                session,
                rows=rows,
                efficiency_config=config,
                now=now,
                factor_fleet_ready=True,
                diagnostic_assignments=projected.assignments,
            )
            assert expected[1][restored] == pytest.approx((20_000 / 60_000) ** 0.25)
            assert await resolve_efficiency_adjustments(
                session,
                rows=rows,
                efficiency_config=config,
                now=now,
                factor_fleet_ready=False,
                diagnostic_assignments=projected.assignments,
            ) == ({}, {}, {})
            with pytest.raises(ValueError, match="cannot serve a validator"):
                await resolve_efficiency_adjustments(
                    session,
                    rows=rows,
                    efficiency_config=config,
                    now=now,
                    requesting_validator_hotkey="validator",
                    diagnostic_assignments=projected.assignments,
                )
            # Changing live knobs cannot refreeze a cohort. Changing accepted
            # restored-row evidence changes only the values guard, not context.
            costs[restored] = 80_000
            changed = await project_frozen_efficiency(
                session,
                config=replace(config, factor_alpha=0.5),
                rows=rows,
                bench_version=9,
                now=now,
                restored_ids=frozenset({restored}),
            )
            assert changed is not None and changed.context == projected.context
            assert changed.values_digest != projected.values_digest
            assert changed.assignments[restored].factor == pytest.approx(
                (20_000 / 80_000) ** 0.25
            )
            costs[restored] = 60_000
            with pytest.raises(
                EfficiencyProjectionUnavailable, match="frozen efficiency reference"
            ):
                await project_frozen_efficiency(
                    session,
                    config=config,
                    rows=rows,
                    bench_version=9,
                    now=now + timedelta(days=1),
                    restored_ids=frozenset({restored}),
                )
        finally:
            event.remove(bind.sync_engine, "before_cursor_execute", read_only)
        assert statements and reads[-1] == [restored]
        assert (
            len(
                await get_bonus_rows(
                    session,
                    [row.agent_id for row in rows],
                    bench_versions=dict.fromkeys([row.agent_id for row in rows], 9),
                    epoch_index=epoch_index_for(now, 24),
                )
            )
            == 5
        )
        await session.rollback()
        finalized.append(rows[-1])
        await ensure_efficiency_state(session, config, now=now)
        persisted = await project_frozen_efficiency(
            session,
            config=config,
            rows=rows,
            bench_version=9,
            now=now,
            restored_ids=frozenset(),
        )
        assert persisted is not None
        assert persisted == projected
        assert (
            await resolve_efficiency_adjustments(
                session,
                rows=rows,
                efficiency_config=config,
                now=now,
                factor_fleet_ready=True,
            )
            == expected
        )

    async def test_inactive_reference_legitimately_has_no_assignments(
        self, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now, rows, _finalized, _costs, reads = await self._board(session, monkeypatch)
        config = EfficiencyBonusConfig(enabled=True, fold_enabled=True, min_cohort=8)
        await ensure_efficiency_state(session, config, now=now)
        reads.clear()
        view = await project_frozen_efficiency(
            session,
            config=config,
            rows=rows,
            bench_version=9,
            now=now,
            restored_ids=frozenset({rows[-1].agent_id}),
        )
        assert view is not None and view.assignments == {}
        assert reads == []
        reference = await get_snapshot(
            session,
            bench_version=9,
            run_size="full",
            epoch_index=epoch_index_for(now, 24),
        )
        assert reference is not None and not reference.active

    async def test_active_reference_keeps_stored_factors_despite_missing_cost(
        self, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now, rows, _finalized, costs, reads = await self._board(session, monkeypatch)
        config = EfficiencyBonusConfig(enabled=True, fold_enabled=True, min_cohort=5)
        await ensure_efficiency_state(session, config, now=now)
        costs.clear()
        reads.clear()
        view = await project_frozen_efficiency(
            session,
            config=config,
            rows=rows,
            bench_version=9,
            now=now,
            restored_ids=frozenset(),
        )
        assert view is not None and len(view.assignments) == 5
        assert rows[-1].agent_id not in view.assignments
        assert reads == [[rows[-1].agent_id]]
        assert view.assignments[rows[0].agent_id].factor == pytest.approx(2**0.25)
