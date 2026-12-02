"""Coldkey-signed Sign in with Ditto OAuth linking and credits:spend scope tests."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import bittensor
import httpx
import pytest

from ditto.api_models.miner_ditto_link import (
    coldkey_ditto_link_confirm_message,
    coldkey_ditto_link_start_message,
    coldkey_ditto_link_status_message,
    coldkey_ditto_link_unlink_message,
)
from ditto.api_server.ditto_link import DittoLinkClient
from ditto.tests.api_server.endpoints.test_miner_ditto_link import (
    CLIENT_ID,
    ISSUER,
    FakeProvider,
    _config,
    _install,
    _sign_in,
)
from ditto.tests.api_server.test_ditto_link import jwks_for, sign_id_token

pytestmark = pytest.mark.asyncio


class ScopedFakeProvider(FakeProvider):
    """Fake Ditto OIDC provider that returns a configurable granted ``scope``."""

    def __init__(self, *, granted_scope: str | None = "openid email") -> None:
        super().__init__()
        self.granted_scope = granted_scope

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/.well-known/jwks.json":
                return httpx.Response(200, json=jwks_for(self.key))
            if request.url.path == "/token":
                form = parse_qs(request.content.decode())
                self.token_requests.append(form)
                code = form.get("code", [""])[0]
                if code not in self.nonce_for_code:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                if form.get("client_secret") != ["app-secret"]:
                    return httpx.Response(400, json={"error": "invalid_client"})
                now = int(time.time())
                token = sign_id_token(
                    self.key,
                    {
                        "iss": ISSUER,
                        "aud": CLIENT_ID,
                        "sub": self.subject,
                        "nonce": self.nonce_for_code[code],
                        "iat": now,
                        "exp": now + 300,
                        "email": "coldkey@example.com",
                        "email_verified": True,
                    },
                )
                payload: dict[str, object] = {
                    "access_token": "at",
                    "id_token": token,
                }
                if self.granted_scope is not None:
                    payload["scope"] = self.granted_scope
                return httpx.Response(200, json=payload)
            return httpx.Response(404)

        return httpx.MockTransport(handler)


def _sig_hex(kp: bittensor.Keypair, payload: bytes) -> str:
    return "0x" + bytes(kp.sign(payload)).hex()


async def _accept_in_browser(
    client: httpx.AsyncClient, provider: FakeProvider, authorize_url: str
) -> tuple[str, httpx.Response]:
    params = parse_qs(urlparse(authorize_url).query)
    state = params["state"][0]
    nonce = params["nonce"][0]
    code = f"code-{uuid4().hex[:8]}"
    provider.nonce_for_code[code] = nonce
    cb = await client.get(
        "/api/v1/miner-auth/ditto/callback",
        params={"code": code, "state": state},
        follow_redirects=False,
    )
    assert cb.status_code == 302, cb.text
    accept_loc = cb.headers["location"]
    parsed = urlparse(accept_loc)
    page = await client.get(
        parsed.path,
        params=parse_qs(parsed.query),
        follow_redirects=False,
    )
    assert page.status_code == 200, page.text
    m = re.search(r'name="t" value="([^"]+)"', page.text)
    assert m is not None, page.text
    token = m.group(1)
    attempt = parse_qs(parsed.query)["attempt"][0]
    decided = await client.post(
        "/api/v1/miner-auth/ditto/accept",
        params={"attempt": attempt},
        data={"t": token, "decision": "accept"},
        follow_redirects=False,
    )
    assert decided.status_code == 303, decided.text
    return page.text, decided


async def test_coldkey_oauth_link_with_spend_scope_end_to_end(
    app, client, session_maker
):
    _install(app, session_maker)
    provider = ScopedFakeProvider(granted_scope="openid email credits:spend")
    app.state.ditto_link = DittoLinkClient(
        _config(allow_spend_scope=True), transport=provider.transport()
    )
    coldkey = bittensor.Keypair.create_from_uri("//ColdkeyAlice")
    other = bittensor.Keypair.create_from_uri("//ColdkeyMallory")

    # 1. Start a coldkey-signed link requesting credits:spend.
    nonce1 = uuid4()
    issued1 = datetime.now(UTC)
    start_body = {
        "miner_coldkey": coldkey.ss58_address,
        "client": "cli",
        "enable_payments": True,
        "nonce": str(nonce1),
        "issued_at": issued1.isoformat(),
        "signature": _sig_hex(
            coldkey,
            coldkey_ditto_link_start_message(
                netuid=118,
                miner_coldkey=coldkey.ss58_address,
                client="cli",
                enable_payments=True,
                nonce=nonce1,
                issued_at=issued1,
            ),
        ),
    }
    started = await client.post("/api/v1/coldkey/ditto-link/start", json=start_body)
    assert started.status_code == 200, started.text
    sdata = started.json()
    assert "credits:spend" in sdata["requested_scopes"]
    assert (
        "credits%3Aspend" in sdata["authorize_url"]
        or "credits:spend" in sdata["authorize_url"]
    )

    # Replaying the exact same start nonce is refused with 409.
    replay = await client.post("/api/v1/coldkey/ditto-link/start", json=start_body)
    assert replay.status_code == 409, replay.text

    # 2. Browser completes OIDC callback + Ditto-side acceptance page.
    accept_html, _ = await _accept_in_browser(client, provider, sdata["authorize_url"])
    assert coldkey.ss58_address in accept_html
    assert "credits:spend" in accept_html

    # Poll attempt with poll_token shows authenticated + credits_spend_enabled.
    polled = await client.get(
        f"/api/v1/coldkey/ditto-link/attempts/{sdata['attempt_id']}",
        headers={"authorization": f"Bearer {sdata['poll_token']}"},
    )
    assert polled.status_code == 200, polled.text
    pdata = polled.json()
    assert pdata["subject_kind"] == "coldkey"
    assert pdata["status"] == "authenticated"
    assert pdata["credits_spend_enabled"] is True
    assert "credits:spend" in pdata["granted_scopes"]

    # Wrong poll token gets 404.
    bad_poll = await client.get(
        f"/api/v1/coldkey/ditto-link/attempts/{sdata['attempt_id']}",
        headers={"authorization": "Bearer wrong-token"},
    )
    assert bad_poll.status_code == 404

    # Another coldkey cannot confirm Alice's attempt.
    m_nonce = uuid4()
    m_issued = datetime.now(UTC)
    steal = await client.post(
        f"/api/v1/coldkey/ditto-link/attempts/{sdata['attempt_id']}/confirm",
        json={
            "miner_coldkey": other.ss58_address,
            "nonce": str(m_nonce),
            "issued_at": m_issued.isoformat(),
            "signature": _sig_hex(
                other,
                coldkey_ditto_link_confirm_message(
                    netuid=118,
                    attempt_id=sdata["attempt_id"],
                    miner_coldkey=other.ss58_address,
                    nonce=m_nonce,
                    issued_at=m_issued,
                ),
            ),
        },
    )
    assert steal.status_code == 404

    # 3. Coldkey holder confirms the link with a fresh signature.
    c_nonce = uuid4()
    c_issued = datetime.now(UTC)
    confirmed = await client.post(
        f"/api/v1/coldkey/ditto-link/attempts/{sdata['attempt_id']}/confirm",
        json={
            "miner_coldkey": coldkey.ss58_address,
            "nonce": str(c_nonce),
            "issued_at": c_issued.isoformat(),
            "signature": _sig_hex(
                coldkey,
                coldkey_ditto_link_confirm_message(
                    netuid=118,
                    attempt_id=sdata["attempt_id"],
                    miner_coldkey=coldkey.ss58_address,
                    nonce=c_nonce,
                    issued_at=c_issued,
                ),
            ),
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    cdata = confirmed.json()
    assert cdata["status"] == "linked"
    assert cdata["coldkey_link"]["miner_coldkey"] == coldkey.ss58_address
    assert cdata["coldkey_link"]["ditto_user_id"] == "ditto-user-1"
    assert cdata["coldkey_link"]["credits_spend_enabled"] is True

    # 4. Signed status check sees the active link.
    st_nonce = uuid4()
    st_issued = datetime.now(UTC)
    status_resp = await client.post(
        "/api/v1/coldkey/ditto-link/status",
        json={
            "miner_coldkey": coldkey.ss58_address,
            "nonce": str(st_nonce),
            "issued_at": st_issued.isoformat(),
            "signature": _sig_hex(
                coldkey,
                coldkey_ditto_link_status_message(
                    netuid=118,
                    miner_coldkey=coldkey.ss58_address,
                    nonce=st_nonce,
                    issued_at=st_issued,
                ),
            ),
        },
    )
    assert status_resp.status_code == 200, status_resp.text
    assert status_resp.json()["allow_spend_scope"] is True
    assert status_resp.json()["link"]["credits_spend_enabled"] is True

    # 5. Signed unlink revokes the link.
    u_nonce = uuid4()
    u_issued = datetime.now(UTC)
    unlinked = await client.post(
        "/api/v1/coldkey/ditto-link/unlink",
        json={
            "miner_coldkey": coldkey.ss58_address,
            "nonce": str(u_nonce),
            "issued_at": u_issued.isoformat(),
            "signature": _sig_hex(
                coldkey,
                coldkey_ditto_link_unlink_message(
                    netuid=118,
                    miner_coldkey=coldkey.ss58_address,
                    nonce=u_nonce,
                    issued_at=u_issued,
                ),
            ),
        },
    )
    assert unlinked.status_code == 204

    st2_nonce = uuid4()
    st2_issued = datetime.now(UTC)
    after = await client.post(
        "/api/v1/coldkey/ditto-link/status",
        json={
            "miner_coldkey": coldkey.ss58_address,
            "nonce": str(st2_nonce),
            "issued_at": st2_issued.isoformat(),
            "signature": _sig_hex(
                coldkey,
                coldkey_ditto_link_status_message(
                    netuid=118,
                    miner_coldkey=coldkey.ss58_address,
                    nonce=st2_nonce,
                    issued_at=st2_issued,
                ),
            ),
        },
    )
    assert after.status_code == 200
    assert after.json()["link"] is None


async def test_spend_scope_refused_when_disabled_and_never_inferred_when_ungranted(
    app, client, session_maker
):
    _install(app, session_maker)
    provider = ScopedFakeProvider(granted_scope="openid email")
    app.state.ditto_link = DittoLinkClient(
        _config(allow_spend_scope=False), transport=provider.transport()
    )
    hotkey = bittensor.Keypair.create_from_uri("//HotkeySpend")
    token = await _sign_in(client, hotkey)

    # enable_payments=True is refused with 409 when allow_spend_scope=False.
    refused = await client.post(
        "/api/v1/me/ditto-link/start",
        headers={"authorization": f"Bearer {token}"},
        json={"client": "cli", "enable_payments": True},
    )
    assert refused.status_code == 409, refused.text

    # Even when allow_spend_scope=True and enable_payments=True is requested,
    # if Ditto only grants "openid email", credits_spend_enabled MUST stay False.
    app.state.ditto_link = DittoLinkClient(
        _config(allow_spend_scope=True), transport=provider.transport()
    )
    started = await client.post(
        "/api/v1/me/ditto-link/start",
        headers={"authorization": f"Bearer {token}"},
        json={"client": "cli", "enable_payments": True},
    )
    assert started.status_code == 200, started.text
    sdata = started.json()
    await _accept_in_browser(client, provider, sdata["authorize_url"])
    confirmed = await client.post(
        f"/api/v1/me/ditto-link/attempts/{sdata['attempt_id']}/confirm",
        headers={"authorization": f"Bearer {token}"},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["link"]["credits_spend_enabled"] is False
    assert confirmed.json()["link"]["granted_scopes"] == ["openid", "email"]


async def test_coldkey_start_rejects_invalid_signature(app, client, session_maker):
    _install(app, session_maker)
    provider = ScopedFakeProvider()
    app.state.ditto_link = DittoLinkClient(_config(), transport=provider.transport())
    coldkey = bittensor.Keypair.create_from_uri("//ColdkeyBadSig")
    resp = await client.post(
        "/api/v1/coldkey/ditto-link/start",
        json={
            "miner_coldkey": coldkey.ss58_address,
            "client": "cli",
            "enable_payments": False,
            "nonce": str(uuid4()),
            "issued_at": datetime.now(UTC).isoformat(),
            "signature": "0x" + "00" * 64,
        },
    )
    assert resp.status_code == 403


async def test_omitted_token_scope_callback_preserves_requested_scopes(
    app, client, session_maker
):
    _install(app, session_maker)
    provider = ScopedFakeProvider(granted_scope=None)
    app.state.ditto_link = DittoLinkClient(
        _config(allow_spend_scope=True), transport=provider.transport()
    )
    hotkey = bittensor.Keypair.create_from_uri("//HotkeyOmittedScope")
    token = await _sign_in(client, hotkey)

    # 1. Payment-enabled request with omitted token scope grants credits:spend.
    started_paid = await client.post(
        "/api/v1/me/ditto-link/start",
        headers={"authorization": f"Bearer {token}"},
        json={"client": "cli", "enable_payments": True},
    )
    assert started_paid.status_code == 200, started_paid.text
    sdata_paid = started_paid.json()
    await _accept_in_browser(client, provider, sdata_paid["authorize_url"])
    confirmed_paid = await client.post(
        f"/api/v1/me/ditto-link/attempts/{sdata_paid['attempt_id']}/confirm",
        headers={"authorization": f"Bearer {token}"},
    )
    assert confirmed_paid.status_code == 200, confirmed_paid.text
    assert confirmed_paid.json()["link"]["credits_spend_enabled"] is True
    assert confirmed_paid.json()["link"]["granted_scopes"] == [
        "openid",
        "email",
        "credits:spend",
    ]

    # 2. Identity-only request with omitted token scope does NOT grant credits:spend.
    started_id = await client.post(
        "/api/v1/me/ditto-link/start",
        headers={"authorization": f"Bearer {token}"},
        json={"client": "cli", "enable_payments": False},
    )
    assert started_id.status_code == 200, started_id.text
    sdata_id = started_id.json()
    await _accept_in_browser(client, provider, sdata_id["authorize_url"])
    confirmed_id = await client.post(
        f"/api/v1/me/ditto-link/attempts/{sdata_id['attempt_id']}/confirm",
        headers={"authorization": f"Bearer {token}"},
    )
    assert confirmed_id.status_code == 200, confirmed_id.text
    assert confirmed_id.json()["link"]["credits_spend_enabled"] is False
    assert confirmed_id.json()["link"]["granted_scopes"] == ["openid", "email"]


async def test_coldkey_signature_verification_offloads_to_thread(
    app, client, session_maker, monkeypatch
):
    from ditto.api_server.endpoints import miner_ditto_link

    _install(app, session_maker)
    provider = ScopedFakeProvider()
    app.state.ditto_link = DittoLinkClient(_config(), transport=provider.transport())
    coldkey = bittensor.Keypair.create_from_uri("//ColdkeyThread")
    offloaded: list[object] = []

    async def fake_to_thread(func, /, *args, **kwargs):
        offloaded.append(func)
        return func(*args, **kwargs)

    monkeypatch.setattr(miner_ditto_link.asyncio, "to_thread", fake_to_thread)

    nonce = uuid4()
    issued = datetime.now(UTC)
    resp = await client.post(
        "/api/v1/coldkey/ditto-link/status",
        json={
            "miner_coldkey": coldkey.ss58_address,
            "nonce": str(nonce),
            "issued_at": issued.isoformat(),
            "signature": _sig_hex(
                coldkey,
                coldkey_ditto_link_status_message(
                    netuid=118,
                    miner_coldkey=coldkey.ss58_address,
                    nonce=nonce,
                    issued_at=issued,
                ),
            ),
        },
    )
    assert resp.status_code == 200, resp.text
    assert offloaded == [miner_ditto_link._verify_coldkey_signature_sync]

    # Missing Authorization header on attempt poll still returns 401.
    no_auth = await client.get(f"/api/v1/coldkey/ditto-link/attempts/{uuid4()}")
    assert no_auth.status_code == 401


async def test_coldkey_nonce_retention_prunes_expired_and_keeps_active(session_maker):
    from datetime import timedelta

    from ditto.db.models import ColdkeyDittoLinkNonce
    from ditto.db.queries.miner_ditto_links import (
        COLDKEY_NONCE_RETENTION,
        record_coldkey_link_nonce,
    )

    now = datetime.now(UTC)
    expired_nonce = uuid4()
    active_nonce = uuid4()
    fresh_nonce = uuid4()
    coldkey = bittensor.Keypair.create_from_uri("//ColdkeyRetention").ss58_address

    async with session_maker() as session, session.begin():
        # Seed one expired nonce (past retention) and one still inside the
        # replay-protection window.
        assert await record_coldkey_link_nonce(
            session,
            nonce=expired_nonce,
            coldkey=coldkey,
            action="status",
            now=now - COLDKEY_NONCE_RETENTION - timedelta(minutes=1),
        )
        assert await record_coldkey_link_nonce(
            session,
            nonce=active_nonce,
            coldkey=coldkey,
            action="status",
            now=now - timedelta(hours=23),
        )

    async with session_maker() as session, session.begin():
        # Recording a fresh nonce prunes expired rows while keeping active ones.
        assert await record_coldkey_link_nonce(
            session,
            nonce=fresh_nonce,
            coldkey=coldkey,
            action="status",
            now=now,
        )
        assert await session.get(ColdkeyDittoLinkNonce, expired_nonce) is None
        assert await session.get(ColdkeyDittoLinkNonce, active_nonce) is not None
        assert await session.get(ColdkeyDittoLinkNonce, fresh_nonce) is not None
        # Active nonce still blocks replay.
        assert (
            await record_coldkey_link_nonce(
                session,
                nonce=active_nonce,
                coldkey=coldkey,
                action="status",
                now=now,
            )
            is False
        )
