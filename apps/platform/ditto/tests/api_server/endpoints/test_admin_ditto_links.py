"""Tests for Backroom Ditto-link visibility, canonical resolution, coldkey-swap
hardening, and coldkey attempt poll OpenAPI Bearer schema.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import bittensor
import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.ditto_link import DittoLinkClient, DittoLinkConfig
from ditto.db.models import (
    Agent,
    EvaluationPayment,
    FeedbackTrackContribution,
    MinerDittoLinkAttempt,
)
from ditto.db.queries.miner_ditto_links import (
    resolve_ditto_account_for_agent,
    resolve_ditto_account_for_coldkey,
    resolve_ditto_account_for_hotkey,
    resolve_ditto_accounts_for_hotkeys,
    revoke_coldkey_link,
    revoke_link,
    upsert_coldkey_link,
    upsert_link,
)
from ditto.tests.api_server.endpoints.test_miner_ditto_link import _install, _sign_in

ADMIN_TOKEN = "admin-ditto-links-test-token-at-least-32-chars"
ADMIN_HEADERS = {"authorization": f"Bearer {ADMIN_TOKEN}"}


def _ss58(uri: str) -> str:
    return bittensor.Keypair.create_from_uri(uri).ss58_address


async def _record_payment(
    session: AsyncSession,
    *,
    miner_hotkey: str,
    miner_coldkey: str,
    timestamp: datetime,
) -> Agent:
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey=miner_hotkey,
        name=f"agent-{uuid4().hex[:6]}",
        sha256="a" * 64,
        status=AgentStatus.EVALUATING,
        created_at=timestamp,
    )
    session.add(agent)
    await session.flush()
    session.add(
        EvaluationPayment(
            agent_id=agent.agent_id,
            miner_hotkey=miner_hotkey,
            miner_coldkey=miner_coldkey,
            block_hash=f"0x{uuid4().hex}{uuid4().hex}",
            extrinsic_index=0,
            amount_rao=1_000_000,
            dest_address=_ss58("//Dest"),
            timestamp=timestamp,
        )
    )
    await session.flush()
    return agent


async def test_admin_ditto_links_endpoint_posture_counts_filters_and_redaction(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    app.state.config = replace(app.state.config, admin_api_token=ADMIN_TOKEN)
    secret_value = "super-secret-client-secret-never-return"
    challenge_value = "callback-challenge-token-never-return"
    client_id_value = "dittobench-app-id-never-echo-raw"
    app.state.ditto_link = DittoLinkClient(
        DittoLinkConfig(
            enabled=True,
            issuer="https://ditto.example.test",
            client_id=client_id_value,
            client_secret=secret_value,
            redirect_url="https://dittobench.ai/api/v1/miner-auth/ditto/callback",
            return_url="https://dittobench.ai/#/reviews",
            allow_spend_scope=True,
            callback_challenge_token=challenge_value,
        )
    )

    # Admin auth is required.
    unauth = await client.get("/api/v1/admin/ditto-account-links")
    assert unauth.status_code == 401

    now = datetime.now(UTC)
    hk1 = _ss58("//AdminLinkHk1")
    hk2 = _ss58("//AdminLinkHk2")
    hk_revoked = _ss58("//AdminLinkHkRevoked")
    ck1 = _ss58("//AdminLinkCk1")
    ck2 = _ss58("//AdminLinkCk2")

    async with session_maker() as session, session.begin():
        await _record_payment(
            session, miner_hotkey=hk1, miner_coldkey=ck1, timestamp=now
        )
        await upsert_link(
            session,
            hotkey=hk1,
            ditto_user_id="user-alpha",
            ditto_email="alpha@private.example",
            miner_coldkey=ck1,
            granted_scopes="openid email credits:spend",
            credits_spend_enabled=True,
            linked_via="cli",
            session_id=None,
            now=now - timedelta(minutes=10),
        )
        await upsert_link(
            session,
            hotkey=hk2,
            ditto_user_id="user-beta",
            ditto_email="beta@private.example",
            miner_coldkey=ck2,
            granted_scopes="openid email",
            credits_spend_enabled=False,
            linked_via="dashboard",
            session_id=None,
            now=now - timedelta(minutes=5),
        )
        await upsert_link(
            session,
            hotkey=hk_revoked,
            ditto_user_id="user-revoked",
            ditto_email="revoked@private.example",
            miner_coldkey=None,
            granted_scopes="openid email credits:spend",
            credits_spend_enabled=True,
            linked_via="cli",
            session_id=None,
            now=now - timedelta(minutes=20),
        )
        await revoke_link(session, hotkey=hk_revoked, now=now - timedelta(minutes=1))

        await upsert_coldkey_link(
            session,
            coldkey=ck1,
            ditto_user_id="user-alpha",
            ditto_email="alpha-ck@private.example",
            granted_scopes="openid email credits:spend",
            credits_spend_enabled=True,
            linked_via="cli",
            now=now - timedelta(minutes=8),
        )
        await upsert_coldkey_link(
            session,
            coldkey=ck2,
            ditto_user_id="user-gamma",
            ditto_email="gamma-ck@private.example",
            granted_scopes="openid email",
            credits_spend_enabled=False,
            linked_via="cli",
            now=now - timedelta(minutes=2),
        )

        # Pending live attempts (2 live: 1 pending, 1 identity_verified) +
        # 2 non-live (1 expired pending, 1 linked) -> pending_attempts == 2.
        session.add_all(
            [
                MinerDittoLinkAttempt(
                    attempt_id=uuid4(),
                    subject_kind="coldkey",
                    miner_coldkey=ck1,
                    state_hash="1" * 64,
                    nonce="n1",
                    code_verifier="v1",
                    client="cli",
                    status="pending",
                    created_at=now,
                    expires_at=now + timedelta(minutes=5),
                ),
                MinerDittoLinkAttempt(
                    attempt_id=uuid4(),
                    subject_kind="coldkey",
                    miner_coldkey=ck2,
                    state_hash="2" * 64,
                    nonce="n2",
                    code_verifier="v2",
                    client="cli",
                    status="identity_verified",
                    created_at=now,
                    expires_at=now + timedelta(minutes=5),
                    accept_expires_at=now + timedelta(minutes=5),
                ),
                MinerDittoLinkAttempt(
                    attempt_id=uuid4(),
                    subject_kind="coldkey",
                    miner_coldkey=ck2,
                    state_hash="3" * 64,
                    nonce="n3",
                    code_verifier="v3",
                    client="cli",
                    status="pending",
                    created_at=now - timedelta(minutes=20),
                    expires_at=now - timedelta(minutes=5),
                ),
                MinerDittoLinkAttempt(
                    attempt_id=uuid4(),
                    subject_kind="coldkey",
                    miner_coldkey=ck1,
                    state_hash="4" * 64,
                    nonce="n4",
                    code_verifier="v4",
                    client="cli",
                    status="linked",
                    created_at=now - timedelta(minutes=5),
                    expires_at=now + timedelta(minutes=5),
                ),
            ]
        )

    resp = await client.get("/api/v1/admin/ditto-account-links", headers=ADMIN_HEADERS)
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    # Never leak client_id, client_secret, challenge token, or emails.
    for sensitive in (
        secret_value,
        challenge_value,
        client_id_value,
        "alpha@private.example",
        "beta@private.example",
        "alpha-ck@private.example",
    ):
        assert sensitive not in resp.text

    body = resp.json()
    assert body["config"] == {
        "enabled": True,
        "issuer": "https://ditto.example.test",
        "redirect_url": "https://dittobench.ai/api/v1/miner-auth/ditto/callback",
        "return_url": "https://dittobench.ai/#/reviews",
        "allow_spend_scope": True,
        "client_id_configured": True,
        "client_secret_configured": True,
        "callback_challenge_configured": True,
    }
    assert body["counts"] == {
        "miner_hotkey_links_active": 2,
        "coldkey_links_active": 2,
        "credits_spend_enabled_count": 2,
        "pending_attempts": 2,
    }
    assert [r["miner_hotkey"] for r in body["miner_ditto_links"]] == [hk2, hk1]
    assert [r["miner_coldkey"] for r in body["coldkey_ditto_links"]] == [ck2, ck1]
    assert body["miner_ditto_links_truncated"] is False
    assert body["coldkey_ditto_links_truncated"] is False

    # Bounded limit sets truncation flags cleanly.
    limited = await client.get(
        "/api/v1/admin/ditto-account-links",
        headers=ADMIN_HEADERS,
        params={"limit": 1},
    )
    assert limited.status_code == 200
    assert limited.json()["limit"] == 1
    assert len(limited.json()["miner_ditto_links"]) == 1
    assert len(limited.json()["coldkey_ditto_links"]) == 1
    assert limited.json()["miner_ditto_links_truncated"] is True
    assert limited.json()["coldkey_ditto_links_truncated"] is True

    # Exact filter by hotkey surfaces both the hotkey row and bound coldkey row.
    by_hk = await client.get(
        "/api/v1/admin/ditto-account-links",
        headers=ADMIN_HEADERS,
        params={"hotkey": hk1},
    )
    assert by_hk.status_code == 200
    assert [r["miner_hotkey"] for r in by_hk.json()["miner_ditto_links"]] == [hk1]
    assert by_hk.json()["miner_ditto_links"][0]["bound_coldkey"] == ck1
    assert by_hk.json()["miner_ditto_links"][0]["granted_scopes"] == [
        "openid",
        "email",
        "credits:spend",
    ]
    assert [r["miner_coldkey"] for r in by_hk.json()["coldkey_ditto_links"]] == [ck1]

    # Exact filter by ditto_user_id matches across both tables.
    by_user = await client.get(
        "/api/v1/admin/ditto-account-links",
        headers=ADMIN_HEADERS,
        params={"ditto_user_id": "user-alpha"},
    )
    assert by_user.status_code == 200
    assert [r["miner_hotkey"] for r in by_user.json()["miner_ditto_links"]] == [hk1]
    assert [r["miner_coldkey"] for r in by_user.json()["coldkey_ditto_links"]] == [ck1]

    # Exact filter by coldkey matches hotkey links bound to it + coldkey row.
    by_ck = await client.get(
        "/api/v1/admin/ditto-account-links",
        headers=ADMIN_HEADERS,
        params={"coldkey": ck2},
    )
    assert by_ck.status_code == 200
    assert [r["miner_hotkey"] for r in by_ck.json()["miner_ditto_links"]] == [hk2]
    assert [r["miner_coldkey"] for r in by_ck.json()["coldkey_ditto_links"]] == [ck2]


async def test_canonical_link_resolution_precedence_and_coldkey_swap_fail_closed(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    hk_swapped = _ss58("//CanonSwappedHk")
    hk_fallback = _ss58("//CanonFallbackHk")
    hk_conflict_a = _ss58("//CanonConflictA")
    hk_conflict_b = _ss58("//CanonConflictB")
    hk_agree_a = _ss58("//CanonAgreeA")
    hk_agree_b = _ss58("//CanonAgreeB")
    ck_old = _ss58("//CanonOldCk")
    ck_new = _ss58("//CanonNewCk")
    ck_conflict = _ss58("//CanonConflictCk")
    ck_agree = _ss58("//CanonAgreeCk")

    async with session_maker() as session, session.begin():
        # 1. hk_swapped was owned by ck_old and linked to user-old.
        agent_old = await _record_payment(
            session,
            miner_hotkey=hk_swapped,
            miner_coldkey=ck_old,
            timestamp=now - timedelta(hours=2),
        )
        await upsert_link(
            session,
            hotkey=hk_swapped,
            ditto_user_id="user-old-owner",
            ditto_email="old@example.com",
            miner_coldkey=ck_old,
            granted_scopes="openid email credits:spend",
            credits_spend_enabled=True,
            linked_via="cli",
            session_id=None,
            now=now - timedelta(hours=2),
        )
        # Before swap: resolves to user-old-owner.
        before = await resolve_ditto_account_for_hotkey(session, hk_swapped)
        assert before is not None
        assert before.ditto_user_id == "user-old-owner"
        assert before.source == "hotkey"

        # 2. Coldkey swap! ck_new now owns hk_swapped (newer payment by ck_new).
        agent_new = await _record_payment(
            session,
            miner_hotkey=hk_swapped,
            miner_coldkey=ck_new,
            timestamp=now - timedelta(minutes=10),
        )
        # ck_new has NOT linked a ColdkeyDittoLink yet -> MUST fail closed (None),
        # never routing to user-old-owner!
        swapped_unlinked = await resolve_ditto_account_for_hotkey(session, hk_swapped)
        assert swapped_unlinked is None
        batch_unlinked = await resolve_ditto_accounts_for_hotkeys(session, [hk_swapped])
        assert hk_swapped not in batch_unlinked

        # Agent-scoped resolution: old agent (paid by ck_old) keeps user-old-owner,
        # new agent (paid by ck_new) fails closed!
        resolved_old_agent = await resolve_ditto_account_for_agent(
            session, agent_id=agent_old.agent_id
        )
        assert resolved_old_agent is not None
        assert resolved_old_agent.ditto_user_id == "user-old-owner"
        assert (
            await resolve_ditto_account_for_agent(session, agent_id=agent_new.agent_id)
            is None
        )

        # 3. Once ck_new links a ColdkeyDittoLink, hk_swapped & agent_new resolve
        #    to ck_new's account (NEVER user-old-owner).
        await upsert_coldkey_link(
            session,
            coldkey=ck_new,
            ditto_user_id="user-new-owner",
            ditto_email="new@example.com",
            granted_scopes="openid email credits:spend",
            credits_spend_enabled=True,
            linked_via="cli",
            now=now - timedelta(minutes=5),
        )
        swapped_linked = await resolve_ditto_account_for_hotkey(session, hk_swapped)
        assert swapped_linked is not None
        assert swapped_linked.ditto_user_id == "user-new-owner"
        assert swapped_linked.source == "coldkey"

        resolved_new_agent = await resolve_ditto_account_for_agent(
            session, agent_id=agent_new.agent_id
        )
        assert resolved_new_agent is not None
        assert resolved_new_agent.ditto_user_id == "user-new-owner"
        assert resolved_new_agent.source == "coldkey"

        # 4. hk_fallback has no MinerDittoLink, falls back to ck_new's ColdkeyDittoLink.
        await _record_payment(
            session, miner_hotkey=hk_fallback, miner_coldkey=ck_new, timestamp=now
        )
        batch_both = await resolve_ditto_accounts_for_hotkeys(
            session, [hk_swapped, hk_fallback]
        )
        assert batch_both[hk_swapped].ditto_user_id == "user-new-owner"
        assert batch_both[hk_fallback].ditto_user_id == "user-new-owner"
        assert batch_both[hk_fallback].source == "coldkey"

        # 5. resolve_ditto_account_for_coldkey:
        #    a) Direct ColdkeyDittoLink wins immediately.
        direct_ck = await resolve_ditto_account_for_coldkey(session, ck_new)
        assert direct_ck is not None
        assert direct_ck.ditto_user_id == "user-new-owner"
        assert direct_ck.source == "coldkey"

        #    b) After revoking ck_new's direct link, passing hk_swapped (bound to
        #       ck_old != ck_new) MUST NOT resolve to user-old-owner!
        await revoke_coldkey_link(session, coldkey=ck_new, now=now)
        assert (
            await resolve_ditto_account_for_coldkey(
                session, ck_new, verified_hotkeys=(hk_swapped,)
            )
            is None
        )

        #    c) Two verified hotkeys pointing to conflicting Ditto accounts fail closed.
        await upsert_link(
            session,
            hotkey=hk_conflict_a,
            ditto_user_id="user-one",
            ditto_email=None,
            miner_coldkey=ck_conflict,
            linked_via="cli",
            session_id=None,
            now=now,
        )
        await upsert_link(
            session,
            hotkey=hk_conflict_b,
            ditto_user_id="user-two",
            ditto_email=None,
            miner_coldkey=ck_conflict,
            linked_via="cli",
            session_id=None,
            now=now,
        )
        assert (
            await resolve_ditto_account_for_coldkey(
                session,
                ck_conflict,
                verified_hotkeys=(hk_conflict_a, hk_conflict_b),
            )
            is None
        )

        #    d) Two verified hotkeys agreeing on one Ditto account resolve cleanly
        #       (and prefer credits_spend_enabled=True deterministically).
        await upsert_link(
            session,
            hotkey=hk_agree_a,
            ditto_user_id="user-shared",
            ditto_email=None,
            miner_coldkey=ck_agree,
            granted_scopes="openid email",
            credits_spend_enabled=False,
            linked_via="cli",
            session_id=None,
            now=now,
        )
        await upsert_link(
            session,
            hotkey=hk_agree_b,
            ditto_user_id="user-shared",
            ditto_email=None,
            miner_coldkey=ck_agree,
            granted_scopes="openid email credits:spend",
            credits_spend_enabled=True,
            linked_via="cli",
            session_id=None,
            now=now,
        )
        agreed = await resolve_ditto_account_for_coldkey(
            session, ck_agree, verified_hotkeys=(hk_agree_a, hk_agree_b)
        )
        assert agreed is not None
        assert agreed.ditto_user_id == "user-shared"
        assert agreed.credits_spend_enabled is True
        assert agreed.source == "hotkey"


async def test_me_ditto_link_and_feedback_track_harden_coldkey_swap_and_fallback(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    kp = bittensor.Keypair.create_from_uri("//SwappedMinerSession")
    auth = {"authorization": f"Bearer {await _sign_in(client, kp)}"}
    ck_old = _ss58("//SwappedMinerOldCk")
    ck_new = _ss58("//SwappedMinerNewCk")
    now = datetime.now(UTC)

    async with session_maker() as session, session.begin():
        await _record_payment(
            session,
            miner_hotkey=kp.ss58_address,
            miner_coldkey=ck_old,
            timestamp=now - timedelta(hours=2),
        )
        await upsert_link(
            session,
            hotkey=kp.ss58_address,
            ditto_user_id="prev-owner-user",
            ditto_email="prev@example.com",
            miner_coldkey=ck_old,
            linked_via="cli",
            session_id=None,
            now=now - timedelta(hours=2),
        )
        await upsert_coldkey_link(
            session,
            coldkey=ck_old,
            ditto_user_id="prev-owner-ck-user",
            ditto_email="prev-ck@example.com",
            linked_via="cli",
            now=now - timedelta(hours=2),
        )
        session.add_all(
            [
                FeedbackTrackContribution(
                    contribution_id=uuid4(),
                    ditto_user_id="prev-owner-user",
                    source="ditto_feedback",
                    external_ref="FB-OLD-1",
                    kind="report",
                    recorded_by="ditto-backend",
                    recorded_at=now,
                    updated_at=now,
                ),
                FeedbackTrackContribution(
                    contribution_id=uuid4(),
                    ditto_user_id="new-owner-ck-user",
                    source="ditto_feedback",
                    external_ref="FB-NEW-1",
                    kind="shipped",
                    recorded_by="ditto-backend",
                    recorded_at=now,
                    updated_at=now,
                ),
            ]
        )
        # Swap hotkey to ck_new (no ck_new ColdkeyDittoLink yet).
        await _record_payment(
            session,
            miner_hotkey=kp.ss58_address,
            miner_coldkey=ck_new,
            timestamp=now - timedelta(minutes=5),
        )

    # /me/ditto-link must NOT leak prev-owner's hotkey link or ck_old's coldkey link.
    me_link = await client.get("/api/v1/me/ditto-link", headers=auth)
    assert me_link.status_code == 200, me_link.text
    assert me_link.json()["link"] is None
    assert me_link.json()["coldkey_link"] is None
    assert "prev@example.com" not in me_link.text
    assert "prev-ck@example.com" not in me_link.text

    # /me/feedback-track and /public/feedback-track/{hotkey} must NOT show prev-owner.
    me_fb = await client.get("/api/v1/me/feedback-track", headers=auth)
    assert me_fb.status_code == 200
    assert me_fb.json()["linked"] is False
    assert me_fb.json()["counts"] == {}
    pub_fb = await client.get(f"/api/v1/public/feedback-track/{kp.ss58_address}")
    assert pub_fb.status_code == 200
    assert pub_fb.json()["linked"] is False
    assert pub_fb.json()["total"] == 0

    # Once ck_new links a ColdkeyDittoLink, both /me/ditto-link and feedback-track
    # resolve cleanly to ck_new's account.
    async with session_maker() as session, session.begin():
        await upsert_coldkey_link(
            session,
            coldkey=ck_new,
            ditto_user_id="new-owner-ck-user",
            ditto_email="new-ck@example.com",
            linked_via="cli",
            now=now,
        )

    me_link_after = await client.get("/api/v1/me/ditto-link", headers=auth)
    assert me_link_after.status_code == 200
    assert me_link_after.json()["link"] is None
    assert me_link_after.json()["coldkey_link"]["miner_coldkey"] == ck_new
    assert me_link_after.json()["coldkey_link"]["ditto_user_id"] == "new-owner-ck-user"

    me_fb_after = await client.get("/api/v1/me/feedback-track", headers=auth)
    assert me_fb_after.status_code == 200
    assert me_fb_after.json()["linked"] is True
    assert me_fb_after.json()["ditto_user_id"] == "new-owner-ck-user"
    assert me_fb_after.json()["counts"] == {"shipped": 1}

    pub_fb_after = await client.get(f"/api/v1/public/feedback-track/{kp.ss58_address}")
    assert pub_fb_after.status_code == 200
    assert pub_fb_after.json()["linked"] is True
    assert pub_fb_after.json()["counts"] == {"shipped": 1}
    assert pub_fb_after.json()["total"] == 1
    assert "new-owner-ck-user" not in pub_fb_after.text


async def test_coldkey_poll_openapi_declares_bearer_security_and_validates_runtime(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    spec = app.openapi()

    poll_op = spec["paths"]["/api/v1/coldkey/ditto-link/attempts/{attempt_id}"]["get"]
    assert poll_op.get("security") == [{"ColdkeyPollBearer": []}]
    scheme = spec["components"]["securitySchemes"]["ColdkeyPollBearer"]
    assert scheme["type"] == "http"
    assert scheme["scheme"] == "bearer"

    header_params = [
        p for p in poll_op.get("parameters", []) if p.get("in") == "header"
    ]
    assert header_params == []
    assert "401" in poll_op["responses"]

    # Runtime validation stays exact: missing, non-Bearer, or empty Bearer -> 401.
    attempt_id = uuid4()
    assert (
        await client.get(f"/api/v1/coldkey/ditto-link/attempts/{attempt_id}")
    ).status_code == 401
    assert (
        await client.get(
            f"/api/v1/coldkey/ditto-link/attempts/{attempt_id}",
            headers={"Authorization": "Basic dXNlcjpwYXNz"},
        )
    ).status_code == 401
    assert (
        await client.get(
            f"/api/v1/coldkey/ditto-link/attempts/{attempt_id}",
            headers={"Authorization": "Bearer    "},
        )
    ).status_code == 401
    # Unknown attempt with well-formed Bearer token -> 404.
    assert (
        await client.get(
            f"/api/v1/coldkey/ditto-link/attempts/{attempt_id}",
            headers={"Authorization": "Bearer some-unknown-poll-token"},
        )
    ).status_code == 404
