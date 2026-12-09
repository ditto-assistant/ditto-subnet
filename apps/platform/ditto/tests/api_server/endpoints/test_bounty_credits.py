"""Ditto credits bounty payouts: spec v2, linked account resolution, hold, and executor.

Covers Issue #3672 (SN-518):
- v1 alpha backwards compatibility alongside ditto-bounty-spec:v2 ditto_credits terms
- ColdkeyDittoLink preference over MinerDittoLink
- MinerDittoLink fallback gated by finalized chain Owner(hotkey) == payee_coldkey
  (never trusting stale bound_coldkey or mismatched chain owner)
- Clean hold (`payee_ditto_account_unlinked`) visible to both miners and operators
  without failing the obligation or losing approvals, followed by clean dispatch
  once the contributor links their coldkey or hotkey to Ditto
- DittoCreditsBountyTransferExecutor idempotent dispatch, uncertain reconciliation,
  different-operator abandon verification, duplicate live receipt protection, and
  fail-closed behavior when credentials or grant URL are unconfigured
- Alembic downgrade refusal when ditto_credits rows exist
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from urllib.parse import unquote

import httpx
import pytest

from ditto.api_models.bounty import (
    PAYOUT_HOLD_DITTO_UNLINKED,
    bounty_abandon_transfer_confirmation,
    bounty_approval_confirmation,
    bounty_award_confirmation,
    bounty_credit_idempotency_key,
    bounty_dispatch_confirmation,
    bounty_reconcile_confirmation,
)
from ditto.api_server import create_api_server
from ditto.api_server.bounty_credits import (
    DittoBountyCreditsConfig,
    DittoCreditsBountyTransferExecutor,
    _classify_grant_payload,
    resolve_bounty_ditto_account,
    resolve_bounty_ditto_accounts_batch,
)
from ditto.api_server.bounty_live import (
    FinneyBountyFeeVerifier,
    HybridBountyFeeVerifier,
    HybridBountyTransferExecutor,
    ManualBountyTransferExecutor,
)
from ditto.api_server.config import (
    ApiServerConfigError,
    check_bounty_credits_config,
    parse_bounty_credits_config_from_env,
)
from ditto.chain import BlockInfo
from ditto.db.queries.miner_ditto_links import (
    revoke_coldkey_link,
    upsert_coldkey_link,
    upsert_link,
)
from ditto.tests.api_server.conftest import make_api_server_config
from ditto.tests.api_server.endpoints.conftest import (
    BOUNTY_TEST_OPERATOR_PROOF_SECRET,
    sign_operator_proof,
)
from ditto.tests.api_server.endpoints.test_bounties import (
    _HEADERS,
    TERMS,
)
from ditto.tests.api_server.endpoints.test_bounties import (
    preview as preview_bounty,
)
from ditto.tests.api_server.endpoints.test_bounty_claims import (
    ALICE,
    BOB,
    CLAIMS,
    World,
)
from ditto.tests.api_server.endpoints.test_bounty_live import (
    AWARD_FUNDING_COLDKEY,
    DISPATCH_BLOCK_HASH,
    LIVE_BLOCK_HASH,
    SECOND_OPERATOR,
    _stake_transfer_extrinsic,
)
from ditto.tests.api_server.endpoints.test_bounty_reviews import (
    ADMIN,
    AS_REVIEWER,
    review,
    submit_body,
)
from ditto.tests.api_server.endpoints.test_bounty_settlement import (
    ONE,
    TWO,
    accepted,
    claim_of,
    obligation,
    policy,
)

pytestmark = pytest.mark.asyncio

CREDITS_POOL = 500_000_000
CREDITS_SINGLE = 100_000_000
CREDITS_DUAL = 400_000_000
CREDITS_GRANT_URL = "https://api.heyditto.ai/v1/credits/grants"
CREDITS_API_TOKEN = "synthetic-credits-token-for-tests-only"


def _signed_client(app) -> httpx.AsyncClient:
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

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
        event_hooks={"request": [_sign]},
    )


async def _policy_with_credits(
    world: World,
    *,
    expected: int = 0,
    single_credits: int | None = CREDITS_SINGLE,
    dual_credits: int | None = CREDITS_DUAL,
):
    body: dict[str, object] = {
        "expected_revision": expected,
        "single_approver_max_alpha_rao": 5_000_000_000,
        "dual_approver_max_alpha_rao": 50_000_000_000,
        "reason": "fixture payout policy with ditto credits limits",
        "confirmation": f"SET BOUNTY PAYOUT POLICY {expected + 1}",
    }
    if single_credits is not None:
        body["single_approver_max_credits"] = single_credits
        body["dual_approver_max_credits"] = dual_credits
    return await world.client.post(
        f"{ADMIN}/payout-policy",
        headers=_HEADERS,
        json=body,
    )


async def _award_credits(
    world: World, claim: dict, amount_credits: int, attribution: str = "Credit to alice"
):
    return await world.client.post(
        f"{ADMIN}/claims/{claim['claim_id']}/award",
        headers=_HEADERS,
        json={
            "amount_credits": amount_credits,
            "attribution": attribution,
            "reason": "fixture ditto credits award decision",
            "confirmation": bounty_award_confirmation(
                claim_id=claim["claim_id"], amount_credits=amount_credits
            ),
        },
    )


async def _approve_credits(
    world: World,
    owed: dict,
    *,
    headers: dict = ONE,
    policy_revision: int = 1,
    round_number: int | None = None,
):
    rnd = round_number or owed["round"]
    amount = owed["amount_credits"]
    payee = owed["payee_coldkey"]
    return await world.client.post(
        f"{ADMIN}/obligations/{owed['obligation_id']}/approve",
        headers=headers,
        json={
            "round": rnd,
            "payee_coldkey": payee,
            "amount_credits": amount,
            "policy_revision": policy_revision,
            "confirmation": bounty_approval_confirmation(
                obligation_id=owed["obligation_id"],
                round_number=rnd,
                amount_credits=amount,
                payee=payee,
            ),
        },
    )


async def _dispatch_live(
    world: World,
    owed: dict,
    *,
    headers: dict = _HEADERS,
    round_number: int | None = None,
):
    rnd = round_number or owed["round"]
    return await world.client.post(
        f"{ADMIN}/obligations/{owed['obligation_id']}/dispatch",
        headers=headers,
        json={
            "round": rnd,
            "confirmation": bounty_dispatch_confirmation(
                obligation_id=owed["obligation_id"], round_number=rnd
            ),
        },
    )


async def test_config_parsing_and_validation_for_bounty_credits(monkeypatch):
    monkeypatch.delenv("DITTO_BOUNTY_CREDITS_ENABLED", raising=False)
    monkeypatch.delenv("DITTO_BOUNTY_CREDITS_GRANT_URL", raising=False)
    monkeypatch.delenv("DITTO_BOUNTY_CREDITS_API_TOKEN", raising=False)
    default_cfg = parse_bounty_credits_config_from_env()
    assert default_cfg.enabled is False
    assert default_cfg.configured is False
    check_bounty_credits_config(default_cfg)

    monkeypatch.setenv("DITTO_BOUNTY_CREDITS_ENABLED", "true")
    monkeypatch.setenv("DITTO_BOUNTY_CREDITS_GRANT_URL", CREDITS_GRANT_URL + "/")
    monkeypatch.setenv("DITTO_BOUNTY_CREDITS_API_TOKEN", CREDITS_API_TOKEN)
    cfg = parse_bounty_credits_config_from_env()
    assert cfg.enabled is True
    assert cfg.grant_url == CREDITS_GRANT_URL
    assert cfg.configured is True
    check_bounty_credits_config(cfg)

    # Loopback HTTP URLs are allowed for local testing.
    for local_url in (
        "http://localhost:8080/grants",
        "http://127.0.0.1:8080/grants",
        "http://[::1]:8080/grants",
    ):
        check_bounty_credits_config(
            DittoBountyCreditsConfig(enabled=True, grant_url=local_url)
        )

    # Non-loopback HTTP (including spoofed localhost-prefix hosts) and malformed
    # URLs must fail closed.
    for bad_url in (
        "http://example.com/grants",
        "http://localhost.evil.com/grants",
        "http://127.0.0.1.evil.com/grants",
        "https://",
        "ftp://api.heyditto.ai/grants",
    ):
        with pytest.raises(ApiServerConfigError):
            check_bounty_credits_config(
                DittoBountyCreditsConfig(enabled=True, grant_url=bad_url)
            )
    with pytest.raises(ApiServerConfigError):
        check_bounty_credits_config(
            DittoBountyCreditsConfig(enabled=True, timeout_seconds=0)
        )


async def test_classify_grant_payload_never_implicitly_confirms_error_payloads():
    # Missing status + receipt + error/message/detail MUST fail closed to uncertain.
    for key in ("message", "error", "detail"):
        outcome = _classify_grant_payload(
            {"id": "abc123", key: "grant rejected"},
            allow_implicit_confirmed=True,
        )
        assert outcome.state == "uncertain"
        assert outcome.external_receipt is None
        assert outcome.error_detail == "grant rejected"

    # Explicit error field with confirmed status also fails closed to uncertain.
    contradictory = _classify_grant_payload(
        {"status": "confirmed", "receipt_id": "abc123", "error": "grant rejected"},
        allow_implicit_confirmed=True,
    )
    assert contradictory.state == "uncertain"
    assert contradictory.external_receipt is None

    # Explicit confirmed status with benign informational message still confirms.
    explicit_ok = _classify_grant_payload(
        {"status": "confirmed", "receipt_id": "abc123", "message": "granted"},
        allow_implicit_confirmed=True,
    )
    assert explicit_ok.state == "confirmed"
    assert explicit_ok.external_receipt == "abc123"

    # Implicit confirmation with receipt and no error still works.
    implicit_ok = _classify_grant_payload(
        {"receipt_id": "abc123"},
        allow_implicit_confirmed=True,
    )
    assert implicit_ok.state == "confirmed"
    assert implicit_ok.external_receipt == "abc123"


async def test_resolve_bounty_ditto_account_coldkey_priority_and_hotkey_fallback(
    session_maker,
):
    now = datetime.now(UTC)
    coldkey = ALICE.coldkey.ss58_address
    hotkey = ALICE.hotkey.ss58_address
    other_coldkey = BOB.coldkey.ss58_address

    async with session_maker() as session, session.begin():
        # 1. Neither linked -> None.
        assert (
            await resolve_bounty_ditto_account(
                session,
                payee_coldkey=coldkey,
                claim_hotkey=hotkey,
                finalized_owner_coldkey=coldkey,
            )
            is None
        )

        # 2. MinerDittoLink exists with stale miner_coldkey == payee_coldkey,
        #    but finalized chain owner does NOT match -> MUST fail closed (None).
        await upsert_link(
            session,
            hotkey=hotkey,
            ditto_user_id="user-hotkey-1",
            ditto_email=None,
            miner_coldkey=coldkey,
            linked_via="cli",
            session_id=None,
            now=now,
        )
        assert (
            await resolve_bounty_ditto_account(
                session,
                payee_coldkey=coldkey,
                claim_hotkey=hotkey,
                finalized_owner_coldkey=other_coldkey,
            )
            is None
        )
        assert (
            await resolve_bounty_ditto_account(
                session,
                payee_coldkey=coldkey,
                claim_hotkey=hotkey,
                finalized_owner_coldkey=None,
            )
            is None
        )

        # 3. Finalized chain owner matches -> MinerDittoLink fallback succeeds.
        hk_resolved = await resolve_bounty_ditto_account(
            session,
            payee_coldkey=coldkey,
            claim_hotkey=hotkey,
            finalized_owner_coldkey=coldkey,
        )
        assert hk_resolved is not None
        assert (hk_resolved.ditto_user_id, hk_resolved.source) == (
            "user-hotkey-1",
            "hotkey",
        )

        # 4. Active ColdkeyDittoLink takes precedence over MinerDittoLink.
        await upsert_coldkey_link(
            session,
            coldkey=coldkey,
            ditto_user_id="user-coldkey-primary",
            ditto_email=None,
            linked_via="cli",
            now=now,
        )
        ck_resolved = await resolve_bounty_ditto_account(
            session,
            payee_coldkey=coldkey,
            claim_hotkey=hotkey,
            finalized_owner_coldkey=coldkey,
        )
        assert ck_resolved is not None
        assert (ck_resolved.ditto_user_id, ck_resolved.source) == (
            "user-coldkey-primary",
            "coldkey",
        )

        # 5. Revoking ColdkeyDittoLink falls back cleanly to verified MinerDittoLink.
        await revoke_coldkey_link(session, coldkey=coldkey, now=now)
        fallback = await resolve_bounty_ditto_account(
            session,
            payee_coldkey=coldkey,
            claim_hotkey=hotkey,
            finalized_owner_coldkey=coldkey,
        )
        assert fallback is not None
        assert (fallback.ditto_user_id, fallback.source) == (
            "user-hotkey-1",
            "hotkey",
        )

        # 6. Coldkey-swap fail-closed guard (#3732): if MinerDittoLink recorded a
        #    different miner_coldkey than payee_coldkey, BOTH canonical and batch
        #    resolution reject the stale hotkey link even when finalized owner matches.
        await upsert_link(
            session,
            hotkey=hotkey,
            ditto_user_id="user-previous-owner",
            ditto_email=None,
            miner_coldkey=other_coldkey,
            linked_via="cli",
            session_id=None,
            now=now,
        )
        assert (
            await resolve_bounty_ditto_account(
                session,
                payee_coldkey=coldkey,
                claim_hotkey=hotkey,
                finalized_owner_coldkey=coldkey,
            )
            is None
        )
        assert (
            await resolve_bounty_ditto_accounts_batch(
                session, pairs=[(coldkey, hotkey)]
            )
            == {}
        )


async def test_rehearsal_ditto_credits_hold_when_unlinked_then_dispatch_after_link(
    app, client, session_maker
):
    world = World(app, client, session_maker)
    # Conflicting asset pools are rejected at the wire model boundary (422).
    conflicting = await client.post(
        f"{ADMIN}/preview",
        headers=_HEADERS,
        json={
            "repo": "ditto-assistant/ditto-subnet",
            "issue": 2942,
            "expected_revision": 0,
            "terms": {
                **TERMS,
                "payout_asset": "ditto_credits",
                "reward_pool_alpha_rao": 100,
                "reward_pool_credits": 500,
            },
        },
    )
    assert conflicting.status_code == 422

    # Preview validates positive pool constraints on single-asset ditto_credits terms.
    bad_preview = await preview_bounty(
        client,
        terms={
            "payout_asset": "ditto_credits",
            "reward_pool_alpha_rao": 0,
            "reward_pool_credits": 0,
        },
    )
    assert any("positive Ditto credits" in r for r in bad_preview["refusals"])

    # Live ditto_credits refused when DITTO_BOUNTY_CREDITS_ENABLED is false.
    live_refused = await preview_bounty(
        client,
        terms={
            "funding_mode": "live",
            "payout_asset": "ditto_credits",
            "reward_pool_alpha_rao": 0,
            "reward_pool_credits": CREDITS_POOL,
        },
    )
    assert any("DITTO_BOUNTY_CREDITS_ENABLED" in r for r in live_refused["refusals"])

    # Publish rehearsal ditto_credits bounty (spec v2).
    await world.start(
        ALICE,
        BOB,
        payout_asset="ditto_credits",
        reward_pool_alpha_rao=0,
        reward_pool_credits=CREDITS_POOL,
    )
    assert world.detail["summary"]["payout_asset"] == "ditto_credits"
    assert world.detail["summary"]["reward_pool_credits"] == CREDITS_POOL
    assert world.detail["summary"]["reward_pool_alpha_rao"] == 0

    claim = await accepted(world, ALICE)
    # Alpha-only policy leaves ditto_credits obligations fail-closed over_policy_limit.
    assert (await policy(world)).status_code == 200

    # Wrong unit (alpha) on ditto_credits claim is refused.
    wrong_unit = await client.post(
        f"{ADMIN}/claims/{claim['claim_id']}/award",
        headers=_HEADERS,
        json={
            "amount_alpha_rao": 1000,
            "attribution": "Credit",
            "reason": "wrong unit attempt",
            "confirmation": bounty_award_confirmation(
                claim_id=claim["claim_id"], amount_alpha_rao=1000
            ),
        },
    )
    assert wrong_unit.status_code == 409

    # Award in Ditto credits.
    awarded = await _award_credits(world, claim, 250_000_000)
    assert awarded.status_code == 200, awarded.text
    prize = obligation(awarded.json(), "award")
    assert prize["asset"] == "ditto_credits"
    assert prize["amount_credits"] == 250_000_000
    assert prize["amount_alpha_rao"] == 0
    assert prize["state"] == "over_policy_limit"
    assert prize["payout_hold_reason"] == PAYOUT_HOLD_DITTO_UNLINKED
    assert prize["payee_ditto_user_id"] is None

    # Public claim read shows payout_hold_reason without leaking private fields.
    public_claim = await claim_of(world, claim)
    public_prize = obligation(public_claim, "award")
    assert public_prize["payout_hold_reason"] == PAYOUT_HOLD_DITTO_UNLINKED
    assert public_prize["payee_ditto_user_id"] is None

    # Cannot approve until policy sets credit limits.
    refused_approve = await _approve_credits(
        world, prize, headers=ONE, policy_revision=1
    )
    assert refused_approve.status_code == 409

    # Raise policy with credit thresholds (revision 2).
    assert (
        await _policy_with_credits(
            world,
            expected=1,
            single_credits=CREDITS_SINGLE,
            dual_credits=CREDITS_DUAL,
        )
    ).status_code == 200

    # Recusal still enforced: award decider & accepting reviewer cannot approve.
    assert (
        await _approve_credits(world, prize, headers=_HEADERS, policy_revision=2)
    ).status_code == 403
    assert (
        await _approve_credits(world, prize, headers=AS_REVIEWER, policy_revision=2)
    ).status_code == 403

    # Dual approval succeeds (250M > 100M single, <= 400M dual).
    a1 = await _approve_credits(world, prize, headers=ONE, policy_revision=2)
    assert a1.status_code == 200 and a1.json()["state"] == "awaiting_approval"
    a2 = await _approve_credits(world, prize, headers=TWO, policy_revision=2)
    assert a2.status_code == 200 and a2.json()["state"] == "approved"
    assert a2.json()["payout_hold_reason"] == PAYOUT_HOLD_DITTO_UNLINKED

    # Dispatch while unlinked holds cleanly: 409, no transfer row, approvals preserved!
    held = await client.post(
        f"{ADMIN}/obligations/{prize['obligation_id']}/dispatch",
        headers=_HEADERS,
        json={
            "round": 1,
            "rehearsal_outcome": "confirmed",
            "confirmation": bounty_dispatch_confirmation(
                obligation_id=prize["obligation_id"], round_number=1
            ),
        },
    )
    assert held.status_code == 409
    assert PAYOUT_HOLD_DITTO_UNLINKED in held.json()["message"]
    still_approved = obligation(await claim_of(world, claim), "award")
    assert still_approved["state"] == "approved"
    assert still_approved["transfers"] == []

    # Contributor links their coldkey to Ditto -> hold clears and admin sees user id.
    async with session_maker() as session, session.begin():
        await upsert_coldkey_link(
            session,
            coldkey=ALICE.coldkey.ss58_address,
            ditto_user_id="ditto-alice-123",
            ditto_email="alice@example.com",
            linked_via="cli",
            now=datetime.now(UTC),
        )
    # Public read NEVER exposes ditto_user_id, while clearing hold reason.
    pub_after = obligation(await claim_of(world, claim), "award")
    assert pub_after["payout_hold_reason"] is None
    assert pub_after["payee_ditto_user_id"] is None
    # Settlement queue (admin) exposes ditto_user_id and link source.
    queue = (await client.get(f"{ADMIN}/queue/settlement", headers=_HEADERS)).json()
    award_item = next(
        item
        for item in queue["items"]
        if item["obligation"]["obligation_id"] == prize["obligation_id"]
    )
    assert award_item["obligation"]["payee_ditto_user_id"] == "ditto-alice-123"
    assert award_item["obligation"]["ditto_link_source"] == "coldkey"
    assert award_item["obligation"]["payout_hold_reason"] is None

    # Now dispatch the SAME already-approved round cleanly!
    sent = await client.post(
        f"{ADMIN}/obligations/{prize['obligation_id']}/dispatch",
        headers=_HEADERS,
        json={
            "round": 1,
            "rehearsal_outcome": "confirmed",
            "confirmation": bounty_dispatch_confirmation(
                obligation_id=prize["obligation_id"], round_number=1
            ),
        },
    )
    assert sent.status_code == 200, sent.text
    settled = sent.json()
    assert settled["state"] == "confirmed"
    assert settled["payee_ditto_user_id"] == "ditto-alice-123"
    assert settled["ditto_link_source"] == "coldkey"
    t = settled["transfers"][0]
    assert t["asset"] == "ditto_credits"
    assert t["payee_ditto_user_id"] == "ditto-alice-123"
    assert t["ditto_link_source"] == "coldkey"
    assert t["idempotency_key"] == bounty_credit_idempotency_key(
        prize["obligation_id"], 1
    )
    assert t["external_receipt"].startswith("rehearsal:credits:")
    assert t["receipt"] is None

    # Revoking the coldkey link AFTER settlement must NOT lose the persisted
    # link source on private admin reads, while public reads still omit private data.
    async with session_maker() as session, session.begin():
        await revoke_coldkey_link(
            session, coldkey=ALICE.coldkey.ss58_address, now=datetime.now(UTC)
        )
    pub_confirmed = obligation(await claim_of(world, claim), "award")
    assert pub_confirmed["payee_ditto_user_id"] is None
    assert pub_confirmed["ditto_link_source"] is None
    assert pub_confirmed["transfers"][0]["payee_ditto_user_id"] is None
    assert pub_confirmed["transfers"][0]["ditto_link_source"] is None

    # Operator report checks all pass!
    bounty_id = world.detail["summary"]["bounty_id"]
    op_view = (await client.get(f"{ADMIN}/{bounty_id}", headers=_HEADERS)).json()
    op_prize = obligation(op_view["claims"][0], "award")
    assert op_prize["payee_ditto_user_id"] == "ditto-alice-123"
    assert op_prize["ditto_link_source"] == "coldkey"
    assert op_prize["transfers"][0]["ditto_link_source"] == "coldkey"
    report = op_view["report"]
    assert [(c["name"], c["ok"]) for c in report["checks"] if not c["ok"]] == []
    assert report["payout_asset"] == "ditto_credits"
    assert report["awarded_credits"] == 250_000_000
    assert report["awards_paid_credits"] == 250_000_000


async def test_live_ditto_credits_executor_dispatch_reconcile_abandon_and_unconfigured(
    session_maker,
):
    recorded_requests: list[tuple[str, str, dict[str, str], dict | None]] = []
    mode: dict[str, str] = {"post": "timeout", "get": "confirmed"}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else None
        recorded_requests.append(
            (request.method, str(request.url), dict(request.headers), body)
        )
        if request.method == "POST":
            action = mode["post"]
            if action == "timeout":
                raise httpx.ReadTimeout("simulated gateway timeout")
            if action == "confirmed":
                assert body is not None
                return httpx.Response(
                    201,
                    json={
                        "status": "confirmed",
                        "receipt_id": f"grant-{body['idempotency_key']}",
                    },
                )
            if action == "duplicate_receipt":
                return httpx.Response(
                    201,
                    json={"status": "confirmed", "receipt_id": "grant-reused-receipt"},
                )
            return httpx.Response(500, json={"error": "upstream boom"})
        if request.method == "GET":
            action = mode["get"]
            if action == "confirmed":
                return httpx.Response(
                    200,
                    json={
                        "status": "confirmed",
                        "receipt_id": "grant-reconciled-r1",
                    },
                )
            if action == "bare_not_found":
                return httpx.Response(404, json={"error": "not found"})
            if action == "attested_not_found":
                key = unquote(str(request.url).rsplit("/", 1)[-1])
                return httpx.Response(
                    404,
                    json={
                        "status": "not_found",
                        "idempotency_key": key,
                        "permanent_record": True,
                    },
                )
            if action == "outage":
                return httpx.Response(503, json={"error": "temporarily unavailable"})
            return httpx.Response(200, json={"status": "pending"})
        return httpx.Response(405)

    transport = httpx.MockTransport(handler)
    credits_cfg = DittoBountyCreditsConfig(
        enabled=True,
        grant_url=CREDITS_GRANT_URL,
        api_token=CREDITS_API_TOKEN,
    )
    app = create_api_server(
        make_api_server_config(
            bounty_live_funding_enabled=True,
            bounty_award_funding_coldkey=AWARD_FUNDING_COLDKEY,
            bounty_credits=credits_cfg,
        )
    )
    app.state.admin_activity_session_maker = session_maker
    # Swap in mock-transport executor (keeping the exact live class & hybrid router).
    live_credits_executor = DittoCreditsBountyTransferExecutor(
        credits_cfg, transport=transport
    )
    app.state.bounty_transfer_executor = HybridBountyTransferExecutor(
        live=ManualBountyTransferExecutor(
            lambda: app.state.chain,
            netuid=118,
            award_funding_coldkey=AWARD_FUNDING_COLDKEY,
        ),
        live_credits=live_credits_executor,
    )
    app.state.bounty_fee_verifier = HybridBountyFeeVerifier(
        live=FinneyBountyFeeVerifier(lambda: app.state.chain, netuid=118)
    )

    async with _signed_client(app) as client:
        world = World(app, client, session_maker)
        await world.start(
            ALICE,
            BOB,
            funding_mode="live",
            payout_asset="ditto_credits",
            reward_pool_alpha_rao=0,
            reward_pool_credits=CREDITS_POOL,
        )
        assert (await _policy_with_credits(world)).status_code == 200

        # Mock Finney fee verification for Alice's live entry fee.
        app.state.chain.get_finalized_block = AsyncMock(
            return_value=BlockInfo(number=9_500_009, hash=DISPATCH_BLOCK_HASH)
        )
        app.state.chain.get_finalized_block_hash = AsyncMock(
            return_value=LIVE_BLOCK_HASH
        )
        app.state.chain.get_extrinsic = AsyncMock(
            return_value=_stake_transfer_extrinsic(
                signer=ALICE.coldkey.ss58_address,
                destination=TERMS["fee_escrow_coldkey"],
                hotkey=TERMS["fee_escrow_hotkey"],
                amount=TERMS["entry_fee_alpha_rao"],
            )
        )
        app.state.chain.check_extrinsic_success = AsyncMock(return_value=True)

        held = (await world.hold(ALICE)).json()
        confirmed_claim = await client.post(
            f"{CLAIMS}/{held['claim_id']}/confirm",
            json={
                "receipt": {
                    "block_hash": LIVE_BLOCK_HASH,
                    "block_number": 9_500_001,
                    "extrinsic_index": 3,
                }
            },
        )
        assert confirmed_claim.status_code == 200, confirmed_claim.text
        claim = confirmed_claim.json()
        submitted = await client.post(
            f"{CLAIMS}/{claim['claim_id']}/submissions",
            json=submit_body(ALICE, claim),
        )
        assert submitted.status_code == 200
        accepted_claim = (
            await review(
                world,
                submitted.json(),
                "accept",
                headers=AS_REVIEWER,
                attribution="Alice live credits work",
            )
        ).json()

        awarded = await _award_credits(world, accepted_claim, 50_000_000)
        assert awarded.status_code == 200, awarded.text
        prize = obligation(awarded.json(), "award")
        assert (
            await _approve_credits(world, prize, headers=ONE, policy_revision=1)
        ).status_code == 200

        # Link Alice's HOTKEY (not coldkey) to test verified hotkey fallback.
        async with session_maker() as session, session.begin():
            await upsert_link(
                session,
                hotkey=ALICE.hotkey.ss58_address,
                ditto_user_id="ditto-alice-hk-verified",
                ditto_email=None,
                miner_coldkey=ALICE.coldkey.ss58_address,
                linked_via="cli",
                session_id=None,
                now=datetime.now(UTC),
            )

        # 1. Fail-closed when unconfigured: 503 BEFORE any DB transfer!
        unconfigured = DittoCreditsBountyTransferExecutor(
            DittoBountyCreditsConfig(
                enabled=True, grant_url=CREDITS_GRANT_URL, api_token=None
            )
        )
        app.state.bounty_transfer_executor = HybridBountyTransferExecutor(
            live=ManualBountyTransferExecutor(
                lambda: app.state.chain,
                netuid=118,
                award_funding_coldkey=AWARD_FUNDING_COLDKEY,
            ),
            live_credits=unconfigured,
        )
        unconf_resp = await _dispatch_live(world, prize)
        assert unconf_resp.status_code == 503
        assert (
            obligation(await claim_of(world, accepted_claim), "award")["transfers"]
            == []
        )

        # Restore configured executor.
        app.state.bounty_transfer_executor = HybridBountyTransferExecutor(
            live=ManualBountyTransferExecutor(
                lambda: app.state.chain,
                netuid=118,
                award_funding_coldkey=AWARD_FUNDING_COLDKEY,
            ),
            live_credits=live_credits_executor,
        )

        # 2. If finalized chain owner mismatches payee_coldkey, dispatch holds (409)!
        world.owners[ALICE.hotkey.ss58_address] = BOB.coldkey.ss58_address
        mismatch_resp = await _dispatch_live(world, prize)
        assert mismatch_resp.status_code == 409
        assert "payout held" in mismatch_resp.json()["message"]
        world.owners[ALICE.hotkey.ss58_address] = ALICE.coldkey.ss58_address

        # 3. Transport timeout during dispatch -> `uncertain` with idempotency_key.
        mode["post"] = "timeout"
        timed_out = await _dispatch_live(world, prize)
        assert timed_out.status_code == 200, timed_out.text
        unc = timed_out.json()
        assert unc["state"] == "uncertain"
        assert unc["payee_ditto_user_id"] == "ditto-alice-hk-verified"
        assert unc["ditto_link_source"] == "hotkey"
        t1 = unc["transfers"][0]
        expected_key_r1 = bounty_credit_idempotency_key(prize["obligation_id"], 1)
        assert t1["idempotency_key"] == expected_key_r1
        assert t1["payee_ditto_user_id"] == "ditto-alice-hk-verified"
        assert t1["ditto_link_source"] == "hotkey"
        assert "ReadTimeout" in (t1["error_detail"] or "")
        # Public read of uncertain obligation never leaks private fields.
        pub_unc = obligation(await claim_of(world, accepted_claim), "award")
        assert pub_unc["payee_ditto_user_id"] is None
        assert pub_unc["ditto_link_source"] is None
        assert pub_unc["transfers"][0]["ditto_link_source"] is None
        # Verify Authorization header & Idempotency-Key were sent on POST.
        post_method, post_url, post_headers, post_body = recorded_requests[-1]
        assert post_method == "POST" and post_url == CREDITS_GRANT_URL
        assert post_headers["authorization"] == f"Bearer {CREDITS_API_TOKEN}"
        assert post_headers["idempotency-key"] == expected_key_r1
        assert post_body is not None
        assert post_body["user_id"] == "ditto-alice-hk-verified"
        assert post_body["amount_credits"] == 50_000_000
        assert post_body["unit"] == "credit"

        # 4. Abandon attempt while Ditto API shows confirmed -> REFUSED (409)!
        mode["get"] = "confirmed"
        bad_abandon = await client.post(
            f"{ADMIN}/transfers/{t1['transfer_id']}/reconcile",
            headers=SECOND_OPERATOR,
            json={
                "manual_outcome": "failed",
                "reason": "checking abandon guard against confirmed grant",
                "confirmation": bounty_abandon_transfer_confirmation(
                    transfer_id=t1["transfer_id"]
                ),
            },
        )
        assert bad_abandon.status_code == 409
        assert "already confirmed" in bad_abandon.json()["message"]

        # 5. Abandon attempt during API outage -> fail-closed 503!
        mode["get"] = "outage"
        outage_abandon = await client.post(
            f"{ADMIN}/transfers/{t1['transfer_id']}/reconcile",
            headers=SECOND_OPERATOR,
            json={
                "manual_outcome": "failed",
                "reason": "checking abandon guard during outage",
                "confirmation": bounty_abandon_transfer_confirmation(
                    transfer_id=t1["transfer_id"]
                ),
            },
        )
        assert outage_abandon.status_code == 503

        # 6a. Bare 404 (no permanent_record attestation) MUST REFUSE abandonment (409)
        #     so an expired idempotency record or missing route can never double-pay!
        mode["get"] = "bare_not_found"
        bare_abandon = await client.post(
            f"{ADMIN}/transfers/{t1['transfer_id']}/reconcile",
            headers=SECOND_OPERATOR,
            json={
                "manual_outcome": "failed",
                "reason": "bare 404 without permanent_record must be refused",
                "confirmation": bounty_abandon_transfer_confirmation(
                    transfer_id=t1["transfer_id"]
                ),
            },
        )
        assert bare_abandon.status_code == 409
        assert "bare HTTP 404" in bare_abandon.json()["message"]
        # Normal reconcile on bare 404 keeps the transfer uncertain.
        bare_reconcile = await client.post(
            f"{ADMIN}/transfers/{t1['transfer_id']}/reconcile",
            headers=_HEADERS,
            json={
                "confirmation": bounty_reconcile_confirmation(
                    transfer_id=t1["transfer_id"]
                ),
            },
        )
        assert bare_reconcile.status_code == 200
        assert bare_reconcile.json()["state"] == "uncertain"
        assert "bare 404" in (
            bare_reconcile.json()["transfers"][0]["error_detail"] or ""
        )

        # 6b. Abandon after Ditto attests permanent 404 -> failed, opens round 2!
        mode["get"] = "attested_not_found"
        # Same operator who dispatched cannot abandon (403).
        self_abandon = await client.post(
            f"{ADMIN}/transfers/{t1['transfer_id']}/reconcile",
            headers=_HEADERS,
            json={
                "manual_outcome": "failed",
                "reason": "self abandon must be refused",
                "confirmation": bounty_abandon_transfer_confirmation(
                    transfer_id=t1["transfer_id"]
                ),
            },
        )
        assert self_abandon.status_code == 403

        abandoned = await client.post(
            f"{ADMIN}/transfers/{t1['transfer_id']}/reconcile",
            headers=SECOND_OPERATOR,
            json={
                "manual_outcome": "failed",
                "reason": "confirmed permanent 404 at Ditto credit API after timeout",
                "confirmation": bounty_abandon_transfer_confirmation(
                    transfer_id=t1["transfer_id"]
                ),
            },
        )
        assert abandoned.status_code == 200, abandoned.text
        assert abandoned.json()["state"] == "failed"
        assert abandoned.json()["round"] == 2

        # 7. Fresh approval for round 2 -> dispatch succeeds with fresh key!
        assert (
            await _approve_credits(
                world, abandoned.json(), headers=ONE, policy_revision=1, round_number=2
            )
        ).status_code == 200
        mode["post"] = "confirmed"
        round2 = await _dispatch_live(world, abandoned.json(), round_number=2)
        assert round2.status_code == 200, round2.text
        settled = round2.json()
        assert settled["state"] == "confirmed"
        t2 = settled["transfers"][-1]
        expected_key_r2 = bounty_credit_idempotency_key(prize["obligation_id"], 2)
        assert t2["idempotency_key"] == expected_key_r2
        assert t2["external_receipt"] == f"grant-{expected_key_r2}"
        assert t2["error_detail"] is None

        # Verify report checks all pass for live ditto_credits payout.
        bounty_id = world.detail["summary"]["bounty_id"]
        op_view = (await client.get(f"{ADMIN}/{bounty_id}", headers=_HEADERS)).json()
        assert [
            (c["name"], c["ok"]) for c in op_view["report"]["checks"] if not c["ok"]
        ] == []

    await live_credits_executor.aclose()


async def test_live_ditto_credits_uncertain_reconciles_to_confirmed_via_lookup(
    session_maker,
):
    mode = {"post": "500"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(502, json={"error": "bad gateway"})
        if request.method == "GET":
            return httpx.Response(
                200,
                json={"status": "confirmed", "grant_id": "ditto-grant-recovered-42"},
            )
        return httpx.Response(405)

    credits_cfg = DittoBountyCreditsConfig(
        enabled=True,
        grant_url=CREDITS_GRANT_URL,
        api_token=CREDITS_API_TOKEN,
    )
    app = create_api_server(
        make_api_server_config(
            bounty_live_funding_enabled=True,
            bounty_award_funding_coldkey=AWARD_FUNDING_COLDKEY,
            bounty_credits=credits_cfg,
        )
    )
    app.state.admin_activity_session_maker = session_maker
    executor = DittoCreditsBountyTransferExecutor(
        credits_cfg, transport=httpx.MockTransport(handler)
    )
    app.state.bounty_transfer_executor = HybridBountyTransferExecutor(
        live=ManualBountyTransferExecutor(
            lambda: app.state.chain,
            netuid=118,
            award_funding_coldkey=AWARD_FUNDING_COLDKEY,
        ),
        live_credits=executor,
    )
    app.state.bounty_fee_verifier = HybridBountyFeeVerifier(
        live=FinneyBountyFeeVerifier(lambda: app.state.chain, netuid=118)
    )

    async with _signed_client(app) as client:
        world = World(app, client, session_maker)
        await world.start(
            ALICE,
            funding_mode="live",
            payout_asset="ditto_credits",
            reward_pool_alpha_rao=0,
            reward_pool_credits=CREDITS_POOL,
        )
        assert (await _policy_with_credits(world)).status_code == 200
        app.state.chain.get_finalized_block_hash = AsyncMock(
            return_value=LIVE_BLOCK_HASH
        )
        app.state.chain.get_extrinsic = AsyncMock(
            return_value=_stake_transfer_extrinsic(
                signer=ALICE.coldkey.ss58_address,
                destination=TERMS["fee_escrow_coldkey"],
                hotkey=TERMS["fee_escrow_hotkey"],
                amount=TERMS["entry_fee_alpha_rao"],
            )
        )
        app.state.chain.check_extrinsic_success = AsyncMock(return_value=True)

        held = (await world.hold(ALICE)).json()
        claim = (
            await client.post(
                f"{CLAIMS}/{held['claim_id']}/confirm",
                json={
                    "receipt": {
                        "block_hash": LIVE_BLOCK_HASH,
                        "block_number": 9_500_001,
                        "extrinsic_index": 3,
                    }
                },
            )
        ).json()
        submitted = (
            await client.post(
                f"{CLAIMS}/{claim['claim_id']}/submissions",
                json=submit_body(ALICE, claim),
            )
        ).json()
        accepted_claim = (
            await review(world, submitted, "accept", headers=AS_REVIEWER)
        ).json()
        prize = obligation(
            (await _award_credits(world, accepted_claim, 50_000_000)).json(), "award"
        )
        assert (
            await _approve_credits(world, prize, headers=ONE, policy_revision=1)
        ).status_code == 200
        async with session_maker() as session, session.begin():
            await upsert_coldkey_link(
                session,
                coldkey=ALICE.coldkey.ss58_address,
                ditto_user_id="ditto-alice-recover",
                ditto_email=None,
                linked_via="cli",
                now=datetime.now(UTC),
            )

        # Dispatch hits 502 -> uncertain.
        unc = (await _dispatch_live(world, prize)).json()
        assert unc["state"] == "uncertain"
        tid = unc["transfers"][0]["transfer_id"]

        # Chain receipt is rejected on a ditto_credits transfer (400).
        bad_receipt = await client.post(
            f"{ADMIN}/transfers/{tid}/reconcile",
            headers=_HEADERS,
            json={
                "receipt": {
                    "block_hash": LIVE_BLOCK_HASH,
                    "block_number": 9_500_002,
                    "extrinsic_index": 1,
                },
                "confirmation": bounty_reconcile_confirmation(transfer_id=tid),
            },
        )
        assert bad_receipt.status_code == 400

        # Reconcile queries Ditto by idempotency key and confirms with grant_id!
        reconciled = await client.post(
            f"{ADMIN}/transfers/{tid}/reconcile",
            headers=_HEADERS,
            json={"confirmation": bounty_reconcile_confirmation(transfer_id=tid)},
        )
        assert reconciled.status_code == 200, reconciled.text
        done = reconciled.json()
        assert done["state"] == "confirmed"
        assert done["transfers"][0]["external_receipt"] == "ditto-grant-recovered-42"
        assert mode["post"] == "500"

    await executor.aclose()


async def test_migration_downgrade_refuses_recorded_ditto_credits_data(
    app, client, session_maker
):
    world = World(app, client, session_maker)
    try:
        await world.start(
            ALICE,
            payout_asset="ditto_credits",
            reward_pool_alpha_rao=0,
            reward_pool_credits=CREDITS_POOL,
        )
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "downgrade", "4f9e2b6a8c15"],
            env=os.environ.copy(),
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0
        assert "refusing to drop recorded bounty ditto_credits payout data" in (
            result.stderr
        ), result.stderr
    finally:
        restored = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            env=os.environ.copy(),
            capture_output=True,
            text=True,
        )
        assert restored.returncode == 0, restored.stderr


async def test_obligation_view_skips_live_transfer_lookups_and_keeps_link_source(
    app, client, session_maker, monkeypatch
):
    from uuid import UUID, uuid4

    from ditto.api_server import bounty_claims, bounty_obligations
    from ditto.api_server.bounty_obligations import (
        current_policy,
        obligation_view,
    )
    from ditto.db.models import BountyClaim, BountyObligation, BountyTransfer

    world = World(app, client, session_maker)
    await world.start(
        ALICE,
        BOB,
        payout_asset="ditto_credits",
        reward_pool_alpha_rao=0,
        reward_pool_credits=CREDITS_POOL,
    )
    assert (await _policy_with_credits(world)).status_code == 200
    claim = await accepted(world, ALICE)
    prize = obligation((await _award_credits(world, claim, 50_000_000)).json(), "award")
    obligation_id = UUID(prize["obligation_id"])
    claim_id = UUID(claim["claim_id"])

    # Insert transfers in dispatched, uncertain, and confirmed states and verify:
    # 1) obligation_view does NOT invoke resolve_bounty_ditto_accounts_batch.
    # 2) Private view returns persisted payee_ditto_user_id + ditto_link_source.
    # 3) Public view omits both private fields.
    # 4) claim_views passes ditto_account_resolved=False for skipped states.
    for round_no, state_name, source_name in (
        (1, "dispatched", "hotkey"),
        (2, "uncertain", "coldkey"),
        (3, "confirmed", "hotkey"),
    ):
        async with session_maker() as session, session.begin():
            # Clean any previous transfer row by updating/re-creating fresh obligation
            # in a savepoint so we test each live state cleanly without violating
            # the append-only trigger.
            owed_row = await session.get(BountyObligation, obligation_id)
            assert owed_row is not None
            claim_row = await session.get(BountyClaim, claim_id)
            assert claim_row is not None
            now = datetime.now(UTC)
            transfer = BountyTransfer(
                transfer_id=uuid4(),
                obligation_id=obligation_id,
                round=round_no,
                asset="ditto_credits",
                executor="simulated",
                simulated=True,
                state=state_name,
                payee_ditto_user_id=f"ditto-user-{state_name}",
                ditto_link_source=source_name,
                idempotency_key=f"bounty-credit:{obligation_id}:r{round_no}",
                external_receipt=(
                    f"rehearsal:credits:{round_no}"
                    if state_name == "confirmed"
                    else None
                ),
                actor="op@ditto.ai",
                dispatched_at=now,
                settled_at=now if state_name == "confirmed" else None,
            )
            session.add(transfer)
            await session.flush()

            lookup_calls: list[object] = []

            async def _spy_batch(_session, *, pairs, calls=lookup_calls):
                calls.append(pairs)
                return {}

            monkeypatch.setattr(
                bounty_obligations, "resolve_bounty_ditto_accounts_batch", _spy_batch
            )
            monkeypatch.setattr(
                bounty_claims, "resolve_bounty_ditto_accounts_batch", _spy_batch
            )

            pol = await current_policy(session)
            priv = await obligation_view(session, owed_row, pol, include_private=True)
            pub = await obligation_view(session, owed_row, pol, include_private=False)
            assert lookup_calls == []
            assert priv.state == state_name
            assert priv.payee_ditto_user_id == f"ditto-user-{state_name}"
            assert priv.ditto_link_source == source_name
            assert priv.transfers[-1].ditto_link_source == source_name
            assert pub.payee_ditto_user_id is None
            assert pub.ditto_link_source is None
            assert pub.transfers[-1].payee_ditto_user_id is None
            assert pub.transfers[-1].ditto_link_source is None

            # Verify claim_views passes ditto_account_resolved=False for skipped states.
            resolved_flags: list[bool] = []
            real_obligation_view = bounty_claims.obligation_view

            async def _capture_view(
                *args,
                flags=resolved_flags,
                real_fn=real_obligation_view,
                **kwargs,
            ):
                if args[1].asset == "ditto_credits":
                    flags.append(bool(kwargs.get("ditto_account_resolved")))
                return await real_fn(*args, **kwargs)

            monkeypatch.setattr(bounty_claims, "obligation_view", _capture_view)
            views = await bounty_claims.claim_views(
                session, [claim_row], now=now, include_private=True
            )
            assert resolved_flags == [False]
            assert views[0].obligations[-1].ditto_link_source == source_name
            monkeypatch.setattr(bounty_claims, "obligation_view", real_obligation_view)
            await session.rollback()


async def test_idempotency_key_unique_index_excludes_simulated_transfers(
    app, client, session_maker
):
    from uuid import UUID, uuid4

    from sqlalchemy.exc import IntegrityError

    from ditto.db.models import BountyTransfer

    world = World(app, client, session_maker)
    await world.start(
        ALICE,
        BOB,
        payout_asset="ditto_credits",
        reward_pool_alpha_rao=0,
        reward_pool_credits=CREDITS_POOL,
    )
    assert (await _policy_with_credits(world)).status_code == 200
    claim_a = await accepted(world, ALICE)
    claim_b = await accepted(world, BOB)
    prize_a = obligation(
        (await _award_credits(world, claim_a, 50_000_000)).json(), "award"
    )
    prize_b = obligation(
        (await _award_credits(world, claim_b, 50_000_000)).json(), "award"
    )
    shared_key = f"bounty-credit:shared-test-key-{uuid4().hex[:8]}"
    now = datetime.now(UTC)

    # A simulated transfer must NOT block a live transfer from using the same key.
    async with session_maker() as session, session.begin():
        session.add(
            BountyTransfer(
                transfer_id=uuid4(),
                obligation_id=UUID(prize_a["obligation_id"]),
                round=1,
                asset="ditto_credits",
                executor="simulated",
                simulated=True,
                state="failed",
                payee_ditto_user_id="ditto-sim-user",
                ditto_link_source="coldkey",
                idempotency_key=shared_key,
                actor="op@ditto.ai",
                dispatched_at=now,
                settled_at=now,
            )
        )
        session.add(
            BountyTransfer(
                transfer_id=uuid4(),
                obligation_id=UUID(prize_b["obligation_id"]),
                round=1,
                asset="ditto_credits",
                executor="ditto_credits",
                simulated=False,
                state="failed",
                payee_ditto_user_id="ditto-live-user",
                ditto_link_source="coldkey",
                idempotency_key=shared_key,
                actor="op@ditto.ai",
                dispatched_at=now,
                settled_at=now,
            )
        )
        await session.flush()

        # A second LIVE transfer with the same idempotency_key MUST fail uniqueness.
        with pytest.raises(IntegrityError):
            async with session.begin_nested():
                session.add(
                    BountyTransfer(
                        transfer_id=uuid4(),
                        obligation_id=UUID(prize_a["obligation_id"]),
                        round=2,
                        asset="ditto_credits",
                        executor="ditto_credits",
                        simulated=False,
                        state="dispatched",
                        payee_ditto_user_id="ditto-live-user-2",
                        ditto_link_source="coldkey",
                        idempotency_key=shared_key,
                        actor="op@ditto.ai",
                        dispatched_at=now,
                    )
                )
                await session.flush()
        await session.rollback()


async def test_executor_post_bare_404_stays_uncertain():
    from types import SimpleNamespace
    from uuid import uuid4

    from ditto.api_server.bounty_credits import DittoCreditsBountyTransferExecutor
    from ditto.api_server.config import DittoBountyCreditsConfig

    obligation_stub = SimpleNamespace(
        obligation_id=uuid4(),
        claim_id=uuid4(),
        bounty_id=uuid4(),
        kind="award",
        asset="ditto_credits",
        amount_credits=50_000_000,
        payee_coldkey=ALICE.coldkey.ss58_address,
    )
    config = DittoBountyCreditsConfig(
        enabled=True,
        grant_url="https://api.heyditto.ai/api/internal/bounty/credits",
        api_token="test-token",
    )

    for status_code, expected_state in (
        (404, "uncertain"),
        (400, "failed"),
        (422, "failed"),
    ):

        def _handler(
            _request: httpx.Request, code: int = status_code
        ) -> httpx.Response:
            return httpx.Response(code, json={"error": f"status {code}"})

        executor = DittoCreditsBountyTransferExecutor(
            config,
            transport=httpx.MockTransport(_handler),
        )
        try:
            outcome = await executor.execute(
                uuid4(),
                obligation_stub,  # type: ignore[arg-type]
                rehearsal=None,
                payee_ditto_user_id="ditto-user-404",
                idempotency_key=f"bounty-credit:test-{status_code}",
            )
            assert outcome.state == expected_state
            assert f"HTTP {status_code}" in (outcome.error_detail or "")
        finally:
            await executor.aclose()
