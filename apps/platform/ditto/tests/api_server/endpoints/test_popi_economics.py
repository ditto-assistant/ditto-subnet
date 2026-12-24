"""Tests for SN118 PoPI unit economics, fixed infra cost schedule, pending candidates,
and manual_local council evaluation recording."""

from __future__ import annotations

import asyncio
import hashlib
import io
import tarfile
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.popi import (
    PopiSettingsUpdate,
    PopiSettingsValues,
    popi_settings_confirmation,
)
from ditto.api_models.popi_economics import INFRA_COST_CONFIRMATION
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_models.ticket_status import TicketStatus
from ditto.api_server import popi as popi_lane
from ditto.api_server.dependencies import get_price_oracle, get_session
from ditto.api_server.popi_economics import _load_deferred_liability
from ditto.db.models import (
    Agent,
    AthReview,
    BenchmarkDataset,
    BenchmarkRollout,
    CathedralEvalAttestation,
    CathedralEvalLease,
    EvaluationPayment,
    GeneratorSubmission,
    GeneratorSubmissionPayment,
    InferenceGrant,
    PopiEvaluation,
    ReadmissionPayment,
    Score,
    ScreeningAttempt,
    ScreeningQuarantine,
    SubmissionFeeBuybackRevision,
    ValidatorQueueWithdrawal,
    ValidatorTicket,
)
from ditto.db.queries.benchmark_rollout import active_bench_version
from ditto.db.queries.queue_order import unleased_queue_backlog

pytestmark = pytest.mark.asyncio

ADMIN_TOKEN = "test-popi-economics-admin-token-32-chars"
ADMIN_HEADERS = {
    "Authorization": f"Bearer {ADMIN_TOKEN}",
    "X-Admin-Actor": "peyton@heyditto.ai",
}
SHA_A = "a" * 64
SHA_B = "b" * 64


class _StubPriceOracle:
    def __init__(self, price: Decimal | Exception) -> None:
        self._price = price

    async def get_tao_usd(self) -> Decimal:
        if isinstance(self._price, Exception):
            raise self._price
        return self._price

    async def aclose(self) -> None:
        return None


def _install(
    app: FastAPI,
    session_maker: async_sessionmaker[AsyncSession],
    *,
    oracle: _StubPriceOracle | None = None,
) -> None:
    app.state.config = replace(app.state.config, admin_api_token=ADMIN_TOKEN)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    if oracle is not None:
        app.dependency_overrides[get_price_oracle] = lambda: oracle
    else:
        app.dependency_overrides.pop(get_price_oracle, None)
        app.state.price_oracle = None


def _make_tar_gz(files: Mapping[str, str]) -> tuple[bytes, str]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content in sorted(files.items()):
            raw = content.encode("utf-8")
            info = tarfile.TarInfo(name=name)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
    data = buf.getvalue()
    return data, hashlib.sha256(data).hexdigest()


# The verified screened image a validator needs before it can lease a row.
_SCREENED: dict[str, Any] = {
    "screening_policy_version": SCREENING_POLICY_VERSION,
    "screened_image_sha256": "12" * 32,
    "screened_image_size_bytes": 123,
    "screened_image_id": "sha256:" + "34" * 32,
    "screened_image_ref": "ditto-screen/test:latest",
    "screened_image_upload_id": UUID(int=1),
    "screened_image_verified_at": datetime(2026, 1, 1, tzinfo=UTC),
}


def _dataset(agent_id: UUID, bench_version: int) -> BenchmarkDataset:
    return BenchmarkDataset(
        agent_id=agent_id,
        bench_version=bench_version,
        seed=1,
        sha256="cd" * 32,
        run_size="full",
    )


def _agent_payment(agent: Agent) -> EvaluationPayment:
    return EvaluationPayment(
        block_hash="0x" + uuid4().hex * 2,
        extrinsic_index=1,
        agent_id=agent.agent_id,
        miner_hotkey=agent.miner_hotkey,
        miner_coldkey="ck",
        amount_rao=500_000_000,
        dest_address="5Treasury",
        timestamp=agent.created_at,
    )


async def _paid_agent(
    session: AsyncSession,
    name: str,
    *,
    status: AgentStatus,
    created_at: datetime,
    bench_version: int,
) -> UUID:
    """A paid submission; ``evaluating`` rows carry everything a lease needs."""
    leasable = status == AgentStatus.EVALUATING
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey=f"hk-{name}",
        name=name,
        version=1,
        sha256=uuid4().hex * 2,
        status=status,
        created_at=created_at,
        **(_SCREENED if leasable else {}),
    )
    session.add(agent)
    await session.flush()
    session.add(_agent_payment(agent))
    if leasable:
        session.add(_dataset(agent.agent_id, bench_version))
    await session.flush()
    return agent.agent_id


async def _generator(
    session: AsyncSession, name: str, *, now: datetime, paid: bool = True, **fields: Any
) -> None:
    data, sha = _make_tar_gz({"gen.go": f"package {name}\n"})
    submission_id = uuid4()
    session.add(
        GeneratorSubmission(
            **{
                "submission_id": submission_id,
                "miner_hotkey": f"hk-gen-{name}",
                "owner_key": f"coldkey:ck-gen-{name}",
                "source_sha256": sha,
                "tree_sha256": hashlib.sha256(name.encode()).hexdigest(),
                "source_bytes": data,
                "size_bytes": len(data),
                "module": f"example.com/gen/{name}",
                "go_version": "1.23",
                "file_count": 1,
                "status": "active",
                "next_run_at": now,
                "submitted_at": now,
                "updated_at": now,
                **fields,
            }
        )
    )
    await session.flush()
    if paid:
        session.add(
            GeneratorSubmissionPayment(
                block_hash="0x" + uuid4().hex * 2,
                extrinsic_index=1,
                submission_id=submission_id,
                miner_hotkey=f"hk-gen-{name}",
                miner_coldkey="ck-gen",
                amount_rao=250_000_000,
                dest_address="5Treasury",
                timestamp=now,
            )
        )


def _ticket(
    agent_id: UUID,
    index: int,
    *,
    status: TicketStatus,
    now: datetime,
    bench_version: int,
) -> ValidatorTicket:
    return ValidatorTicket(
        agent_id=agent_id,
        validator_hotkey=f"val-{index}",
        slot_id="slot-0",
        status=status,
        issued_at=now - timedelta(hours=1),
        deadline=now + timedelta(hours=1),
        bench_version=bench_version,
        attempt_count=1,
    )


async def _activate_bench(
    session: AsyncSession, *, bench_version: int, opened_at: datetime
) -> BenchmarkRollout:
    rollout = BenchmarkRollout(
        rollout_id=uuid4(),
        from_version=bench_version - 1,
        desired_version=bench_version,
        status="activated",
        cohort_size=5,
        created_at=opened_at,
        activated_at=opened_at + timedelta(hours=1),
    )
    session.add(rollout)
    await session.flush()
    return rollout


# ---------------------------------------------------------------------------
# Fixed Infra Cost Schedule CRUD & CAS tests
# ---------------------------------------------------------------------------


async def test_infra_cost_schedule_crud_cas_and_validation(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)

    # Requires admin auth
    assert (await client.get("/api/v1/admin/popi/infra-costs")).status_code == 401

    # Initial unconfigured state
    init_resp = await client.get(
        "/api/v1/admin/popi/infra-costs", headers=ADMIN_HEADERS
    )
    assert init_resp.status_code == 200, init_resp.text
    init_body = init_resp.json()
    assert init_body["configured"] is False
    assert init_body["revision"] == 0
    assert init_body["items"] == []
    assert init_body["monthly_total_usd_micros"] == 0
    assert init_body["confirmation_hint"] == INFRA_COST_CONFIRMATION

    # Wrong confirmation phrase rejected with 400
    bad_phrase = await client.put(
        "/api/v1/admin/popi/infra-costs",
        headers=ADMIN_HEADERS,
        json={
            "expected_revision": 0,
            "items": [],
            "reason": "Seed initial fixed infrastructure costs",
            "actor": "peyton@heyditto.ai",
            "confirmation": "WRONG PHRASE",
        },
    )
    assert bad_phrase.status_code == 400

    # Duplicate item keys rejected with 422
    dup_resp = await client.put(
        "/api/v1/admin/popi/infra-costs",
        headers=ADMIN_HEADERS,
        json={
            "expected_revision": 0,
            "items": [
                {
                    "key": "hetzner_screeners",
                    "label": "Hetzner A",
                    "category": "screener",
                    "monthly_usd_micros": 100_000_000,
                },
                {
                    "key": "hetzner_screeners",
                    "label": "Hetzner B",
                    "category": "screener",
                    "monthly_usd_micros": 200_000_000,
                },
            ],
            "reason": "Duplicate keys must fail",
            "actor": "peyton@heyditto.ai",
            "confirmation": INFRA_COST_CONFIRMATION,
        },
    )
    assert dup_resp.status_code == 422

    # Valid update sets revision 1 and computes monthly total over active items only
    put_resp = await client.put(
        "/api/v1/admin/popi/infra-costs",
        headers=ADMIN_HEADERS,
        json={
            "expected_revision": 0,
            "items": [
                {
                    "key": "hetzner_screeners",
                    "label": "Hetzner Screener Fleet",
                    "category": "screener",
                    "monthly_usd_micros": 600_000_000,
                    "active": True,
                },
                {
                    "key": "cloud_sql_postgres",
                    "label": "Cloud SQL Postgres",
                    "category": "database",
                    "monthly_usd_micros": 300_000_000,
                    "active": True,
                },
                {
                    "key": "retired_node",
                    "label": "Decommissioned Box",
                    "category": "validator",
                    "monthly_usd_micros": 999_000_000,
                    "active": False,
                },
            ],
            "reason": "Configure initial monthly SN118 infra schedule",
            "actor": "peyton@heyditto.ai",
            "confirmation": INFRA_COST_CONFIRMATION,
        },
    )
    assert put_resp.status_code == 200, put_resp.text
    updated = put_resp.json()
    assert updated["configured"] is True
    assert updated["revision"] == 1
    assert updated["monthly_total_usd_micros"] == 900_000_000
    assert updated["updated_by"] == "peyton@heyditto.ai"
    assert len(updated["recent_revisions"]) == 1
    assert updated["recent_revisions"][0]["revision"] == 1

    # Stale expected_revision fails CAS with 409
    stale_resp = await client.put(
        "/api/v1/admin/popi/infra-costs",
        headers=ADMIN_HEADERS,
        json={
            "expected_revision": 0,
            "items": [],
            "reason": "Stale CAS should fail cleanly",
            "actor": "peyton@heyditto.ai",
            "confirmation": INFRA_COST_CONFIRMATION,
        },
    )
    assert stale_resp.status_code == 409


# ---------------------------------------------------------------------------
# Unified GET /api/v1/admin/popi/economics tests
# ---------------------------------------------------------------------------


async def test_popi_economics_end_to_end_math_and_graceful_fallbacks(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    enforced_at = now - timedelta(hours=12)

    async with session_maker() as session, session.begin():
        await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=0,
                settings=PopiSettingsValues(mode="enforce"),
                reason="Enforce PoPI for economics test",
                actor="peyton@heyditto.ai",
                confirmation=popi_settings_confirmation("enforce"),
            ),
            now=enforced_at,
        )
        bench_v = await active_bench_version(session)

        # Configure 50% buyback-burn effective before the window
        session.add(
            SubmissionFeeBuybackRevision(
                parent_revision=0,
                mode="enforce",
                buyback_burn_bps=5000,
                burn_action="burn_alpha",
                include_readmissions=True,
                actor="peyton@heyditto.ai",
                reason="50% submission fee burn",
                created_at=enforced_at - timedelta(hours=1),
            )
        )

        # Agent 1 (scored in window, paid 1.0 TAO = 1e9 rao)
        agent_scored = Agent(
            agent_id=uuid4(),
            miner_hotkey="hk-scored",
            name="scored-agent",
            version=1,
            sha256=SHA_A,
            status=AgentStatus.SCORED,
            created_at=enforced_at + timedelta(hours=1),
        )
        # Agent 2 (in-flight evaluating, paid 0.5 TAO = 5e8 rao -> deferred liability)
        agent_inflight = Agent(
            agent_id=uuid4(),
            miner_hotkey="hk-inflight",
            name="inflight-agent",
            version=1,
            sha256=SHA_B,
            status=AgentStatus.EVALUATING,
            created_at=enforced_at + timedelta(hours=2),
            **_SCREENED,
        )
        # Pre-PoPI historical scored agent (for pre-vs-post daily comparison)
        agent_pre = Agent(
            agent_id=uuid4(),
            miner_hotkey="hk-pre",
            name="pre-popi-agent",
            version=1,
            sha256="c" * 64,
            status=AgentStatus.SCORED,
            created_at=enforced_at - timedelta(days=2),
        )
        session.add_all([agent_scored, agent_inflight, agent_pre])
        await session.flush()
        session.add(_dataset(agent_inflight.agent_id, bench_v))

        # Generator unscored submission (paid 0.25 TAO -> deferred liability)
        gen_unscored_id = uuid4()
        gen_tar, gen_sha = _make_tar_gz({"gen.go": "package gen\n"})
        session.add(
            GeneratorSubmission(
                submission_id=gen_unscored_id,
                miner_hotkey="hk-gen",
                owner_key="coldkey:ck-gen",
                source_sha256=gen_sha,
                tree_sha256=hashlib.sha256(b"tree-gen").hexdigest(),
                source_bytes=gen_tar,
                size_bytes=len(gen_tar),
                module="example.com/gen/unscored",
                go_version="1.23",
                file_count=1,
                status="active",
                next_run_at=now,
                submitted_at=enforced_at + timedelta(hours=3),
                updated_at=enforced_at + timedelta(hours=3),
                round_score=None,
            )
        )
        # Payments in window:
        # - agent_scored: 1.0 TAO + agent_inflight: 0.5 TAO = 1.5 TAO
        # - generator: 0.25 TAO
        # - fresh admitted readmission: 0.25 TAO
        # - credited readmission: 10.0 TAO (must NOT be double-counted!)
        # Total gross = 2.0 TAO = 2_000_000_000 rao.
        session.add_all(
            [
                EvaluationPayment(
                    block_hash="0x" + "1" * 64,
                    extrinsic_index=1,
                    agent_id=agent_scored.agent_id,
                    miner_hotkey="hk-scored",
                    miner_coldkey="ck-scored",
                    amount_rao=1_000_000_000,
                    dest_address="5Treasury",
                    timestamp=enforced_at + timedelta(hours=1),
                ),
                EvaluationPayment(
                    block_hash="0x" + "2" * 64,
                    extrinsic_index=1,
                    agent_id=agent_inflight.agent_id,
                    miner_hotkey="hk-inflight",
                    miner_coldkey="ck-inflight",
                    amount_rao=500_000_000,
                    dest_address="5Treasury",
                    timestamp=enforced_at + timedelta(hours=2),
                ),
                GeneratorSubmissionPayment(
                    block_hash="0x" + "3" * 64,
                    extrinsic_index=1,
                    submission_id=gen_unscored_id,
                    miner_hotkey="hk-gen",
                    miner_coldkey="ck-gen",
                    amount_rao=250_000_000,
                    dest_address="5Treasury",
                    timestamp=enforced_at + timedelta(hours=3),
                ),
                ReadmissionPayment(
                    block_hash="0x" + "4" * 64,
                    extrinsic_index=1,
                    agent_id=agent_scored.agent_id,
                    bench_version=bench_v,
                    miner_hotkey="hk-scored",
                    miner_coldkey="ck-scored",
                    amount_rao=250_000_000,
                    dest_address="5Treasury",
                    timestamp=enforced_at + timedelta(hours=4),
                    funding="fresh",
                    outcome="admitted",
                ),
                ReadmissionPayment(
                    block_hash="0x" + "5" * 64,
                    extrinsic_index=1,
                    agent_id=agent_scored.agent_id,
                    bench_version=bench_v,
                    miner_hotkey="hk-scored",
                    miner_coldkey="ck-scored",
                    amount_rao=10_000_000_000,
                    dest_address="5Treasury",
                    timestamp=enforced_at + timedelta(hours=4),
                    funding="fresh",
                    outcome="credited",
                    refusal_reason="already_admitted",
                ),
            ]
        )

        # Post-PoPI grant (in window) + Pre-PoPI grant (2 days prior)
        ticket_post = ValidatorTicket(
            agent_id=agent_scored.agent_id,
            validator_hotkey="val-1",
            slot_id="slot-0",
            status=TicketStatus.ISSUED,
            issued_at=enforced_at + timedelta(hours=1),
            deadline=enforced_at + timedelta(hours=2),
            bench_version=bench_v,
            attempt_count=1,
        )
        ticket_pre = ValidatorTicket(
            agent_id=agent_pre.agent_id,
            validator_hotkey="val-1",
            slot_id="slot-1",
            status=TicketStatus.ISSUED,
            issued_at=enforced_at - timedelta(days=2),
            deadline=enforced_at - timedelta(days=2) + timedelta(hours=1),
            bench_version=bench_v,
            attempt_count=1,
        )
        session.add_all([ticket_post, ticket_pre])
        await session.flush()

        # Post-PoPI grant: chat=10M, emb=2M, dec=3M, seed=50M (miner_ditto_balance!)
        # Platform actual = 15_000_000 ($15.00), miner_paid_seed = 50_000_000 ($50.00)
        session.add(
            InferenceGrant(
                grant_id=uuid4(),
                agent_id=agent_scored.agent_id,
                bench_version=bench_v,
                validator_hotkey="val-1",
                slot_id="slot-0",
                ticket_deadline=ticket_post.deadline,
                status="revoked",
                bearer_digest=None,
                broker_public_key=None,
                generation=1,
                allowed_models=["m"],
                route_provider="p",
                route_profile="rp",
                request_budget=100,
                token_budget=100_000,
                embedding_model="e",
                embedding_profile="ep",
                embedding_provider="p",
                embedding_dimensions=768,
                embedding_request_budget=100,
                embedding_token_budget=100_000,
                request_count=10,
                prompt_tokens=1_000,
                completion_tokens=200,
                cost_microusd=10_000_000,
                embedding_request_count=4,
                embedding_tokens=800,
                embedding_cost_microusd=2_000_000,
                decision_request_count=2,
                decision_tokens=250,
                decision_cost_microusd=3_000_000,
                seed_request_count=5,
                seed_prompt_tokens=500,
                seed_completion_tokens=100,
                seed_cost_microusd=50_000_000,
                seed_billing_mode="miner_ditto_balance",
                ledger_cost_microusd=70_000_000,
                expires_at=ticket_post.deadline,
                created_at=enforced_at + timedelta(hours=2),
            )
        )
        # Pre-PoPI grant: 700M over 7d = 100M/day
        session.add(
            InferenceGrant(
                grant_id=uuid4(),
                agent_id=agent_pre.agent_id,
                bench_version=bench_v,
                validator_hotkey="val-1",
                slot_id="slot-1",
                ticket_deadline=ticket_pre.deadline,
                status="revoked",
                bearer_digest=None,
                broker_public_key=None,
                generation=1,
                allowed_models=["m"],
                route_provider="p",
                route_profile="rp",
                request_budget=100,
                token_budget=100_000,
                embedding_model="e",
                embedding_profile="ep",
                embedding_provider="p",
                embedding_dimensions=768,
                embedding_request_budget=100,
                embedding_token_budget=100_000,
                request_count=50,
                cost_microusd=700_000_000,
                expires_at=ticket_pre.deadline,
                created_at=enforced_at - timedelta(days=2),
            )
        )

        # Council evaluations in window:
        # 1) hosted_openrouter metered ($2.00 = 2_000_000 microusd)
        # 2) manual_local ($0 cloud cash spend even if vote reports $0.50 notional)
        # 3) legacy unmetered row (council_unmetered_votes=1)
        session.add_all(
            [
                PopiEvaluation(
                    evaluation_id=uuid4(),
                    track="agent",
                    submission_id=str(agent_scored.agent_id),
                    miner_coldkey="ck-scored",
                    miner_hotkey="hk-scored",
                    source_sha256=SHA_A,
                    stage1_gate_passed=True,
                    stage1_score=0.85,
                    council_status="accepted",
                    council_votes_json=[
                        {
                            "model_family": "gemini",
                            "model_id": "google/gemini-4-neon",
                            "verdict": "accept",
                            "novelty": 4,
                            "generalizability": 4,
                            "product_fit": 5,
                            "impact_tier": "T2",
                            "rationale": "Good.",
                            "prompt_tokens": 10_000,
                            "completion_tokens": 1_000,
                            "reasoning_tokens": 300,
                            "cost_microusd": 1_200_000,
                            "cost_source": "provider_usage_cost",
                            "billing_mode": "hosted_openrouter",
                        },
                        {
                            "model_family": "openai",
                            "model_id": "openai/gpt-6.1-sol",
                            "verdict": "accept",
                            "novelty": 4,
                            "generalizability": 4,
                            "product_fit": 4,
                            "impact_tier": "T2",
                            "rationale": "Good.",
                            "prompt_tokens": 9_000,
                            "completion_tokens": 900,
                            "reasoning_tokens": 200,
                            "cost_microusd": 800_000,
                            "cost_source": "rate_card_estimate",
                            "billing_mode": "hosted_openrouter",
                        },
                    ],
                    council_prompt_tokens=19_000,
                    council_completion_tokens=1_900,
                    council_reasoning_tokens=500,
                    council_cost_microusd=2_000_000,
                    council_billing_mode="hosted_openrouter",
                    council_metered_votes=2,
                    council_unmetered_votes=0,
                    recorded_by="popi-council-loop",
                    evaluated_at=enforced_at + timedelta(hours=3),
                ),
                PopiEvaluation(
                    evaluation_id=uuid4(),
                    track="agent",
                    submission_id=str(uuid4()),
                    miner_coldkey="ck-manual",
                    miner_hotkey="hk-manual",
                    source_sha256="d" * 64,
                    stage1_gate_passed=True,
                    stage1_score=0.81,
                    council_status="accepted",
                    council_votes_json=[
                        {
                            "model_family": "anthropic",
                            "model_id": "claude-opus-4.6",
                            "verdict": "accept",
                            "novelty": 4,
                            "generalizability": 4,
                            "product_fit": 4,
                            "impact_tier": "T1",
                            "rationale": "Desktop T3 review.",
                            "cost_microusd": 500_000,
                            "cost_source": "manual_local",
                            "billing_mode": "manual_local",
                        }
                    ],
                    council_cost_microusd=500_000,
                    council_billing_mode="manual_local",
                    council_metered_votes=1,
                    council_unmetered_votes=0,
                    recorded_by="peyton@heyditto.ai",
                    evaluated_at=enforced_at + timedelta(hours=4),
                ),
                PopiEvaluation(
                    evaluation_id=uuid4(),
                    track="agent",
                    submission_id=str(uuid4()),
                    miner_coldkey="ck-legacy",
                    miner_hotkey="hk-legacy",
                    source_sha256="e" * 64,
                    stage1_gate_passed=True,
                    stage1_score=0.79,
                    council_status="rejected",
                    rejection_code="NO_MATERIAL_NOVELTY",
                    council_votes_json=[
                        {
                            "model_family": "gemini",
                            "model_id": "google/gemini-4-neon",
                            "verdict": "reject",
                            "novelty": 2,
                            "generalizability": 2,
                            "product_fit": 2,
                            "rationale": "Legacy unmetered.",
                        }
                    ],
                    council_billing_mode=None,
                    council_metered_votes=0,
                    council_unmetered_votes=1,
                    recorded_by="popi-council-loop",
                    evaluated_at=enforced_at + timedelta(hours=5),
                ),
            ]
        )

        # Cathedral lease + attestation: 3e9 nano-USD = 3_000_000 micro-USD ($3.00)
        cathedral_lease_id = f"cel_{uuid4().hex}"
        session.add(
            CathedralEvalLease(
                lease_id=cathedral_lease_id,
                nonce_hex=uuid4().hex + uuid4().hex,
                agent_id=agent_scored.agent_id,
                miner_hotkey="hk-scored",
                screened_image_sha256="1" * 64,
                bench_version=bench_v,
                seed=1,
                seed_scope="canonical",
                replicate=0,
                issued_at=int((enforced_at + timedelta(hours=2)).timestamp()),
                deadline=int((enforced_at + timedelta(hours=4)).timestamp()),
                runner_policy_digest="2" * 64,
                runner_policy={},
                weight_eligible=True,
                status="verified",
                purpose="cutover",
                worker_id="worker-1",
                runner_hotkey=f"cathedral-runner:{cathedral_lease_id}",
            )
        )
        await session.flush()
        session.add(
            CathedralEvalAttestation(
                lease_id=cathedral_lease_id,
                agent_id=agent_scored.agent_id,
                bench_version=bench_v,
                purpose="cutover",
                bundle_sha256="f" * 64,
                bundle={"ok": True},
                platform_verdict="verified",
                verifier_package_version="1.0.0",
                cost_nano_usd=3_000_000_000,
                created_at=enforced_at + timedelta(hours=3),
            )
        )

    # 2. Query with live_spot oracle = $400/TAO and unconfigured fixed infra
    _install(app, session_maker, oracle=_StubPriceOracle(Decimal("400.00")))
    resp = await client.get(
        "/api/v1/admin/popi/economics?window=since_popi_enforce",
        headers=ADMIN_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    econ = resp.json()

    # Window resolved from popi_settings_audit enforce transition
    assert econ["window"] == "since_popi_enforce"
    assert econ["popi_enforced_at"] is not None
    assert econ["tao_usd"] == pytest.approx(400.0)
    assert econ["tao_usd_source"] == "live_spot"

    # Revenue: 2.0 TAO gross ($800 = 800_000_000 microusd).
    # Buyback applies to evaluation_payments (1.5 TAO) + fresh readmissions (0.25 TAO)
    # = 1.75 TAO * 50% = 0.875 TAO (875_000_000 rao); generator fees (0.25 TAO) are
    # 100% retained.
    # Net retained = 1.125 TAO (1_125_000_000 rao = $450 at $400/TAO).
    rev = econ["fee_revenue"]
    assert rev["agent_uploads_count"] == 2
    assert rev["agent_uploads_rao"] == 1_500_000_000
    assert rev["generator_uploads_count"] == 1
    assert rev["generator_uploads_rao"] == 250_000_000
    assert rev["readmissions_count"] == 1  # credited row excluded!
    assert rev["readmissions_rao"] == 250_000_000
    assert rev["total_fees_rao"] == 2_000_000_000
    assert rev["total_fees_usd_micros"] == 800_000_000
    assert rev["buyback_obligation_rao"] == 875_000_000
    assert rev["net_retained_fees_rao"] == 1_125_000_000
    assert rev["net_retained_fees_usd_micros"] == 450_000_000

    # Variable costs:
    # - hosted inference platform actual = $15 (15M), miner seed = $50 (50M)
    # - council cash = $2 (2_000_000); manual_local $0.50 excluded from cash spend!
    # - cathedral = $3 (3_000_000)
    # Total variable actual = $20 (20_000_000)
    vc = econ["variable_costs"]
    assert vc["hosted_inference"]["platform_actual_cost_microusd"] == 15_000_000
    assert vc["hosted_inference"]["miner_paid_seed_cost_microusd"] == 50_000_000
    assert vc["hosted_inference"]["ledger_cost_microusd"] == 70_000_000
    assert vc["council_llm"]["cash_cost_microusd"] == 2_000_000
    assert vc["council_llm"]["total_cost_microusd"] == 2_500_000
    assert vc["council_llm"]["metered_votes"] == 3
    assert vc["council_llm"]["unmetered_votes"] == 1
    assert vc["cathedral_eval"]["accepted_bundles_count"] == 1
    assert vc["cathedral_eval"]["total_cost_microusd"] == 3_000_000
    assert vc["total_variable_cost_actual_microusd"] == 20_000_000

    # Variable profit: $450 - $20 = $430 (430M), margin = round(430/450 * 1e4) = 9556
    vp = econ["variable_profit"]
    assert vp["variable_profit_actual_usd_micros"] == 430_000_000
    assert vp["variable_margin_actual_bps"] == 9556

    # Fixed infra unconfigured -> net profit warns excludes_unconfigured_fixed_infra
    assert econ["fixed_infra"]["configured"] is False
    assert econ["net_profit"]["excludes_unconfigured_fixed_infra"] is True
    assert econ["net_profit"]["net_profit_actual_usd_micros"] == 430_000_000

    # Deferred liability: 1 in-flight paid agent + 1 unscored paid generator
    dl = econ["deferred_liability"]
    assert dl["paid_unscored_agents_count"] == 1
    assert dl["paid_unscored_generators_count"] == 1
    assert dl["agent_median_cost_microusd"] == 15_000_000
    assert dl["estimated_agent_liability_microusd"] == 15_000_000

    # Pre vs Post PoPI daily run-rate comparison:
    # Pre-PoPI 7d: 700M / 7 = 100M/day. Post-PoPI 12h: 15M / 0.5 = 30M/day (-70%)
    cmp = econ["pre_vs_post_popi"]
    assert cmp["available"] is True
    assert cmp["pre_popi"]["daily_hosted_inference_actual_microusd"] == 100_000_000
    assert cmp["post_popi"]["daily_hosted_inference_actual_microusd"] == pytest.approx(
        30_000_000, rel=0.05
    )
    assert cmp["daily_hosted_inference_actual_pct_change"] is not None
    assert cmp["daily_hosted_inference_actual_pct_change"] < -60.0

    # 3. Configure fixed infra ($600/mo = $20/day -> ~$10 prorated over 12h)
    put_resp = await client.put(
        "/api/v1/admin/popi/infra-costs",
        headers=ADMIN_HEADERS,
        json={
            "expected_revision": 0,
            "items": [
                {
                    "key": "infra_total",
                    "label": "Total Fixed Infra",
                    "category": "platform",
                    "monthly_usd_micros": 600_000_000,
                    "active": True,
                }
            ],
            "reason": "Configure fixed infra for net profit test",
            "actor": "peyton@heyditto.ai",
            "confirmation": INFRA_COST_CONFIRMATION,
        },
    )
    assert put_resp.status_code == 200, put_resp.text

    # Query with operator_override tao_usd=500 -> gross $1000, net 1.125 TAO = $562.50
    override_resp = await client.get(
        "/api/v1/admin/popi/economics?window=since_popi_enforce&tao_usd=500",
        headers=ADMIN_HEADERS,
    )
    assert override_resp.status_code == 200, override_resp.text
    ov = override_resp.json()
    assert ov["tao_usd_source"] == "operator_override"
    assert ov["fee_revenue"]["net_retained_fees_usd_micros"] == 562_500_000
    assert ov["fixed_infra"]["configured"] is True
    assert ov["net_profit"]["excludes_unconfigured_fixed_infra"] is False
    # Fixed infra prorated for ~12h is ~10_000_000 ($10)
    assert ov["fixed_infra"]["prorated_window_usd_micros"] == pytest.approx(
        10_000_000, rel=0.05
    )
    assert ov["net_profit"]["net_profit_actual_usd_micros"] == pytest.approx(
        532_500_000, rel=0.05
    )

    # 4. Graceful degradation when PriceOracle fails -> USD revenue/profit null.
    _install(
        app,
        session_maker,
        oracle=_StubPriceOracle(RuntimeError("CoinGecko 503")),
    )
    degraded_resp = await client.get(
        "/api/v1/admin/popi/economics?window=24h",
        headers=ADMIN_HEADERS,
    )
    assert degraded_resp.status_code == 200, degraded_resp.text
    deg = degraded_resp.json()
    assert deg["tao_usd"] is None
    assert deg["tao_usd_source"] == "unavailable"
    assert deg["fee_revenue"]["total_fees_rao"] == 2_000_000_000
    assert deg["fee_revenue"]["total_fees_usd_micros"] is None
    assert deg["variable_profit"]["variable_profit_actual_usd_micros"] is None
    assert deg["net_profit"]["net_profit_actual_usd_micros"] is None
    assert deg["variable_costs"]["total_variable_cost_actual_microusd"] == 20_000_000


async def test_popi_economics_since_popi_enforce_falls_back_to_24h_when_never_enforced(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker, oracle=_StubPriceOracle(Decimal("350.00")))
    resp = await client.get(
        "/api/v1/admin/popi/economics?window=since_popi_enforce",
        headers=ADMIN_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["popi_enforced_at"] is None
    assert body["window_hours"] == pytest.approx(24.0, rel=0.01)


# ---------------------------------------------------------------------------
# Pending Candidates Feed & Manual Local Evaluation Recording tests
# ---------------------------------------------------------------------------


async def test_pending_candidates_feed_and_manual_local_evaluation_recording(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker, oracle=_StubPriceOracle(Decimal("400.00")))
    now = datetime.now(UTC)

    async with session_maker() as session, session.begin():
        await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=0,
                settings=PopiSettingsValues(
                    mode="enforce",
                    council_loop_enabled=False,
                    agent_gate_quality_floor=0.70,
                    generator_gate_discrimination_floor=0.15,
                    agent_stage1_quorum=1,
                ),
                reason="Desktop T3 Code PoPI council mode",
                actor="peyton@heyditto.ai",
                confirmation=popi_settings_confirmation("enforce"),
            ),
            now=now - timedelta(hours=2),
        )
        bench_v = await active_bench_version(session)

        # Qualifying agent (no active evaluation yet)
        agent_pending = Agent(
            agent_id=uuid4(),
            miner_hotkey="hk-agent-pending",
            name="desktop-review-agent",
            version=3,
            sha256=SHA_A,
            size_bytes=512,
            status=AgentStatus.SCORED,
            shadow=False,
            created_at=now - timedelta(hours=1),
        )
        session.add(agent_pending)
        await session.flush()
        session.add(
            EvaluationPayment(
                block_hash="0x" + "a" * 64,
                extrinsic_index=0,
                agent_id=agent_pending.agent_id,
                miner_hotkey="hk-agent-pending",
                miner_coldkey="ck-agent-pending",
                amount_rao=1_000_000_000,
                dest_address="5Treasury",
                timestamp=now - timedelta(hours=1),
            )
        )
        session.add(
            Score(
                agent_id=agent_pending.agent_id,
                validator_hotkey="val-1",
                bench_version=bench_v,
                run_id="run-pending-1",
                seed=101,
                composite=0.86,
                tool_mean=0.86,
                memory_mean=0.86,
                median_ms=200,
                n=114,
                generated_at=now - timedelta(minutes=30),
                created_at=now - timedelta(minutes=30),
                updated_at=now - timedelta(minutes=30),
            )
        )

        # Superseded prior evaluation for agent_pending -> prior_superseded_ids.
        prior_ev_id = uuid4()
        session.add(
            PopiEvaluation(
                evaluation_id=prior_ev_id,
                track="agent",
                submission_id=str(agent_pending.agent_id),
                miner_coldkey="ck-agent-pending",
                miner_hotkey="hk-agent-pending",
                source_sha256=SHA_A,
                stage1_gate_passed=True,
                stage1_score=0.86,
                council_status="needs_human_review",
                council_votes_json=[],
                recorded_by="popi-council-loop",
                evaluated_at=now - timedelta(minutes=20),
                superseded_at=now - timedelta(minutes=10),
                superseded_by="peyton@heyditto.ai",
                superseded_reason="Retry via desktop T3 council",
            )
        )

        # Qualifying generator (no active evaluation yet)
        gen_pending_id = uuid4()
        gen_tar, gen_sha = _make_tar_gz({"gen.go": "package gen\n"})
        session.add(
            GeneratorSubmission(
                submission_id=gen_pending_id,
                miner_hotkey="hk-gen-pending",
                owner_key="coldkey:ck-gen-pending",
                source_sha256=gen_sha,
                tree_sha256=hashlib.sha256(b"tree-pending").hexdigest(),
                source_bytes=gen_tar,
                size_bytes=len(gen_tar),
                module="example.com/miner/temporal-gen",
                go_version="1.23",
                file_count=1,
                status="active",
                next_run_at=now - timedelta(minutes=15),
                submitted_at=now - timedelta(hours=1),
                updated_at=now - timedelta(minutes=15),
                public_default=False,
                round_score=0.33,
                round_scored_index=1,
            )
        )

    # 1. Fetch pending candidates across both tracks
    cand_resp = await client.get(
        "/api/v1/admin/popi/pending-candidates",
        headers=ADMIN_HEADERS,
    )
    assert cand_resp.status_code == 200, cand_resp.text
    cand_body = cand_resp.json()
    assert cand_body["mode"] == "enforce"
    assert cand_body["council_loop_enabled"] is False
    assert cand_body["count"] == 2
    by_track = {item["track"]: item for item in cand_body["items"]}
    assert set(by_track) == {"agent", "generator"}

    agent_cand = by_track["agent"]
    assert agent_cand["submission_id"] == str(agent_pending.agent_id)
    assert agent_cand["miner_coldkey"] == "ck-agent-pending"
    assert agent_cand["miner_hotkey"] == "hk-agent-pending"
    assert agent_cand["source_sha256"] == SHA_A
    assert agent_cand["stage1_score"] == pytest.approx(0.86)
    assert agent_cand["agent_name"] == "desktop-review-agent"
    assert agent_cand["agent_version"] == 3
    assert agent_cand["is_retry"] is True
    assert agent_cand["prior_superseded_evaluation_ids"] == [str(prior_ev_id)]

    gen_cand = by_track["generator"]
    assert gen_cand["submission_id"] == str(gen_pending_id)
    assert gen_cand["miner_coldkey"] == "ck-gen-pending"
    assert gen_cand["generator_module"] == "example.com/miner/temporal-gen"
    assert gen_cand["stage1_score"] == pytest.approx(0.33)
    assert gen_cand["is_retry"] is False
    assert gen_cand["prior_superseded_evaluation_ids"] == []

    # Track filter works
    agent_only = await client.get(
        "/api/v1/admin/popi/pending-candidates?track=agent",
        headers=ADMIN_HEADERS,
    )
    assert agent_only.status_code == 200
    assert agent_only.json()["count"] == 1
    assert agent_only.json()["items"][0]["track"] == "agent"

    # 2. Record manual desktop T3 Code evaluation WITHOUT passing council_billing_mode:
    # must default to "manual_local" ($0 cloud cash) and remove candidate from feed.
    rec_resp = await client.post(
        "/api/v1/admin/popi/evaluations",
        headers=ADMIN_HEADERS,
        json={
            "track": "agent",
            "submission_id": str(agent_pending.agent_id),
            "miner_coldkey": "ck-agent-pending",
            "miner_hotkey": "hk-agent-pending",
            "source_sha256": SHA_A,
            "stage1_gate_passed": True,
            "stage1_score": 0.86,
            "council_votes": [
                {
                    "model_family": "openai",
                    "model_id": "gpt-6.1-sol",
                    "verdict": "accept",
                    "novelty": 4,
                    "generalizability": 4,
                    "product_fit": 5,
                    "impact_tier": "T2",
                    "rationale": "Strong generalizable retrieval improvement.",
                    "prompt_tokens": 11_000,
                    "completion_tokens": 900,
                    "cost_microusd": 0,
                },
                {
                    "model_family": "anthropic",
                    "model_id": "claude-opus-4.6",
                    "verdict": "accept",
                    "novelty": 4,
                    "generalizability": 5,
                    "product_fit": 4,
                    "impact_tier": "T2",
                    "rationale": "Clean generalizable improvement.",
                    "prompt_tokens": 10_500,
                    "completion_tokens": 850,
                    "cost_microusd": 0,
                },
            ],
            "actor": "peyton@heyditto.ai",
        },
    )
    assert rec_resp.status_code == 201, rec_resp.text
    rec_row = rec_resp.json()
    assert rec_row["council_billing_mode"] == "manual_local"
    assert rec_row["council_prompt_tokens"] == 21_500
    assert rec_row["council_completion_tokens"] == 1_750
    assert rec_row["council_cost_microusd"] == 0
    assert rec_row["council_metered_votes"] == 2
    assert rec_row["council_unmetered_votes"] == 0

    # Agent is no longer in pending-candidates
    after_resp = await client.get(
        "/api/v1/admin/popi/pending-candidates",
        headers=ADMIN_HEADERS,
    )
    assert after_resp.status_code == 200
    assert after_resp.json()["count"] == 1
    assert after_resp.json()["items"][0]["track"] == "generator"

    # Economics tags it as manual_local with $0 cloud cash spend
    econ_resp = await client.get(
        "/api/v1/admin/popi/economics?window=24h",
        headers=ADMIN_HEADERS,
    )
    assert econ_resp.status_code == 200
    council_econ = econ_resp.json()["variable_costs"]["council_llm"]
    assert council_econ["cash_cost_microusd"] == 0
    assert council_econ["metered_votes"] == 2
    assert council_econ["unmetered_votes"] == 0
    manual_rows = [
        b
        for b in council_econ["by_billing_mode"]
        if b["billing_mode"] == "manual_local"
    ]
    assert len(manual_rows) == 1
    assert manual_rows[0]["votes"] == 2
    assert manual_rows[0]["cash_cost_microusd"] == 0


async def test_infra_cost_revisions_are_immutable_in_db(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """UPDATE, DELETE, and TRUNCATE on sn118_infra_cost_revisions are rejected."""
    _install(app, session_maker, oracle=_StubPriceOracle(Decimal("400.00")))
    put_resp = await client.put(
        "/api/v1/admin/popi/infra-costs",
        headers=ADMIN_HEADERS,
        json={
            "expected_revision": 0,
            "items": [
                {
                    "key": "hetzner_screeners",
                    "label": "Hetzner screeners",
                    "category": "screener",
                    "monthly_usd_micros": 100_000_000,
                    "active": True,
                }
            ],
            "configured": True,
            "reason": "Seed revision 1 to test DB immutability triggers",
            "actor": "peyton@heyditto.ai",
            "confirmation": INFRA_COST_CONFIRMATION,
        },
    )
    assert put_resp.status_code == 200, put_resp.text

    for sql in (
        (
            "UPDATE sn118_infra_cost_revisions "
            "SET reason = 'tampered reason' WHERE revision = 1"
        ),
        "DELETE FROM sn118_infra_cost_revisions WHERE revision = 1",
        "TRUNCATE sn118_infra_cost_revisions",
    ):
        with pytest.raises(DBAPIError, match="append-only"):
            async with session_maker() as s, s.begin():
                await s.execute(text(sql))


async def test_concurrent_first_infra_cost_updates_return_409_not_500(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Concurrent revision-0 updates serialize cleanly: one 200 and one 409."""
    _install(app, session_maker, oracle=_StubPriceOracle(Decimal("400.00")))
    body = {
        "expected_revision": 0,
        "items": [
            {
                "key": "platform_db",
                "label": "Cloud SQL Postgres",
                "category": "database",
                "monthly_usd_micros": 250_000_000,
                "active": True,
            }
        ],
        "configured": True,
        "reason": "Concurrent first-time fixed infra schedule update",
        "actor": "peyton@heyditto.ai",
        "confirmation": INFRA_COST_CONFIRMATION,
    }
    r1, r2 = await asyncio.gather(
        client.put("/api/v1/admin/popi/infra-costs", headers=ADMIN_HEADERS, json=body),
        client.put("/api/v1/admin/popi/infra-costs", headers=ADMIN_HEADERS, json=body),
    )
    assert sorted([r1.status_code, r2.status_code]) == [200, 409]


async def test_pending_candidates_cursor_pagination_and_bounded_superseded_history(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Cursor pagination does not skip candidates when earlier ones are evaluated,
    and prior_superseded_evaluation_ids is bounded per submission."""
    from ditto.api_server.popi_council_loop import (
        MAX_PRIOR_SUPERSEDED_IDS_PER_SUBMISSION,
    )

    _install(app, session_maker, oracle=_StubPriceOracle(Decimal("400.00")))
    now = datetime.now(UTC)
    async with session_maker() as s, s.begin():
        await popi_lane.apply_settings(
            s,
            PopiSettingsUpdate(
                expected_version=0,
                settings=PopiSettingsValues(
                    mode="enforce",
                    agent_stage1_quorum=1,
                    agent_gate_quality_floor=0.70,
                    generator_gate_discrimination_floor=0.15,
                    council_loop_enabled=False,
                ),
                reason="Test cursor stability and bounded superseded history",
                actor="peyton@heyditto.ai",
                confirmation=popi_settings_confirmation("enforce"),
            ),
            now=now - timedelta(hours=3),
        )
        gen_ids = [uuid4(), uuid4(), uuid4()]
        gen_shas: list[str] = []
        # Candidate 0 has 25 superseded evaluations (retry bucket = 0);
        # Candidates 1 & 2 are fresh (bucket = 1), ordered by updated_at ASC.
        for idx, gid in enumerate(gen_ids):
            gen_tar, gsha = _make_tar_gz({"gen.go": f"package gen // {idx}\n"})
            gen_shas.append(gsha)
            s.add(
                GeneratorSubmission(
                    submission_id=gid,
                    owner_key=f"coldkey:ck-cur-{idx}",
                    miner_hotkey=f"hk-cur-{idx}",
                    source_sha256=gsha,
                    tree_sha256=hashlib.sha256(f"tree-cur-{idx}".encode()).hexdigest(),
                    source_bytes=gen_tar,
                    size_bytes=len(gen_tar),
                    module=f"example.com/miner/cur-{idx}",
                    go_version="1.23",
                    file_count=1,
                    status="active",
                    next_run_at=now - timedelta(minutes=30 - idx * 5),
                    submitted_at=now - timedelta(hours=2),
                    updated_at=now - timedelta(minutes=30 - idx * 5),
                    public_default=False,
                    round_score=0.25 + idx * 0.05,
                    round_scored_index=1,
                )
            )
        superseded_ids_oldest_to_newest: list[str] = []
        for k in range(MAX_PRIOR_SUPERSEDED_IDS_PER_SUBMISSION + 5):
            ev_id = uuid4()
            superseded_ids_oldest_to_newest.append(str(ev_id))
            s.add(
                PopiEvaluation(
                    evaluation_id=ev_id,
                    track="generator",
                    submission_id=str(gen_ids[0]),
                    miner_coldkey="ck-cur-0",
                    miner_hotkey="hk-cur-0",
                    source_sha256=gen_shas[0],
                    stage1_gate_passed=True,
                    stage1_score=0.25,
                    council_status="needs_human_review",
                    council_votes_json=[],
                    gate_slice_eligible=False,
                    recorded_by="popi-council-loop",
                    evaluated_at=now - timedelta(minutes=100 - k),
                    superseded_at=now - timedelta(minutes=90 - k),
                    superseded_by="peyton@heyditto.ai",
                    superseded_reason=f"Retry #{k}",
                )
            )

    # Page 1 (limit=1) returns candidate 0 (retry) with bounded superseded IDs
    p1 = await client.get(
        "/api/v1/admin/popi/pending-candidates?limit=1",
        headers=ADMIN_HEADERS,
    )
    assert p1.status_code == 200, p1.text
    b1 = p1.json()
    assert b1["count"] == 1
    assert b1["has_more"] is True
    assert b1["next_cursor"]
    assert b1["items"][0]["submission_id"] == str(gen_ids[0])
    assert b1["items"][0]["is_retry"] is True
    expected_recent_20 = list(
        reversed(
            superseded_ids_oldest_to_newest[-MAX_PRIOR_SUPERSEDED_IDS_PER_SUBMISSION:]
        )
    )
    assert (
        len(b1["items"][0]["prior_superseded_evaluation_ids"])
        == MAX_PRIOR_SUPERSEDED_IDS_PER_SUBMISSION
    )
    assert b1["items"][0]["prior_superseded_evaluation_ids"] == expected_recent_20

    # Simulate council loop evaluating candidate 0 between page 1 and page 2!
    async with session_maker() as s, s.begin():
        s.add(
            PopiEvaluation(
                evaluation_id=uuid4(),
                track="generator",
                submission_id=str(gen_ids[0]),
                miner_coldkey="ck-cur-0",
                miner_hotkey="hk-cur-0",
                source_sha256=gen_shas[0],
                stage1_gate_passed=True,
                stage1_score=0.25,
                council_status="rejected",
                council_votes_json=[],
                gate_slice_eligible=False,
                recorded_by="popi-council-loop",
                evaluated_at=now,
            )
        )

    # Page 2 using next_cursor MUST return candidate 1 (not skip to candidate 2!)
    p2 = await client.get(
        f"/api/v1/admin/popi/pending-candidates?limit=1&cursor={b1['next_cursor']}",
        headers=ADMIN_HEADERS,
    )
    assert p2.status_code == 200, p2.text
    b2 = p2.json()
    assert b2["count"] == 1
    assert b2["has_more"] is True
    assert b2["next_cursor"]
    assert b2["items"][0]["submission_id"] == str(gen_ids[1])
    assert b2["items"][0]["is_retry"] is False

    # Evaluate candidate 1 before page 3 -> page 3 must still return candidate 2
    async with session_maker() as s, s.begin():
        s.add(
            PopiEvaluation(
                evaluation_id=uuid4(),
                track="generator",
                submission_id=str(gen_ids[1]),
                miner_coldkey="ck-cur-1",
                miner_hotkey="hk-cur-1",
                source_sha256=gen_shas[1],
                stage1_gate_passed=True,
                stage1_score=0.30,
                council_status="rejected",
                council_votes_json=[],
                gate_slice_eligible=False,
                recorded_by="popi-council-loop",
                evaluated_at=now,
            )
        )

    p3 = await client.get(
        f"/api/v1/admin/popi/pending-candidates?limit=1&cursor={b2['next_cursor']}",
        headers=ADMIN_HEADERS,
    )
    assert p3.status_code == 200, p3.text
    b3 = p3.json()
    assert b3["count"] == 1
    assert b3["has_more"] is False
    assert b3["next_cursor"] is None
    assert b3["items"][0]["submission_id"] == str(gen_ids[2])

    # Malformed cursor returns 400
    bad = await client.get(
        "/api/v1/admin/popi/pending-candidates?cursor=not-valid-base64!!!",
        headers=ADMIN_HEADERS,
    )
    assert bad.status_code == 400


# ---------------------------------------------------------------------------
# Deferred scoring liability
# ---------------------------------------------------------------------------

_ACTIVE_BENCH = 20


async def test_deferred_liability_counts_only_active_bench_work_validators_will_score(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    now = datetime.now(UTC)
    opened_at = now - timedelta(days=3)
    before, after = opened_at - timedelta(days=5), opened_at + timedelta(days=1)

    async with session_maker() as session, session.begin():
        rollout = await _activate_bench(
            session, bench_version=_ACTIVE_BENCH, opened_at=opened_at
        )

        async def paid(name: str, status: AgentStatus, at: datetime = after) -> UUID:
            return await _paid_agent(
                session,
                name,
                status=status,
                created_at=at,
                bench_version=_ACTIVE_BENCH,
            )

        # Owed: queued, leased, and still in screening.
        await paid("queued", AgentStatus.EVALUATING)
        leased = await paid("leased", AgentStatus.EVALUATING)
        session.add(
            _ticket(
                leased,
                0,
                status=TicketStatus.ISSUED,
                now=now,
                bench_version=_ACTIVE_BENCH,
            )
        )
        await paid("uploaded", AgentStatus.UPLOADED)
        await paid("screening", AgentStatus.SCREENING)

        # Prior-bench rows. The evaluating one even has an active-bench dataset
        # (a policy rescreen regenerates it), which does not admit it.
        await paid("old-uploaded", AgentStatus.UPLOADED, before)
        await paid("old-evaluating", AgentStatus.EVALUATING, before)

        # Held rows, by status and by an open hold record.
        await paid("quarantined", AgentStatus.QUARANTINED)
        await paid("copy-held", AgentStatus.ATH_PENDING_REVIEW)
        await paid("rejected", AgentStatus.REJECTED)
        open_quarantine = await paid("open-quarantine", AgentStatus.UPLOADED)
        attempt_id = uuid4()
        session.add(
            ScreeningAttempt(
                attempt_id=attempt_id,
                agent_id=open_quarantine,
                screener_hotkey="screener",
                policy_version=SCREENING_POLICY_VERSION,
                status="quarantined",
                started_at=after,
                deadline=after + timedelta(minutes=15),
                finished_at=after + timedelta(minutes=10),
            )
        )
        await session.flush()
        session.add(
            ScreeningQuarantine(
                quarantine_id=uuid4(),
                agent_id=open_quarantine,
                attempt_id=attempt_id,
                screener_hotkey="screener",
                policy_version=SCREENING_POLICY_VERSION,
                manifest_digest="ab" * 32,
                reason_code="source-review",
                status="active",
            )
        )
        open_review = await paid("open-copy-review", AgentStatus.EVALUATING)
        session.add(
            AthReview(
                review_id=uuid4(),
                agent_id=open_review,
                status="pending",
                original_policy_version=SCREENING_POLICY_VERSION,
                original_evidence={},
                algorithm_provenance={},
            )
        )

        # Withdrawn from the queue, and quorum already spent.
        withdrawn = await paid("withdrawn", AgentStatus.EVALUATING)
        session.add(
            ValidatorQueueWithdrawal(
                withdrawal_id=uuid4(),
                agent_id=withdrawn,
                bench_version=_ACTIVE_BENCH,
                actor="operator@example.com",
                reason="terminal artifact failure",
                expected_snapshot="ab" * 32,
                score_count=0,
                ticket_snapshot=[],
            )
        )
        full_quorum = await paid("full-quorum", AgentStatus.EVALUATING)
        session.add_all(
            _ticket(
                full_quorum,
                index,
                status=TicketStatus.SCORED,
                now=now,
                bench_version=_ACTIVE_BENCH,
            )
            for index in range(1, 4)
        )

        await _generator(session, "waiting", now=now)
        await _generator(session, "unpaid", now=now, paid=False)
        await _generator(session, "scored", now=now, round_score=0.5)
        await _generator(session, "held", now=now, copy_held_at=now)
        await _generator(session, "superseded", now=now, status="superseded")

    resp = await client.get(
        "/api/v1/admin/popi/economics?window=24h", headers=ADMIN_HEADERS
    )
    assert resp.status_code == 200, resp.text
    liability = resp.json()["deferred_liability"]
    assert liability["paid_unscored_agents_count"] == 4
    assert liability["paid_unscored_generators_count"] == 1
    assert (
        "active bench v20 in-flight paid submissions awaiting scoring "
        "(excluding prior-bench/quarantined rows)" in liability["basis_note"]
    )

    # get_validator_capacity's eligible_unleased_count. It ignores the copy
    # review row because the allocator reads that hold from the agent's status.
    async with session_maker() as session:
        unleased, _ = await unleased_queue_backlog(
            session, bench_version=_ACTIVE_BENCH, now=now, rollout=rollout
        )
    assert unleased == 2


async def test_deferred_liability_is_zero_when_only_prior_bench_rows_remain(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    opened_at = now - timedelta(days=3)
    async with session_maker() as session, session.begin():
        await _activate_bench(session, bench_version=_ACTIVE_BENCH, opened_at=opened_at)
        for index, status in enumerate(
            (AgentStatus.UPLOADED, AgentStatus.SCREENING, AgentStatus.EVALUATING)
        ):
            await _paid_agent(
                session,
                f"old-{index}",
                status=status,
                created_at=opened_at - timedelta(days=1),
                bench_version=_ACTIVE_BENCH - 1,
            )
        liability = await _load_deferred_liability(session, now=now)
    assert liability.paid_unscored_agents_count == 0
    assert liability.total_estimated_liability_microusd == 0


async def test_deferred_liability_counts_an_agent_once_across_payment_rows(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    async with session_maker() as session:
        await _activate_bench(
            session, bench_version=_ACTIVE_BENCH, opened_at=now - timedelta(days=3)
        )
        agent_id = await _paid_agent(
            session,
            "twice-paid",
            status=AgentStatus.EVALUATING,
            created_at=now - timedelta(days=1),
            bench_version=_ACTIVE_BENCH,
        )
        # The schema allows one payment per agent today. Drop that inside this
        # transaction only, so the count does not depend on it.
        await session.execute(
            text(
                "ALTER TABLE evaluation_payments "
                "DROP CONSTRAINT evaluation_payments_agent_id_key"
            )
        )
        agent = await session.get_one(Agent, agent_id)
        session.add(_agent_payment(agent))
        await session.flush()
        liability = await _load_deferred_liability(session, now=now)
        await session.rollback()
    assert liability.paid_unscored_agents_count == 1
