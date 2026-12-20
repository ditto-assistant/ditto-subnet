"""End-to-end Postgres + FastAPI tests for submission-fee buyback-and-burn."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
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

    # Seed one historical upload fee (10.0 TAO) paid BEFORE buyback activation —
    # must stay excluded (forward-only, zero retroactive liability).
    async with session_maker() as session:
        hist_time = datetime.now(UTC) - timedelta(hours=2)
        a_hist = uuid4()
        session.add(
            Agent(
                agent_id=a_hist,
                miner_hotkey=_MINER_CK,
                name="agent-historical",
                sha256=a_hist.hex * 2,
                status="scored",
                created_at=hist_time,
                screening_policy_version=8,
            )
        )
        await session.flush()
        session.add(
            EvaluationPayment(
                block_hash="0x" + "10" * 32,
                extrinsic_index=0,
                agent_id=a_hist,
                miner_hotkey=_MINER_CK,
                miner_coldkey=_MINER_CK,
                dest_address=_DEPOSIT_CK,
                amount_rao=10_000_000_000,
                timestamp=hist_time,
            )
        )
        await session.commit()

    # 1. Default policy is off at 0% (0 bps); historical 10 TAO is excluded.
    r0 = await client.get("/api/v1/admin/submission-fee-buyback", headers=_ADMIN)
    assert r0.status_code == 200, r0.text
    d0 = r0.json()
    assert d0["current"]["revision"] == 0
    assert d0["current"]["policy"]["mode"] == "off"
    assert d0["current"]["policy"]["buyback_burn_bps"] == 0
    assert d0["accounting"]["accrual_start_at"] is None
    assert d0["accounting"]["historical_excluded_fees_rao"] == 10_000_000_000
    assert d0["accounting"]["gross_eligible_fees_rao"] == 0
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

    # 3. Enable shadow mode at 50% (5000 bps) -> still 0 target (no retroactive!).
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
    assert d1["accounting"]["accrual_start_at"] is not None
    assert d1["accounting"]["historical_excluded_fees_rao"] == 10_000_000_000
    assert d1["accounting"]["target_buyback_rao"] == 0
    assert d1["accounting"]["pending_obligation_rao"] == 0

    # Now record a new 2.0 TAO fee AFTER rev 1 -> accrues 1.0 TAO (50%).
    async with session_maker() as session:
        t_after_r1 = datetime.now(UTC)
        a1 = uuid4()
        session.add(
            Agent(
                agent_id=a1,
                miner_hotkey=_MINER_CK,
                name="agent-after-r1",
                sha256=a1.hex * 2,
                status="scored",
                created_at=t_after_r1,
                screening_policy_version=8,
            )
        )
        await session.flush()
        session.add(
            EvaluationPayment(
                block_hash="0x" + "11" * 32,
                extrinsic_index=1,
                agent_id=a1,
                miner_hotkey=_MINER_CK,
                miner_coldkey=_MINER_CK,
                dest_address=_DEPOSIT_CK,
                amount_rao=2_000_000_000,
                timestamp=t_after_r1,
            )
        )
        await session.commit()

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

    # 5. Promote to enforce at 25% (2500 bps): prior 2.0 TAO stays at 50% (1.0 TAO),
    #    and a new 2.0 TAO fee after rev 2 accrues 25% (0.5 TAO) -> total 1.5 TAO.
    r2 = await client.post(
        "/api/v1/admin/submission-fee-buyback",
        headers=_ADMIN,
        json={
            "expected_revision": 1,
            "policy": {
                "mode": "enforce",
                "buyback_burn_bps": 2500,
                "burn_action": "recycle_alpha",
                "min_sweep_rao": 100_000_000,
                "max_sweep_rao": 1_000_000_000,
                "max_slippage_bps": 150,
            },
            "reason": "Promote submission-fee buyback-and-burn to 25% enforce",
            "actor": "peyton@omniaura.ai",
            "confirmation": submission_fee_buyback_confirmation(
                mode="enforce", buyback_burn_bps=2500, burn_action="recycle_alpha"
            ),
        },
    )
    assert r2.status_code == 201, r2.text

    # Add a new 2.0 TAO payment AFTER rev 2 -> accrues 0.5 TAO (25%),
    # so piecewise total = 1.0 (from rev 1 @ 50%) + 0.5 (from rev 2 @ 25%) = 1.5 TAO!
    async with session_maker() as session:
        t_after_r2 = datetime.now(UTC)
        a2 = uuid4()
        session.add(
            Agent(
                agent_id=a2,
                miner_hotkey=_MINER_CK,
                name="agent-after-r2",
                sha256=a2.hex * 2,
                status="scored",
                created_at=t_after_r2,
                screening_policy_version=8,
            )
        )
        await session.flush()
        session.add(
            EvaluationPayment(
                block_hash="0x" + "22" * 32,
                extrinsic_index=2,
                agent_id=a2,
                miner_hotkey=_MINER_CK,
                miner_coldkey=_MINER_CK,
                dest_address=_DEPOSIT_CK,
                amount_rao=2_000_000_000,
                timestamp=t_after_r2,
            )
        )
        await session.commit()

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
    assert pub["buyback_burn_bps"] == 2500
    assert pub["buyback_burn_pct"] == 25.0
    assert pub["accounting"]["historical_excluded_fees_rao"] == 10_000_000_000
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


class _FakeChainClient:
    def __init__(
        self,
        *,
        block_hash: str,
        extrinsic: Any,
        events: list[dict[str, Any]] | None = None,
        succeeded: bool = True,
        fail_pylon: bool = False,
        fail_finalized: bool = False,
        events_error: Exception | None = None,
    ) -> None:
        self._block_hash = block_hash
        self._extrinsic = extrinsic
        self._events = events
        self._succeeded = succeeded
        self._fail_pylon = fail_pylon
        self._fail_finalized = fail_finalized
        self._events_error = events_error
        self.archive_fallback_called = False

    async def get_finalized_block_hash(self, block_number: int) -> str:
        from ditto.chain.errors import ChainConnectionError

        _ = block_number
        if self._fail_finalized:
            raise ChainConnectionError("rpc down")
        return self._block_hash

    async def get_extrinsic(self, block_number: int, extrinsic_index: int) -> Any:
        from ditto.chain.errors import ChainConnectionError

        _ = block_number, extrinsic_index
        if self._fail_pylon:
            raise ChainConnectionError("pylon lag")
        return self._extrinsic

    async def get_extrinsic_at_block_hash(
        self, block_number: int, block_hash: str, extrinsic_index: int
    ) -> Any:
        _ = block_number, block_hash, extrinsic_index
        self.archive_fallback_called = True
        return self._extrinsic

    async def get_extrinsic_events(
        self, block_hash: str, extrinsic_index: int
    ) -> list[dict[str, Any]]:
        _ = block_hash
        if self._events_error is not None:
            raise self._events_error
        if self._events is not None:
            return list(self._events)
        terminal = "ExtrinsicSuccess" if self._succeeded else "ExtrinsicFailed"
        return [
            {
                "phase": "ApplyExtrinsic",
                "extrinsic_idx": extrinsic_index,
                "module_id": "System",
                "event_id": terminal,
                "event": {
                    "module_id": "System",
                    "event_id": terminal,
                    "attributes": {},
                },
            }
        ]


def _sys_event(
    extrinsic_index: int, event_id: str = "ExtrinsicSuccess"
) -> dict[str, Any]:
    return {
        "phase": "ApplyExtrinsic",
        "extrinsic_idx": extrinsic_index,
        "module_id": "System",
        "event_id": event_id,
        "event": {"module_id": "System", "event_id": event_id, "attributes": {}},
    }


def _subtensor_event(
    extrinsic_index: int,
    event_id: str,
    attributes: Any,
    *,
    top_level_attrs: bool = False,
) -> dict[str, Any]:
    if top_level_attrs:
        return {
            "phase": "ApplyExtrinsic",
            "extrinsic_idx": extrinsic_index,
            "module_id": "SubtensorModule",
            "event_id": event_id,
            "attributes": attributes,
        }
    return {
        "phase": "ApplyExtrinsic",
        "extrinsic_idx": extrinsic_index,
        "module_id": "SubtensorModule",
        "event_id": event_id,
        "event": {
            "module_id": "SubtensorModule",
            "event_id": event_id,
            "attributes": attributes,
        },
    }


@pytest.mark.asyncio
async def test_record_buyback_receipt_verify_on_chain(
    buyback_app: FastAPI,
    client: httpx.AsyncClient,
) -> None:
    from ditto.chain.errors import ChainConnectionError, ExtrinsicNotFoundError
    from ditto.chain.models import ExtrinsicInfo

    block_hash = "0x" + "ee" * 32
    ext_hash = "0x" + "ff" * 32

    def _body(**overrides: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "burn_action": "burn_alpha",
            "target_netuid": 118,
            "tao_spent_rao": 100_000_000,
            "alpha_burned_rao": 38_200_000_000,
            "block_number": 9_714_900,
            "block_hash": block_hash,
            "extrinsic_index": 5,
            "extrinsic_hash": ext_hash,
            "executor_coldkey": _EXECUTOR,
            "note": "Verified on-chain burn batch",
            "actor": "peyton@omniaura.ai",
            "verify_on_chain": True,
            "confirmation": record_buyback_receipt_confirmation(
                tao_spent_rao=100_000_000,
                alpha_burned_rao=38_200_000_000,
                block_number=9_714_900,
            ),
        }
        payload.update(overrides)
        return payload

    # 1. Fails closed with 503 if app.state.chain is absent.
    if hasattr(buyback_app.state, "chain"):
        delattr(buyback_app.state, "chain")
    r_no_chain = await client.post(
        "/api/v1/admin/submission-fee-buyback/receipts",
        headers=_ADMIN,
        json=_body(),
    )
    assert r_no_chain.status_code == 503

    good_ext = ExtrinsicInfo(
        block_number=9_714_900,
        extrinsic_index=5,
        extrinsic_hash=ext_hash,
        call_module="SubtensorModule",
        call_function="burn_alpha",
        call_args={"hotkey": _MINER_CK, "amount": 38_200_000_000, "netuid": 118},
        signer_address=_EXECUTOR,
    )
    good_burn_events = [
        _subtensor_event(5, "AlphaBurned", [_EXECUTOR, _MINER_CK, 38_200_000_000, 118]),
        _sys_event(5),
    ]

    # 2. Mismatched finalized block hash -> 409.
    buyback_app.state.chain = _FakeChainClient(
        block_hash="0x" + "99" * 32, extrinsic=good_ext, events=good_burn_events
    )
    r_bad_hash = await client.post(
        "/api/v1/admin/submission-fee-buyback/receipts",
        headers=_ADMIN,
        json=_body(),
    )
    assert r_bad_hash.status_code == 409

    # 3. ExtrinsicFailed -> 409.
    buyback_app.state.chain = _FakeChainClient(
        block_hash=block_hash, extrinsic=good_ext, succeeded=False
    )
    r_failed = await client.post(
        "/api/v1/admin/submission-fee-buyback/receipts",
        headers=_ADMIN,
        json=_body(),
    )
    assert r_failed.status_code == 409

    # 3b. Missing AlphaBurned event despite ExtrinsicSuccess -> 409.
    buyback_app.state.chain = _FakeChainClient(
        block_hash=block_hash, extrinsic=good_ext, events=[_sys_event(5)]
    )
    r_missing_evt = await client.post(
        "/api/v1/admin/submission-fee-buyback/receipts",
        headers=_ADMIN,
        json=_body(),
    )
    assert r_missing_evt.status_code == 409

    # 3c. ChainError on event read -> 503; ExtrinsicNotFoundError -> 409.
    buyback_app.state.chain = _FakeChainClient(
        block_hash=block_hash,
        extrinsic=good_ext,
        events_error=ChainConnectionError("archive timeout"),
    )
    r_chain_err = await client.post(
        "/api/v1/admin/submission-fee-buyback/receipts",
        headers=_ADMIN,
        json=_body(),
    )
    assert r_chain_err.status_code == 503

    buyback_app.state.chain = _FakeChainClient(
        block_hash=block_hash,
        extrinsic=good_ext,
        events_error=ExtrinsicNotFoundError("no terminal event"),
    )
    r_not_found = await client.post(
        "/api/v1/admin/submission-fee-buyback/receipts",
        headers=_ADMIN,
        json=_body(),
    )
    assert r_not_found.status_code == 409

    # 4. Claimed alpha_burned_rao exceeding call_args.amount -> 409 (fail-closed).
    bad_amount_ext = ExtrinsicInfo(
        block_number=9_714_900,
        extrinsic_index=5,
        extrinsic_hash=ext_hash,
        call_module="SubtensorModule",
        call_function="burn_alpha",
        call_args={"hotkey": _MINER_CK, "amount": 123, "netuid": 118},
        signer_address=_EXECUTOR,
    )
    buyback_app.state.chain = _FakeChainClient(
        block_hash=block_hash,
        extrinsic=bad_amount_ext,
        events=good_burn_events,
    )
    r_bad_amt = await client.post(
        "/api/v1/admin/submission-fee-buyback/receipts",
        headers=_ADMIN,
        json=_body(),
    )
    assert r_bad_amt.status_code == 409

    # 5. Valid burn_alpha with Pylon fallback to archive succeeds with 201.
    chain = _FakeChainClient(
        block_hash=block_hash,
        extrinsic=good_ext,
        events=good_burn_events,
        fail_pylon=True,
    )
    buyback_app.state.chain = chain
    r_ok = await client.post(
        "/api/v1/admin/submission-fee-buyback/receipts",
        headers=_ADMIN,
        json=_body(),
    )
    assert r_ok.status_code == 201, r_ok.text
    assert chain.archive_fallback_called is True

    # 5b. Live Finney block 9715435:9 regression: Subtensor Alpha->AlphaShares->Alpha
    #     rounding emits AlphaBurned = 37_550_719_533 (1 rao less than call_args.amount
    #     = 37_550_719_534). Event-matching receipt must succeed (201), while claiming
    #     the unrounded call_args amount must fail closed (409).
    finney_block_hash = (
        "0x12b15426d326cbe6f9b1e93e3560ff67eb73e9fec1c70f13754275db8dc715eb"
    )
    finney_ext_hash = (
        "0xe19af21f2f02f1477f332bd69ac336416b318ca5b0b7c23df15e3272d2612839"
    )
    finney_hotkey = "5HEouuDaDASnWdqDwYtwQATS5z916W9DyDAtK6WyB2jPRReb"
    finney_ext = ExtrinsicInfo(
        block_number=9_715_435,
        extrinsic_index=9,
        extrinsic_hash=finney_ext_hash,
        call_module="SubtensorModule",
        call_function="burn_alpha",
        call_args={
            "hotkey": finney_hotkey,
            "amount": 37_550_719_534,
            "netuid": 118,
        },
        signer_address=_EXECUTOR,
    )
    finney_events = [
        _subtensor_event(
            9,
            "AlphaBurned",
            [_EXECUTOR, finney_hotkey, 37_550_719_533, 118],
        ),
        _sys_event(9),
    ]
    buyback_app.state.chain = _FakeChainClient(
        block_hash=finney_block_hash,
        extrinsic=finney_ext,
        events=finney_events,
    )
    r_unrounded = await client.post(
        "/api/v1/admin/submission-fee-buyback/receipts",
        headers=_ADMIN,
        json=_body(
            block_number=9_715_435,
            block_hash=finney_block_hash,
            extrinsic_index=9,
            extrinsic_hash=finney_ext_hash,
            alpha_burned_rao=37_550_719_534,
            confirmation=record_buyback_receipt_confirmation(
                tao_spent_rao=100_000_000,
                alpha_burned_rao=37_550_719_534,
                block_number=9_715_435,
            ),
        ),
    )
    assert r_unrounded.status_code == 409

    r_finney = await client.post(
        "/api/v1/admin/submission-fee-buyback/receipts",
        headers=_ADMIN,
        json=_body(
            block_number=9_715_435,
            block_hash=finney_block_hash,
            extrinsic_index=9,
            extrinsic_hash=finney_ext_hash,
            alpha_burned_rao=37_550_719_533,
            confirmation=record_buyback_receipt_confirmation(
                tao_spent_rao=100_000_000,
                alpha_burned_rao=37_550_719_533,
                block_number=9_715_435,
            ),
        ),
    )
    assert r_finney.status_code == 201, r_finney.text
    assert r_finney.json()["alpha_burned_rao"] == 37_550_719_533

    # 5c. recycle_alpha verifies AlphaRecycled (including top-level dict attributes).
    rec_block_hash = "0x" + "56" * 32
    rec_ext_hash = "0x" + "78" * 32
    rec_ext = ExtrinsicInfo(
        block_number=9_715_440,
        extrinsic_index=3,
        extrinsic_hash=rec_ext_hash,
        call_module="SubtensorModule",
        call_function="recycle_alpha",
        call_args={"hotkey": finney_hotkey, "amount": 10_000_000_001, "netuid": 118},
        signer_address=_EXECUTOR,
    )
    buyback_app.state.chain = _FakeChainClient(
        block_hash=rec_block_hash,
        extrinsic=rec_ext,
        events=[
            _subtensor_event(
                3,
                "AlphaRecycled",
                {
                    "coldkey": _EXECUTOR,
                    "hotkey": finney_hotkey,
                    "amount": 10_000_000_000,
                    "netuid": 118,
                },
                top_level_attrs=True,
            ),
            _sys_event(3),
        ],
    )
    r_recycle = await client.post(
        "/api/v1/admin/submission-fee-buyback/receipts",
        headers=_ADMIN,
        json=_body(
            burn_action="recycle_alpha",
            block_number=9_715_440,
            block_hash=rec_block_hash,
            extrinsic_index=3,
            extrinsic_hash=rec_ext_hash,
            alpha_burned_rao=10_000_000_000,
            confirmation=record_buyback_receipt_confirmation(
                tao_spent_rao=100_000_000,
                alpha_burned_rao=10_000_000_000,
                block_number=9_715_440,
            ),
        ),
    )
    assert r_recycle.status_code == 201, r_recycle.text

    # 6. add_stake_burn verifies both call amount and AddStakeBurn event.
    asb_block_hash = "0x" + "12" * 32
    asb_ext_hash = "0x" + "34" * 32
    asb_ext = ExtrinsicInfo(
        block_number=9_714_905,
        extrinsic_index=2,
        extrinsic_hash=asb_ext_hash,
        call_module="SubtensorModule",
        call_function="add_stake_burn",
        call_args={"hotkey": _MINER_CK, "amount": 100_000_000, "netuid": 118},
        signer_address=_EXECUTOR,
    )
    asb_body = _body(
        block_number=9_714_905,
        block_hash=asb_block_hash,
        extrinsic_index=2,
        extrinsic_hash=asb_ext_hash,
        confirmation=record_buyback_receipt_confirmation(
            tao_spent_rao=100_000_000,
            alpha_burned_rao=38_200_000_000,
            block_number=9_714_905,
        ),
    )

    # Missing AddStakeBurn event -> 409.
    buyback_app.state.chain = _FakeChainClient(
        block_hash=asb_block_hash, extrinsic=asb_ext, events=[_sys_event(2)]
    )
    assert (
        await client.post(
            "/api/v1/admin/submission-fee-buyback/receipts",
            headers=_ADMIN,
            json=asb_body,
        )
    ).status_code == 409

    # Mismatched alpha in AddStakeBurn event -> 409.
    buyback_app.state.chain = _FakeChainClient(
        block_hash=asb_block_hash,
        extrinsic=asb_ext,
        events=[
            _subtensor_event(
                2,
                "AddStakeBurn",
                {
                    "netuid": 118,
                    "hotkey": _MINER_CK,
                    "amount": 100_000_000,
                    "alpha": 1,
                },
            ),
            _sys_event(2),
        ],
    )
    assert (
        await client.post(
            "/api/v1/admin/submission-fee-buyback/receipts",
            headers=_ADMIN,
            json=asb_body,
        )
    ).status_code == 409

    # Matching AddStakeBurn event -> 201.
    buyback_app.state.chain = _FakeChainClient(
        block_hash=asb_block_hash,
        extrinsic=asb_ext,
        events=[
            _subtensor_event(
                2,
                "AddStakeBurn",
                {
                    "netuid": 118,
                    "hotkey": _MINER_CK,
                    "amount": 100_000_000,
                    "alpha": 38_200_000_000,
                },
            ),
            _sys_event(2),
        ],
    )
    r_asb = await client.post(
        "/api/v1/admin/submission-fee-buyback/receipts",
        headers=_ADMIN,
        json=asb_body,
    )
    assert r_asb.status_code == 201, r_asb.text
