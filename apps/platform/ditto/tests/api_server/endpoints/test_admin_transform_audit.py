"""Operator read of reproduce-under-transform audit telemetry (issue #453)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_server.dependencies import get_session
from ditto.db.queries.audit import (
    EVENT_AUDIT,
    EVENT_FINALIZED,
    EVENT_SCORE,
    append_audit_entry,
)

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_URL = "/api/v1/admin/transform-audit"


def _install(
    app: FastAPI,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


@pytest.mark.asyncio
async def test_requires_admin_auth(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    response = await client.get(_URL)
    assert response.status_code in (401, 403)


@pytest.mark.asyncio
async def test_empty_log_returns_posture_and_zero_counts(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    response = await client.get(_URL, headers=_HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["posture"] == {
        "audit_bps": 2500,
        "audit_alpha": 0.01,
        "min_discordant": 6,
        "platform_hold_enforced": False,
        "scorer_enforced_min_bench_version": 7,
        "scorer_max_penalty": 0.4,
    }
    assert body["total_events"] == 0
    assert body["failed_count"] == 0
    assert body["enforced_count"] == 0
    assert body["latest_created_at"] is None
    assert body["bench_version"] is None
    assert body["failed_only"] is False
    assert body["limit"] == 20
    assert body["events"] == []
    assert body["truncated"] is False


@pytest.mark.asyncio
async def test_summarizes_filters_and_excludes_outlier_audit_kinds(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    agent_pass = uuid4()
    agent_fail_legacy = uuid4()
    agent_outlier = uuid4()

    async with session_maker() as session, session.begin():
        # 1. Passing transform_audit entry with explicit bench_version in payload.
        await append_audit_entry(
            session,
            agent_id=agent_pass,
            validator_hotkey=None,
            event=EVENT_AUDIT,
            payload={
                "miner_hotkey": "hk-pass",
                "bench_version": 12,
                "audit_pairs": {
                    "both_correct": 8,
                    "base_only": 2,
                    "transform_only": 3,
                    "both_wrong": 1,
                },
                "transform_audit_pvalue": None,
                "audit_alpha": 0.01,
                "audit_bps": 2500,
                "failed": False,
                "enforced": False,
            },
            recorded_at=t0,
        )
        # 2. Outlier-escalation entries sharing EVENT_AUDIT via audit_kind:
        # must NEVER appear in transform-audit counts or events.
        await append_audit_entry(
            session,
            agent_id=agent_outlier,
            validator_hotkey=None,
            event=EVENT_AUDIT,
            payload={
                "audit_kind": "anomalous_score",
                "bench_version": 13,
                "enforced": True,
                "evidence": {"composite": 0.99},
            },
            recorded_at=t0 + timedelta(minutes=1),
        )
        await append_audit_entry(
            session,
            agent_id=agent_outlier,
            validator_hotkey=None,
            event=EVENT_AUDIT,
            payload={
                "audit_kind": "anomalous_score_axis",
                "bench_version": 13,
                "enforced": False,
                "evidence": {"composite": 0.70},
            },
            recorded_at=t0 + timedelta(minutes=2),
        )
        # 3. Historical failing transform_audit entry WITHOUT bench_version in
        # its own payload, paired with a sibling agent_finalized entry carrying
        # bench_version=13 at the same timestamp.
        t_fail = t0 + timedelta(minutes=5)
        await append_audit_entry(
            session,
            agent_id=agent_fail_legacy,
            validator_hotkey=None,
            event=EVENT_AUDIT,
            payload={
                "miner_hotkey": "hk-fail",
                "audit_pairs": {
                    "both_correct": 1,
                    "base_only": 7,
                    "transform_only": 0,
                    "both_wrong": 4,
                },
                "transform_audit_pvalue": 0.0078125,
                "audit_alpha": 0.01,
                "audit_bps": 2500,
                "failed": True,
                "enforced": False,
            },
            recorded_at=t_fail,
        )
        await append_audit_entry(
            session,
            agent_id=agent_fail_legacy,
            validator_hotkey=None,
            event=EVENT_FINALIZED,
            payload={
                "miner_hotkey": "hk-fail",
                "bench_version": 13,
                "median_composite": 0.75,
            },
            recorded_at=t_fail,
        )
        # 4. Unrelated score event.
        await append_audit_entry(
            session,
            agent_id=agent_pass,
            validator_hotkey="val-1",
            event=EVENT_SCORE,
            payload={"composite": 0.5},
            recorded_at=t0 + timedelta(minutes=6),
        )

    # Full unfiltered view: only the 2 real transform_audit events, newest first.
    res = await client.get(_URL, headers=_HEADERS)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["total_events"] == 2
    assert body["failed_count"] == 1
    assert body["enforced_count"] == 0
    assert body["truncated"] is False
    assert [e["agent_id"] for e in body["events"]] == [
        str(agent_fail_legacy),
        str(agent_pass),
    ]
    fail_event, pass_event = body["events"]
    assert fail_event["bench_version"] == 13
    assert fail_event["base_only"] == 7
    assert fail_event["transform_only"] == 0
    assert fail_event["discordant"] == 7
    assert fail_event["pvalue"] == pytest.approx(0.0078125)
    assert fail_event["failed"] is True
    assert fail_event["enforced"] is False

    assert pass_event["bench_version"] == 12
    assert pass_event["base_only"] == 2
    assert pass_event["transform_only"] == 3
    assert pass_event["discordant"] == 5
    assert pass_event["pvalue"] is None
    assert pass_event["failed"] is False
    assert pass_event["enforced"] is False

    # failed_only=true keeps total_events=2 for the scope, filters events to failed.
    res_failed = await client.get(
        _URL, headers=_HEADERS, params={"failed_only": "true"}
    )
    assert res_failed.status_code == 200
    body_failed = res_failed.json()
    assert body_failed["failed_only"] is True
    assert body_failed["total_events"] == 2
    assert body_failed["failed_count"] == 1
    assert [e["agent_id"] for e in body_failed["events"]] == [str(agent_fail_legacy)]

    # bench_version=13 matches historical entry via finalized sibling fallback.
    res_v13 = await client.get(_URL, headers=_HEADERS, params={"bench_version": 13})
    assert res_v13.status_code == 200
    body_v13 = res_v13.json()
    assert body_v13["bench_version"] == 13
    assert body_v13["total_events"] == 1
    assert body_v13["failed_count"] == 1
    assert [e["agent_id"] for e in body_v13["events"]] == [str(agent_fail_legacy)]

    # limit=1 sets truncated=True.
    res_paged = await client.get(_URL, headers=_HEADERS, params={"limit": 1})
    assert res_paged.status_code == 200
    body_paged = res_paged.json()
    assert len(body_paged["events"]) == 1
    assert body_paged["truncated"] is True


@pytest.mark.asyncio
async def test_tolerates_malformed_historical_payload(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    agent_id = uuid4()
    async with session_maker() as session, session.begin():
        await append_audit_entry(
            session,
            agent_id=agent_id,
            validator_hotkey=None,
            event=EVENT_AUDIT,
            payload={
                "bench_version": "not-a-number",
                "audit_pairs": {"base_only": "bad", "transform_only": -3},
                "transform_audit_pvalue": "nope",
                "failed": None,
                "enforced": None,
            },
            recorded_at=datetime(2026, 12, 2, tzinfo=UTC),
        )

    res = await client.get(_URL, headers=_HEADERS)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["total_events"] == 1
    [event] = body["events"]
    assert event["agent_id"] == str(agent_id)
    assert event["bench_version"] is None
    assert event["base_only"] == 0
    assert event["transform_only"] == 0
    assert event["discordant"] == 0
    assert event["pvalue"] is None
    assert event["failed"] is False
    assert event["enforced"] is False
