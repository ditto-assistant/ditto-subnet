"""Live bounty funding: operator proof, Finney fees, and manual-chain payouts."""

from __future__ import annotations

from unittest.mock import AsyncMock

import httpx
import pytest

from ditto.api_models.bounty import (
    BountyFeeReceipt,
    bounty_abandon_transfer_confirmation,
    bounty_dispatch_confirmation,
    bounty_reconcile_confirmation,
)
from ditto.api_server import create_api_server
from ditto.api_server.bounty_live import (
    FinneyBountyFeeVerifier,
    HybridBountyFeeVerifier,
    HybridBountyTransferExecutor,
    ManualBountyTransferExecutor,
)
from ditto.chain import BlockInfo, ChainConnectionError, ExtrinsicInfo
from ditto.tests.api_server.conftest import make_api_server_config
from ditto.tests.api_server.endpoints.test_bounties import (
    _HEADERS,
    TERMS,
)
from ditto.tests.api_server.endpoints.test_bounties import (
    preview as preview_bounty,
)
from ditto.tests.api_server.endpoints.test_bounties import (
    publish as publish_bounty,
)
from ditto.tests.api_server.endpoints.test_bounty_claims import (
    ALICE,
    BOB,
    CLAIMS,
    World,
)
from ditto.tests.api_server.endpoints.test_bounty_reviews import (
    review,
    submit_body,
)
from ditto.tests.api_server.endpoints.test_bounty_settlement import (
    ADMIN,
    ONE,
    approve,
    award,
    claim_of,
    obligation,
    policy,
)

pytestmark = pytest.mark.asyncio

LIVE_BLOCK_HASH = "0x" + "aa" * 32
DISPATCH_BLOCK_HASH = "0x" + "a0" * 32
PAYOUT_BLOCK_HASH_1 = "0x" + "bb" * 32
PAYOUT_BLOCK_HASH_2 = "0x" + "cc" * 32
EARLY_BLOCK_HASH = "0x" + "99" * 32
AWARD_FUNDING_COLDKEY = "5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy"
SECOND_OPERATOR = {
    **_HEADERS,
    "X-Admin-Actor": "second-operator@example.com",
}


def _stake_transfer_extrinsic(
    *,
    signer: str,
    destination: str,
    hotkey: str,
    amount: int,
    origin_netuid: int = 118,
    dest_netuid: int = 118,
    block_number: int = 9_500_001,
    extrinsic_index: int = 3,
    wrapped_in_proxy: bool = False,
) -> ExtrinsicInfo:
    args = {
        "destination_coldkey": destination,
        "hotkey": hotkey,
        "origin_netuid": origin_netuid,
        "destination_netuid": dest_netuid,
        "alpha_amount": amount,
    }
    if wrapped_in_proxy:
        return ExtrinsicInfo(
            block_number=block_number,
            extrinsic_index=extrinsic_index,
            extrinsic_hash="0x" + "11" * 32,
            call_module="Proxy",
            call_function="proxy",
            call_args={
                "real": signer,
                "call": {
                    "call_module": "SubtensorModule",
                    "call_function": "transfer_stake",
                    "call_args": args,
                },
            },
            signer_address="5DelegateProxy1111111111111111111111111111111111",
            succeeded=True,
        )
    return ExtrinsicInfo(
        block_number=block_number,
        extrinsic_index=extrinsic_index,
        extrinsic_hash="0x" + "22" * 32,
        call_module="SubtensorModule",
        call_function="transfer_stake",
        call_args=args,
        signer_address=signer,
        succeeded=True,
    )


async def test_live_bounty_requires_flag_and_operator_proof(
    app, client, session_maker, monkeypatch
):
    world = World(app, client, session_maker)
    # Default config keeps live funding refused.
    shown = await preview_bounty(client, terms={"funding_mode": "live"})
    assert any("separate operator approval" in r for r in shown["refusals"])

    # Enable flag, remove operator proof secret -> preview refuses and writes 503.
    app.state.config = make_api_server_config(
        bounty_live_funding_enabled=True,
        admin_api_token=app.state.config.admin_api_token,
    )
    monkeypatch.delenv("BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET", raising=False)
    shown = await preview_bounty(client, terms={"funding_mode": "live"})
    assert any(
        "BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET" in r for r in shown["refusals"]
    )
    refused_write = await publish_bounty(client, terms={"funding_mode": "live"})
    assert refused_write.status_code == 503
    assert world is not None


async def test_live_bounty_end_to_end_finney_fee_and_manual_payout_reconciliation(
    session_maker,
):
    app = create_api_server(
        make_api_server_config(
            bounty_live_funding_enabled=True,
            bounty_award_funding_coldkey=AWARD_FUNDING_COLDKEY,
        )
    )
    app.state.admin_activity_session_maker = session_maker
    # Build an httpx client with the same operator proof hook used by bounty tests.
    from ditto.tests.api_server.endpoints.conftest import (
        BOUNTY_TEST_OPERATOR_PROOF_SECRET,
        sign_operator_proof,
    )

    async def _sign(req: httpx.Request) -> None:
        if req.method.upper() != "GET" and req.url.path.startswith(
            "/api/v1/admin/bounties"
        ):
            actor = req.headers.get("x-admin-actor")
            if actor and "x-backroom-operator-proof" not in req.headers:
                body = await req.aread()
                req.headers["X-Backroom-Operator-Proof"] = sign_operator_proof(
                    secret=BOUNTY_TEST_OPERATOR_PROOF_SECRET,
                    actor=actor,
                    method=req.method,
                    path=req.url.path,
                    body=body,
                )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
        event_hooks={"request": [_sign]},
    ) as client:
        world = World(app, client, session_maker)
        assert isinstance(app.state.bounty_fee_verifier, HybridBountyFeeVerifier)
        assert isinstance(
            app.state.bounty_transfer_executor, HybridBountyTransferExecutor
        )

        # Publish a live-funded bounty revision.
        shown = await preview_bounty(client, terms={"funding_mode": "live"})
        assert shown["refusals"] == []
        await world.start(ALICE, BOB, funding_mode="live")
        assert world.detail["summary"]["funding_mode"] == "live"

        # Hold a live claim: no simulated_receipt is returned.
        held = await world.hold(ALICE)
        assert held.status_code == 200, held.text
        claim = held.json()
        assert claim["funding_mode"] == "live"
        assert claim["simulated_receipt"] is None
        claim_id = claim["claim_id"]

        # Configure chain mocks for fee verification and payout reconciliation.
        current_head = BlockInfo(number=9_500_009, hash=DISPATCH_BLOCK_HASH)
        block_hashes = {
            9_500_001: LIVE_BLOCK_HASH,
            9_500_005: EARLY_BLOCK_HASH,
            9_500_009: DISPATCH_BLOCK_HASH,
            9_500_010: PAYOUT_BLOCK_HASH_1,
            9_500_011: PAYOUT_BLOCK_HASH_2,
        }
        extrinsics: dict[tuple[int, int], ExtrinsicInfo] = {}
        block_extrinsics: dict[int, list[ExtrinsicInfo]] = {}
        success_map: dict[tuple[str, int], bool] = {}

        app.state.chain.get_finalized_block = AsyncMock(
            side_effect=lambda: current_head
        )
        app.state.chain.get_finalized_block_hash = AsyncMock(
            side_effect=lambda num: block_hashes[num]
        )
        app.state.chain.get_extrinsic = AsyncMock(
            side_effect=lambda num, idx: extrinsics[(num, idx)]
        )
        app.state.chain.get_block_extrinsics = AsyncMock(
            side_effect=lambda num, _bh: block_extrinsics.get(num, [])
        )
        app.state.chain.check_extrinsic_success = AsyncMock(
            side_effect=lambda bh, idx: success_map[(bh, idx)]
        )

        # 1. Wrong escrow destination -> 402 rejected.
        extrinsics[(9_500_001, 3)] = _stake_transfer_extrinsic(
            signer=ALICE.coldkey.ss58_address,
            destination=BOB.coldkey.ss58_address,
            hotkey=TERMS["fee_escrow_hotkey"],
            amount=TERMS["entry_fee_alpha_rao"],
        )
        success_map[(LIVE_BLOCK_HASH, 3)] = True
        bad_dest = await client.post(
            f"{CLAIMS}/{claim_id}/confirm",
            json={
                "receipt": {
                    "block_hash": LIVE_BLOCK_HASH,
                    "block_number": 9_500_001,
                    "extrinsic_index": 3,
                }
            },
        )
        assert bad_dest.status_code == 402, bad_dest.text

        # 2. Failed extrinsic -> 402 rejected.
        extrinsics[(9_500_001, 3)] = _stake_transfer_extrinsic(
            signer=ALICE.coldkey.ss58_address,
            destination=TERMS["fee_escrow_coldkey"],
            hotkey=TERMS["fee_escrow_hotkey"],
            amount=TERMS["entry_fee_alpha_rao"],
        )
        success_map[(LIVE_BLOCK_HASH, 3)] = False
        failed_ext = await client.post(
            f"{CLAIMS}/{claim_id}/confirm",
            json={
                "receipt": {
                    "block_hash": LIVE_BLOCK_HASH,
                    "block_number": 9_500_001,
                    "extrinsic_index": 3,
                }
            },
        )
        assert failed_ext.status_code == 402, failed_ext.text

        # 3. Valid finalized transfer_stake -> 200 claimed!
        success_map[(LIVE_BLOCK_HASH, 3)] = True
        confirmed = await client.post(
            f"{CLAIMS}/{claim_id}/confirm",
            json={
                "receipt": {
                    "block_hash": LIVE_BLOCK_HASH,
                    "block_number": 9_500_001,
                    "extrinsic_index": 3,
                }
            },
        )
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["slot_status"] == "claimed"

        # Submit, accept, award, set payout policy, approve refund + award.
        submitted = await client.post(
            f"{CLAIMS}/{claim_id}/submissions",
            json=submit_body(ALICE, confirmed.json()),
        )
        assert submitted.status_code == 200, submitted.text
        accepted = await review(world, submitted.json(), "accept")
        assert accepted.status_code == 200, accepted.text
        awarded = await award(world, accepted.json(), amount=5_000_000_000)
        assert awarded.status_code == 200, awarded.text
        assert (
            await policy(world, single=10_000_000_000, dual=100_000_000_000)
        ).status_code == 200

        current = await claim_of(world, accepted.json())
        refund_ob = obligation(current, "fee_refund")
        award_ob = obligation(current, "award")
        assert refund_ob["simulated"] is False
        assert award_ob["simulated"] is False
        assert (await approve(world, refund_ob, headers=ONE)).status_code == 200
        assert (await approve(world, award_ob, headers=ONE)).status_code == 200

        # Dispatching a live obligation with rehearsal_outcome is rejected (400).
        bad_dispatch = await client.post(
            f"{ADMIN}/obligations/{refund_ob['obligation_id']}/dispatch",
            headers=_HEADERS,
            json={
                "round": 1,
                "rehearsal_outcome": "confirmed",
                "confirmation": bounty_dispatch_confirmation(
                    obligation_id=refund_ob["obligation_id"], round_number=1
                ),
            },
        )
        assert bad_dispatch.status_code == 400, bad_dispatch.text

        # Live dispatch succeeds without hot wallet and records state=uncertain
        # at finalized block 9_500_009.
        dispatched = await client.post(
            f"{ADMIN}/obligations/{refund_ob['obligation_id']}/dispatch",
            headers=_HEADERS,
            json={
                "round": 1,
                "confirmation": bounty_dispatch_confirmation(
                    obligation_id=refund_ob["obligation_id"], round_number=1
                ),
            },
        )
        assert dispatched.status_code == 200, dispatched.text
        transfer = dispatched.json()["transfers"][0]
        assert transfer["state"] == "uncertain"
        assert transfer["simulated"] is False
        transfer_id = transfer["transfer_id"]

        # Receipt block BEFORE dispatch (9_500_005 < 9_500_009) is rejected (409).
        extrinsics[(9_500_005, 1)] = _stake_transfer_extrinsic(
            signer=TERMS["fee_escrow_coldkey"],
            destination=ALICE.coldkey.ss58_address,
            hotkey=TERMS["fee_escrow_hotkey"],
            amount=refund_ob["amount_alpha_rao"],
            block_number=9_500_005,
            extrinsic_index=1,
        )
        success_map[(EARLY_BLOCK_HASH, 1)] = True
        early_rec = await client.post(
            f"{ADMIN}/transfers/{transfer_id}/reconcile",
            headers=_HEADERS,
            json={
                "receipt": {
                    "block_hash": EARLY_BLOCK_HASH,
                    "block_number": 9_500_005,
                    "extrinsic_index": 1,
                },
                "confirmation": bounty_reconcile_confirmation(transfer_id=transfer_id),
            },
        )
        assert early_rec.status_code == 409, early_rec.text
        assert "predates transfer dispatch block" in early_rec.text

        # Payee-originated self-transfer (wrong source) is rejected (409).
        extrinsics[(9_500_010, 4)] = _stake_transfer_extrinsic(
            signer=ALICE.coldkey.ss58_address,
            destination=ALICE.coldkey.ss58_address,
            hotkey=TERMS["fee_escrow_hotkey"],
            amount=refund_ob["amount_alpha_rao"],
            block_number=9_500_010,
            extrinsic_index=4,
        )
        success_map[(PAYOUT_BLOCK_HASH_1, 4)] = True
        self_rec = await client.post(
            f"{ADMIN}/transfers/{transfer_id}/reconcile",
            headers=_HEADERS,
            json={
                "receipt": {
                    "block_hash": PAYOUT_BLOCK_HASH_1,
                    "block_number": 9_500_010,
                    "extrinsic_index": 4,
                },
                "confirmation": bounty_reconcile_confirmation(transfer_id=transfer_id),
            },
        )
        assert self_rec.status_code == 409, self_rec.text
        assert "source" in self_rec.text

        # Reconciling with a mismatched receipt (wrong amount) is rejected (409).
        extrinsics[(9_500_010, 5)] = _stake_transfer_extrinsic(
            signer=TERMS["fee_escrow_coldkey"],
            destination=ALICE.coldkey.ss58_address,
            hotkey=TERMS["fee_escrow_hotkey"],
            amount=1,
            block_number=9_500_010,
            extrinsic_index=5,
        )
        success_map[(PAYOUT_BLOCK_HASH_1, 5)] = True
        bad_rec = await client.post(
            f"{ADMIN}/transfers/{transfer_id}/reconcile",
            headers=_HEADERS,
            json={
                "receipt": {
                    "block_hash": PAYOUT_BLOCK_HASH_1,
                    "block_number": 9_500_010,
                    "extrinsic_index": 5,
                },
                "confirmation": bounty_reconcile_confirmation(transfer_id=transfer_id),
            },
        )
        assert bad_rec.status_code == 409, bad_rec.text

        # Reconciling with a finalized Proxy.proxy transfer_stake from
        # fee_escrow_coldkey confirms the refund!
        extrinsics[(9_500_010, 5)] = _stake_transfer_extrinsic(
            signer=TERMS["fee_escrow_coldkey"],
            destination=ALICE.coldkey.ss58_address,
            hotkey=TERMS["fee_escrow_hotkey"],
            amount=refund_ob["amount_alpha_rao"],
            block_number=9_500_010,
            extrinsic_index=5,
            wrapped_in_proxy=True,
        )
        good_rec = await client.post(
            f"{ADMIN}/transfers/{transfer_id}/reconcile",
            headers=_HEADERS,
            json={
                "receipt": {
                    "block_hash": PAYOUT_BLOCK_HASH_1,
                    "block_number": 9_500_010,
                    "extrinsic_index": 5,
                },
                "confirmation": bounty_reconcile_confirmation(transfer_id=transfer_id),
            },
        )
        assert good_rec.status_code == 200, good_rec.text
        assert good_rec.json()["state"] == "confirmed"
        assert good_rec.json()["transfers"][0]["receipt"] == {
            "block_hash": PAYOUT_BLOCK_HASH_1,
            "block_number": 9_500_010,
            "extrinsic_index": 5,
        }

        # Dispatch award obligation at block 9_500_009 and test manual_outcome guards.
        award_dispatch = await client.post(
            f"{ADMIN}/obligations/{award_ob['obligation_id']}/dispatch",
            headers=_HEADERS,
            json={
                "round": 1,
                "confirmation": bounty_dispatch_confirmation(
                    obligation_id=award_ob["obligation_id"], round_number=1
                ),
            },
        )
        assert award_dispatch.status_code == 200, award_dispatch.text
        award_tx1 = award_dispatch.json()["transfers"][0]["transfer_id"]
        abandon_phrase = bounty_abandon_transfer_confirmation(transfer_id=award_tx1)

        # Guard 1: missing reason -> 400.
        no_reason = await client.post(
            f"{ADMIN}/transfers/{award_tx1}/reconcile",
            headers=SECOND_OPERATOR,
            json={
                "manual_outcome": "failed",
                "confirmation": abandon_phrase,
            },
        )
        assert no_reason.status_code == 400, no_reason.text

        # Guard 2: generic reconcile phrase refused for manual_outcome -> 409.
        wrong_phrase = await client.post(
            f"{ADMIN}/transfers/{award_tx1}/reconcile",
            headers=SECOND_OPERATOR,
            json={
                "manual_outcome": "failed",
                "reason": "custody signer never broadcast extrinsic",
                "confirmation": bounty_reconcile_confirmation(transfer_id=award_tx1),
            },
        )
        assert wrong_phrase.status_code == 409, wrong_phrase.text
        assert abandon_phrase in wrong_phrase.text

        # Guard 3: dispatching operator cannot abandon their own transfer -> 403.
        same_op = await client.post(
            f"{ADMIN}/transfers/{award_tx1}/reconcile",
            headers=_HEADERS,
            json={
                "manual_outcome": "failed",
                "reason": "custody signer never broadcast extrinsic",
                "confirmation": abandon_phrase,
            },
        )
        assert same_op.status_code == 403, same_op.text

        # Guard 4: finalized block scan detects a matching transfer_stake since
        # dispatch and refuses abandonment (409), pointing at the receipt.
        current_head = BlockInfo(number=9_500_010, hash=PAYOUT_BLOCK_HASH_1)
        matching_award_ext = _stake_transfer_extrinsic(
            signer=AWARD_FUNDING_COLDKEY,
            destination=ALICE.coldkey.ss58_address,
            hotkey=TERMS["fee_escrow_hotkey"],
            amount=award_ob["amount_alpha_rao"],
            block_number=9_500_010,
            extrinsic_index=7,
            wrapped_in_proxy=True,
        )
        block_extrinsics[9_500_010] = [matching_award_ext]
        success_map[(PAYOUT_BLOCK_HASH_1, 7)] = True
        found_on_chain = await client.post(
            f"{ADMIN}/transfers/{award_tx1}/reconcile",
            headers=SECOND_OPERATOR,
            json={
                "manual_outcome": "failed",
                "reason": "custody signer thought extrinsic dropped",
                "confirmation": abandon_phrase,
            },
        )
        assert found_on_chain.status_code == 409, found_on_chain.text
        assert "matching finalized transfer_stake" in found_on_chain.text
        assert "extrinsic 7" in found_on_chain.text

        # When no matching transfer_stake landed since dispatch, a second
        # operator with abandon phrase + reason succeeds and opens round 2.
        block_extrinsics[9_500_010] = []
        failed_rec = await client.post(
            f"{ADMIN}/transfers/{award_tx1}/reconcile",
            headers=SECOND_OPERATOR,
            json={
                "manual_outcome": "failed",
                "reason": "custody signer confirmed tx never broadcast",
                "confirmation": abandon_phrase,
            },
        )
        assert failed_rec.status_code == 200, failed_rec.text
        assert failed_rec.json()["state"] == "failed"
        assert failed_rec.json()["round"] == 2

        # Audit records the second operator and the abandon reason.
        bounty_id = world.detail["summary"]["bounty_id"]
        op_view = (await client.get(f"{ADMIN}/{bounty_id}", headers=_HEADERS)).json()
        abandoned_audit = [
            e
            for e in op_view["audit"]
            if e["kind"] == "transfer_reconciled" and award_tx1 in e["detail"]
        ]
        assert len(abandoned_audit) == 1
        assert abandoned_audit[0]["actor"] == "second-operator@example.com"
        assert (
            abandoned_audit[0]["reason"]
            == "custody signer confirmed tx never broadcast"
        )

        # Re-approve round 2 and dispatch at block 9_500_010.
        assert (await approve(world, failed_rec.json(), headers=ONE)).status_code == 200
        award_dispatch2 = await client.post(
            f"{ADMIN}/obligations/{award_ob['obligation_id']}/dispatch",
            headers=_HEADERS,
            json={
                "round": 2,
                "confirmation": bounty_dispatch_confirmation(
                    obligation_id=award_ob["obligation_id"], round_number=2
                ),
            },
        )
        assert award_dispatch2.status_code == 200, award_dispatch2.text
        award_tx2 = award_dispatch2.json()["transfers"][-1]["transfer_id"]

        # Award signed by fee_escrow_coldkey (wrong source for an award) -> 409.
        extrinsics[(9_500_011, 1)] = _stake_transfer_extrinsic(
            signer=TERMS["fee_escrow_coldkey"],
            destination=ALICE.coldkey.ss58_address,
            hotkey=TERMS["fee_escrow_hotkey"],
            amount=award_ob["amount_alpha_rao"],
            block_number=9_500_011,
            extrinsic_index=1,
        )
        success_map[(PAYOUT_BLOCK_HASH_2, 1)] = True
        wrong_award_source = await client.post(
            f"{ADMIN}/transfers/{award_tx2}/reconcile",
            headers=_HEADERS,
            json={
                "receipt": {
                    "block_hash": PAYOUT_BLOCK_HASH_2,
                    "block_number": 9_500_011,
                    "extrinsic_index": 1,
                },
                "confirmation": bounty_reconcile_confirmation(transfer_id=award_tx2),
            },
        )
        assert wrong_award_source.status_code == 409, wrong_award_source.text
        assert "source" in wrong_award_source.text

        # Reusing PAYOUT_BLOCK_HASH_1/5 (even if source & amount matched) -> 409!
        extrinsics[(9_500_010, 5)] = _stake_transfer_extrinsic(
            signer=AWARD_FUNDING_COLDKEY,
            destination=ALICE.coldkey.ss58_address,
            hotkey=TERMS["fee_escrow_hotkey"],
            amount=award_ob["amount_alpha_rao"],
            block_number=9_500_010,
            extrinsic_index=5,
        )
        dup_rec = await client.post(
            f"{ADMIN}/transfers/{award_tx2}/reconcile",
            headers=_HEADERS,
            json={
                "receipt": {
                    "block_hash": PAYOUT_BLOCK_HASH_1,
                    "block_number": 9_500_010,
                    "extrinsic_index": 5,
                },
                "confirmation": bounty_reconcile_confirmation(transfer_id=award_tx2),
            },
        )
        assert dup_rec.status_code == 409, dup_rec.text

        # Distinct finalized receipt from AWARD_FUNDING_COLDKEY succeeds!
        extrinsics[(9_500_011, 2)] = _stake_transfer_extrinsic(
            signer=AWARD_FUNDING_COLDKEY,
            destination=ALICE.coldkey.ss58_address,
            hotkey=TERMS["fee_escrow_hotkey"],
            amount=award_ob["amount_alpha_rao"],
            block_number=9_500_011,
            extrinsic_index=2,
        )
        success_map[(PAYOUT_BLOCK_HASH_2, 2)] = True
        final_rec = await client.post(
            f"{ADMIN}/transfers/{award_tx2}/reconcile",
            headers=_HEADERS,
            json={
                "receipt": {
                    "block_hash": PAYOUT_BLOCK_HASH_2,
                    "block_number": 9_500_011,
                    "extrinsic_index": 2,
                },
                "confirmation": bounty_reconcile_confirmation(transfer_id=award_tx2),
            },
        )
        assert final_rec.status_code == 200, final_rec.text
        assert final_rec.json()["state"] == "confirmed"


async def test_manual_executor_refuses_award_when_funding_coldkey_unconfigured():
    from uuid import uuid4

    from fastapi import HTTPException

    chain = AsyncMock()
    executor = ManualBountyTransferExecutor(
        chain, netuid=118, award_funding_coldkey=None
    )
    ob = AsyncMock(
        kind="award",
        payee_coldkey=ALICE.coldkey.ss58_address,
        amount_alpha_rao=5_000_000_000,
    )
    with pytest.raises(HTTPException) as exc:
        await executor.lookup(
            uuid4(),
            ob,
            rehearsal=None,
            receipt=BountyFeeReceipt(
                block_hash=PAYOUT_BLOCK_HASH_2,
                block_number=9_500_011,
                extrinsic_index=2,
            ),
            fee_escrow_coldkey=TERMS["fee_escrow_coldkey"],
            dispatched_block_number=9_500_010,
        )
    assert exc.value.status_code == 503
    assert "DITTO_BOUNTY_AWARD_FUNDING_COLDKEY" in str(exc.value.detail)


async def test_finney_fee_verifier_propagates_chain_outage():
    chain = AsyncMock()
    chain.get_finalized_block_hash = AsyncMock(
        side_effect=ChainConnectionError("rpc down")
    )
    verifier = FinneyBountyFeeVerifier(chain, netuid=118)
    claim = AsyncMock(funding_mode="live", netuid=118)
    with pytest.raises(ChainConnectionError):
        await verifier.verify(
            BountyFeeReceipt(
                block_hash=LIVE_BLOCK_HASH, block_number=9_500_001, extrinsic_index=1
            ),
            claim=claim,
        )
    assert ManualBountyTransferExecutor(chain, netuid=118).simulated is False
