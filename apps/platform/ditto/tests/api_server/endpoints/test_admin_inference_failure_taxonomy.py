"""``/admin/inference-failure-taxonomy`` against a real ledger.

The 2026-09-22 incident is the fixture: a shared-pool ``upstream_http_429``
burst on one model where some failed rows carried the last attempted upstream
and some carried nothing at all. These tests pin the two claims an operator
acts on -- which model/route/code is burning, and how much of that is actually
*known* -- plus the boring case where nothing is wrong.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.ticket_status import TicketStatus
from ditto.api_server.dependencies import get_session
from ditto.db.models import (
    Agent,
    AgentStatus,
    InferenceGrant,
    InferenceRequest,
    ValidatorTicket,
)

pytestmark = pytest.mark.asyncio

_PATH = "/api/v1/admin/inference-failure-taxonomy"
_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_BENCH_VERSION = 7
_BURST_MODEL = "openai/gpt-oss-20b"


def _install(app: FastAPI, session_maker: async_sessionmaker[AsyncSession]) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


async def _grant(
    session: AsyncSession, now: datetime, *, validator_hotkey: str = "validator-a"
) -> InferenceGrant:
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey=f"miner-{uuid4().hex[:8]}",
        name="failure-taxonomy",
        sha256=uuid4().hex * 2,
        status=AgentStatus.EVALUATING,
        created_at=now,
    )
    ticket = ValidatorTicket(
        agent_id=agent.agent_id,
        validator_hotkey=validator_hotkey,
        slot_id="slot-0",
        status=TicketStatus.ISSUED,
        issued_at=now - timedelta(hours=2),
        deadline=now + timedelta(minutes=20),
        bench_version=_BENCH_VERSION,
        attempt_count=1,
    )
    session.add_all([agent, ticket])
    await session.flush()
    grant = InferenceGrant(
        grant_id=uuid4(),
        agent_id=agent.agent_id,
        bench_version=_BENCH_VERSION,
        validator_hotkey=ticket.validator_hotkey,
        slot_id=ticket.slot_id,
        ticket_deadline=ticket.deadline,
        status="active",
        bearer_digest=None,
        broker_public_key=None,
        generation=1,
        allowed_models=[_BURST_MODEL],
        route_provider="Groq",
        route_profile="openrouter-route-test-v1",
        request_budget=10_000,
        token_budget=1_000_000,
        embedding_model="test-embedding",
        embedding_profile="openrouter-embedding-test-v1",
        embedding_provider="perplexity",
        embedding_dimensions=768,
        embedding_request_budget=1000,
        embedding_token_budget=1_000_000,
        embedding_request_count=0,
        embedding_tokens=0,
        embedding_cost_microusd=0,
        embedding_active_requests=0,
        request_count=0,
        prompt_tokens=0,
        completion_tokens=0,
        cost_microusd=0,
        active_requests=0,
        expires_at=ticket.deadline,
    )
    session.add(grant)
    await session.flush()
    return grant


def _rows(
    grant: InferenceGrant,
    *,
    count: int,
    started_at: datetime,
    status: str,
    kind: str = "chat",
    model: str = _BURST_MODEL,
    upstream_provider: str | None = None,
    terminal_error_code: str | None = None,
    openrouter_attempts: int = 1,
    fallback_phase: int = 0,
    held_for: timedelta = timedelta(0),
) -> list[InferenceRequest]:
    return [
        InferenceRequest(
            grant_id=grant.grant_id,
            nonce=uuid4(),
            generation=grant.generation,
            status=status,
            request_kind=kind,
            model=model,
            reserved_tokens=16,
            max_chargeable_tokens=4096,
            prompt_tokens=10 if status == "completed" else 0,
            completion_tokens=5 if status == "completed" else 0,
            cost_microusd=0,
            upstream_provider=upstream_provider,
            upstream_attempts=1,
            openrouter_attempts=openrouter_attempts,
            fallback_phase=fallback_phase,
            terminal_error_code=terminal_error_code,
            timed_out=False,
            latency_ms=None if status == "started" else 900,
            started_at=started_at,
            completed_at=None if status == "started" else started_at + held_for,
        )
        for _ in range(count)
    ]


def _lane(body: dict[str, Any], window: int, kind: str) -> dict[str, Any]:
    (lane,) = [
        row
        for row in body["lanes"]
        if row["window_seconds"] == window and row["request_kind"] == kind
    ]
    return lane


def _groups(body: dict[str, Any], window: int, kind: str) -> list[dict[str, Any]]:
    return [
        row
        for row in body["groups"]
        if row["window_seconds"] == window and row["request_kind"] == kind
    ]


def _burst(body: dict[str, Any], kind: str) -> dict[str, Any]:
    (burst,) = [row for row in body["rate_limit_bursts"] if row["request_kind"] == kind]
    return burst


def _one(groups: Iterable[dict[str, Any]], **match: Any) -> dict[str, Any]:
    (found,) = [
        row for row in groups if all(row[key] == value for key, value in match.items())
    ]
    return found


async def test_unsafe_provider_text_never_reaches_the_operator_surface(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """``upstream_provider`` arrives inside an untrusted provider response."""
    _install(app, session_maker)
    smuggled = "Groq\nrate_limit_exceeded for key sk-live-0001"
    now = datetime.now(UTC)
    async with session_maker() as session, session.begin():
        grant = await _grant(session, now)
        session.add_all(
            _rows(
                grant,
                count=3,
                started_at=now - timedelta(seconds=20),
                status="failed",
                upstream_provider=smuggled,
                terminal_error_code="upstream_http_429",
            )
        )
    response = await client.get(_PATH, headers=_HEADERS)
    assert response.status_code == 200, response.text
    assert "sk-live-0001" not in response.text
    group = _one(_groups(response.json(), 60, "chat"), failed=3)
    assert group["upstream_route"] is None
    assert group["route_basis"] == "unrecognized"


async def test_seed_chat_and_decision_rows_classify_truthfully_without_500(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """``seed_chat`` (miner-billed Ditto Router and platform-billed OpenRouter)
    and ``decision`` rows in ``inference_requests`` return 200 with accurate
    gateway, route_basis, lane totals, share_of_settled_calls, and burst rows.
    """
    from ditto.api_models.inference_concurrency_settings import (
        DEFAULT_DECISION_GLOBAL_CONCURRENCY,
        DEFAULT_SEED_GLOBAL_CONCURRENCY,
    )

    _install(app, session_maker)
    now = datetime.now(UTC)
    recent = now - timedelta(seconds=20)
    seed_model = "z-ai/glm-5.3-flash"
    async with session_maker() as session, session.begin():
        grant = await _grant(session, now, validator_hotkey="validator-seed")
        session.add_all(
            [
                # Miner-billed seed_chat via Ditto Router: 2 completed, 1 402, 2 429s
                *_rows(
                    grant,
                    count=2,
                    started_at=recent,
                    status="completed",
                    kind="seed_chat",
                    model=seed_model,
                    upstream_provider="ditto-router",
                    openrouter_attempts=0,
                    held_for=timedelta(seconds=2),
                ),
                *_rows(
                    grant,
                    count=1,
                    started_at=recent,
                    status="failed",
                    kind="seed_chat",
                    model=seed_model,
                    upstream_provider="ditto-router",
                    terminal_error_code="ditto_router_payment_required",
                    openrouter_attempts=0,
                    held_for=timedelta(seconds=1),
                ),
                *_rows(
                    grant,
                    count=2,
                    started_at=recent,
                    status="failed",
                    kind="seed_chat",
                    model=seed_model,
                    upstream_provider="ditto-router",
                    terminal_error_code="upstream_http_429",
                    openrouter_attempts=0,
                    held_for=timedelta(seconds=1),
                ),
                # Platform-billed seed_chat via OpenRouter: 3 ok, 1 429, 1 timeout
                *_rows(
                    grant,
                    count=3,
                    started_at=recent,
                    status="completed",
                    kind="seed_chat",
                    model=seed_model,
                    upstream_provider="DeepInfra",
                    openrouter_attempts=1,
                    fallback_phase=0,
                    held_for=timedelta(seconds=2),
                ),
                *_rows(
                    grant,
                    count=1,
                    started_at=recent,
                    status="failed",
                    kind="seed_chat",
                    model=seed_model,
                    upstream_provider="DeepInfra",
                    terminal_error_code="upstream_http_429",
                    openrouter_attempts=2,
                    fallback_phase=0,
                    held_for=timedelta(seconds=1),
                ),
                *_rows(
                    grant,
                    count=1,
                    started_at=recent,
                    status="failed",
                    kind="seed_chat",
                    model=seed_model,
                    upstream_provider=None,
                    terminal_error_code="provider_timeout",
                    openrouter_attempts=1,
                    fallback_phase=1,
                    held_for=timedelta(seconds=1),
                ),
                # In-flight seed_chat row: counted in lane totals, excluded from groups
                *_rows(
                    grant,
                    count=1,
                    started_at=recent,
                    status="started",
                    kind="seed_chat",
                    model=seed_model,
                    openrouter_attempts=0,
                ),
                # Decision lane row: configured route_basis and openrouter gateway
                *_rows(
                    grant,
                    count=1,
                    started_at=recent,
                    status="completed",
                    kind="decision",
                    model="typesafe/jev-1.14",
                    upstream_provider="System One",
                    openrouter_attempts=0,
                    held_for=timedelta(seconds=1),
                ),
            ]
        )

    response = await client.get(_PATH, headers=_HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()

    # Lane totals include seed_chat and decision alongside core chat/embedding.
    seed_lane = _lane(body, 60, "seed_chat")
    assert seed_lane["calls"] == 11
    assert seed_lane["settled"] == 10
    assert seed_lane["completed"] == 5
    assert seed_lane["failed"] == 5
    assert seed_lane["in_flight"] == 1
    assert seed_lane["rate_limited_failures"] == 3
    assert seed_lane["failure_share"] == 0.5
    assert seed_lane["groups_total"] == 6
    assert seed_lane["groups_returned"] == 6

    seed_groups = _groups(body, 60, "seed_chat")
    router_ok = _one(seed_groups, gateway="ditto-router", completed=2)
    assert router_ok["upstream_route"] is None
    assert router_ok["route_basis"] == "router_internal"
    assert router_ok["openrouter_attempts_max"] == 0
    assert router_ok["share_of_settled_calls"] == 0.2

    router_402 = _one(
        seed_groups,
        gateway="ditto-router",
        terminal_error_code="ditto_router_payment_required",
    )
    assert router_402["upstream_http_status"] is None
    assert router_402["route_basis"] == "router_internal"

    router_429 = _one(
        seed_groups,
        gateway="ditto-router",
        terminal_error_code="upstream_http_429",
    )
    assert router_429["upstream_http_status"] == 429
    assert router_429["failed"] == 2

    or_ok = _one(seed_groups, gateway="openrouter", completed=3)
    assert or_ok["upstream_route"] == "DeepInfra"
    assert or_ok["route_basis"] == "confirmed_selected"
    assert or_ok["share_of_settled_calls"] == 0.3

    or_429 = _one(
        seed_groups,
        gateway="openrouter",
        terminal_error_code="upstream_http_429",
    )
    assert or_429["upstream_route"] == "DeepInfra"
    assert or_429["route_basis"] == "last_attempted"
    assert or_429["upstream_http_status"] == 429
    assert or_429["openrouter_attempts_max"] == 2

    reliable_timeout = _one(
        seed_groups, gateway="reliable", terminal_error_code="provider_timeout"
    )
    assert reliable_timeout["upstream_route"] is None
    assert reliable_timeout["route_basis"] == "unknown"

    decision_group = _one(_groups(body, 60, "decision"), completed=1)
    assert decision_group["gateway"] == "openrouter"
    assert decision_group["upstream_route"] == "System One"
    assert decision_group["route_basis"] == "configured"
    assert decision_group["share_of_settled_calls"] == 1.0

    # Rate-limit bursts report seed_chat and decision using their own limits.
    seed_burst = _burst(body, "seed_chat")
    assert seed_burst["rate_limited_failures"] == 3
    assert seed_burst["global_concurrency_limit"] == DEFAULT_SEED_GLOBAL_CONCURRENCY
    assert seed_burst["active"] is False
    assert seed_burst["tickets_total"] == 1
    assert seed_burst["tickets"][0]["validator_hotkey"] == "validator-seed"
    assert seed_burst["tickets"][0]["rate_limited_failures"] == 3

    decision_burst = _burst(body, "decision")
    assert (
        decision_burst["global_concurrency_limit"]
        == DEFAULT_DECISION_GLOBAL_CONCURRENCY
    )
    assert decision_burst["rate_limited_failures"] == 0
