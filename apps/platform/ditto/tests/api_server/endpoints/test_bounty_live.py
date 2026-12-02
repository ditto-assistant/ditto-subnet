"""Live bounty funding: operator proof, Finney fees, and manual-chain payouts."""

from __future__ import annotations

from unittest.mock import AsyncMock

import httpx
import pytest

from ditto.api_models.bounty import (
    BountyFeeReceipt,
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
from ditto.chain import ChainConnectionError, ExtrinsicInfo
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
PAYOUT_BLOCK_HASH_1 = "0x" + "bb" * 32
PAYOUT_BLOCK_HASH_2 = "0x" + "cc" * 32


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
    app = create_api_server(make_api_server_config(bounty_live_funding_enabled=True))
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

        # Configure chain mocks for fee verification.
        block_hashes = {
            9_500_001: LIVE_BLOCK_HASH,
            9_500_010: PAYOUT_BLOCK_HASH_1,
            9_500_011: PAYOUT_BLOCK_HASH_2,
        }
        extrinsics: dict[tuple[int, int], ExtrinsicInfo] = {}
        success_map: dict[tuple[str, int], bool] = {}

        app.state.chain.get_finalized_block_hash = AsyncMock(
            side_effect=lambda num: block_hashes[num]
        )
        app.state.chain.get_extrinsic = AsyncMock(
            side_effect=lambda num, idx: extrinsics[(num, idx)]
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

        # Live dispatch succeeds without hot wallet and records state=uncertain.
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

        # Reconciling with a finalized Proxy.proxy transfer_stake confirms the payout!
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

        # Dispatch award obligation, test manual_outcome='failed' -> fresh round,
        # and confirm duplicate live receipt reuse is refused.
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
        failed_rec = await client.post(
            f"{ADMIN}/transfers/{award_tx1}/reconcile",
            headers=_HEADERS,
            json={
                "manual_outcome": "failed",
                "confirmation": bounty_reconcile_confirmation(transfer_id=award_tx1),
            },
        )
        assert failed_rec.status_code == 200, failed_rec.text
        assert failed_rec.json()["state"] == "failed"
        assert failed_rec.json()["round"] == 2

        # Re-approve round 2 and settle with a distinct finalized receipt.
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

        # Reusing PAYOUT_BLOCK_HASH_1/5 (even if amount matched) is rejected!
        extrinsics[(9_500_010, 5)] = _stake_transfer_extrinsic(
            signer=TERMS["fee_escrow_coldkey"],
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

        # Distinct finalized receipt succeeds!
        extrinsics[(9_500_011, 2)] = _stake_transfer_extrinsic(
            signer=TERMS["fee_escrow_coldkey"],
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
