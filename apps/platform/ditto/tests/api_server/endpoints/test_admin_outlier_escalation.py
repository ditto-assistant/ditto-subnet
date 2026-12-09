"""Operator read of the anomalous-score outlier escalation (issue #476).

Covers the env loader's per-field source reporting, that the settings scoring
consumes are unchanged by it, the admin endpoint's posture and bounded
audit-chain activity, and the read-only dry-run replay over the scored ledger.
"""

from __future__ import annotations

import math
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints import validator as v
from ditto.api_server.outlier_escalation import (
    OutlierEscalationSettings,
    load_outlier_escalation_settings,
)
from ditto.db.models import Agent, Score

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_URL = "/api/v1/admin/outlier-escalation"
_SPREAD_COHORT = [0.58, 0.59, 0.60, 0.61, 0.62, 0.60, 0.60, 0.61]
_FIELDS = (
    "mode",
    "min_bench_version",
    "min_cohort_size",
    "modified_z_threshold",
    "min_composite_floor",
    "per_axis_enforce",
)


# ---------------------------------------------------------------------------
# Loader: sources, and scoring settings unchanged
# ---------------------------------------------------------------------------


def test_loader_reports_rejected_env_and_falls_back() -> None:
    loaded = load_outlier_escalation_settings(
        {
            "DITTO_OUTLIER_ESCALATION_MODE": "enforcing",
            "DITTO_OUTLIER_ESCALATION_MIN_BENCH_VERSION": "12.0",
            "DITTO_OUTLIER_ESCALATION_MIN_COHORT_SIZE": "",
            "DITTO_OUTLIER_ESCALATION_MODIFIED_Z_THRESHOLD": "six",
            "DITTO_OUTLIER_ESCALATION_MIN_COMPOSITE_FLOOR": "0,9",
            "DITTO_OUTLIER_ESCALATION_PER_AXIS_ENFORCE": "enforce",
        }
    )
    assert loaded.settings == OutlierEscalationSettings()
    assert all(
        getattr(loaded.sources, name) == "default_invalid_env" for name in _FIELDS
    )


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------


def _install(
    app: FastAPI,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


def _load_env(monkeypatch: pytest.MonkeyPatch, environ: dict[str, str]) -> None:
    loaded = load_outlier_escalation_settings(environ)
    monkeypatch.setattr(v, "OUTLIER_ESCALATION_SETTINGS_LOAD", loaded)
    monkeypatch.setattr(v, "OUTLIER_ESCALATION_SETTINGS", loaded.settings)


def _agent() -> Agent:
    return Agent(
        agent_id=uuid4(),
        miner_hotkey=f"miner-{uuid4().hex[:8]}",
        name="outlier-agent",
        sha256="ab" * 32,
        status=AgentStatus.SCORED,
        screening_policy_version=9,
    )


@pytest.mark.asyncio
async def test_reports_every_field_from_env(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(app, session_maker)
    _load_env(
        monkeypatch,
        {
            "DITTO_OUTLIER_ESCALATION_MODE": "observe",
            "DITTO_OUTLIER_ESCALATION_MIN_BENCH_VERSION": "13",
            "DITTO_OUTLIER_ESCALATION_MIN_COHORT_SIZE": "10",
            "DITTO_OUTLIER_ESCALATION_MODIFIED_Z_THRESHOLD": "5.5",
            "DITTO_OUTLIER_ESCALATION_MIN_COMPOSITE_FLOOR": "0.8",
            "DITTO_OUTLIER_ESCALATION_PER_AXIS_ENFORCE": "on",
        },
    )

    body = (await client.get(_URL, headers=_HEADERS)).json()

    assert body["settings"] == {
        "mode": "observe",
        "min_bench_version": 13,
        "min_cohort_size": 10,
        "modified_z_threshold": 5.5,
        "min_composite_floor": 0.8,
        "per_axis_enforce": True,
    }
    assert body["sources"] == dict.fromkeys(_FIELDS, "env")
    assert body["invalid_env_fields"] == []


@pytest.mark.asyncio
async def test_non_finite_env_threshold_is_an_explicit_null(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The legacy parser accepts "inf"/"nan"; the read must not hide or crash
    on them. The value is reported null with source env, so it stands out."""
    _install(app, session_maker)
    _load_env(
        monkeypatch,
        {
            "DITTO_OUTLIER_ESCALATION_MODIFIED_Z_THRESHOLD": "inf",
            "DITTO_OUTLIER_ESCALATION_MIN_COMPOSITE_FLOOR": "nan",
        },
    )

    response = await client.get(_URL, headers=_HEADERS)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["settings"]["modified_z_threshold"] is None
    assert body["settings"]["min_composite_floor"] is None
    assert body["sources"]["modified_z_threshold"] == "env"
    assert body["sources"]["min_composite_floor"] == "env"
    assert math.isinf(v.OUTLIER_ESCALATION_SETTINGS.modified_z_threshold)


# ---------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------

_DRY_RUN_URL = f"{_URL}/dry-run"


async def _seed_scored(
    session_maker: async_sessionmaker[AsyncSession],
    *composites: float,
    status: AgentStatus = AgentStatus.SCORED,
    bench_version: int = 12,
    memory_mean: float | None = None,
) -> Agent:
    """One agent with one score row per composite (its quorum).

    Both axes equal the composite unless ``memory_mean`` pins that axis."""
    agent = _agent()
    agent.status = status
    async with session_maker() as session, session.begin():
        session.add(agent)
        await session.flush()
        session.add_all(
            Score(
                agent_id=agent.agent_id,
                validator_hotkey=f"validator-{index}",
                bench_version=bench_version,
                run_id=f"run-{agent.agent_id.hex[:8]}-{index}",
                signature=None,
                seed=7,
                composite=composite,
                tool_mean=composite,
                memory_mean=composite if memory_mean is None else memory_mean,
                median_ms=100,
                n=114,
                details={},
                generated_at=datetime.now(UTC),
            )
            for index, composite in enumerate(composites)
        )
    return agent


async def _seed_spread_ledger(
    session_maker: async_sessionmaker[AsyncSession],
) -> tuple[Agent, Agent]:
    """The spread cohort plus a 0.99 spike and a 0.70 row below the floor."""
    for composite in _SPREAD_COHORT:
        await _seed_scored(session_maker, composite, composite, composite)
    spike = await _seed_scored(session_maker, 0.98, 0.99, 0.995)
    high = await _seed_scored(session_maker, 0.70, 0.70, 0.70)
    return spike, high


@pytest.mark.asyncio
async def test_dry_run_counts_would_trigger_rows_even_when_off(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(app, session_maker)
    _load_env(monkeypatch, {})
    spike, _high = await _seed_spread_ledger(session_maker)
    # Outside the scoring-time ledger: a held agent, and another bench version.
    await _seed_scored(session_maker, 0.99, status=AgentStatus.ATH_PENDING_REVIEW)
    await _seed_scored(session_maker, 0.99, bench_version=11)

    response = await client.get(
        _DRY_RUN_URL, headers=_HEADERS, params={"bench_version": 12}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["bench_version"] == 12
    assert body["bench_version_in_scope"] is True
    assert body["settings"]["mode"] == "off"
    assert body["overridden_fields"] == []
    assert body["ledger_size"] == len(_SPREAD_COHORT) + 2
    assert body["cohort_size"] == len(_SPREAD_COHORT) + 1
    assert body["cohort_too_small"] is False
    assert body["ledger_median"] == pytest.approx(0.605, abs=1e-9)
    assert body["ledger_mad"] == pytest.approx(0.01, abs=1e-9)
    # The 0.70 row is out-of-band by distance but below the 0.90 floor.
    assert body["would_trigger_count"] == 1
    assert body["truncated"] is False
    [entry] = body["would_trigger"]
    assert entry["agent_id"] == str(spike.agent_id)
    assert entry["miner_hotkey"] == spike.miner_hotkey
    evidence = entry["evidence"]
    assert evidence["composite"] == pytest.approx(0.99)
    assert evidence["cohort_size"] == len(_SPREAD_COHORT) + 1
    assert evidence["modified_z"] > 6.0
    assert evidence["upward"] is True
    assert evidence["above_floor"] is True


# ---------------------------------------------------------------------------
# Per-axis evidence (outlier-escalation-v2)
# ---------------------------------------------------------------------------
