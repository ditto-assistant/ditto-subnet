"""What Platform recorded for one upload-payment proof (SN-455)."""

import hashlib
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_server.dependencies import get_session
from ditto.db.models import (
    Agent,
    AgentStatus,
    EvaluationPayment,
)

_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_TOKEN}", "X-Admin-Actor": "operator"}
_HOTKEY = "5MinerHotkey"
_COLDKEY = "5PaymentColdkey"
_DEST = "5UploadFeeAddress"


def _proof(seed: str) -> str:
    return "0x" + hashlib.sha256(seed.encode()).hexdigest()


def _install(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_TOKEN)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


async def _seed_agent(
    maker: async_sessionmaker[AsyncSession], *, name: str, created_at: datetime
) -> UUID:
    agent_id = uuid4()
    async with maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=_HOTKEY,
                name=name,
                version=34,
                sha256=agent_id.hex * 2,
                status=AgentStatus.SCORED,
                created_at=created_at,
                screening_policy_version=14,
            )
        )
    return agent_id


async def _seed_payment(
    maker: async_sessionmaker[AsyncSession],
    *,
    block_hash: str,
    block_time: datetime,
    agent_id: UUID | None = None,
    credit_for_agent_id: UUID | None = None,
) -> None:
    async with maker() as session, session.begin():
        session.add(
            EvaluationPayment(
                block_hash=block_hash,
                extrinsic_index=12,
                agent_id=agent_id,
                credit_for_agent_id=credit_for_agent_id,
                miner_hotkey=_HOTKEY,
                miner_coldkey=_COLDKEY,
                amount_rao=100_000_000,
                dest_address=_DEST,
                timestamp=block_time,
            )
        )


async def _read(
    client: httpx.AsyncClient, block_hash: str, extrinsic_index: int = 12
) -> dict:
    response = await client.get(
        f"/api/v1/admin/upload-payments/{block_hash}/{extrinsic_index}",
        headers=_HEADERS,
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_a_credit_reports_its_identical_upload_and_recovery_window(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    now = datetime.now(UTC)
    earlier = await _seed_agent(session_maker, name="dup", created_at=now)
    fresh_hash, stale_hash = _proof("fresh-credit"), _proof("stale-credit")
    await _seed_payment(
        session_maker,
        block_hash=fresh_hash,
        block_time=now - timedelta(hours=1),
        credit_for_agent_id=earlier,
    )
    await _seed_payment(
        session_maker,
        block_hash=stale_hash,
        block_time=now - timedelta(hours=25),
        credit_for_agent_id=earlier,
    )

    fresh = await _read(client, fresh_hash)
    stale = await _read(client, stale_hash)

    assert fresh["state"] == stale["state"] == "reusable_credit"
    assert fresh["agent"]["agent_id"] == str(earlier)
    assert fresh["recovery_expired"] is False
    assert datetime.fromisoformat(fresh["recovery_expires_at"]) == (
        datetime.fromisoformat(fresh["block_timestamp"]) + timedelta(hours=24)
    )
    assert stale["recovery_expired"] is True


@pytest.mark.asyncio
async def test_an_unrecorded_proof_reports_no_record(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    block_hash = _proof("never-recorded")

    body = await _read(client, block_hash.upper().replace("0X", "0x"), 7)

    assert body["state"] == "unrecorded"
    assert body["block_hash"] == block_hash
    assert body["extrinsic_index"] == 7
    for field in (
        "miner_hotkey",
        "miner_coldkey",
        "amount_rao",
        "block_timestamp",
        "recorded_at",
        "agent",
        "generator_submission_id",
        "recovery_expires_at",
        "recovery_expired",
    ):
        assert body[field] is None, field


async def test_a_readmission_proof_reports_the_readmission_lane(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """SN-485: a proof that paid a readmission is not 'unrecorded'."""
    from decimal import Decimal

    from ditto.api_server.payment_verifier import VerifiedPayment
    from ditto.db.queries.payments import insert_readmission_payment

    _install(app, session_maker)
    now = datetime.now(UTC)
    readmitted = await _seed_agent(session_maker, name="readmitted", created_at=now)
    refused = await _seed_agent(session_maker, name="refused", created_at=now)

    def verified(block_hash: str) -> VerifiedPayment:
        return VerifiedPayment(
            block_hash=block_hash,
            extrinsic_index=12,
            miner_hotkey=_HOTKEY,
            miner_coldkey=_COLDKEY,
            amount_rao=75_000_000,
            tao_usd_rate=Decimal("400"),
            dest_address=_DEST,
            block_timestamp=now - timedelta(days=2),
        )

    paid, credited = _proof("readmission-paid"), _proof("readmission-credited")
    async with session_maker() as session, session.begin():
        await insert_readmission_payment(
            session,
            verified=verified(paid),
            agent_id=readmitted,
            bench_version=19,
            rollout_id=None,
        )
        await insert_readmission_payment(
            session,
            verified=verified(credited),
            agent_id=refused,
            bench_version=19,
            rollout_id=None,
            outcome="credited",
            refusal_reason="a rollout opened after payment",
        )

    body = (
        await client.get(f"/api/v1/admin/upload-payments/{paid}/12", headers=_HEADERS)
    ).json()
    assert body["state"] == "funded_readmission"
    assert body["agent"]["agent_id"] == str(readmitted)
    assert body["readmission"]["outcome"] == "admitted"
    assert body["readmission"]["bench_version"] == 19

    body = (
        await client.get(
            f"/api/v1/admin/upload-payments/{credited}/12", headers=_HEADERS
        )
    ).json()
    # The banked credit is what the miner can spend; the readmission record
    # says why it exists, and it lasts 30 days, not 24 hours.
    assert body["state"] == "reusable_credit"
    assert body["readmission"]["outcome"] == "credited"
    assert body["readmission"]["refusal_reason"] == "a rollout opened after payment"
    assert body["recovery_expired"] is False
