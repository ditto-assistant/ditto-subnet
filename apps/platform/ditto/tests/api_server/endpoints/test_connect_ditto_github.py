"""Connect Ditto reuses provider consent without changing signed miner proofs."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

import bittensor
import httpx
import pytest
from fastapi import HTTPException, Request

from ditto.api_models.contributor_identity import GithubLinkRequest
from ditto.api_models.miner_ditto_link import coldkey_ditto_link_start_message
from ditto.api_server.ditto_link import DittoLinkClient, DittoLinkRejected
from ditto.api_server.endpoints.miner_github_link import (
    _attempt_owned_by_miner,
    confirm,
)
from ditto.chain.models import BlockInfo
from ditto.db.models import MinerGithubLinkAttempt
from ditto.tests.api_server.endpoints.test_coldkey_ditto_link import (
    ScopedFakeProvider,
    _accept_in_browser,
    _sig_hex,
)
from ditto.tests.api_server.endpoints.test_miner_ditto_link import (
    FakeProvider,
    _accept_params,
    _config,
    _decide,
    _install,
    _sign_in,
)
from ditto.tests.api_server.endpoints.test_miner_github_link import signed_link

pytestmark = pytest.mark.asyncio

GITHUB_SCOPES = "openid email connection:github:read"


@pytest.mark.parametrize(
    "document",
    [
        None,
        [],
        "invalid",
        7,
        {"sub": "ditto-user-1", "ready": True, "requirements": None},
        {"sub": "ditto-user-1", "ready": True, "requirements": {}},
        {"sub": "ditto-user-1", "ready": True, "requirements": [None]},
        {
            "sub": "ditto-user-1",
            "ready": True,
            "requirements": [{"app": "github", "identity": None}],
        },
        {
            "sub": "ditto-user-1",
            "ready": True,
            "requirements": [
                {
                    "app": "github",
                    "status": "connected",
                    "identity": {"id": "9223372036854775808", "login": "miner"},
                }
            ],
        },
    ],
)
async def test_malformed_connections_are_rejected_as_a_link_failure(document):
    provider = FakeProvider()
    provider.nonce_for_code["malformed-code"] = "nonce"
    delegate = provider.transport()

    def handle(request):
        if request.url.path == "/oauth/connections":
            return httpx.Response(
                200,
                content=json.dumps(document),
                headers={"content-type": "application/json"},
            )
        return delegate.handle_request(request)

    service = DittoLinkClient(
        _config(scopes=GITHUB_SCOPES), transport=httpx.MockTransport(handle)
    )
    try:
        with pytest.raises(DittoLinkRejected, match="Connect GitHub"):
            await service.exchange_code(
                code="malformed-code", code_verifier="verifier", nonce="nonce"
            )
    finally:
        await service.aclose()


async def test_both_disabled_gates_block_proofs_before_database_access():
    state = SimpleNamespace(
        github_link=SimpleNamespace(
            enabled=False, config=SimpleNamespace(enabled=False)
        ),
        ditto_link=SimpleNamespace(enabled=False),
    )
    request = Request({"type": "http", "app": SimpleNamespace(state=state)})
    database = AsyncMock()
    key = bittensor.Keypair.create_from_uri("//Alice")
    body = GithubLinkRequest.model_validate(signed_link(key, str(uuid4())))
    with pytest.raises(HTTPException) as rejected:
        await confirm(body, request, database)
    assert rejected.value.status_code == 503
    database.get.assert_not_awaited()


async def test_enabled_ditto_does_not_bypass_a_disabled_direct_github_gate():
    state = SimpleNamespace(
        github_link=SimpleNamespace(enabled=False),
        ditto_link=SimpleNamespace(enabled=True),
    )
    request = Request({"type": "http", "app": SimpleNamespace(state=state)})
    database = AsyncMock()
    database.get.return_value = None  # No server-created Ditto attempt.
    key = bittensor.Keypair.create_from_uri("//Alice")
    body = GithubLinkRequest.model_validate(signed_link(key, str(uuid4())))
    with pytest.raises(HTTPException) as rejected:
        await confirm(body, request, database)
    assert rejected.value.status_code == 503
    database.rollback.assert_awaited_once()


@pytest.mark.parametrize("malformed_json", [False, True])
async def test_connection_provider_outage_suggests_retry(malformed_json):
    provider = FakeProvider()
    provider.nonce_for_code["outage-code"] = "nonce"
    delegate = provider.transport()

    def handle(request):
        if request.url.path == "/oauth/connections":
            return (
                httpx.Response(
                    200, content="{", headers={"content-type": "application/json"}
                )
                if malformed_json
                else httpx.Response(503)
            )
        return delegate.handle_request(request)

    service = DittoLinkClient(
        _config(scopes=GITHUB_SCOPES), transport=httpx.MockTransport(handle)
    )
    try:
        with pytest.raises(DittoLinkRejected, match="Try again"):
            await service.exchange_code(
                code="outage-code", code_verifier="verifier", nonce="nonce"
            )
    finally:
        await service.aclose()


async def test_only_confirmed_ditto_pairings_allow_same_hotkey_session_handoff():
    original, cli = uuid4(), uuid4()
    attempt = SimpleNamespace(session_id=original, hotkey="alice")
    miner = SimpleNamespace(session_id=cli, miner_hotkey="alice")
    paired = SimpleNamespace(
        session_id=original,
        miner_hotkey="alice",
        status="linked",
        user_accepted_at=object(),
    )
    assert _attempt_owned_by_miner(attempt, miner, paired)
    assert not _attempt_owned_by_miner(attempt, miner, None)
    assert not _attempt_owned_by_miner(
        attempt, SimpleNamespace(session_id=cli, miner_hotkey="bob"), paired
    )
    paired.status = "authenticated"
    assert not _attempt_owned_by_miner(attempt, miner, paired)
    paired.status = "linked"
    paired.user_accepted_at = None
    assert not _attempt_owned_by_miner(attempt, miner, paired)


@pytest.mark.parametrize("separate_session", [False, True])
@pytest.mark.parametrize("github_link_enabled", [True, False])
@pytest.mark.parametrize("ditto_link_enabled", [True, False])
async def test_connect_ditto_then_sign_the_same_github_proof(
    app,
    client,
    session_maker,
    github_link_enabled,
    ditto_link_enabled,
    separate_session,
):
    _install(app, session_maker)
    provider = FakeProvider()
    app.state.ditto_link = DittoLinkClient(
        _config(scopes=GITHUB_SCOPES), transport=provider.transport()
    )
    # The direct OAuth app can be disabled for the Ditto path. The Ditto gate
    # remains authoritative if it is disabled after consent was approved.
    app.state.github_link.config = replace(
        app.state.github_link.config, enabled=github_link_enabled
    )
    owner = bittensor.Keypair.create_from_uri("//Bob").ss58_address
    app.state.chain = SimpleNamespace(
        get_finalized_block=AsyncMock(
            return_value=BlockInfo(number=123, hash="0x" + "ab" * 32)
        ),
        get_coldkey_for_hotkey=AsyncMock(return_value=owner),
    )
    key = bittensor.Keypair.create_from_uri("//Alice")
    auth = {"authorization": f"Bearer {await _sign_in(client, key)}"}
    started = await client.post(
        "/api/v1/me/ditto-link/start", headers=auth, json={"client": "cli"}
    )
    attempt = started.json()["attempt_id"]
    query = parse_qs(urlparse(started.json()["authorize_url"]).query)
    assert "connection:github:read" in query["scope"][0].split()
    provider.nonce_for_code["connect-code"] = query["nonce"][0]
    callback = await client.get(
        "/api/v1/miner-auth/ditto/callback",
        params={"code": "connect-code", "state": query["state"][0]},
    )
    # Accepting also approves this GitHub account, so the page has to name it.
    page = await client.get(
        "/api/v1/miner-auth/ditto/accept", params=_accept_params(callback)
    )
    assert "<strong>@miner</strong> (account ID 123)" in page.text
    assert "claim GitHub bounty credit as <strong>@miner</strong>" in page.text
    body = signed_link(key, attempt, user_id=123, login="miner")
    early = await client.post("/api/v1/me/github-link/confirm", headers=auth, json=body)
    assert early.status_code == 409
    assert (
        await _decide(client, _accept_params(callback), "accept")
    ).status_code == 303
    early = await client.post("/api/v1/me/github-link/confirm", headers=auth, json=body)
    assert early.status_code == 409
    linked = await client.post(
        f"/api/v1/me/ditto-link/attempts/{attempt}/confirm", headers=auth
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["github_proof_attempt_id"] == attempt
    if separate_session:
        auth = {"authorization": f"Bearer {await _sign_in(client, key)}"}
        polled = await client.get(
            f"/api/v1/me/github-link/attempts/{attempt}", headers=auth
        )
        assert polled.status_code == 200, polled.text
        assert polled.json()["github_user_id"] == 123
    app.state.ditto_link.config = replace(
        app.state.ditto_link.config, enabled=ditto_link_enabled
    )
    signed = await client.post(
        "/api/v1/me/github-link/confirm", headers=auth, json=body
    )
    if not ditto_link_enabled:
        assert signed.status_code == 503
        status = await client.get("/api/v1/me/github-link", headers=auth)
        assert status.json()["link"] is None
        return
    assert signed.status_code == 200, signed.text
    assert signed.json()["github_user_id"] == 123
    assert signed.json()["signature"] == body["proof"]["signature"]
    assert signed.json()["owner_block"] == 123
    assert len(provider.token_requests) == 1
    replay = await client.post(
        "/api/v1/me/github-link/confirm", headers=auth, json=body
    )
    assert replay.status_code == 409


@pytest.mark.parametrize("wrong_subject", [False, True])
async def test_missing_or_other_accounts_connection_never_becomes_a_proof(
    app, client, session_maker, wrong_subject
):
    _install(app, session_maker)
    provider = FakeProvider()
    provider.connection_ready = wrong_subject
    provider.connection_subject = "another-account" if wrong_subject else None
    app.state.ditto_link = DittoLinkClient(
        _config(scopes=GITHUB_SCOPES), transport=provider.transport()
    )
    key = bittensor.Keypair.create_from_uri("//Alice")
    auth = {"authorization": f"Bearer {await _sign_in(client, key)}"}
    started = await client.post(
        "/api/v1/me/ditto-link/start", headers=auth, json={"client": "cli"}
    )
    query = parse_qs(urlparse(started.json()["authorize_url"]).query)
    provider.nonce_for_code["bad-code"] = query["nonce"][0]
    callback = await client.get(
        "/api/v1/miner-auth/ditto/callback",
        params={"code": "bad-code", "state": query["state"][0]},
    )
    assert "ditto=error" in callback.headers["location"]
    proof = await client.get(
        f"/api/v1/me/github-link/attempts/{started.json()['attempt_id']}", headers=auth
    )
    assert proof.status_code == 404


async def test_ditto_still_links_when_the_github_scope_is_not_granted(
    app, client, session_maker
):
    """A Ditto deployment without the scope must not break account linking."""
    _install(app, session_maker)
    provider = ScopedFakeProvider(granted_scope="openid email")
    app.state.ditto_link = DittoLinkClient(
        _config(scopes=GITHUB_SCOPES), transport=provider.transport()
    )
    key = bittensor.Keypair.create_from_uri("//Alice")
    auth = {"authorization": f"Bearer {await _sign_in(client, key)}"}
    started = await client.post(
        "/api/v1/me/ditto-link/start", headers=auth, json={"client": "cli"}
    )
    page, _ = await _accept_in_browser(
        client, provider, started.json()["authorize_url"]
    )
    assert "GitHub" not in page
    linked = await client.post(
        f"/api/v1/me/ditto-link/attempts/{started.json()['attempt_id']}/confirm",
        headers=auth,
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["status"] == "linked"
    assert linked.json()["github_proof_attempt_id"] is None


@pytest.mark.parametrize("granted_scope", ["openid email", GITHUB_SCOPES])
async def test_coldkey_links_never_request_or_record_a_github_proof(
    app, client, session_maker, granted_scope
):
    """Coldkey attempts have no hotkey, which a GitHub proof attempt requires."""
    _install(app, session_maker)
    provider = FakeProvider()
    provider.granted_scope = granted_scope
    app.state.ditto_link = DittoLinkClient(
        _config(scopes=GITHUB_SCOPES), transport=provider.transport()
    )
    coldkey = bittensor.Keypair.create_from_uri("//ColdkeyAlice")
    nonce, issued_at = uuid4(), datetime.now(UTC)
    started = await client.post(
        "/api/v1/coldkey/ditto-link/start",
        json={
            "miner_coldkey": coldkey.ss58_address,
            "client": "cli",
            "nonce": str(nonce),
            "issued_at": issued_at.isoformat(),
            "signature": _sig_hex(
                coldkey,
                coldkey_ditto_link_start_message(
                    netuid=118,
                    miner_coldkey=coldkey.ss58_address,
                    client="cli",
                    enable_payments=False,
                    nonce=nonce,
                    issued_at=issued_at,
                ),
            ),
        },
    )
    assert started.status_code == 200, started.text
    assert started.json()["requested_scopes"] == ["openid", "email"]
    page, _ = await _accept_in_browser(
        client, provider, started.json()["authorize_url"]
    )
    assert coldkey.ss58_address in page and "GitHub" not in page
    async with session_maker() as session:
        attempt_id = UUID(started.json()["attempt_id"])
        assert await session.get(MinerGithubLinkAttempt, attempt_id) is None
