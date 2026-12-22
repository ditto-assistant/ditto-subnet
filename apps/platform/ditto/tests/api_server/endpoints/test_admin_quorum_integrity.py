"""Tests for read-only ``GET /api/v1/admin/quorum-integrity`` diagnostics."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_quorum_integrity import (
    QuorumScoreRow,
    analyze_quorum_integrity,
)
from ditto.db.models import Agent, Score
from ditto.db.queries.scores import SCORING_QUORUM

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_URL = "/api/v1/admin/quorum-integrity"
_VALID_SHA = "ab" * 32


def _install(
    app: FastAPI,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


def _row(
    agent_id: UUID,
    validator: str,
    composite: float,
    *,
    name: str = "agent",
    transcript_sha256: str | None = _VALID_SHA,
) -> QuorumScoreRow:
    return QuorumScoreRow(
        agent_id=agent_id,
        agent_name=name,
        miner_hotkey=f"miner-{agent_id.hex[:6]}",
        agent_status=AgentStatus.SCORED.value,
        validator_hotkey=validator,
        run_id=f"run-{agent_id.hex[:6]}-{validator}",
        composite=composite,
        transcript_sha256=transcript_sha256,
    )


def test_analyze_quorum_integrity_detects_broad_spread_and_collusion_pairs() -> None:
    # Three agents where (v1, v2) form a tight pair far above v3 (inflation)
    # and one agent where (v1, v2) form a tight pair far below v3 (suppression).
    a1, a2, a3, a4 = uuid4(), uuid4(), uuid4(), uuid4()
    # One broad 3-way split [0.20, 0.55, 0.90] that single-outlier detection skips.
    a_broad = uuid4()
    # One below-quorum agent (2 scores) that must be ignored.
    a_incomplete = uuid4()

    rows = [
        # a1: v1=0.90, v2=0.91, v3=0.60 -> tight pair (v1,v2) higher than v3
        _row(a1, "v1", 0.90, name="inflated-1"),
        _row(a1, "v2", 0.91, name="inflated-1"),
        _row(a1, "v3", 0.60, name="inflated-1", transcript_sha256=None),
        # a2: v1=0.88, v2=0.89, v3=0.55 -> tight pair (v1,v2) higher than v3
        _row(a2, "v1", 0.88, name="inflated-2"),
        _row(a2, "v2", 0.89, name="inflated-2"),
        _row(a2, "v3", 0.55, name="inflated-2", transcript_sha256="not-hex"),
        # a3: v1=0.85, v2=0.86, v3=0.50 -> tight pair (v1,v2) higher than v3
        _row(a3, "v1", 0.85, name="inflated-3"),
        _row(a3, "v2", 0.86, name="inflated-3"),
        _row(a3, "v3", 0.50, name="inflated-3"),
        # a4: v1=0.30, v2=0.31, v3=0.80 -> tight pair (v1,v2) lower than v3
        _row(a4, "v1", 0.30, name="suppressed-1"),
        _row(a4, "v2", 0.31, name="suppressed-1"),
        _row(a4, "v3", 0.80, name="suppressed-1"),
        # a_broad: 3-way split [0.20, 0.55, 0.90] -> broad_spread
        _row(a_broad, "v1", 0.20, name="three-way"),
        _row(a_broad, "v4", 0.55, name="three-way"),
        _row(a_broad, "v5", 0.90, name="three-way"),
        # a_incomplete: only 2 scores -> ignored
        _row(a_incomplete, "v1", 0.10, name="incomplete"),
        _row(a_incomplete, "v2", 0.99, name="incomplete"),
    ]

    result = analyze_quorum_integrity(
        rows,
        bench_version=13,
        min_spread=0.15,
        tight_pair_gap=0.03,
        min_shared_quorums=3,
        limit=50,
    )

    assert result.bench_version == 13
    assert result.quorum_size == SCORING_QUORUM
    assert result.quorums_analyzed == 5
    assert result.wide_spread_quorum_count == 5
    assert result.single_outlier_count == 4
    assert result.broad_spread_count == 1

    # Largest spread first: a_broad (0.70) comes first with kind="broad_spread".
    first_wide = result.wide_spread_quorums[0]
    assert first_wide.agent_id == a_broad
    assert first_wide.kind == "broad_spread"
    assert first_wide.spread == pytest.approx(0.70)
    assert first_wide.outlier_validator_hotkey is None
    assert first_wide.outlier_direction is None

    # Suspicious pair (v1, v2) has 4 shared quorums, all 4 tight-pair distant-third:
    # 3 higher (inflation) and 1 lower (suppression).
    assert len(result.suspicious_pairs) >= 1
    top_pair = result.suspicious_pairs[0]
    assert (top_pair.validator_a, top_pair.validator_b) == ("v1", "v2")
    assert top_pair.shared_quorums == 4
    assert top_pair.tight_pair_distant_third_count == 4
    assert top_pair.pair_higher_count == 3
    assert top_pair.pair_lower_count == 1
    assert top_pair.mean_pair_gap == pytest.approx(0.01)

    # Validator summaries track outlier counts and transcript declarations.
    by_val = {s.validator_hotkey: s for s in result.validator_summaries}
    assert by_val["v3"].quorum_count == 4
    assert by_val["v3"].outlier_low_count == 3
    assert by_val["v3"].outlier_high_count == 1
    assert by_val["v3"].transcript_declared_count == 2

    # Transcript coverage over the 15 finalized scores (2 missing/malformed).
    assert result.transcript_coverage.total_scores == 15
    assert result.transcript_coverage.declared_count == 13
    assert result.transcript_coverage.missing_count == 2
    assert result.transcript_coverage.coverage_ratio == pytest.approx(13 / 15)


async def _seed_quorum(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    name: str,
    status: AgentStatus,
    bench_version: int,
    entries: list[tuple[str, float, dict | None]],
) -> UUID:
    agent_id = uuid4()
    async with session_maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=f"miner-{agent_id.hex[:8]}",
                name=name,
                sha256="ab" * 32,
                status=status,
                screening_policy_version=9,
            )
        )
        await session.flush()
        session.add_all(
            Score(
                agent_id=agent_id,
                validator_hotkey=hotkey,
                bench_version=bench_version,
                run_id=f"run-{agent_id.hex[:6]}-{idx}",
                signature=None,
                seed=42,
                composite=composite,
                tool_mean=composite,
                memory_mean=composite,
                median_ms=100,
                n=50,
                details=details,
                generated_at=datetime.now(UTC),
            )
            for idx, (hotkey, composite, details) in enumerate(entries)
        )
    return agent_id


@pytest.mark.asyncio
async def test_admin_quorum_integrity_endpoint_requires_auth_and_queries_db(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)

    unauth = await client.get(_URL)
    assert unauth.status_code == 401

    # Seed 3 finalized quorums on bench_version=12 plus one EVALUATING agent
    # (must be ignored) and one different bench_version=13 agent.
    for i in range(3):
        await _seed_quorum(
            session_maker,
            name=f"pair-agent-{i}",
            status=AgentStatus.SCORED if i < 2 else AgentStatus.LIVE,
            bench_version=12,
            entries=[
                ("val-a", 0.90, {"transcript_sha256": _VALID_SHA, "blob": "x" * 64}),
                ("val-b", 0.91, {"transcript_sha256": _VALID_SHA}),
                ("val-c", 0.50, None),
            ],
        )
    broad_id = await _seed_quorum(
        session_maker,
        name="broad-agent",
        status=AgentStatus.SCORED,
        bench_version=12,
        entries=[
            ("val-a", 0.20, {"transcript_sha256": _VALID_SHA}),
            ("val-d", 0.55, {"transcript_sha256": _VALID_SHA}),
            ("val-e", 0.90, {"transcript_sha256": _VALID_SHA}),
        ],
    )
    await _seed_quorum(
        session_maker,
        name="still-evaluating",
        status=AgentStatus.EVALUATING,
        bench_version=12,
        entries=[
            ("val-a", 0.10, None),
            ("val-b", 0.95, None),
            ("val-c", 0.95, None),
        ],
    )
    await _seed_quorum(
        session_maker,
        name="other-era",
        status=AgentStatus.SCORED,
        bench_version=13,
        entries=[
            ("val-a", 0.70, {"transcript_sha256": _VALID_SHA}),
            ("val-b", 0.71, {"transcript_sha256": _VALID_SHA}),
            ("val-c", 0.72, {"transcript_sha256": _VALID_SHA}),
        ],
    )

    resp = await client.get(
        f"{_URL}?bench_version=12&min_spread=0.15&tight_pair_gap=0.03&min_shared_quorums=3",
        headers=_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["bench_version"] == 12
    assert body["quorum_size"] == SCORING_QUORUM
    assert body["quorums_analyzed"] == 4
    assert body["wide_spread_quorum_count"] == 4
    assert body["single_outlier_count"] == 3
    assert body["broad_spread_count"] == 1
    assert body["wide_spread_quorums"][0]["agent_id"] == str(broad_id)
    assert body["wide_spread_quorums"][0]["kind"] == "broad_spread"
    assert len(body["suspicious_pairs"]) >= 1
    assert body["suspicious_pairs"][0]["validator_a"] == "val-a"
    assert body["suspicious_pairs"][0]["validator_b"] == "val-b"
    assert body["suspicious_pairs"][0]["tight_pair_distant_third_count"] == 3
    assert body["suspicious_pairs"][0]["pair_higher_count"] == 3
    assert body["suspicious_pairs"][0]["pair_lower_count"] == 0
    assert body["transcript_coverage"] == {
        "total_scores": 12,
        "declared_count": 9,
        "missing_count": 3,
        "coverage_ratio": pytest.approx(9 / 12),
    }

    # Explicit bench_version=13 sees only the clean v13 quorum.
    resp_v13 = await client.get(f"{_URL}?bench_version=13", headers=_HEADERS)
    assert resp_v13.status_code == 200, resp_v13.text
    v13 = resp_v13.json()
    assert v13["quorums_analyzed"] == 1
    assert v13["wide_spread_quorum_count"] == 0
    assert v13["transcript_coverage"]["coverage_ratio"] == pytest.approx(1.0)
