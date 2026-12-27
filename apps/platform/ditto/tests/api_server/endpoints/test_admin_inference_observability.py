from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.inference_observability import RuntimeProfileArtifact
from ditto.api_models.ticket_status import TicketStatus
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_inference_observability import _danilabs_binding
from ditto.db.models import (
    Agent,
    AgentStatus,
    InferenceGrant,
    InferenceRequest,
    ProviderOutageCircuit,
    ValidatorTicket,
)

pytestmark = pytest.mark.asyncio
_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {
    "Authorization": f"Bearer {_ADMIN_TOKEN}",
    "X-Admin-Actor": "operator@example.com",
}
_PROFILE_ID = UUID("11111111-1111-4111-8111-111111111111")


async def test_danilabs_binding_requires_complete_valid_process_metrics() -> None:
    samples = (
        "ditto_danilabs_binding_key_present 1\n"
        "ditto_danilabs_binding_scope 1\n"
        "ditto_danilabs_binding_router_competition 1\n"
        "ditto_danilabs_binding_deadline_seconds 1.7944128e+09\n"
    )
    binding = _danilabs_binding(samples)
    assert binding is not None
    assert binding.key_present is True
    assert binding.router_competition is True
    assert binding.scope == "canary"
    assert binding.deadline == datetime(2026, 11, 11, 16, tzinfo=UTC)
    assert _danilabs_binding("") is None  # old relay: unknown, not disabled
    assert (
        _danilabs_binding(
            samples.replace("ditto_danilabs_binding_router_competition 1\n", "")
        )
        is None
    )
    assert (
        _danilabs_binding(
            samples.replace("router_competition 1", "router_competition 2")
        )
        is None
    )
    assert _danilabs_binding(samples.replace("scope 1", "scope 3")) is None
    assert _danilabs_binding(samples + "ditto_danilabs_binding_scope 1\n") is None
    unset = _danilabs_binding(
        samples.replace("key_present 1", "key_present 0")
        .replace("scope 1", "scope 0")
        .replace("1.7944128e+09", "0")
    )
    assert unset is not None
    assert (unset.key_present, unset.scope, unset.deadline) == (
        False,
        "unset_or_invalid",
        None,
    )


def _artifact() -> RuntimeProfileArtifact:
    created = datetime.now(UTC)
    return RuntimeProfileArtifact(
        profile_id=_PROFILE_ID,
        target="platform-relay-1",
        profile_type="cpu",
        seconds=15,
        source_revision="a" * 40,
        checked_out_revision="a" * 40,
        revision_drift=False,
        actor="operator@example.com",
        reason="investigate slow benchmark runs",
        created_at=created,
        expires_at=created + timedelta(minutes=15),
        byte_size=5,
        sha256="b" * 64,
        filename="relay-cpu.pb.gz",
        download_path=f"/api/v1/admin/runtime-profiles/{_PROFILE_ID}/download",
    )


def _install(app: FastAPI) -> MagicMock:
    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)
    store = MagicMock()
    store.capture = AsyncMock(return_value=_artifact())
    store.get.return_value = _artifact()
    app.state.runtime_profiles = store
    return store


def _capture_payload(
    confirmation: str = "CAPTURE RUNTIME PROFILE",
) -> dict[str, object]:
    return {
        "target": "platform-relay-1",
        "profile_type": "cpu",
        "seconds": 15,
        "reason": "investigate slow benchmark runs",
        "confirmation": confirmation,
    }


async def test_capture_requires_exact_confirmation_and_actor(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    store = _install(app)
    wrong = await client.post(
        "/api/v1/admin/runtime-profiles",
        json=_capture_payload("yes"),
        headers=_HEADERS,
    )
    assert wrong.status_code == 409
    no_actor = await client.post(
        "/api/v1/admin/runtime-profiles",
        json=_capture_payload(),
        headers={"Authorization": f"Bearer {_ADMIN_TOKEN}"},
    )
    assert no_actor.status_code == 422
    store.capture.assert_not_awaited()


async def test_capture_passes_signed_in_actor_to_private_store(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    store = _install(app)
    response = await client.post(
        "/api/v1/admin/runtime-profiles",
        json=_capture_payload(),
        headers=_HEADERS,
    )
    assert response.status_code == 200, response.text
    store.capture.assert_awaited_once_with(
        target="platform-relay-1",
        profile_type="cpu",
        seconds=15,
        actor="operator@example.com",
        reason="investigate slow benchmark runs",
    )


async def test_download_requires_actor_even_behind_admin_token(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    _install(app)
    response = await client.get(
        f"/api/v1/admin/runtime-profiles/{_PROFILE_ID}/download",
        headers={"Authorization": f"Bearer {_ADMIN_TOKEN}"},
    )
    assert response.status_code == 422


def _install_session(
    app: FastAPI, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


async def test_runtime_metrics_reads_the_ledger_and_keeps_its_shape(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """The Backroom contract, end to end against a real ledger.

    The relay probes hit loopback ports nothing listens on in a test and must
    come back ``unavailable`` rather than take the endpoint down with them.
    """
    _install(app)
    _install_session(app, session_maker)
    now = datetime.now(UTC)
    epoch = uuid4()
    async with session_maker() as session, session.begin():
        session.add(
            ProviderOutageCircuit(
                provider="openrouter",
                state="open",
                epoch=epoch,
                opened_at=now,
                retry_at=now + timedelta(minutes=2),
                last_failure_at=now,
                failure_count=3,
                last_status=429,
                last_error_code="upstream_http_429",
                probe_kind="screening",
                probe_key="review-1",
                probe_expires_at=now + timedelta(minutes=10),
                updated_at=now,
            )
        )
    response = await client.get(
        "/api/v1/admin/inference-runtime-metrics", headers=_HEADERS
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {
        "observed_at",
        "settings_revision",
        "settings_checksum",
        "lanes",
        "windows",
        "relays",
        "provider_circuit",
    }
    assert body["provider_circuit"] == {
        "provider": "openrouter",
        "state": "open",
        "epoch": str(epoch),
        "opened_at": now.isoformat().replace("+00:00", "Z"),
        "retry_at": (now + timedelta(minutes=2)).isoformat().replace("+00:00", "Z"),
        "last_failure_at": now.isoformat().replace("+00:00", "Z"),
        "closed_at": None,
        "failure_count": 3,
        "last_status": 429,
        "last_error_code": "upstream_http_429",
        "probe_kind": "screening",
        "probe_key": "review-1",
        "probe_expires_at": (now + timedelta(minutes=10))
        .isoformat()
        .replace("+00:00", "Z"),
    }
    assert [lane["request_kind"] for lane in body["lanes"]] == [
        "chat",
        "decision",
        "embedding",
        "seed_chat",
    ]
    for lane in body["lanes"]:
        assert set(lane) >= {
            "active_requests",
            "live_grants",
            "stale_started_requests",
            "per_ticket_limit",
            "per_validator_limit",
            "global_limit",
            "per_ticket_rpm_limit",
            "per_validator_rpm_limit",
            "global_rpm_limit",
            "peak_per_ticket_concurrency_60m",
            "peak_per_validator_concurrency_60m",
            "peak_global_concurrency_60m",
        }
    # An empty hour has no window rows; the shape is a list either way.
    assert body["windows"] == []
    assert [relay["target"] for relay in body["relays"]] == [
        "platform-relay-1",
        "platform-relay-2",
    ]
    assert {relay["status"] for relay in body["relays"]} == {"unavailable"}


async def test_grant_costs_require_admin_and_bound_window(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app)
    _install_session(app, session_maker)
    assert (await client.get("/api/v1/admin/inference-grant-costs")).status_code == 401
    for hours in (0, 745):
        response = await client.get(
            f"/api/v1/admin/inference-grant-costs?hours={hours}", headers=_HEADERS
        )
        assert response.status_code == 422
    response = await client.get(
        "/api/v1/admin/inference-grant-costs?hours=744", headers=_HEADERS
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["aggregation_basis"] == "grant_created_at_full_lifetime"
    assert data["provider_bill_reconciled"] is False
    assert data["groups"] == []
    assert data["total_cost_microusd"] == data["unclassified_cost_microusd"] == 0
    assert data["platform_actual_cost_microusd"] == 0
    assert data["miner_billed_seed_cost_microusd"] == 0
    assert data["ledger_cost_microusd"] == 0
    assert data["grants"] == data["unclassified_grants"] == 0


async def test_grant_costs_endpoint_exposes_all_four_lanes_and_billing_split(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app)
    _install_session(app, session_maker)
    now = datetime.now(UTC)
    async with session_maker() as session, session.begin():
        agent = Agent(
            agent_id=uuid4(),
            miner_hotkey=f"miner-{uuid4().hex[:8]}",
            name="four-lane-costs",
            sha256=uuid4().hex * 2,
            status=AgentStatus.EVALUATING,
            created_at=now,
        )
        ticket = ValidatorTicket(
            agent_id=agent.agent_id,
            validator_hotkey="validator-four-lane",
            slot_id="slot-0",
            status=TicketStatus.ISSUED,
            issued_at=now - timedelta(hours=1),
            deadline=now + timedelta(minutes=30),
            bench_version=18,
            attempt_count=1,
        )
        session.add_all([agent, ticket])
        await session.flush()
        session.add(
            InferenceGrant(
                grant_id=uuid4(),
                agent_id=agent.agent_id,
                bench_version=18,
                validator_hotkey=ticket.validator_hotkey,
                slot_id=ticket.slot_id,
                ticket_deadline=ticket.deadline,
                status="active",
                bearer_digest=None,
                broker_public_key=None,
                generation=1,
                allowed_models=["openai/gpt-oss-20b"],
                route_provider="Groq",
                route_profile="openrouter-route-test-v1",
                request_budget=1000,
                token_budget=1_000_000,
                embedding_model="test-embedding",
                embedding_profile="openrouter-embedding-test-v1",
                embedding_provider="perplexity",
                embedding_dimensions=768,
                embedding_request_budget=1000,
                embedding_token_budget=1_000_000,
                embedding_request_count=2,
                embedding_tokens=500,
                embedding_cost_microusd=4_000,
                embedding_active_requests=0,
                request_count=8,
                prompt_tokens=1_000,
                completion_tokens=200,
                cost_microusd=30_000,
                active_requests=0,
                decision_request_count=3,
                decision_tokens=500,
                decision_cost_microusd=9_000,
                seed_request_count=5,
                seed_prompt_tokens=600,
                seed_completion_tokens=150,
                seed_cost_microusd=50_000,
                seed_billing_mode="miner_ditto_balance",
                ledger_cost_microusd=99_000,
                expires_at=ticket.deadline,
                created_at=now - timedelta(minutes=5),
            )
        )

    response = await client.get(
        "/api/v1/admin/inference-grant-costs?hours=24", headers=_HEADERS
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["platform_actual_cost_microusd"] == 43_000
    assert data["total_cost_microusd"] == 43_000
    assert data["miner_billed_seed_cost_microusd"] == 50_000
    assert data["ledger_cost_microusd"] == 99_000
    assert len(data["groups"]) == 1
    grp = data["groups"][0]
    assert grp["decision_cost_microusd"] == 9_000
    assert grp["seed_cost_microusd"] == 50_000
    assert grp["platform_seed_cost_microusd"] == 0
    assert grp["miner_seed_cost_microusd"] == 50_000
    assert grp["platform_actual_cost_microusd"] == 43_000
    assert grp["ledger_cost_microusd"] == 99_000


async def test_runtime_metrics_handles_seed_chat_rows_without_500(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """``seed_chat`` rows in ``inference_requests`` appear in runtime windows
    instead of triggering a Pydantic validation 500."""
    _install(app)
    _install_session(app, session_maker)
    now = datetime.now(UTC)
    recent = now - timedelta(seconds=15)
    async with session_maker() as session, session.begin():
        agent = Agent(
            agent_id=uuid4(),
            miner_hotkey=f"miner-{uuid4().hex[:8]}",
            name="seed-runtime",
            sha256=uuid4().hex * 2,
            status=AgentStatus.EVALUATING,
            created_at=now,
        )
        ticket = ValidatorTicket(
            agent_id=agent.agent_id,
            validator_hotkey="validator-seed-runtime",
            slot_id="slot-0",
            status=TicketStatus.ISSUED,
            issued_at=now - timedelta(hours=1),
            deadline=now + timedelta(minutes=30),
            bench_version=18,
            attempt_count=1,
        )
        session.add_all([agent, ticket])
        await session.flush()
        grant = InferenceGrant(
            grant_id=uuid4(),
            agent_id=agent.agent_id,
            bench_version=18,
            validator_hotkey=ticket.validator_hotkey,
            slot_id=ticket.slot_id,
            ticket_deadline=ticket.deadline,
            status="active",
            bearer_digest=None,
            broker_public_key=None,
            generation=1,
            allowed_models=["openai/gpt-oss-20b"],
            route_provider="Groq",
            route_profile="openrouter-route-test-v1",
            request_budget=1000,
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
            decision_active_requests=2,
            seed_active_requests=3,
            expires_at=ticket.deadline,
        )
        session.add(grant)
        await session.flush()
        session.add_all(
            [
                InferenceRequest(
                    grant_id=grant.grant_id,
                    nonce=uuid4(),
                    generation=grant.generation,
                    status="completed",
                    request_kind="seed_chat",
                    model="z-ai/glm-5.3-flash",
                    reserved_tokens=64,
                    max_chargeable_tokens=4096,
                    prompt_tokens=120,
                    completion_tokens=30,
                    cost_microusd=10,
                    upstream_provider="ditto-router",
                    upstream_attempts=1,
                    openrouter_attempts=0,
                    fallback_phase=0,
                    timed_out=False,
                    latency_ms=400,
                    started_at=recent,
                    completed_at=recent + timedelta(milliseconds=400),
                ),
                InferenceRequest(
                    grant_id=grant.grant_id,
                    nonce=uuid4(),
                    generation=grant.generation,
                    status="failed",
                    request_kind="seed_chat",
                    model="z-ai/glm-5.3-flash",
                    reserved_tokens=64,
                    max_chargeable_tokens=4096,
                    prompt_tokens=0,
                    completion_tokens=0,
                    cost_microusd=0,
                    upstream_provider="ditto-router",
                    upstream_attempts=1,
                    openrouter_attempts=0,
                    fallback_phase=0,
                    terminal_error_code="upstream_http_429",
                    timed_out=False,
                    latency_ms=200,
                    started_at=recent,
                    completed_at=recent + timedelta(milliseconds=200),
                ),
                InferenceRequest(
                    grant_id=grant.grant_id,
                    nonce=uuid4(),
                    generation=grant.generation,
                    status="completed",
                    request_kind="chat",
                    model="openai/gpt-oss-20b",
                    reserved_tokens=64,
                    max_chargeable_tokens=4096,
                    prompt_tokens=50,
                    completion_tokens=10,
                    cost_microusd=5,
                    upstream_provider="DeepInfra",
                    upstream_attempts=1,
                    openrouter_attempts=1,
                    fallback_phase=0,
                    timed_out=False,
                    latency_ms=300,
                    started_at=recent,
                    completed_at=recent + timedelta(milliseconds=300),
                ),
            ]
        )

    response = await client.get(
        "/api/v1/admin/inference-runtime-metrics", headers=_HEADERS
    )
    assert response.status_code == 200, response.text
    body = response.json()
    seed_windows = [
        window for window in body["windows"] if window["request_kind"] == "seed_chat"
    ]
    assert [window["window_seconds"] for window in seed_windows] == [60, 300, 900, 3600]
    win_60 = seed_windows[0]
    assert win_60["calls"] == 2
    assert win_60["completed"] == 1
    assert win_60["failed"] == 1
    assert win_60["tokens"] == 150
    assert win_60["latency_p50_ms"] == 300
    assert win_60["latency_max_ms"] == 400
    assert win_60["peak_global_concurrency"] == 2
    assert any(window["request_kind"] == "chat" for window in body["windows"])
    lanes_by_kind = {lane["request_kind"]: lane for lane in body["lanes"]}
    assert lanes_by_kind["decision"]["active_requests"] == 2
    assert lanes_by_kind["seed_chat"]["active_requests"] == 3
