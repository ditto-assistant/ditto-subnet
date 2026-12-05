"""Real-PG tests for miner-billed POST /seed grants and /me/seed-billing (SN-508)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import bittensor
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.inference_concurrency_settings import (
    InferenceConcurrencySettings,
    SeedLaneSettings,
)
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints import miner_auth, miner_seed_billing
from ditto.api_server.inference_concurrency_settings import (
    InferenceConcurrencySettingsResolver,
    apply_settings,
)
from ditto.api_server.miner_session import login_message
from ditto.db.models import (
    Agent,
    EvaluationPayment,
    InferenceGrant,
    InferenceProviderRoute,
    InferenceRoutingPolicy,
    ValidatorTicket,
)
from ditto.db.queries.inference import ensure_inference_grant
from ditto.db.queries.inference_concurrency_settings import (
    insert_inference_concurrency_settings_revision,
)
from ditto.db.queries.miner_ditto_links import upsert_coldkey_link, upsert_link
from ditto.db.queries.miner_seed_billing import upsert_seed_billing_settings
from ditto.tests.api_server.conftest import make_api_server_config


def _install(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


async def _sign_in(client: httpx.AsyncClient, keypair: bittensor.Keypair) -> str:
    started = await client.post(
        "/api/v1/miner-auth/device",
        json={"scopes": ["read", "profile"], "ttl_seconds": 3600},
    )
    assert started.status_code == 200, started.text
    user_code = started.json()["user_code"]
    public = await client.get(f"/api/v1/miner-auth/device/{user_code}")
    grant_id = public.json()["grant_id"]
    nonce = uuid4()
    issued_at = datetime.now(UTC)
    payload = login_message(
        netuid=118,
        miner_hotkey=keypair.ss58_address,
        user_code=user_code,
        grant_id=grant_id,
        ttl_seconds=3600,
        scopes="profile,read",
        nonce=nonce,
        issued_at=issued_at,
        key_kind="hotkey",
        signer=keypair.ss58_address,
    )
    approved = await client.post(
        f"/api/v1/miner-auth/device/{user_code}/approve",
        json={
            "netuid": 118,
            "miner_hotkey": keypair.ss58_address,
            "nonce": str(nonce),
            "issued_at": issued_at.astimezone(UTC).isoformat(timespec="microseconds"),
            "proof": {
                "key_kind": "hotkey",
                "signer": keypair.ss58_address,
                "signature": keypair.sign(payload).hex(),
            },
        },
    )
    assert approved.status_code == 200, approved.text
    return str(approved.json()["access_token"])


async def _make_agent_and_ticket(
    session: AsyncSession,
    *,
    miner_hotkey: str,
    validator_hotkey: str | None = None,
    purpose: TicketPurpose = TicketPurpose.CANONICAL_QUORUM,
    bench_version: int = 18,
    payment_coldkey: str | None = None,
) -> tuple[Agent, ValidatorTicket]:
    now = datetime.now(UTC)
    if validator_hotkey is None:
        validator_hotkey = bittensor.Keypair.create_from_mnemonic(
            bittensor.Keypair.generate_mnemonic()
        ).ss58_address
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey=miner_hotkey,
        name=f"agent-{uuid4().hex[:6]}",
        sha256="a" * 64,
        status=AgentStatus.EVALUATING,
        created_at=now,
    )
    session.add(agent)
    await session.flush()
    if payment_coldkey is not None:
        session.add(
            EvaluationPayment(
                agent_id=agent.agent_id,
                miner_hotkey=miner_hotkey,
                miner_coldkey=payment_coldkey,
                block_hash=f"0x{uuid4().hex}{uuid4().hex}",
                extrinsic_index=0,
                amount_rao=1_000_000,
                dest_address=validator_hotkey,
                timestamp=now,
            )
        )
        await session.flush()
    ticket = ValidatorTicket(
        agent_id=agent.agent_id,
        bench_version=bench_version,
        validator_hotkey=validator_hotkey,
        slot_id="slot-0",
        status=TicketStatus.ISSUED,
        purpose=purpose,
        deadline=now + timedelta(hours=1),
        attempt_count=1,
    )
    session.add(ticket)
    await session.flush()
    return agent, ticket


def _miner_billed_proxy_config():
    base = make_api_server_config().inference_proxy
    base = replace(
        base,
        enabled=True,
        openrouter_api_key="test-key",
        routing_mode="adaptive",
        allowed_models=("openai/gpt-oss-20b", "z-ai/glm-5.3-flash"),
    )
    return apply_settings(
        base,
        InferenceConcurrencySettings(
            seed_lane=SeedLaneSettings(
                enabled=True,
                billing_mode="miner_ditto_balance",
                model="z-ai/glm-5.3-flash",
                cost_ceiling_microusd=500_000,
            )
        ),
    )


@pytest.mark.asyncio
async def test_miner_billed_grant_mint_gating_and_caps(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    cfg = _miner_billed_proxy_config()
    now = datetime.now(UTC)
    unlinked_hk = bittensor.Keypair.create_from_mnemonic(
        bittensor.Keypair.generate_mnemonic()
    ).ss58_address
    no_consent_hk = bittensor.Keypair.create_from_mnemonic(
        bittensor.Keypair.generate_mnemonic()
    ).ss58_address
    linked_hk = bittensor.Keypair.create_from_mnemonic(
        bittensor.Keypair.generate_mnemonic()
    ).ss58_address
    coldkey_agent_hk = bittensor.Keypair.create_from_mnemonic(
        bittensor.Keypair.generate_mnemonic()
    ).ss58_address
    coldkey_addr = bittensor.Keypair.create_from_mnemonic(
        bittensor.Keypair.generate_mnemonic()
    ).ss58_address

    async with session_maker() as session, session.begin():
        session.add(
            InferenceRoutingPolicy(
                model="openai/gpt-oss-20b",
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
                model="openai/gpt-oss-20b",
                provider="aggregate-zdr",
                profile_revision="openrouter-aggregate-zdr-v1",
                status="healthy",
                calibration_status="eligible",
                prompt_price_per_token=0.00000003,
                completion_price_per_token=0.00000013,
                ewma_tokens_per_second=150,
                ewma_latency_ms=900,
                ewma_error_rate=0,
                ewma_timeout_rate=0,
                calibration_tool_accuracy=0.65,
                calibration_composite=0.20,
                calibration_sample_count=60,
                calibration_manifest_sha256="ab" * 32,
                sample_count=20,
                discovered_at=now,
            )
        )
        await session.flush()

        # 1. Unlinked miner -> $0 paid /seed (seed_model is None); QA still minted!
        _, t_unlinked = await _make_agent_and_ticket(session, miner_hotkey=unlinked_hk)
        g_unlinked = await ensure_inference_grant(
            session, ticket=t_unlinked, config=cfg
        )
        assert g_unlinked is not None
        assert g_unlinked.seed_model is None
        assert g_unlinked.seed_cost_ceiling_microusd == 0
        assert g_unlinked.allowed_models == ["openai/gpt-oss-20b"]

        # 2. Linked miner WITHOUT credits:spend consent -> $0 paid /seed!
        await upsert_link(
            session,
            hotkey=no_consent_hk,
            ditto_user_id="ditto-no-consent",
            ditto_email="noconsent@example.com",
            miner_coldkey=None,
            granted_scopes="openid email",
            credits_spend_enabled=False,
            linked_via="cli",
            session_id=None,
            now=now,
        )
        _, t_no_consent = await _make_agent_and_ticket(
            session, miner_hotkey=no_consent_hk
        )
        g_no_consent = await ensure_inference_grant(
            session, ticket=t_no_consent, config=cfg
        )
        assert g_no_consent is not None
        assert g_no_consent.seed_model is None

        # 3. Linked miner WITH credits:spend consent + custom per-run cap -> stamped!
        await upsert_link(
            session,
            hotkey=linked_hk,
            ditto_user_id="ditto-paying-user",
            ditto_email="paying@example.com",
            miner_coldkey=None,
            granted_scopes="openid email credits:spend",
            credits_spend_enabled=True,
            linked_via="cli",
            session_id=None,
            now=now,
        )
        await upsert_seed_billing_settings(
            session,
            ditto_user_id="ditto-paying-user",
            per_run_cap_microusd=200_000,
            daily_cap_microusd=300_000,
            updated_by_hotkey=linked_hk,
            now=now,
        )
        _, t_paid1 = await _make_agent_and_ticket(session, miner_hotkey=linked_hk)
        g_paid1 = await ensure_inference_grant(session, ticket=t_paid1, config=cfg)
        assert g_paid1 is not None
        assert g_paid1.seed_model == "z-ai/glm-5.3-flash"
        assert g_paid1.seed_billing_mode == "miner_ditto_balance"
        assert g_paid1.seed_billing_ditto_user_id == "ditto-paying-user"
        assert g_paid1.seed_cost_ceiling_microusd == 200_000

        # 4. Before run 1 settles, its live 200k ceiling is reserved against the
        #    300k daily cap, so run 2 only gets the remaining 100k (never 200k)!
        _, t_paid2 = await _make_agent_and_ticket(session, miner_hotkey=linked_hk)
        g_paid2 = await ensure_inference_grant(session, ticket=t_paid2, config=cfg)
        assert g_paid2 is not None
        assert g_paid2.seed_cost_ceiling_microusd == 100_000

        # 5. With 300k reserved across live runs 1 + 2, run 3 gets no paid seed lane!
        _, t_paid3 = await _make_agent_and_ticket(session, miner_hotkey=linked_hk)
        g_paid3 = await ensure_inference_grant(session, ticket=t_paid3, config=cfg)
        assert g_paid3 is not None
        assert g_paid3.seed_model is None

        # 5b. Reconciling run 1 (revoked after settling 50k) frees 150k headroom!
        g_paid1.seed_cost_microusd = 50_000
        g_paid1.status = "revoked"
        await session.flush()
        _, t_paid4 = await _make_agent_and_ticket(session, miner_hotkey=linked_hk)
        g_paid4 = await ensure_inference_grant(session, ticket=t_paid4, config=cfg)
        assert g_paid4 is not None
        assert g_paid4.seed_cost_ceiling_microusd == 150_000

        # 6. Coldkey link fallback works when hotkey itself is not directly linked!
        await upsert_coldkey_link(
            session,
            coldkey=coldkey_addr,
            ditto_user_id="ditto-coldkey-user",
            ditto_email="coldkey@example.com",
            granted_scopes="openid email credits:spend",
            credits_spend_enabled=True,
            linked_via="cli",
            now=now,
        )
        _, t_coldkey = await _make_agent_and_ticket(
            session,
            miner_hotkey=coldkey_agent_hk,
            payment_coldkey=coldkey_addr,
        )
        g_coldkey = await ensure_inference_grant(session, ticket=t_coldkey, config=cfg)
        assert g_coldkey is not None
        assert g_coldkey.seed_model == "z-ai/glm-5.3-flash"
        assert g_coldkey.seed_billing_mode == "miner_ditto_balance"
        assert g_coldkey.seed_billing_ditto_user_id == "ditto-coldkey-user"

        # 7. Internal benchmark_canary stays platform-billed (never bills miner!).
        _, t_canary = await _make_agent_and_ticket(
            session,
            miner_hotkey=linked_hk,
            purpose=TicketPurpose.BENCHMARK_CANARY,
        )
        g_canary = await ensure_inference_grant(session, ticket=t_canary, config=cfg)
        assert g_canary is not None
        assert g_canary.seed_model == "z-ai/glm-5.3-flash"
        assert g_canary.seed_billing_mode == "platform"
        assert g_canary.seed_billing_ditto_user_id is None


@pytest.mark.asyncio
async def test_me_seed_billing_get_put_and_cost_history(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    app = FastAPI()
    app.state.config = make_api_server_config()
    app.state.session_maker = session_maker
    app.state.inference_concurrency_settings = InferenceConcurrencySettingsResolver(
        ttl_seconds=0
    )
    app.include_router(miner_auth.router, prefix="/api/v1")
    app.include_router(miner_seed_billing.router, prefix="/api/v1")
    _install(app, session_maker)

    keypair = bittensor.Keypair.create_from_mnemonic(
        bittensor.Keypair.generate_mnemonic()
    )
    val_hk = bittensor.Keypair.create_from_mnemonic(
        bittensor.Keypair.generate_mnemonic()
    ).ss58_address
    now = datetime.now(UTC)

    # Enable miner_ditto_balance on the live concurrency settings board.
    async with session_maker() as session, session.begin():
        await insert_inference_concurrency_settings_revision(
            session,
            parent_revision=0,
            scope="*",
            settings={
                "seed_lane": {
                    "enabled": True,
                    "billing_mode": "miner_ditto_balance",
                    "model": "z-ai/glm-5.3-flash",
                    "cost_ceiling_microusd": 500_000,
                }
            },
            checksum="a" * 64,
            reason="enable miner billed seed lane for test",
            actor="tester",
        )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        token = await _sign_in(client, keypair)
        headers = {"authorization": f"Bearer {token}"}

        # Unlinked miner sees ineligible_reason=unlinked and cannot PUT caps.
        resp = await client.get("/api/v1/me/seed-billing", headers=headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["billing_mode"] == "miner_ditto_balance"
        assert data["linked"] is False
        assert data["paid_seeding_eligible"] is False
        assert data["ineligible_reason"] == "unlinked"
        assert "continual retests" in data["ongoing_spend_notice"]

        put_unlinked = await client.put(
            "/api/v1/me/seed-billing",
            headers=headers,
            json={"per_run_cap_microusd": 250_000, "daily_cap_microusd": 1_000_000},
        )
        assert put_unlinked.status_code == 409

        # Link with credits:spend and seed one grant that hit 402.
        async with session_maker() as session, session.begin():
            await upsert_link(
                session,
                hotkey=keypair.ss58_address,
                ditto_user_id="ditto-miner-42",
                ditto_email="miner42@example.com",
                miner_coldkey=None,
                granted_scopes="openid email credits:spend",
                credits_spend_enabled=True,
                linked_via="cli",
                session_id=None,
                now=now,
            )
            agent, ticket = await _make_agent_and_ticket(
                session,
                miner_hotkey=keypair.ss58_address,
                validator_hotkey=val_hk,
                purpose=TicketPurpose.CONTINUAL_RETEST,
            )
            grant = InferenceGrant(
                grant_id=uuid4(),
                agent_id=agent.agent_id,
                bench_version=18,
                validator_hotkey=val_hk,
                slot_id="slot-0",
                ticket_deadline=ticket.deadline,
                status="active",
                allowed_models=["openai/gpt-oss-20b"],
                request_budget=16384,
                token_budget=25_000_000,
                embedding_model="perplexity/pplx-embed-v1-0.6b",
                embedding_profile="dittobench-v7-openrouter-pplx-embed-v1-0.6b-768-v1",
                embedding_provider="Perplexity",
                embedding_dimensions=768,
                embedding_request_budget=100_000,
                embedding_token_budget=1_000_000_000,
                seed_model="z-ai/glm-5.3-flash",
                seed_prompt_microusd_per_mtok=52_500,
                seed_completion_microusd_per_mtok=81_500,
                seed_cost_ceiling_microusd=500_000,
                seed_request_budget=4_096,
                seed_token_budget=20_000_000,
                seed_request_count=12,
                seed_prompt_tokens=100_000,
                seed_completion_tokens=20_000,
                seed_cost_microusd=68_800,
                seed_billing_mode="miner_ditto_balance",
                seed_billing_ditto_user_id="ditto-miner-42",
                seed_balance_exhausted_at=now,
                expires_at=ticket.deadline,
            )
            session.add(grant)

        # Rejects per-run cap above platform max (500_000) with 422.
        too_high = await client.put(
            "/api/v1/me/seed-billing",
            headers=headers,
            json={"per_run_cap_microusd": 600_000, "daily_cap_microusd": None},
        )
        assert too_high.status_code == 422

        # Valid update persists caps and returns full spend + 402 balance_paused state.
        updated = await client.put(
            "/api/v1/me/seed-billing",
            headers=headers,
            json={"per_run_cap_microusd": 250_000, "daily_cap_microusd": 2_000_000},
        )
        assert updated.status_code == 200, updated.text
        body = updated.json()
        assert body["linked"] is True
        assert body["credits_spend_enabled"] is True
        assert body["paid_seeding_eligible"] is True
        assert body["per_run_cap_microusd"] == 250_000
        assert body["daily_cap_microusd"] == 2_000_000
        assert body["spent_24h_microusd"] == 68_800
        assert body["runs_24h"] == 1
        assert body["balance_paused"] is True
        assert len(body["recent_runs"]) == 1
        assert body["recent_runs"][0]["run_kind"] == "continual_retest"
        assert body["recent_runs"][0]["balance_exhausted"] is True

        # Partial PUT updates only the supplied field (prevents lost-update races).
        only_daily = await client.put(
            "/api/v1/me/seed-billing",
            headers=headers,
            json={"daily_cap_microusd": 1_500_000},
        )
        assert only_daily.status_code == 200, only_daily.text
        assert only_daily.json()["per_run_cap_microusd"] == 250_000
        assert only_daily.json()["daily_cap_microusd"] == 1_500_000

        only_per_run = await client.put(
            "/api/v1/me/seed-billing",
            headers=headers,
            json={"per_run_cap_microusd": 300_000},
        )
        assert only_per_run.status_code == 200, only_per_run.text
        assert only_per_run.json()["per_run_cap_microusd"] == 300_000
        assert only_per_run.json()["daily_cap_microusd"] == 1_500_000

        # A newly minted in-flight grant with zero settled tokens must NOT clear
        # the 402 balance_paused warning from the earlier grant!
        async with session_maker() as session, session.begin():
            agent2, ticket2 = await _make_agent_and_ticket(
                session, miner_hotkey=keypair.ss58_address
            )
            in_flight = InferenceGrant(
                grant_id=uuid4(),
                agent_id=agent2.agent_id,
                bench_version=18,
                validator_hotkey=ticket2.validator_hotkey,
                slot_id="slot-0",
                ticket_deadline=ticket2.deadline,
                status="pending",
                allowed_models=["openai/gpt-oss-20b"],
                request_budget=16384,
                token_budget=25_000_000,
                embedding_model="perplexity/pplx-embed-v1-0.6b",
                embedding_profile="dittobench-v7-openrouter-pplx-embed-v1-0.6b-768-v1",
                embedding_provider="Perplexity",
                embedding_dimensions=768,
                embedding_request_budget=100_000,
                embedding_token_budget=1_000_000_000,
                seed_model="z-ai/glm-5.3-flash",
                seed_prompt_microusd_per_mtok=52_500,
                seed_completion_microusd_per_mtok=81_500,
                seed_cost_ceiling_microusd=300_000,
                seed_request_budget=4_096,
                seed_token_budget=20_000_000,
                seed_billing_mode="miner_ditto_balance",
                seed_billing_ditto_user_id="ditto-miner-42",
                expires_at=ticket2.deadline,
                created_at=now + timedelta(seconds=10),
            )
            session.add(in_flight)

        still_paused = await client.get("/api/v1/me/seed-billing", headers=headers)
        assert still_paused.status_code == 200
        assert still_paused.json()["balance_paused"] is True

        # Once that newer grant settles paid seed tokens without 402, banner clears!
        async with session_maker() as session, session.begin():
            fresh = await session.get(InferenceGrant, in_flight.grant_id)
            assert fresh is not None
            fresh.status = "active"
            fresh.seed_request_count = 1
            fresh.seed_prompt_tokens = 1_000
            fresh.seed_completion_tokens = 200
            fresh.seed_cost_microusd = 70

        cleared = await client.get("/api/v1/me/seed-billing", headers=headers)
        assert cleared.status_code == 200
        assert cleared.json()["balance_paused"] is False

        # Live reservation (300k ceiling + 68.8k settled = 368.8k) triggers
        # daily_cap_reached at 350k even though settled spend is 68.87k.
        cap_hit = await client.put(
            "/api/v1/me/seed-billing",
            headers=headers,
            json={"daily_cap_microusd": 350_000},
        )
        assert cap_hit.status_code == 200, cap_hit.text
        assert cap_hit.json()["paid_seeding_eligible"] is False
        assert cap_hit.json()["ineligible_reason"] == "daily_cap_reached"

        # Explicit null per_run_cap_microusd is rejected at schema validation (422).
        null_per_run = await client.put(
            "/api/v1/me/seed-billing",
            headers=headers,
            json={"per_run_cap_microusd": None},
        )
        assert null_per_run.status_code == 422

        # Setting per_run_cap_microusd=0 pauses paid seeding cleanly.
        paused = await client.put(
            "/api/v1/me/seed-billing",
            headers=headers,
            json={"per_run_cap_microusd": 0, "daily_cap_microusd": None},
        )
        assert paused.status_code == 200, paused.text
        assert paused.json()["paid_seeding_eligible"] is False
        assert paused.json()["ineligible_reason"] == "per_run_cap_zero"
