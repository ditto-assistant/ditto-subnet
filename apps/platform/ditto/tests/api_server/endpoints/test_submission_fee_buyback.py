"""End-to-end Postgres + FastAPI tests for submission-fee buyback-and-burn."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import bittensor
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.submission_fee_buyback import (
    record_buyback_receipt_confirmation,
    submission_fee_buyback_confirmation,
)
from ditto.api_server.dependencies import get_session
from ditto.db.models import Agent, EvaluationPayment

_ADMIN_TOKEN = "test-buyback-admin-token-at-least-32-chars"
_ADMIN = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_EXECUTOR = bittensor.Keypair.create_from_uri("//Alice").ss58_address
_MINER_CK = bittensor.Keypair.create_from_uri("//Bob").ss58_address
_DEPOSIT_CK = bittensor.Keypair.create_from_uri("//Charlie").ss58_address


@pytest.fixture
def buyback_app(
    app: FastAPI, session_maker: async_sessionmaker[AsyncSession]
) -> FastAPI:
    app.state.config = replace(
        app.state.config,
        admin_api_token=_ADMIN_TOKEN,
        upload_payment_address=_DEPOSIT_CK,
    )
    app.state.session_maker = session_maker

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    return app


@pytest.mark.asyncio
async def test_submission_fee_buyback_lifecycle_and_receipt_accounting(
    buyback_app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _ = buyback_app

    # Seed two verified upload fees totaling 2.0 TAO (2_000_000_000 rao).
    async with session_maker() as session:
        now = datetime.now(UTC)
        a1, a2 = uuid4(), uuid4()
        session.add_all(
            [
                Agent(
                    agent_id=a1,
                    miner_hotkey=_MINER_CK,
                    name="agent-1",
                    sha256=a1.hex * 2,
                    status="scored",
                    created_at=now,
                    screening_policy_version=8,
                ),
                Agent(
                    agent_id=a2,
                    miner_hotkey=_MINER_CK,
                    name="agent-2",
                    sha256=a2.hex * 2,
                    status="scored",
                    created_at=now,
                    screening_policy_version=8,
                ),
            ]
        )
        await session.flush()
        session.add_all(
            [
                EvaluationPayment(
                    block_hash="0x" + "11" * 32,
                    extrinsic_index=1,
                    agent_id=a1,
                    miner_hotkey=_MINER_CK,
                    miner_coldkey=_MINER_CK,
                    dest_address=_DEPOSIT_CK,
                    amount_rao=1_000_000_000,
                    timestamp=now,
                ),
                EvaluationPayment(
                    block_hash="0x" + "22" * 32,
                    extrinsic_index=2,
                    agent_id=a2,
                    miner_hotkey=_MINER_CK,
                    miner_coldkey=_MINER_CK,
                    dest_address=_DEPOSIT_CK,
                    amount_rao=1_000_000_000,
                    timestamp=now,
                ),
            ]
        )
        await session.commit()

    # 1. Default policy is off at 0% (0 bps) with 0 target obligation.
    r0 = await client.get("/api/v1/admin/submission-fee-buyback", headers=_ADMIN)
    assert r0.status_code == 200, r0.text
    d0 = r0.json()
    assert d0["current"]["revision"] == 0
    assert d0["current"]["policy"]["mode"] == "off"
    assert d0["current"]["policy"]["buyback_burn_bps"] == 0
    assert d0["accounting"]["gross_eligible_fees_rao"] == 2_000_000_000
    assert d0["accounting"]["target_buyback_rao"] == 0
    assert d0["accounting"]["pending_obligation_rao"] == 0

    # 2. Enforce mode refuses 0 bps; wrong confirmation returns 409.
    r_bad_zero = await client.post(
        "/api/v1/admin/submission-fee-buyback",
        headers=_ADMIN,
        json={
            "expected_revision": 0,
            "policy": {"mode": "enforce", "buyback_burn_bps": 0},
            "reason": "Invalid enforce with zero percentage",
            "actor": "peyton@omniaura.ai",
            "confirmation": submission_fee_buyback_confirmation(
                mode="enforce", buyback_burn_bps=0, burn_action="burn_alpha"
            ),
        },
    )
    assert r_bad_zero.status_code == 422

    r_bad_conf = await client.post(
        "/api/v1/admin/submission-fee-buyback",
        headers=_ADMIN,
        json={
            "expected_revision": 0,
            "policy": {"mode": "shadow", "buyback_burn_bps": 5000},
            "reason": "Enable 50% shadow buyback and burn",
            "actor": "peyton@omniaura.ai",
            "confirmation": "WRONG PHRASE",
        },
    )
    assert r_bad_conf.status_code == 409

    # 3. Enable shadow mode at 50% (5000 bps) -> target = 1.0 TAO.
    r1 = await client.post(
        "/api/v1/admin/submission-fee-buyback",
        headers=_ADMIN,
        json={
            "expected_revision": 0,
            "policy": {
                "mode": "shadow",
                "buyback_burn_bps": 5000,
                "burn_action": "burn_alpha",
                "min_sweep_rao": 100_000_000,
                "max_sweep_rao": 600_000_000,
                "max_slippage_bps": 200,
            },
            "reason": "Phase in SN116-style 50% submission-fee buyback and burn",
            "actor": "peyton@omniaura.ai",
            "confirmation": submission_fee_buyback_confirmation(
                mode="shadow", buyback_burn_bps=5000, burn_action="burn_alpha"
            ),
        },
    )
    assert r1.status_code == 201, r1.text
    d1 = r1.json()
    assert d1["current"]["revision"] == 1
    assert d1["current"]["policy"]["buyback_burn_pct"] == 50.0
    assert d1["accounting"]["target_buyback_rao"] == 1_000_000_000
    assert d1["accounting"]["pending_obligation_rao"] == 1_000_000_000

    # Stale expected_revision=0 now fails with 409 CAS conflict.
    r_stale = await client.post(
        "/api/v1/admin/submission-fee-buyback",
        headers=_ADMIN,
        json={
            "expected_revision": 0,
            "policy": {"mode": "enforce", "buyback_burn_bps": 7500},
            "reason": "Stale revision attempt",
            "actor": "peyton@omniaura.ai",
            "confirmation": submission_fee_buyback_confirmation(
                mode="enforce", buyback_burn_bps=7500, burn_action="burn_alpha"
            ),
        },
    )
    assert r_stale.status_code == 409

    # 4. Preview sweep caps batch to max_sweep_rao (0.6 TAO) and blocks in shadow mode.
    p_shadow = (
        await client.get("/api/v1/admin/submission-fee-buyback/preview", headers=_ADMIN)
    ).json()
    assert p_shadow["sweep_amount_rao"] == 600_000_000
    assert p_shadow["remaining_obligation_rao"] == 400_000_000
    assert p_shadow["capped_by_max_sweep"] is True
    assert p_shadow["eligible_to_execute"] is False
    assert p_shadow["blocked_reason"] == "buyback_mode_shadow"

    # 5. Promote to enforce at 75% (7500 bps) -> target = 1.5 TAO, preview eligible!
    r2 = await client.post(
        "/api/v1/admin/submission-fee-buyback",
        headers=_ADMIN,
        json={
            "expected_revision": 1,
            "policy": {
                "mode": "enforce",
                "buyback_burn_bps": 7500,
                "burn_action": "recycle_alpha",
                "min_sweep_rao": 100_000_000,
                "max_sweep_rao": 1_000_000_000,
                "max_slippage_bps": 150,
            },
            "reason": "Promote submission-fee buyback-and-burn to 75% enforce",
            "actor": "peyton@omniaura.ai",
            "confirmation": submission_fee_buyback_confirmation(
                mode="enforce", buyback_burn_bps=7500, burn_action="recycle_alpha"
            ),
        },
    )
    assert r2.status_code == 201, r2.text
    p_enf = (
        await client.get("/api/v1/admin/submission-fee-buyback/preview", headers=_ADMIN)
    ).json()
    assert p_enf["eligible_to_execute"] is True
    assert p_enf["blocked_reason"] is None
    assert p_enf["sweep_amount_rao"] == 1_000_000_000
    assert p_enf["remaining_obligation_rao"] == 500_000_000

    # 6. Record verified on-chain buyback-and-burn receipt & verify replay protection.
    receipt_body = {
        "burn_action": "recycle_alpha",
        "target_netuid": 118,
        "tao_spent_rao": 1_000_000_000,
        "alpha_burned_rao": 85_000_000_000,
        "block_number": 6_123_456,
        "block_hash": "0x" + "cc" * 32,
        "extrinsic_index": 7,
        "extrinsic_hash": "0x" + "dd" * 32,
        "executor_coldkey": _EXECUTOR,
        "note": "Daily SN118 fee buyback and recycle batch #1",
        "actor": "peyton@omniaura.ai",
        "confirmation": record_buyback_receipt_confirmation(
            tao_spent_rao=1_000_000_000,
            alpha_burned_rao=85_000_000_000,
            block_number=6_123_456,
        ),
    }
    r_rcpt = await client.post(
        "/api/v1/admin/submission-fee-buyback/receipts",
        headers=_ADMIN,
        json=receipt_body,
    )
    assert r_rcpt.status_code == 201, r_rcpt.text

    # Replay of same (block_hash, extrinsic_index) fails with 409.
    r_dup = await client.post(
        "/api/v1/admin/submission-fee-buyback/receipts",
        headers=_ADMIN,
        json=receipt_body,
    )
    assert r_dup.status_code == 409

    # 6b. Sweep preview enforces configured sweep_cadence_hours after a recent receipt.
    p_cadence = (
        await client.get("/api/v1/admin/submission-fee-buyback/preview", headers=_ADMIN)
    ).json()
    assert p_cadence["eligible_to_execute"] is False
    assert p_cadence["blocked_reason"] == "sweep_cadence_not_elapsed"

    # 6c. Confirmation binds include_readmissions (mismatched toggle -> 409).
    r_readm_mismatch = await client.post(
        "/api/v1/admin/submission-fee-buyback",
        headers=_ADMIN,
        json={
            "expected_revision": 2,
            "policy": {
                "mode": "enforce",
                "buyback_burn_bps": 7500,
                "burn_action": "recycle_alpha",
                "include_readmissions": False,
            },
            "reason": "Toggle readmissions without updating confirmation",
            "actor": "peyton@omniaura.ai",
            "confirmation": submission_fee_buyback_confirmation(
                mode="enforce",
                buyback_burn_bps=7500,
                burn_action="recycle_alpha",
                include_readmissions=True,
            ),
        },
    )
    assert r_readm_mismatch.status_code == 409

    # 7. Public transparency endpoint reflects updated obligation & alpha burned,
    #    and omits internal operator note/actor fields on public receipts.
    r_pub = await client.get("/api/v1/public/submission-fee-buyback")
    assert r_pub.status_code == 200, r_pub.text
    pub = r_pub.json()
    assert pub["mode"] == "enforce"
    assert pub["buyback_burn_bps"] == 7500
    assert pub["buyback_burn_pct"] == 75.0
    assert pub["accounting"]["executed_tao_rao"] == 1_000_000_000
    assert pub["accounting"]["pending_obligation_rao"] == 500_000_000
    assert pub["accounting"]["total_alpha_burned_rao"] == 85_000_000_000
    assert len(pub["recent_receipts"]) == 1
    assert "note" not in pub["recent_receipts"][0]
    assert "actor" not in pub["recent_receipts"][0]

    # Admin view still includes note and actor for auditability.
    r_adm_after = (
        await client.get("/api/v1/admin/submission-fee-buyback", headers=_ADMIN)
    ).json()
    assert r_adm_after["recent_receipts"][0]["note"] == receipt_body["note"]
    assert r_adm_after["recent_receipts"][0]["actor"] == receipt_body["actor"]
