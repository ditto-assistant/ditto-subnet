"""Cathedral eval offload on Platform, end to end against real Postgres.

Leases are issued through ``POST /api/v1/cathedral-eval/lease``; bundles are
then built *from that lease* with the shared package's synthetic hotel
(``ditto_cathedral_attestation.testing``), so the policy digest, nonce and
lease fields are exactly what Platform recorded.
"""

from __future__ import annotations

import base64
import json
import secrets
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import bittensor
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.cathedral_eval import (
    PER_CASE_MAX_BYTES,
    RESULT_MAX_BYTES,
    lease_requeue_confirmation,
    settings_confirmation,
)
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_server import cathedral_eval as lane
from ditto.api_server.dependencies import (
    get_chain_client,
    get_session,
    get_storage_client,
)
from ditto.chain.models import NeuronInfo
from ditto.db.models import (
    Agent,
    CathedralEvalAttestation,
    CathedralEvalLease,
    CathedralEvalLeaseRequeue,
    CathedralEvalSettingsAudit,
    InferenceGrant,
    InferenceProviderRoute,
    InferenceRoutingPolicy,
    Score,
    ValidatorHeartbeat,
    ValidatorTicket,
)
from ditto_cathedral_attestation import (
    LeasePublic,
    RunnerPolicy,
    bundle_sha256,
    canonical_json,
    encode_per_case,
    encode_statement,
)
from ditto_cathedral_attestation import testing as fake
from ditto_cathedral_attestation.statement import BUNDLE_SCHEMA

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_WORKER_TOKEN = "test-cathedral-worker-token-32-chars-x"
_ADMIN = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_WORKER = {"Authorization": f"Bearer {_WORKER_TOKEN}"}
_KEY = bittensor.Keypair.create_from_uri("//Alice")
_VALIDATOR = {"X-Validator-Hotkey": _KEY.ss58_address}
T0 = datetime.fromtimestamp(fake.T0, UTC)
BENCH = 13  # below the dueling floor: no season needed
_SLOTS = iter(range(10_000))


class Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


class FakeStorage:
    async def presigned_get_url(self, *, key: str, expires_in: int = 300) -> str:
        return f"https://storage.test/{key}?ttl={expires_in}"


@dataclass
class Env:
    app: FastAPI
    client: httpx.AsyncClient
    clock: Clock
    maker: async_sessionmaker[AsyncSession]
    hotel: fake.FakeCathedral
    policy: RunnerPolicy

    async def settings(self, **overrides: Any) -> httpx.Response:
        current = (
            await self.client.get(
                "/api/v1/admin/cathedral-eval/settings", headers=_ADMIN
            )
        ).json()
        mode = overrides.pop("mode", "shadow")
        body = {
            "expected_version": overrides.pop("expected_version", current["version"]),
            "settings": {
                "mode": mode,
                "runner_policy": self.policy.to_json(),
                "max_concurrent_rooms": 4,
                "shadow_sample_per_hour": 10,
                **overrides,
            },
            "reason": "Cathedral shadow end-to-end test",
            "actor": "ops@test",
            "confirmation": settings_confirmation(mode),
        }
        return await self.client.put(
            "/api/v1/admin/cathedral-eval/settings", headers=_ADMIN, json=body
        )

    async def lease(self) -> httpx.Response:
        return await self.client.post(
            "/api/v1/cathedral-eval/lease", headers=_WORKER, json={"worker_id": "w1"}
        )

    async def submit(self, lease_id: str, bundle: dict[str, Any]) -> httpx.Response:
        return await self.client.post(
            f"/api/v1/cathedral-eval/leases/{lease_id}/result",
            headers=_WORKER,
            json={"bundle": bundle},
        )

    async def agent_with_ticket(
        self, *, bench_version: int = BENCH, season_id: UUID | None = None
    ) -> UUID:
        async with self.maker() as session, session.begin():
            agent = Agent(
                agent_id=uuid4(),
                miner_hotkey="5Fminer",
                name=f"agent-{uuid4().hex[:6]}",
                sha256="a" * 64,
                status=AgentStatus.EVALUATING,
                created_at=self.clock.now - timedelta(days=1),
                screened_image_sha256="aa" * 32,
                screened_image_size_bytes=1024,
                screened_image_id="sha256:" + "aa" * 32,
                screened_image_ref="registry.test/agent@sha256:" + "aa" * 32,
                screened_image_upload_id=uuid4(),
                screened_image_verified_at=self.clock.now - timedelta(days=1),
            )
            session.add(agent)
            await session.flush()
            session.add(
                ValidatorTicket(
                    agent_id=agent.agent_id,
                    validator_hotkey=_KEY.ss58_address,
                    slot_id=f"slot-{next(_SLOTS) % 8}",
                    bench_version=bench_version,
                    status=TicketStatus.ISSUED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    purpose_revision=1,
                    issued_at=self.clock.now - timedelta(hours=1),
                    deadline=self.clock.now + timedelta(hours=2),
                    seed=42,
                    dataset_sha256="bb" * 32,
                    dueling_season_id=season_id,
                    slice_sha256="cc" * 32 if season_id else None,
                )
            )
            return agent.agent_id

    async def scores(self, agent_id: UUID, composites: list[float]) -> None:
        async with self.maker() as session, session.begin():
            for idx, composite in enumerate(composites):
                session.add(
                    Score(
                        agent_id=agent_id,
                        bench_version=BENCH,
                        validator_hotkey=f"5Fval{idx}",
                        run_id=f"run-{idx}",
                        signature=None,
                        seed=idx,
                        composite=composite,
                        tool_mean=composite,
                        memory_mean=0.0,
                        median_ms=100,
                        n=400,
                        details={"composite_stderr": 0.01},
                        generated_at=self.clock.now,
                    )
                )


def ledger_headers() -> dict[str, str]:
    """The scoring-ledger read proof (#3820 signs every Cathedral call with it)."""
    nonce = uuid4()
    requested_at = datetime.now(UTC)
    stamp = requested_at.isoformat(timespec="microseconds")
    message = f"validator-ledger:v1:{_KEY.ss58_address}:{nonce}:{stamp}".encode()
    return {
        "X-Validator-Hotkey": _KEY.ss58_address,
        "X-Validator-Ledger-Nonce": str(nonce),
        "X-Validator-Ledger-Requested-At": stamp,
        "X-Validator-Ledger-Signature": _KEY.sign(message).hex(),
    }


def room_input(issued: dict[str, Any]) -> dict[str, Any]:
    return json.loads(base64.b64decode(issued["room_input_b64"]))


async def install_inference(
    app: FastAPI,
    maker: async_sessionmaker[AsyncSession],
    *,
    bench_version: int = BENCH,
) -> None:
    """A mintable ticket-scoped grant for ``bench_version`` (policy + route)."""
    from ditto.api_server.inference_routing import benchmark_model

    now = datetime.now(UTC)
    model = benchmark_model(bench_version)
    async with maker() as session, session.begin():
        if await session.get(InferenceRoutingPolicy, model) is None:
            session.add(
                InferenceRoutingPolicy(
                    model=model,
                    enabled=True,
                    speed_weight=0.65,
                    cost_weight=0.25,
                    exploration_weight=0.10,
                    exploration_ticket_budget=3,
                    min_tool_accuracy=0.55,
                    min_composite=0.15,
                    min_calibration_samples=20,
                    max_error_rate=0.25,
                    max_timeout_rate=0.15,
                    cooldown_seconds=30,
                    ewma_alpha=0.20,
                    updated_at=now,
                )
            )
            session.add(
                InferenceProviderRoute(
                    model=model,
                    provider="Groq",
                    profile_revision=f"openrouter-route-test-v{bench_version}",
                    status="healthy",
                    calibration_status="eligible",
                    calibration_tool_accuracy=0.65,
                    calibration_composite=0.20,
                    calibration_sample_count=60,
                    calibration_manifest_sha256="c" * 64,
                    ewma_error_rate=0,
                    ewma_timeout_rate=0,
                    sample_count=60,
                    selected_ticket_count=0,
                    exploration_ticket_count=0,
                    discovered_at=now,
                    last_observed_at=now,
                    updated_at=now,
                )
            )
    allowed = tuple(
        dict.fromkeys((*app.state.config.inference_proxy.allowed_models, model))
    )
    app.state.config = replace(
        app.state.config,
        inference_proxy=replace(
            app.state.config.inference_proxy,
            enabled=True,
            openrouter_api_key="test-only",
            allowed_models=allowed,
            routing_mode="adaptive",
            public_base_url="https://platform.test",
        ),
    )


def bundle_for(
    env: Env,
    lease_json: dict[str, Any],
    *,
    statement_edit: Callable[[dict[str, Any]], None] | None = None,
    receipts_edit: Callable[[list[dict[str, Any]]], None] | None = None,
    room_bytes: bytes | None = None,
) -> dict[str, Any]:
    """A signed synthetic bundle for exactly this Platform lease."""
    lease = LeasePublic.from_json(lease_json)
    lease_bundle = room_bytes or canonical_json(lease.to_json())
    per_case = encode_per_case(fake.per_case_rows())
    stmt = fake.statement_for(lease, env.policy, per_case, lease_bundle)
    if statement_edit is not None:
        statement_edit(stmt)
    statement = encode_statement(stmt)
    receipts = fake.receipt_statements(env.policy, lease_bundle, statement, per_case)
    if receipts_edit is not None:
        receipts_edit(receipts)
    return {
        "schema": BUNDLE_SCHEMA,
        "statement_b64": base64.b64encode(statement).decode(),
        "per_case_b64": base64.b64encode(per_case).decode(),
        "evidence": env.hotel.evidence(receipts),
    }


@pytest.fixture
async def env(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[Env]:
    app.state.config = replace(
        app.state.config,
        admin_api_token=_ADMIN_TOKEN,
        cathedral_eval_worker_token=_WORKER_TOKEN,
    )
    app.state.session_maker = session_maker

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    async def _chain() -> Any:
        chain = MagicMock()
        chain.get_recent_neurons = AsyncMock(
            return_value=[
                NeuronInfo(
                    hotkey=_KEY.ss58_address,
                    coldkey="cold",
                    uid=1,
                    stake=1000.0,
                    validator_permit=True,
                )
            ]
        )
        return chain

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_storage_client] = FakeStorage
    app.dependency_overrides[get_chain_client] = _chain
    await install_inference(app, session_maker)
    clock = Clock(T0)
    app.state.cathedral_clock = clock
    hotel = fake.FakeCathedral()
    yield Env(app, client, clock, session_maker, hotel, fake.test_policy(hotel))


async def _issued(env: Env) -> dict[str, Any]:
    response = await env.lease()
    assert response.status_code == 200, response.text
    return response.json()


# ─── Worker auth and default-off ─────────────────────────────────────────────


async def test_mode_off_answers_204(env: Env) -> None:
    await env.agent_with_ticket()
    response = await env.lease()
    assert response.status_code == 204
    view = (
        await env.client.get("/api/v1/admin/cathedral-eval/settings", headers=_ADMIN)
    ).json()
    assert view["settings"]["mode"] == "off"
    assert view["settings"]["score_diff_z"] == 1.64
    assert view["version"] == 0


async def test_worker_auth(env: Env) -> None:
    bad = await env.client.post(
        "/api/v1/cathedral-eval/lease",
        headers={"Authorization": "Bearer nope"},
        json={"worker_id": "w"},
    )
    assert bad.status_code == 401
    env.app.state.config = replace(
        env.app.state.config, cathedral_eval_worker_token=None
    )
    assert (await env.lease()).status_code == 503


# ─── Settings and audit ──────────────────────────────────────────────────────


async def test_settings_write_is_guarded_and_audited(env: Env) -> None:
    no_policy = await env.settings(runner_policy=None)
    assert no_policy.status_code == 422
    current = (
        await env.client.get("/api/v1/admin/cathedral-eval/settings", headers=_ADMIN)
    ).json()
    wrong = await env.client.put(
        "/api/v1/admin/cathedral-eval/settings",
        headers=_ADMIN,
        json={
            "expected_version": current["version"],
            "settings": {"mode": "shadow", "runner_policy": env.policy.to_json()},
            "reason": "wrong confirmation phrase",
            "actor": "ops@test",
            "confirmation": "yes",
        },
    )
    assert wrong.status_code == 422
    short = await env.client.put(
        "/api/v1/admin/cathedral-eval/settings",
        headers=_ADMIN,
        json={
            "expected_version": 0,
            "settings": {"mode": "off"},
            "reason": "short",
            "actor": "ops@test",
            "confirmation": settings_confirmation("off"),
        },
    )
    assert short.status_code == 422
    canary_without_agents = await env.settings(mode="canary")
    assert canary_without_agents.status_code == 422

    ok = await env.settings()
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["version"] == 1
    assert body["runner_policy_digest"] == env.policy.digest()
    assert body["room_command_sha256"] == env.policy.room_command_sha256()

    stale = await env.settings(expected_version=0)
    assert stale.status_code == 409

    audit = (
        await env.client.get(
            "/api/v1/admin/cathedral-eval/settings/audit", headers=_ADMIN
        )
    ).json()
    assert audit["count"] == 1
    row = audit["items"][0]
    assert row["actor"] == "ops@test"
    assert row["before"]["mode"] == "off"
    assert row["after"]["mode"] == "shadow"
    async with env.maker() as session:
        assert (
            len((await session.scalars(select(CathedralEvalSettingsAudit))).all()) == 1
        )


# ─── Shadow lease, ingest, feed, verdicts ────────────────────────────────────


async def test_shadow_lease_ingest_and_validator_feed(env: Env) -> None:
    agent_id = await env.agent_with_ticket()
    assert (await env.settings()).status_code == 200
    issued = await _issued(env)
    lease = issued["lease"]
    assert set(issued) == {"lease", "runner_policy", "room_input_b64"}
    assert lease["agent_id"] == str(agent_id)
    assert lease["seed"] == 42
    assert lease["seed_scope"] == "agent"
    assert lease["dataset_sha256"] == "bb" * 32
    assert lease["weight_eligible"] is False
    assert lease["runner_policy_digest"] == env.policy.digest()
    assert len(lease["nonce_hex"]) == 64
    assert issued["runner_policy"] == env.policy.to_json()

    # The room input (#3821): the lease fields at the top level, the job a
    # validator would lease, the artifact, and the lease-scoped exchange.
    raw = base64.b64decode(issued["room_input_b64"])
    room = json.loads(raw)
    assert room["room_input_schema"] == "ditto.sn118.cathedral_room_input.v1"
    assert LeasePublic.from_json(room) == LeasePublic.from_json(lease)
    assert room["runner_policy"] == env.policy.to_json()
    job = room["job"]
    assert job["agent_id"] == str(agent_id)
    assert job["seed"] == 42 and job["seed_scope"] == "agent"
    assert job["requires_screened_image"] is True
    assert job["inference"]["grant_id"]
    assert room["artifact"]["screened_image_sha256"] == "aa" * 32
    assert room["artifact"]["screened_image_url"].startswith("https://storage.test/")
    exchange = room["inference_exchange"]
    assert exchange["url"] == (
        f"https://platform.test/api/v1/cathedral-eval/leases/{lease['lease_id']}"
        "/inference/exchange"
    )
    assert len(exchange["token"]) >= 32
    async with env.maker() as session:
        ticket = await session.get(
            ValidatorTicket,
            (agent_id, BENCH, f"cathedral-runner:{lease['lease_id']}"),
        )
        assert ticket is not None
        assert ticket.purpose == TicketPurpose.CATHEDRAL_EVAL
        assert ticket.status == TicketStatus.ISSUED
    # One shadow replicate per agent; the runner ticket is never a candidate.
    assert (await env.lease()).status_code == 204

    broker = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()

    async def _exchange(token: str, **overrides: Any) -> httpx.Response:
        return await env.client.post(
            exchange["url"].removeprefix("https://platform.test"),
            headers={"Authorization": f"Bearer {token}"},
            json={
                "lease_id": lease["lease_id"],
                "grant_id": job["inference"]["grant_id"],
                "broker_public_key": broker,
                "nonce": str(uuid4()),
                "requested_at": env.clock.now.isoformat(),
                **overrides,
            },
        )

    assert (await _exchange("x" * 43)).status_code == 401
    exchanged = await _exchange(exchange["token"])
    assert exchanged.status_code == 200, exchanged.text
    body = exchanged.json()
    assert body["grant_id"] == job["inference"]["grant_id"]
    assert body["proxy_url"] == job["inference"]["proxy_url"]
    assert body["bearer"]
    nonce = str(uuid4())
    assert (await _exchange(exchange["token"], nonce=nonce)).status_code == 200
    assert (await _exchange(exchange["token"], nonce=nonce)).status_code == 409
    wrong_grant = await _exchange(exchange["token"], grant_id=str(uuid4()))
    assert wrong_grant.status_code == 409

    env.clock.now = T0 + timedelta(hours=1)
    bundle = bundle_for(env, lease, room_bytes=raw)
    result = await env.submit(lease["lease_id"], bundle)
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["platform_verdict"] == "verified"
    assert body["lease_status"] == "verified"
    assert body["bundle_sha256"] == bundle_sha256(bundle)

    # The result revoked the room's token, grant and ticket.
    assert (await _exchange(exchange["token"])).status_code == 401
    async with env.maker() as session:
        ticket = await session.get(
            ValidatorTicket,
            (agent_id, BENCH, f"cathedral-runner:{lease['lease_id']}"),
        )
        assert ticket is not None and ticket.status == TicketStatus.EXPIRED
        grant = await session.get(InferenceGrant, UUID(job["inference"]["grant_id"]))
        assert grant is not None and grant.status == "revoked"

    again = await env.submit(lease["lease_id"], bundle)
    assert again.status_code == 409

    feed = await env.client.get(
        "/api/v1/validator/cathedral-eval/attestations?limit=10",
        headers=ledger_headers(),
    )
    assert feed.status_code == 200, feed.text
    items = feed.json()["items"]
    assert len(items) == 1
    assert items[0]["lease"] == lease
    assert items[0]["bundle"] == bundle
    assert items[0]["runner_policy"] == env.policy.to_json()
    assert feed.json()["next_cursor"] is None
    caught_up = await env.client.get(
        "/api/v1/validator/cathedral-eval/attestations",
        params={"after": items[0]["cursor"]},
        headers=ledger_headers(),
    )
    assert caught_up.json()["items"] == []
    unsigned = await env.client.get(
        "/api/v1/validator/cathedral-eval/attestations", headers=_VALIDATOR
    )
    assert unsigned.status_code == 401

    report = [
        {"bundle_sha256": body["bundle_sha256"], "verdict": "verified", "code": None},
        {"bundle_sha256": "ee" * 32, "verdict": "verified", "code": None},
    ]
    verdicts = await env.client.post(
        "/api/v1/validator/cathedral-eval/verdicts",
        headers=ledger_headers(),
        json=report,
    )
    assert verdicts.status_code == 200, verdicts.text
    assert verdicts.json() == {"accepted": 1, "unknown_bundles": ["ee" * 32]}
    replayed_proof = ledger_headers()
    first = await env.client.post(
        "/api/v1/validator/cathedral-eval/verdicts",
        headers=replayed_proof,
        json=report[:1],
    )
    assert first.status_code == 200
    second = await env.client.post(
        "/api/v1/validator/cathedral-eval/verdicts",
        headers=replayed_proof,
        json=report[:1],
    )
    assert second.status_code == 409

    detail = (
        await env.client.get(
            f"/api/v1/admin/cathedral-eval/attestations/{body['bundle_sha256']}",
            headers=_ADMIN,
        )
    ).json()
    assert detail["attestation"]["validator_verified"] == 1
    assert detail["statement"]["lease_nonce_hex"] == lease["nonce_hex"]

    listing = (
        await env.client.get(
            "/api/v1/admin/cathedral-eval/attestations?status=verified",
            headers=_ADMIN,
        )
    ).json()
    assert listing["count"] == 1
    assert listing["items"][0]["composite"] == pytest.approx(0.500001)

    leases = (
        await env.client.get("/api/v1/admin/cathedral-eval/leases", headers=_ADMIN)
    ).json()
    assert leases["items"][0]["status"] == "verified"

    fleet = (
        await env.client.get(
            "/api/v1/admin/cathedral-eval/verifier-fleet", headers=_ADMIN
        )
    ).json()
    assert fleet["required_protocol"] == 38
    assert fleet["rows"][0]["verified"] == 1
    assert fleet["rows"][0]["disagreements"] == 0
    assert fleet["fleet_ready"] is False

    await env.scores(agent_id, [0.49, 0.50, 0.52])
    diffs = (
        await env.client.get(
            "/api/v1/admin/cathedral-eval/shadow-diffs", headers=_ADMIN
        )
    ).json()
    assert diffs["summary"]["n_agents"] == 1
    assert diffs["summary"]["verifier_disagreements"] == 0
    row = diffs["rows"][0]
    assert row["validator_median_composite"] == pytest.approx(0.50)
    assert row["within"] is True

    status = (await env.client.get("/api/v1/public/cathedral-eval/status")).json()
    assert status["mode"] == "shadow"
    assert status["verified_count"] == 1
    assert status["shadow_agreement_rate"] == 1.0
    per_agent = (
        await env.client.get(f"/api/v1/public/cathedral-eval/agents/{agent_id}")
    ).json()
    assert per_agent["verified"] == 1
    assert per_agent["latest_verdict"] == "verified"


async def _heartbeat(env: Env, *, protocol: int, mode: str | None) -> None:
    now = datetime.now(UTC)
    async with env.maker() as session, session.begin():
        session.add(
            ValidatorHeartbeat(
                validator_hotkey=_KEY.ss58_address,
                software_version="1.0.0",
                protocol_version=protocol,
                code_digest="ab" * 32,
                state="idle",
                first_seen_at=now,
                cathedral_verifier=(
                    {"mode": mode, "verified": 0} if mode is not None else None
                ),
                reported_at=now,
                seen_at=now,
                signature="00" * 64,
            )
        )


async def test_cutover_needs_the_whole_fleet_enforcing(env: Env) -> None:
    agent_id = await env.agent_with_ticket()
    env.clock.now = datetime.now(UTC)
    assert (await env.settings()).status_code == 200
    await _heartbeat(env, protocol=38, mode="shadow")
    blocked = await env.settings(mode="cutover", canary_agent_ids=[str(agent_id)])
    assert blocked.status_code == 409
    fleet = (
        await env.client.get(
            "/api/v1/admin/cathedral-eval/verifier-fleet", headers=_ADMIN
        )
    ).json()
    assert fleet["live_validators"] == 1
    assert fleet["live_supporting"] == 1
    assert fleet["live_enforcing"] == 0
    assert fleet["rows"][0]["verifier_mode"] == "shadow"
    async with env.maker() as session, session.begin():
        await session.execute(
            text(
                "UPDATE validator_heartbeats SET cathedral_verifier = "
                '\'{"mode": "enforce"}\'::jsonb'
            )
        )
    ok = await env.settings(mode="cutover", canary_agent_ids=[str(agent_id)])
    assert ok.status_code == 200, ok.text
    fleet = (
        await env.client.get(
            "/api/v1/admin/cathedral-eval/verifier-fleet", headers=_ADMIN
        )
    ).json()
    assert fleet["fleet_ready"] is True
    assert fleet["rows"][0]["cutover_ready"] is True


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("tampered", "output_hash_mismatch"),
        ("wrong_nonce", "lease_mismatch"),
        ("dataset", "dataset_hash_mismatch"),
        ("stale", "stale_attestation"),
    ],
)
async def test_rejected_bundles_are_stored_with_their_code(
    env: Env, label: str, expected: str
) -> None:
    await env.agent_with_ticket()
    assert (await env.settings()).status_code == 200
    lease = (await _issued(env))["lease"]
    env.clock.now = T0 + timedelta(hours=1)
    if label == "tampered":
        bundle = bundle_for(env, lease)
        raw = bytearray(base64.b64decode(bundle["statement_b64"]))
        raw[raw.index(b'"composite_micros":') + 19] = ord("9")
        bundle["statement_b64"] = base64.b64encode(bytes(raw)).decode()
    elif label == "wrong_nonce":
        bundle = bundle_for(
            env, lease, statement_edit=lambda s: s.update(lease_nonce_hex="ab" * 32)
        )
    elif label == "dataset":
        bundle = bundle_for(
            env, lease, statement_edit=lambda s: s.update(dataset_sha256="dd" * 32)
        )
    else:
        # The room was deleted after the lease deadline (plus skew), even
        # if submitted before the server clock crosses the deadline.
        late = lease["deadline"] + 3600

        def _late(receipts: list[dict[str, Any]]) -> None:
            receipts[-1]["issued_at"] = late

        bundle = bundle_for(env, lease, receipts_edit=_late)
    response = await env.submit(lease["lease_id"], bundle)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["platform_verdict"] == "rejected"
    assert body["rejection_code"] == expected
    assert body["lease_status"] == "rejected"
    async with env.maker() as session:
        row = await session.scalar(select(CathedralEvalAttestation))
        assert row is not None
        assert row.rejection_code == expected
        assert row.bundle == bundle
    rejected = (
        await env.client.get(
            f"/api/v1/admin/cathedral-eval/attestations?code={expected}",
            headers=_ADMIN,
        )
    ).json()
    assert rejected["count"] == 1


async def test_replayed_bundle_and_nonce_are_refused(env: Env) -> None:
    await env.agent_with_ticket()
    await env.agent_with_ticket()
    assert (await env.settings()).status_code == 200
    first = (await _issued(env))["lease"]
    second = (await _issued(env))["lease"]
    assert first["nonce_hex"] != second["nonce_hex"]
    env.clock.now = T0 + timedelta(hours=1)
    bundle = bundle_for(env, first)
    assert (await env.submit(first["lease_id"], bundle)).json()[
        "platform_verdict"
    ] == "verified"
    # The same bytes for another lease: a replay, refused outright.
    replay = await env.submit(second["lease_id"], bundle)
    assert replay.status_code == 409
    # A nonce is single-use at the database level too.
    async with env.maker() as session:
        with pytest.raises(Exception, match="cathedral_eval_leases_nonce_key"):
            async with session.begin():
                await session.execute(
                    text(
                        "UPDATE cathedral_eval_leases SET nonce_hex = :n "
                        "WHERE lease_id = :l"
                    ),
                    {"n": first["nonce_hex"], "l": second["lease_id"]},
                )


async def test_infra_failure_parks_without_retry(env: Env) -> None:
    await env.agent_with_ticket()
    assert (await env.settings()).status_code == 200
    lease = (await _issued(env))["lease"]
    failed = await env.client.post(
        f"/api/v1/cathedral-eval/leases/{lease['lease_id']}/failure",
        headers=_WORKER,
        json={"code": "cathedral_unavailable", "detail": "room create 503"},
    )
    assert failed.status_code == 200, failed.text
    assert failed.json()["lease_status"] == "infra_failed"
    again = await env.client.post(
        f"/api/v1/cathedral-eval/leases/{lease['lease_id']}/failure",
        headers=_WORKER,
        json={"code": "cathedral_unavailable"},
    )
    assert again.status_code == 409
    # No automatic retry: the agent's shadow replicate is spent.
    assert (await env.lease()).status_code == 204
    late = await env.submit(lease["lease_id"], bundle_for(env, lease))
    assert late.status_code == 409


async def test_room_cap_and_hourly_sample(env: Env) -> None:
    for _ in range(3):
        await env.agent_with_ticket()
    assert (await env.settings(max_concurrent_rooms=1)).status_code == 200
    assert (await env.lease()).status_code == 200
    assert (await env.lease()).status_code == 204
    assert (
        await env.settings(max_concurrent_rooms=5, shadow_sample_per_hour=2)
    ).status_code == 200
    assert (await env.lease()).status_code == 200
    assert (await env.lease()).status_code == 204


async def test_dueling_version_needs_an_open_season(env: Env) -> None:
    await env.agent_with_ticket(bench_version=18, season_id=uuid4())
    assert (await env.settings()).status_code == 200
    assert (await env.lease()).status_code == 204


# ─── Canary: weight-eligible replicates and the ledger binding ───────────────


async def test_canary_replicates_bind_the_ledger_entry(env: Env) -> None:
    agent_id = await env.agent_with_ticket()
    await env.scores(agent_id, [0.5])
    assert (
        await env.settings(mode="canary", canary_agent_ids=[str(agent_id)])
    ).status_code == 200
    refs_key = {agent_id: ("5Fminer", BENCH)}
    leases = [(await _issued(env))["lease"] for _ in range(3)]
    assert (await env.lease()).status_code == 204
    assert [lease["replicate"] for lease in leases] == [0, 1, 2]
    assert len({lease["seed"] for lease in leases}) == 3
    assert all(lease["weight_eligible"] for lease in leases)
    env.clock.now = T0 + timedelta(hours=1)
    shas = []
    for lease in leases[:2]:
        body = (await env.submit(lease["lease_id"], bundle_for(env, lease))).json()
        assert body["platform_verdict"] == "verified", body
        shas.append(body["bundle_sha256"])
    async with env.maker() as session:
        # Two of three replicates: not yet bound.
        assert await lane.ledger_bundle_refs(session, refs_key) == {}
    body = (await env.submit(leases[2]["lease_id"], bundle_for(env, leases[2]))).json()
    shas.append(body["bundle_sha256"])
    async with env.maker() as session:
        assert await lane.ledger_bundle_refs(session, refs_key) == {agent_id: shas}
    assert (await env.settings(mode="shadow")).status_code == 200
    async with env.maker() as session:
        assert await lane.ledger_bundle_refs(session, refs_key) == {}


# ─── Pure math ───────────────────────────────────────────────────────────────


def test_shadow_diff_math() -> None:
    pair = lane.ShadowPair(
        agent_id=uuid4(),
        bench_version=BENCH,
        cathedral_composite=0.60,
        cathedral_stderr=0.03,
        validator_composites=(0.50, 0.55, 0.40),
        validator_stderrs=(0.04, 0.04, 0.05),
    )
    row = lane.shadow_diff_row(pair, z_limit=1.64)
    assert row.validator_median_composite == pytest.approx(0.50)
    assert row.validator_stderr == pytest.approx(0.04)
    assert row.diff == pytest.approx(0.10)
    assert row.z == pytest.approx(0.10 / 0.05)
    assert row.within is False
    inside = lane.shadow_diff_row(replace(pair, cathedral_composite=0.55), z_limit=1.64)
    assert inside.z == pytest.approx(1.0)
    assert inside.within is True
    exact = lane.shadow_diff_row(
        replace(
            pair,
            cathedral_composite=0.5,
            cathedral_stderr=0.0,
            validator_stderrs=(),
        ),
        z_limit=1.64,
    )
    assert exact.z is None and exact.within is True

    summary = lane.shadow_summary([row, inside], disagreements=2, z_limit=1.64)
    assert summary.n_agents == 2
    assert summary.pct_within == 0.5
    assert summary.mean_diff == pytest.approx(0.075)
    low, high = summary.mean_diff_ci95 or (0.0, 0.0)
    assert low < 0.075 < high
    assert summary.verifier_disagreements == 2
    empty = lane.shadow_summary([], disagreements=0, z_limit=1.64)
    assert empty.pct_within is None and empty.mean_diff_ci95 is None


def test_replicate_seed_is_stable_and_distinct() -> None:
    agent = uuid4()
    seeds = {lane.replicate_seed(agent, BENCH, i) for i in range(3)}
    assert len(seeds) == 3
    assert lane.replicate_seed(agent, BENCH, 0) == lane.replicate_seed(agent, BENCH, 0)
    assert all(0 <= seed < 2**62 for seed in seeds)
    assert lane.replicate_median_micros([3, 1, 2]) == 2


async def test_late_submission_after_deadline_returns_409(env: Env) -> None:
    await env.agent_with_ticket()
    assert (await env.settings()).status_code == 200
    lease = (await _issued(env))["lease"]
    bundle = bundle_for(env, lease)
    # Advance the server clock past the lease deadline without running an expiry sweep.
    env.clock.now = datetime.fromtimestamp(lease["deadline"] + 1, UTC)
    response = await env.submit(lease["lease_id"], bundle)
    assert response.status_code == 409, response.text
    async with env.maker() as session:
        assert await session.scalar(select(CathedralEvalAttestation)) is None


async def test_close_runner_ticket_revokes_grant_after_ticket_expired(env: Env) -> None:
    await env.agent_with_ticket()
    assert (await env.settings()).status_code == 200
    issued = await _issued(env)
    lease_id = issued["lease"]["lease_id"]
    async with env.maker() as session, session.begin():
        row = await session.get(CathedralEvalLease, lease_id)
        assert row is not None
        ticket = await session.get(
            ValidatorTicket,
            (row.agent_id, row.bench_version, row.runner_hotkey),
        )
        assert ticket is not None
        # Simulate expire_overdue_tickets marking the ticket EXPIRED first.
        ticket.status = TicketStatus.EXPIRED
    failed = await env.client.post(
        f"/api/v1/cathedral-eval/leases/{lease_id}/failure",
        headers=_WORKER,
        json={"code": "cathedral_unavailable", "detail": "room died"},
    )
    assert failed.status_code == 200, failed.text
    async with env.maker() as session:
        row = await session.get(CathedralEvalLease, lease_id)
        assert row is not None and row.grant_id is not None
        grant = await session.get(InferenceGrant, row.grant_id)
        assert grant is not None
        assert grant.status == "revoked"


async def test_failed_grant_activation_does_not_mark_lease_running(env: Env) -> None:
    await env.agent_with_ticket()
    assert (await env.settings()).status_code == 200
    issued = await _issued(env)
    lease_id = issued["lease"]["lease_id"]
    room_input = json.loads(base64.b64decode(issued["room_input_b64"]))
    token = room_input["inference_exchange"]["token"]
    # Revoke the grant first so activate_inference_grant returns None.
    async with env.maker() as session, session.begin():
        row = await session.get(CathedralEvalLease, lease_id)
        assert row is not None and row.grant_id is not None
        grant = await session.get(InferenceGrant, row.grant_id)
        assert grant is not None
        grant.status = "revoked"
    resp = await env.client.post(
        f"/api/v1/cathedral-eval/leases/{lease_id}/inference/exchange",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "lease_id": lease_id,
            "grant_id": room_input["job"]["inference"]["grant_id"],
            "broker_public_key": "A" * 43,
            "nonce": "11" * 16,
            "requested_at": int(env.clock.now.timestamp()),
        },
    )
    assert resp.status_code == 409, resp.text
    async with env.maker() as session:
        row = await session.get(CathedralEvalLease, lease_id)
        assert row is not None
        assert row.status == "issued"


async def test_shadow_pairs_excludes_records_older_than_lookback(env: Env) -> None:
    agent_id = await env.agent_with_ticket()
    await env.scores(agent_id, [0.50])
    assert (await env.settings()).status_code == 200
    lease = (await _issued(env))["lease"]
    env.clock.now = T0 + timedelta(hours=1)
    assert (
        await env.submit(lease["lease_id"], bundle_for(env, lease))
    ).status_code == 200
    async with env.maker() as session:
        att = await session.scalar(select(CathedralEvalAttestation))
        assert att is not None
        assert len(await lane.shadow_pairs(session, now=att.created_at)) == 1
        assert (
            await lane.shadow_pairs(
                session,
                now=att.created_at + lane.SHADOW_LOOKBACK + timedelta(seconds=1),
            )
            == []
        )


async def test_dueling_version_leases_without_season_when_popi_disables_dueling_seasons(
    env: Env,
) -> None:
    """Bug 1 fix: v16+ agents lease in shadow & cutover when PoPI disables seasons."""
    from ditto.api_models.popi import (
        PopiSettingsUpdate,
        PopiSettingsValues,
        popi_settings_confirmation,
    )
    from ditto.api_server import popi as popi_lane

    await install_inference(env.app, env.maker, bench_version=20)
    agent_id = await env.agent_with_ticket(bench_version=20, season_id=None)
    assert (await env.settings(mode="shadow")).status_code == 200
    # Without disable_dueling_seasons, v20 without an open season returns 204.
    assert (await env.lease()).status_code == 204

    # Enable PoPI enforce + disable_dueling_seasons.
    async with env.maker() as session, session.begin():
        await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=0,
                settings=PopiSettingsValues(
                    mode="enforce", disable_dueling_seasons=True
                ),
                reason="Enable PoPI enforce with dueling seasons disabled",
                actor="ops@test",
                confirmation=popi_settings_confirmation("enforce"),
            ),
            now=env.clock.now,
        )

    issued = await _issued(env)
    lease = issued["lease"]
    assert lease["agent_id"] == str(agent_id)
    assert lease["bench_version"] == 20
    assert lease["dueling_season_id"] is None
    assert lease["dueling_slice_sha256"] is None
    assert issued.get("slice_b64") is None


async def test_general_cutover_drains_evaluating_agents_and_finalizes_stage1_score(
    env: Env,
) -> None:
    """Bug 2 + PoPI 1-replicate cutover: empty canary_agent_ids drains FIFO."""
    from ditto.api_models.popi import (
        PopiSettingsUpdate,
        PopiSettingsValues,
        popi_settings_confirmation,
    )
    from ditto.api_server import popi as popi_lane
    from ditto.db.models import BenchmarkRollout

    # Set active bench version to 20 (a dueling bench version) and enable
    # PoPI enforce with disable_dueling_seasons=True.
    await install_inference(env.app, env.maker, bench_version=20)
    env.clock.now = datetime.now(UTC)
    await _heartbeat(env, protocol=38, mode="enforce")
    async with env.maker() as session, session.begin():
        session.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=19,
                desired_version=20,
                status="activated",
                created_at=env.clock.now - timedelta(days=2),
                activated_at=env.clock.now - timedelta(days=2),
            )
        )

    # replicates_per_agent < 3 is rejected while PoPI is off.
    bad_rep = await env.settings(
        mode="cutover", canary_agent_ids=[], replicates_per_agent=1
    )
    assert bad_rep.status_code == 422, bad_rep.text

    async with env.maker() as session, session.begin():
        await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=0,
                settings=PopiSettingsValues(
                    mode="enforce",
                    disable_dueling_seasons=True,
                    agent_stage1_quorum=1,
                ),
                reason="PoPI enforce with 1-replicate Cathedral cutover",
                actor="ops@test",
                confirmation=popi_settings_confirmation("enforce"),
            ),
            now=env.clock.now,
        )

    # Create two screened EVALUATING agents with NO validator tickets at all
    # (general cutover must drain them directly in FIFO order).
    async with env.maker() as session, session.begin():
        first_agent = Agent(
            agent_id=uuid4(),
            miner_hotkey="5Fminer1",
            name="cutover-first",
            sha256="1" * 64,
            status=AgentStatus.EVALUATING,
            created_at=env.clock.now - timedelta(hours=2),
            screened_image_sha256="11" * 32,
            screened_image_size_bytes=1024,
            screened_image_id="sha256:" + "11" * 32,
            screened_image_ref="registry.test/first@sha256:" + "11" * 32,
            screened_image_upload_id=uuid4(),
            screened_image_verified_at=env.clock.now - timedelta(hours=2),
        )
        second_agent = Agent(
            agent_id=uuid4(),
            miner_hotkey="5Fminer2",
            name="cutover-second",
            sha256="2" * 64,
            status=AgentStatus.EVALUATING,
            created_at=env.clock.now - timedelta(hours=1),
            screened_image_sha256="22" * 32,
            screened_image_size_bytes=1024,
            screened_image_id="sha256:" + "22" * 32,
            screened_image_ref="registry.test/second@sha256:" + "22" * 32,
            screened_image_upload_id=uuid4(),
            screened_image_verified_at=env.clock.now - timedelta(hours=1),
        )
        session.add_all([first_agent, second_agent])

    # Enable cutover with empty canary_agent_ids=[] and replicates_per_agent=1.
    ok_cutover = await env.settings(
        mode="cutover", canary_agent_ids=[], replicates_per_agent=1
    )
    assert ok_cutover.status_code == 200, ok_cutover.text
    assert ok_cutover.json()["settings"]["replicates_per_agent"] == 1

    # Leases drain in FIFO order: first_agent then second_agent, 1 replicate each.
    # Pin server clock to fake.T0 so synthetic hotel cert validity matches.
    env.clock.now = T0
    lease1 = (await _issued(env))["lease"]
    lease2 = (await _issued(env))["lease"]
    assert (await env.lease()).status_code == 204
    assert lease1["agent_id"] == str(first_agent.agent_id)
    assert lease2["agent_id"] == str(second_agent.agent_id)
    assert lease1["weight_eligible"] is True
    assert lease1["bench_version"] == 20
    assert lease1["dueling_season_id"] is None
    async with env.maker() as session:
        lease_row = await session.get(CathedralEvalLease, lease1["lease_id"])
        assert lease_row is not None
        assert lease_row.purpose == "cutover"

    # Submit verified bundle for first_agent -> records attested Score and
    # transitions AgentStatus.EVALUATING -> AgentStatus.SCORED immediately.
    env.clock.now = T0 + timedelta(hours=1)
    res1 = await env.submit(lease1["lease_id"], bundle_for(env, lease1))
    assert res1.status_code == 200, res1.text
    assert res1.json()["platform_verdict"] == "verified"
    sha1 = res1.json()["bundle_sha256"]

    async with env.maker() as session:
        refreshed = await session.get(Agent, first_agent.agent_id)
        assert refreshed is not None
        assert refreshed.status == AgentStatus.SCORED
        score = await session.get(
            Score,
            (first_agent.agent_id, 20, lane.runner_hotkey(lease1["lease_id"])),
        )
        assert score is not None
        assert score.signature is None
        assert score.details is not None
        assert score.details["source"] == "cathedral_eval"
        assert score.details["bundle_sha256"] == sha1
        assert await lane.ledger_bundle_refs(
            session, {first_agent.agent_id: ("5Fminer1", 20)}
        ) == {first_agent.agent_id: [sha1]}
        # Cathedral-recorded scores must never pollute shadow_pairs validator scores.
        assert await lane.shadow_pairs(session, now=env.clock.now) == []


def test_per_case_max_bytes_fits_under_result_max_bytes() -> None:
    per_case_b64 = ((PER_CASE_MAX_BYTES + 2) // 3) * 4
    statement_b64 = (((1 << 16) + 2) // 3) * 4
    assert per_case_b64 + statement_b64 + (1 << 20) <= RESULT_MAX_BYTES


async def test_admin_requeue_releases_infra_failed_slot_and_records_audit(
    env: Env,
) -> None:
    from ditto.api_models.popi import (
        PopiSettingsUpdate,
        PopiSettingsValues,
        popi_settings_confirmation,
    )
    from ditto.api_server import popi as popi_lane

    agent_id = await env.agent_with_ticket()
    await env.scores(agent_id, [0.5])
    async with env.maker() as session, session.begin():
        await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=0,
                settings=PopiSettingsValues(mode="enforce"),
                reason="Enable PoPI enforce for single-replicate requeue test",
                actor="ops@test",
                confirmation=popi_settings_confirmation("enforce"),
            ),
            now=env.clock.now,
        )
    assert (
        await env.settings(
            mode="canary",
            canary_agent_ids=[str(agent_id)],
            replicates_per_agent=1,
        )
    ).status_code == 200

    first = (await _issued(env))["lease"]
    assert first["replicate"] == 0
    # Mark infra_failed: automatic retry must stay off (204).
    failed = await env.client.post(
        f"/api/v1/cathedral-eval/leases/{first['lease_id']}/failure",
        headers=_WORKER,
        json={"code": "cathedral_unavailable", "detail": "HTTP 502 on exec"},
    )
    assert failed.status_code == 200
    assert (await env.lease()).status_code == 204

    # Wrong confirmation phrase is rejected (422).
    bad_confirm = await env.client.post(
        f"/api/v1/admin/cathedral-eval/leases/{first['lease_id']}/requeue",
        headers=_ADMIN,
        json={
            "reason": "Transient 502 during Cathedral exec",
            "actor": "ops@test",
            "confirmation": "WRONG PHRASE",
        },
    )
    assert bad_confirm.status_code == 422

    # Valid manual requeue releases the slot and writes an immutable audit row.
    requeued = await env.client.post(
        f"/api/v1/admin/cathedral-eval/leases/{first['lease_id']}/requeue",
        headers=_ADMIN,
        json={
            "reason": "Transient 502 during Cathedral exec",
            "actor": "ops@test",
            "confirmation": lease_requeue_confirmation(first["lease_id"]),
        },
    )
    assert requeued.status_code == 200, requeued.text
    body = requeued.json()
    assert body["lease_id"] == first["lease_id"]
    assert body["previous_status"] == "infra_failed"
    assert body["lease_status"] == "requeued"
    assert body["actor"] == "ops@test"

    # Requeueing a second time is rejected (409).
    again = await env.client.post(
        f"/api/v1/admin/cathedral-eval/leases/{first['lease_id']}/requeue",
        headers=_ADMIN,
        json={
            "reason": "Duplicate requeue attempt should fail",
            "actor": "ops@test",
            "confirmation": lease_requeue_confirmation(first["lease_id"]),
        },
    )
    assert again.status_code == 409

    # Audit row and requeued lease status are persisted and filterable via admin list.
    async with env.maker() as session:
        audit = await session.scalar(
            select(CathedralEvalLeaseRequeue).where(
                CathedralEvalLeaseRequeue.lease_id == first["lease_id"]
            )
        )
        assert audit is not None
        assert audit.previous_status == "infra_failed"
        assert audit.actor == "ops@test"
        assert audit.reason == "Transient 502 during Cathedral exec"

    listed = await env.client.get(
        "/api/v1/admin/cathedral-eval/leases?status=requeued", headers=_ADMIN
    )
    assert listed.status_code == 200
    assert [row["lease_id"] for row in listed.json()["items"]] == [first["lease_id"]]

    # Worker now receives a fresh lease with replicate=1 and a distinct seed.
    second = (await _issued(env))["lease"]
    assert second["lease_id"] != first["lease_id"]
    assert second["replicate"] == 1
    assert second["seed"] != first["seed"]
    # Budget is now full again (1 active non-requeued lease).
    assert (await env.lease()).status_code == 204

    # Active/verified leases cannot be requeued (409).
    active_req = await env.client.post(
        f"/api/v1/admin/cathedral-eval/leases/{second['lease_id']}/requeue",
        headers=_ADMIN,
        json={
            "reason": "Active lease must never be requeued",
            "actor": "ops@test",
            "confirmation": lease_requeue_confirmation(second["lease_id"]),
        },
    )
    assert active_req.status_code == 409


async def test_canary_mode_leases_newly_uploaded_evaluating_agent_without_prior_score(
    env: Env,
) -> None:
    from ditto.db.models import BenchmarkRollout

    # Set active bench version to BENCH (13) with no prior Score row on the agent.
    async with env.maker() as session, session.begin():
        session.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=12,
                desired_version=BENCH,
                status="activated",
                created_at=env.clock.now - timedelta(days=2),
                activated_at=env.clock.now - timedelta(days=2),
            )
        )
        agent = Agent(
            agent_id=uuid4(),
            miner_hotkey="5Fnewcanary",
            name="canary-no-score",
            sha256="9" * 64,
            status=AgentStatus.EVALUATING,
            created_at=env.clock.now - timedelta(hours=1),
            screened_image_sha256="99" * 32,
            screened_image_size_bytes=1024,
            screened_image_id="sha256:" + "99" * 32,
            screened_image_ref="registry.test/canary@sha256:" + "99" * 32,
            screened_image_upload_id=uuid4(),
            screened_image_verified_at=env.clock.now - timedelta(hours=1),
        )
        session.add(agent)
        agent_id = agent.agent_id

    assert (
        await env.settings(mode="canary", canary_agent_ids=[str(agent_id)])
    ).status_code == 200
    issued = await _issued(env)
    lease = issued["lease"]
    assert lease["agent_id"] == str(agent_id)
    assert lease["bench_version"] == BENCH
    assert lease["weight_eligible"] is True
