"""End-to-end tests for the relative token-efficiency bonus (bench_version 7).

Covers the platform-layer contract from ``docs/relative-efficiency-bonus.md``:
the leaderboard materializes an epoch-frozen cohort snapshot, assigns
insert-once bonuses against its robust reference, exposes base composite /
bonus / effective composite distinctly, honors the N_min activation gate, and
leaves every bench_version < 7 board byte-identical (no snapshot, no bonus
row, null fields). The validator-facing ledger exposes effective_composite
only behind the default-off fold flag.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import bittensor
import httpx
import pytest
from fastapi import FastAPI, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
)

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server import EfficiencyBonusConfig, create_api_server
from ditto.api_server.dependencies import get_chain_client, get_session
from ditto.api_server.efficiency import (
    EfficiencyStateMaterializer,
    ensure_efficiency_state,
)
from ditto.api_server.endpoints.public import build_public_leaderboard
from ditto.chain.models import NeuronInfo
from ditto.db.models import (
    Agent,
    BenchmarkRollout,
    EfficiencyBonus,
    EfficiencyCohortSnapshot,
)
from ditto.db.queries.scores import upsert_score
from ditto.tests.api_server.conftest import make_api_server_config
from ditto.tests.api_server.endpoints.test_public import (
    _check_finalized_admission_parity,
)
from ditto.tests.legacy_era import retired_era_writes_allowed

_VALIDATORS = [
    "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
    "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty",
    "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm",
]
_KEYPAIR = bittensor.Keypair.create_from_uri("//Alice")
_VALIDATOR_HOTKEY = _KEYPAIR.ss58_address
_T0 = datetime(2026, 7, 24, 12, 0, 0, tzinfo=UTC)

_MINERS = [
    "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm",
    "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty",
    "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
    "5CZq6MdanxF3j8ACp8oVtiaphTeyrA7QFPU92ke2jEFzK1mp",
    "5HGjWAeFDfFCWPsjFQdVV2Msvz2XtMktvgocEZcCj68kUMaw",
]


def _make_app(
    maker: async_sessionmaker[AsyncSession],
    *,
    efficiency: EfficiencyBonusConfig,
) -> FastAPI:
    import os

    # These tests assert mutate-then-refetch sequences; the public TTL cache
    # would serve the stale first body (it has its own middleware coverage).
    os.environ["PUBLIC_CACHE_DISABLED"] = "1"
    app = create_api_server(make_api_server_config(efficiency_bonus=efficiency))
    app.state.commit_hash = "test-commit"

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    return app


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    )


_ENABLED = EfficiencyBonusConfig(
    enabled=True,
    cap=0.05,
    cohort_size=25,
    min_cohort=3,
    epoch_hours=24,
)
# Same tuning, switch off. This is the shape an operator actually has when they
# want to LOOK at the boost: the knobs are set, the feature is not turned on.
_DISABLED = replace(_ENABLED, enabled=False)


async def _activate_bench_version(
    maker: async_sessionmaker[AsyncSession], version: int
) -> None:
    async with maker() as s, s.begin():
        s.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=2,
                desired_version=version,
                status="activated",
                cohort_size=5,
                activated_at=_T0,
            )
        )


def _details(total_tokens: int, *, bench_version: int = 7) -> dict:
    return {
        "bench_version": bench_version,
        "token_usage": {
            "status": "complete",
            "total_tokens": total_tokens,
            "usage_unavailable": 0,
        },
        "token_efficiency": {"formula_version": "v7-quality-only-v1"},
    }


async def _seed_finalized(
    maker: async_sessionmaker[AsyncSession],
    *,
    miner: str,
    composite: float,
    total_tokens: int,
    bench_version: int = 7,
    memory_mean: float | None = None,
    sha256: str | None = None,
    normalized_source_hash: str | None = None,
    created_at: datetime | None = None,
) -> UUID:
    """One agent with a full k=3 quorum of identical v7 scores + audited usage."""
    agent_id = uuid4()
    async with maker() as s, s.begin():
        s.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=miner,
                name="agent",
                sha256=sha256 or agent_id.hex * 2,
                normalized_source_hash=normalized_source_hash,
                size_bytes=524288,
                status=AgentStatus.SCORED,
                dataset_run_size="full",
                created_at=created_at or _T0,
            )
        )
        await s.flush()
        for i, validator in enumerate(_VALIDATORS):
            await upsert_score(
                s,
                agent_id=agent_id,
                validator_hotkey=validator,
                bench_version=bench_version,
                run_id=f"run_{agent_id.hex[:8]}_{i}",
                seed=42,
                composite=composite,
                tool_mean=composite,
                memory_mean=memory_mean if memory_mean is not None else composite,
                median_ms=500,
                n=110,
                generated_at=_T0 + timedelta(minutes=i),
                signature="ab" * 64,
                details=_details(total_tokens, bench_version=bench_version),
            )
    return agent_id


async def _seed_v7_board(
    maker: async_sessionmaker[AsyncSession],
) -> dict[str, UUID]:
    """Three distinct-lineage finalized v7 agents: lean, median, heavy."""
    await _activate_bench_version(maker, 7)
    lean = await _seed_finalized(
        maker, miner=_MINERS[0], composite=0.80, total_tokens=100_000
    )
    mid = await _seed_finalized(
        maker, miner=_MINERS[1], composite=0.70, total_tokens=200_000
    )
    heavy = await _seed_finalized(
        maker, miner=_MINERS[2], composite=0.60, total_tokens=400_000
    )
    return {"lean": lean, "mid": mid, "heavy": heavy}


def _entry(payload: dict, agent_id: UUID) -> dict:
    for entry in payload["entries"]:
        if entry["agent_id"] == str(agent_id):
            return entry
    raise AssertionError(f"agent {agent_id} not on the board")


class TestLeaderboardBonusExposure:
    @pytest.fixture(autouse=True)
    def admission_parity(self, monkeypatch):
        _check_finalized_admission_parity(monkeypatch)

    async def test_composed_board_preserves_caller_transaction_and_frozen_bonus(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        agents = await _seed_v7_board(session_maker)
        app = _make_app(session_maker, efficiency=_ENABLED)
        app.state.session_maker = session_maker
        app.state.efficiency_materializer = EfficiencyStateMaterializer()
        request = Request({"type": "http", "app": app})
        pending_id = uuid4()
        async with session_maker() as caller:
            # A read has already autobegun this composed request's transaction.
            assert await caller.get(Agent, agents["lean"]) is not None
            caller.add(
                Agent(
                    agent_id=pending_id,
                    miner_hotkey=_MINERS[4],
                    name="caller-uncommitted-agent",
                    sha256="ab" * 32,
                    size_bytes=524288,
                    status=AgentStatus.SCORED,
                    created_at=_T0,
                )
            )
            await caller.flush()
            transaction = caller.get_transaction()
            board = await build_public_leaderboard(request, Response(), caller)
            assert caller.get_transaction() is transaction
            assert transaction is not None and transaction.is_active
            lean = next(row for row in board.entries if row.agent_id == agents["lean"])
            assert lean.efficiency_bonus == 0.05
            await caller.rollback()
        async with session_maker() as verify:
            assert await verify.get(Agent, pending_id) is None
            bonuses = list((await verify.scalars(select(EfficiencyBonus))).all())
            assert len(bonuses) == 3

    async def test_below_n_min_is_inactive_and_awards_nothing(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        await _activate_bench_version(session_maker, 7)
        a = await _seed_finalized(
            session_maker, miner=_MINERS[0], composite=0.8, total_tokens=100_000
        )
        b = await _seed_finalized(
            session_maker, miner=_MINERS[1], composite=0.7, total_tokens=200_000
        )
        app = _make_app(session_maker, efficiency=_ENABLED)
        async with _client(app) as client:
            payload = (await client.get("/api/v1/public/leaderboard")).json()

        status = payload["efficiency"]
        assert status is not None
        assert status["active"] is False
        assert status["cohort_size"] == 2
        assert status["reference_p25_tokens"] is None
        assert status["reference_median_tokens"] is None
        for agent_id in (a, b):
            entry = _entry(payload, agent_id)
            assert entry["efficiency_bonus"] is None
            assert entry["effective_composite"] is None
            assert "efficiency_snapshot_id" not in entry
        # Inactive epochs assign no rows at all — activation later must be
        # able to freeze these agents at their first ACTIVE epoch.
        async with session_maker() as s:
            assert (await s.scalars(select(EfficiencyBonus))).all() == []

    async def test_lineage_dedupe_collapses_copies_before_the_frontier(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        await _activate_bench_version(session_maker, 7)
        original = await _seed_finalized(
            session_maker,
            miner=_MINERS[0],
            composite=0.85,
            total_tokens=100_000,
            sha256="cc" * 32,
            created_at=_T0,
        )
        copycat = await _seed_finalized(
            session_maker,
            miner=_MINERS[1],
            composite=0.80,
            total_tokens=100_000,
            sha256="cc" * 32,  # byte-identical artifact under another hotkey
            created_at=_T0 + timedelta(hours=1),
        )
        others = [
            await _seed_finalized(
                session_maker,
                miner=miner,
                composite=0.7 - i * 0.05,
                total_tokens=200_000 + i * 100_000,
            )
            for i, miner in enumerate(_MINERS[2:4])
        ]
        app = _make_app(session_maker, efficiency=_ENABLED)
        async with _client(app) as client:
            board = (await client.get("/api/v1/public/leaderboard")).json()
            snapshot_id = board["efficiency"]["snapshot_id"]
            snapshot = (
                await client.get(f"/api/v1/public/efficiency/snapshots/{snapshot_id}")
            ).json()

        # 4 submissions, 3 lineages: the duplicate collapsed into the original.
        assert board["efficiency"]["cohort_size"] == 3
        members = {member["agent_id"]: member for member in snapshot["members"]}
        assert str(original) in members
        assert str(copycat) not in members
        assert members[str(original)]["collapsed_agent_ids"] == [str(copycat)]
        for other in others:
            assert str(other) in members
        # No raw lineage digests on the public wire — opaque ordinals only.
        assert "lineage_key" not in next(iter(members.values()))

    async def test_pre_v7_board_is_untouched(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """A board on a retired era stays byte-identical with the flag ON.

        The bonus is a v7 feature, so the only way to prove it never engages
        below v7 is to serve a board built from genuinely sub-v7 scores. The
        bench-version floor refuses to write those, which is exactly the
        production situation: the v2 rows are grandfathered by a ``NOT VALID``
        constraint and are still read back by the leaderboard. The helper
        reproduces that state rather than pretending v2 rows no longer exist.
        """
        # Default active version (2): flag ON but the bonus must never engage.
        async with (
            session_maker() as floor_session,
            retired_era_writes_allowed(floor_session),
        ):
            for i, miner in enumerate(_MINERS[:3]):
                await _seed_finalized(
                    session_maker,
                    miner=miner,
                    composite=0.8 - i * 0.1,
                    total_tokens=100_000 * (i + 1),
                    bench_version=2,
                )
        app = _make_app(session_maker, efficiency=_ENABLED)
        async with _client(app) as client:
            payload = (await client.get("/api/v1/public/leaderboard")).json()

        assert payload["efficiency"] is None
        for entry in payload["entries"]:
            assert entry["efficiency_bonus"] is None
            assert entry["effective_composite"] is None
            assert "efficiency_snapshot_id" not in entry
        async with session_maker() as s:
            assert (await s.scalars(select(EfficiencyCohortSnapshot))).all() == []
            assert (await s.scalars(select(EfficiencyBonus))).all() == []

    async def test_a_preview_never_reaches_the_validator_ledger(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """fold_effective = enabled AND fold_enabled, and a preview is neither.

        The preview exists to be looked at. If it could reach the ledger it
        would be a scoring change wearing an observability costume.
        """
        from ditto.api_server.efficiency import preview_efficiency_board

        await _seed_v7_board(session_maker)
        config = _DISABLED
        assert config.enabled is False
        assert config.fold_enabled is False

        async with session_maker() as s:
            view = await preview_efficiency_board(s, config, bench_version=7, now=_T0)

        assert view is not None
        assert view.preview is True
        # `bonuses` is what every fold-facing reader consumes; a preview leaves
        # it empty and puts its numbers in a field no fold path reads.
        assert view.bonuses == {}
        assert view.preview_bonuses

    async def test_snapshot_endpoint_404_for_unknown_id(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        app = _make_app(session_maker, efficiency=_ENABLED)
        async with _client(app) as client:
            response = await client.get(
                f"/api/v1/public/efficiency/snapshots/{uuid4()}"
            )
        assert response.status_code == 404


class TestValidatorLedgerFoldFlag:
    def _headers(self) -> dict[str, str]:
        nonce = uuid4()
        requested_at = datetime.now(UTC)
        requested = requested_at.astimezone(UTC).isoformat(timespec="microseconds")
        signed = (
            f"validator-ledger:v1:{_VALIDATOR_HOTKEY}:{nonce}:{requested}"
        ).encode()
        return {
            "X-Validator-Hotkey": _VALIDATOR_HOTKEY,
            "X-Validator-Ledger-Nonce": str(nonce),
            "X-Validator-Ledger-Requested-At": requested_at.isoformat(),
            "X-Validator-Ledger-Signature": _KEYPAIR.sign(signed).hex(),
        }

    def _install_chain(self, app: FastAPI) -> None:
        from unittest.mock import AsyncMock, MagicMock

        async def _chain() -> MagicMock:
            c = MagicMock()
            c.get_recent_neurons = AsyncMock(
                return_value=[
                    NeuronInfo(
                        hotkey=_VALIDATOR_HOTKEY,
                        coldkey="5GReceiverColdkeyPlaceholderXXXXXXXXXXXXXXXXXXX",
                        uid=1,
                        stake=1000.0,
                        validator_permit=True,
                    )
                ]
            )
            return c

        app.dependency_overrides[get_chain_client] = _chain

    async def _ledger(
        self,
        maker: async_sessionmaker[AsyncSession],
        efficiency: EfficiencyBonusConfig,
    ) -> dict:
        app = _make_app(maker, efficiency=efficiency)
        self._install_chain(app)
        async with _client(app) as client:
            response = await client.get(
                "/api/v1/scoring/scores", headers=self._headers()
            )
        assert response.status_code == 200
        return response.json()

    async def test_fold_flag_off_keeps_ledger_fields_null(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        await _seed_v7_board(session_maker)
        async with session_maker() as s:
            await ensure_efficiency_state(s, _ENABLED, now=_T0)

        payload = await self._ledger(session_maker, _ENABLED)
        assert payload["count"] == 3
        for entry in payload["entries"]:
            assert entry["efficiency_bonus"] is None
            assert entry["effective_composite"] is None
