"""Contract tests for the operator control over the terminal-review gate.

The write path is guarded exactly like the burn control, and for the same
reason: it decides who is paid. The reads are what an operator rehearses the
switch from, and what a miner appeal is answered with.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.emission_eligibility import window_start
from ditto.api_server.dependencies import get_session
from ditto.db.models import (
    Agent,
    AthReview,
    AthReviewAction,
    EmissionEligibilityShadowRecord,
    Score,
)
from ditto.db.queries.emission_eligibility import (
    count_shadow_records_in_window,
    list_shadow_records,
    record_shadow_exclusions,
)
from ditto.tests.api_server.endpoints.test_emission_eligibility_ledger import (
    _fleet,
    _unverified_weight_setter,
)

pytestmark = pytest.mark.asyncio

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_URL = "/api/v1/admin/emission-eligibility"
_CONFIRMATION = "APPLY EMISSION ELIGIBILITY"
_MINER = "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"
_VALIDATOR = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
_NOW = datetime(2026, 9, 23, 14, 37, 11, tzinfo=UTC)
_SHA = "cd" * 32


def _install(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)
    app.state.session_maker = maker

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    app.state.emission_eligibility.invalidate()


def _payload(
    *, expected_revision: int = 0, enforcement: str = "shadow", **overrides: object
) -> dict[str, object]:
    settings: dict[str, object] = {"enforcement": enforcement}
    settings.update(overrides)
    return {
        "expected_revision": expected_revision,
        "scope": "*",
        "settings": settings,
        "reason": "owner-approved rehearsal of the terminal-review gate",
        "actor": "operator@example.com",
        "confirmation": _CONFIRMATION,
    }


async def _seed_scored_agent(
    session: AsyncSession, *, sha256: str = _SHA, composite: float = 0.9
) -> UUID:
    agent_id = uuid4()
    async with session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=_MINER,
                name="alpha",
                sha256=sha256,
                status=AgentStatus.SCORED,
                created_at=_NOW - timedelta(days=3),
            )
        )
        await session.flush()
        session.add(
            Score(
                agent_id=agent_id,
                bench_version=7,
                validator_hotkey=_VALIDATOR,
                run_id="run_1",
                seed=42,
                composite=composite,
                tool_mean=0.9,
                memory_mean=0.9,
                median_ms=500,
                n=114,
                generated_at=_NOW - timedelta(days=2),
            )
        )
    return agent_id


async def _open_hold(session: AsyncSession, agent_id: UUID) -> UUID:
    """A stranded hold: pending review, ``agents.status`` still ``scored``.

    Exactly the production state ``docs/ath-review-queue.md`` documents and the
    one this gate exists for.
    """
    review_id = uuid4()
    async with session.begin():
        session.add(
            AthReview(
                review_id=review_id,
                agent_id=agent_id,
                status="pending",
                opened_at=_NOW - timedelta(hours=6),
                original_reason="held for source review",
                original_policy_version=1,
                original_evidence={},
                algorithm_provenance={"review_kind": "deferred_source_review"},
            )
        )
        session.add(
            AthReviewAction(
                action_id=uuid4(),
                review_id=review_id,
                action="reopen",
                reason="opened by the deferred source review",
                actor="platform:deferred-source-review",
                evidence={"sha256": _SHA},
            )
        )
    return review_id


class TestPosture:
    async def test_unconfigured_platform_serves_the_off_default(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        response = await client.get(_URL, headers=_HEADERS)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["current"] is None
        assert body["history"] == []
        assert body["default"]["enforcement"] == "off"
        effective = body["effective"]
        # Merging this must not be able to move emissions. That is the whole
        # claim, and it is this assertion.
        assert effective["settings"]["enforcement"] == "off"
        assert effective["effective_enforcement"] == "off"
        assert effective["source"] == "default"
        assert effective["revision"] == 0
        assert effective["shadow_excluded_count"] == 0
        # The operator is told when a clear recorded now would take effect, so
        # "when does this miner start earning" is not a hand calculation.
        assert effective["next_window_start"] > effective["current_window_start"]
        assert body["confirmation_phrase"] == _CONFIRMATION

    async def test_write_requires_the_typed_confirmation(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        payload = _payload() | {"confirmation": "yes"}
        response = await client.post(_URL, headers=_HEADERS, json=payload)
        assert response.status_code == 409
        assert _CONFIRMATION in response.text


class TestShadowRehearsal:
    async def test_a_windows_finding_is_recorded_once_not_once_per_poll(
        self, session: AsyncSession
    ) -> None:
        agent_id = await _seed_scored_agent(session)
        window = window_start(_NOW, window_seconds=3_600)
        row = {
            "record_id": uuid4(),
            "agent_id": agent_id,
            "artifact_sha256": _SHA,
            "bench_version": 7,
            "state": "unresolved_review",
            "reason": "Source review for this exact artifact is still open.",
            "policy_revision": 1,
            "policy_checksum": "0" * 64,
            "enforcement": "shadow",
            "window_start": window,
        }
        async with session.begin():
            assert await record_shadow_exclusions(session, rows=[row]) == 1
        # Validators poll every 30 seconds. Without the per-window key this
        # table would grow by the withheld set twice a minute.
        async with session.begin():
            assert (
                await record_shadow_exclusions(
                    session, rows=[row | {"record_id": uuid4()}]
                )
                == 0
            )
        assert (
            await session.scalar(
                select(func.count()).select_from(EmissionEligibilityShadowRecord)
            )
            == 1
        )
        assert (
            await count_shadow_records_in_window(
                session,
                window_start=window,
                policy_revision=1,
                policy_checksum="0" * 64,
            )
            == 1
        )
        assert (
            await count_shadow_records_in_window(
                session,
                window_start=window,
                policy_revision=2,
                policy_checksum="1" * 64,
            )
            == 0
        )
        records = await list_shadow_records(session, agent_id=agent_id)
        assert [record.state for record in records] == ["unresolved_review"]


class TestPerAgentRead:
    async def test_policy_read_counts_unverified_weight_setter_in_protocol_gate(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session: AsyncSession,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        seen_at = datetime.now(UTC)
        await _fleet(session, seen_at=seen_at)
        await _unverified_weight_setter(session, seen_at=seen_at)
        applied = await client.post(
            _URL, headers=_HEADERS, json=_payload(enforcement="enforce")
        )
        assert applied.status_code == 200, applied.text
        app.state.emission_eligibility.invalidate()

        policy = (await client.get(_URL, headers=_HEADERS)).json()["effective"]
        assert policy["settings"]["enforcement"] == "enforce"
        assert policy["effective_enforcement"] == "shadow"
        assert policy["fleet_protocol_ready"] is False
        assert policy["live_validator_count"] == 2

    async def test_a_never_scored_agent_does_not_read_as_earning(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session: AsyncSession,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """DrPresident v20: screening-failed, never scored, read "earning"."""
        _install(app, session_maker)
        scored_id = await _seed_scored_agent(session)
        failed_id = uuid4()
        async with session.begin():
            session.add(
                Agent(
                    agent_id=failed_id,
                    miner_hotkey=_MINER,
                    name="alpha",
                    sha256="ef" * 32,
                    status=AgentStatus.SCREENING_FAILED,
                    created_at=_NOW,
                )
            )

        async def read(agent_id: UUID) -> dict:
            response = await client.get(
                f"/api/v1/admin/agents/{agent_id}/emission-eligibility",
                headers=_HEADERS,
            )
            assert response.status_code == 200, response.text
            return response.json()

        failed = await read(failed_id)
        assert failed["eligibility"]["enforcement"] == "off"
        assert failed["eligibility"]["state"] == "not_scored"
        assert failed["eligibility"]["reward_eligible"] is False
        assert "not earning" in failed["eligibility"]["reason"]
        assert failed["in_ledger"] is False
        scored = await read(scored_id)
        assert scored["eligibility"]["state"] == "eligible"
        assert scored["eligibility"]["reward_eligible"] is True
