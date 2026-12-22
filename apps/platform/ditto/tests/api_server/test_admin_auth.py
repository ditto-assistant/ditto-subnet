"""Tests for Platform admin auth, actor binding, IP allowlist, and batch signing."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import uuid4

import httpx
import pytest
from fastapi import Depends, FastAPI, Request
from sqlalchemy import select

from ditto.api_server.admin_auth import (
    AdminOperatorToken,
    admin_internal_signing_secret,
    is_valid_admin_authorization,
    mint_signed_admin_token,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.db.models import AdminActivity

SIGNING_KEY_V1 = "v1-admin-signing-key-with-at-least-32-chars"
SIGNING_KEY_V2 = "v2-admin-signing-key-with-at-least-32-chars"
OPERATOR_TOKEN_ALICE = "alice-operator-token-with-at-least-32-chars"
OPERATOR_TOKEN_EXPIRED = "expired-operator-token-at-least-32-chars"
LEGACY_TOKEN = "legacy-shared-admin-token-at-least-32-chars"


def _install_test_routes(app: FastAPI, session_maker=None) -> None:
    if session_maker is not None:
        app.state.session_maker = session_maker
        app.state.admin_activity_session_maker = session_maker

        async def _session():
            async with session_maker() as session:
                yield session

        app.dependency_overrides[get_session] = _session

    @app.get("/api/v1/admin/auth-probe")
    async def _probe_get(
        request: Request,
        _admin: Annotated[None, Depends(require_admin)],
    ) -> dict[str, str | None]:
        return {
            "actor": getattr(request.state, "authenticated_admin_actor", None),
            "method": getattr(request.state, "admin_auth_method", None),
        }

    @app.post("/api/v1/admin/auth-probe/{agent_id}")
    async def _probe_post(
        agent_id: str,
        request: Request,
        payload: dict,
        _admin: Annotated[None, Depends(require_admin)],
    ) -> dict[str, str | None]:
        del payload
        return {
            "agent_id": agent_id,
            "actor": getattr(request.state, "authenticated_admin_actor", None),
            "method": getattr(request.state, "admin_auth_method", None),
        }


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _raw_signed_token(payload: dict, secret: str) -> str:
    payload_b64 = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"ditto-admin-v1.{payload_b64}".encode("ascii")
    sig_b64 = _b64url(
        hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    )
    return f"ditto-admin-v1.{payload_b64}.{sig_b64}"


def _client_with_ip(app: FastAPI, peer_ip: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(peer_ip, 54321)),
        base_url="http://testserver",
    )


@pytest.mark.asyncio
async def test_unconfigured_admin_returns_503(app: FastAPI, client: httpx.AsyncClient):
    app.state.config = replace(
        app.state.config,
        admin_api_token=None,
        admin_signing_keys={},
        admin_operator_tokens=(),
    )
    _install_test_routes(app)

    response = await client.get(
        "/api/v1/admin/auth-probe",
        headers={"Authorization": f"Bearer {LEGACY_TOKEN}"},
    )
    assert response.status_code == 503
    assert response.json()["message"] == "admin API is not configured"


@pytest.mark.asyncio
async def test_signed_token_valid_rotation_and_actor_binding(
    app: FastAPI, client: httpx.AsyncClient
):
    app.state.config = replace(
        app.state.config,
        admin_api_token=None,
        admin_signing_keys={"v1": SIGNING_KEY_V1, "v2": SIGNING_KEY_V2},
    )
    _install_test_routes(app)

    tok_v1 = mint_signed_admin_token(
        secret=SIGNING_KEY_V1, key_id="v1", actor="alice@heyditto.ai", ttl_seconds=60
    )
    tok_v2 = mint_signed_admin_token(
        secret=SIGNING_KEY_V2, key_id="v2", actor="bob@heyditto.ai", ttl_seconds=60
    )

    resp_v1 = await client.get(
        "/api/v1/admin/auth-probe",
        headers={
            "Authorization": f"Bearer {tok_v1}",
            "X-Admin-Actor": "Alice@HeyDitto.ai",
        },
    )
    assert resp_v1.status_code == 200
    assert resp_v1.json() == {"actor": "alice@heyditto.ai", "method": "signed_token"}

    resp_v2 = await client.get(
        "/api/v1/admin/auth-probe",
        headers={
            "Authorization": f"Bearer {tok_v2}",
            "X-Admin-Actor": "bob@heyditto.ai",
        },
    )
    assert resp_v2.status_code == 200
    assert resp_v2.json() == {"actor": "bob@heyditto.ai", "method": "signed_token"}

    # Forged X-Admin-Actor is rejected with 403 across all admin endpoints.
    forged = await client.get(
        "/api/v1/admin/auth-probe",
        headers={
            "Authorization": f"Bearer {tok_v1}",
            "X-Admin-Actor": "bob@heyditto.ai",
        },
    )
    assert forged.status_code == 403
    assert (
        forged.json()["message"]
        == "X-Admin-Actor does not match authenticated admin credential"
    )

    # Completing rotation by dropping v1 rejects v1 while v2 keeps working.
    app.state.config = replace(
        app.state.config, admin_signing_keys={"v2": SIGNING_KEY_V2}
    )
    assert (
        await client.get(
            "/api/v1/admin/auth-probe",
            headers={"Authorization": f"Bearer {tok_v1}"},
        )
    ).status_code == 401
    assert (
        await client.get(
            "/api/v1/admin/auth-probe",
            headers={"Authorization": f"Bearer {tok_v2}"},
        )
    ).status_code == 200


@pytest.mark.asyncio
async def test_signed_token_rejects_expired_ttl_tampered_unknown_kid_and_bad_claims(
    app: FastAPI, client: httpx.AsyncClient
):
    app.state.config = replace(
        app.state.config,
        admin_api_token=None,
        admin_signing_keys={"primary": SIGNING_KEY_V1},
        admin_signed_token_max_ttl_seconds=300,
    )
    _install_test_routes(app)

    now = int(datetime.now(UTC).timestamp())

    # Expired token
    expired = mint_signed_admin_token(
        secret=SIGNING_KEY_V1,
        key_id="primary",
        actor="alice@heyditto.ai",
        ttl_seconds=60,
        now=now - 120,
    )
    resp_expired = await client.get(
        "/api/v1/admin/auth-probe",
        headers={"Authorization": f"Bearer {expired}"},
    )
    assert resp_expired.status_code == 401

    # TTL exceeds max_ttl_seconds
    over_ttl = mint_signed_admin_token(
        secret=SIGNING_KEY_V1,
        key_id="primary",
        actor="alice@heyditto.ai",
        ttl_seconds=301,
        now=now,
    )
    assert (
        await client.get(
            "/api/v1/admin/auth-probe",
            headers={"Authorization": f"Bearer {over_ttl}"},
        )
    ).status_code == 401

    # Unknown kid
    unknown_kid = mint_signed_admin_token(
        secret=SIGNING_KEY_V1,
        key_id="unknown",
        actor="alice@heyditto.ai",
        ttl_seconds=60,
        now=now,
    )
    assert (
        await client.get(
            "/api/v1/admin/auth-probe",
            headers={"Authorization": f"Bearer {unknown_kid}"},
        )
    ).status_code == 401

    # Tampered signature
    valid = mint_signed_admin_token(
        secret=SIGNING_KEY_V1,
        key_id="primary",
        actor="alice@heyditto.ai",
        ttl_seconds=60,
        now=now,
    )
    prefix, payload_b64, sig_b64 = valid.split(".")
    flipped = ("A" if sig_b64[0] != "A" else "B") + sig_b64[1:]
    tampered = f"{prefix}.{payload_b64}.{flipped}"
    assert (
        await client.get(
            "/api/v1/admin/auth-probe",
            headers={"Authorization": f"Bearer {tampered}"},
        )
    ).status_code == 401

    # Malformed payload variants (all validly signed with the real key)
    bad_payloads = [
        {
            "v": 2,
            "kid": "primary",
            "sub": "alice@heyditto.ai",
            "iat": now,
            "exp": now + 60,
            "jti": str(uuid4()),
        },
        {
            "v": 1,
            "kid": "primary",
            "sub": "alice@heyditto.ai",
            "iat": now + 60,
            "exp": now + 120,
            "jti": str(uuid4()),
        },
        {
            "v": 1,
            "kid": "primary",
            "sub": "alice@heyditto.ai\nforged",
            "iat": now,
            "exp": now + 60,
            "jti": str(uuid4()),
        },
        {
            "v": 1,
            "kid": "primary",
            "sub": " alice@heyditto.ai",
            "iat": now,
            "exp": now + 60,
            "jti": str(uuid4()),
        },
        {
            "v": 1,
            "kid": "primary",
            "sub": "alice@heyditto.ai",
            "iat": now,
            "exp": now + 60,
            "jti": "not-a-uuid",
        },
        {
            "v": 1,
            "kid": "primary",
            "sub": "alice@heyditto.ai",
            "iat": True,
            "exp": now + 60,
            "jti": str(uuid4()),
        },
    ]
    for bad_payload in bad_payloads:
        bad_token = _raw_signed_token(bad_payload, SIGNING_KEY_V1)
        assert (
            await client.get(
                "/api/v1/admin/auth-probe",
                headers={"Authorization": f"Bearer {bad_token}"},
            )
        ).status_code == 401


@pytest.mark.asyncio
async def test_signed_token_records_authenticated_actor_in_admin_activity(
    app: FastAPI, client: httpx.AsyncClient, session_maker
):
    app.state.config = replace(
        app.state.config,
        admin_api_token=None,
        admin_signing_keys={"primary": SIGNING_KEY_V1},
    )
    _install_test_routes(app, session_maker)

    token = mint_signed_admin_token(
        secret=SIGNING_KEY_V1, key_id="primary", actor="alice@heyditto.ai"
    )
    # Matching X-Admin-Actor (different case) -> AdminActivity records canonical sub.
    resp1 = await client.post(
        f"/api/v1/admin/auth-probe/{uuid4()}",
        headers={
            "Authorization": f"Bearer {token}",
            "X-Admin-Actor": "ALICE@heyditto.ai",
        },
        json={"actor": "spoofed-in-body@heyditto.ai"},
    )
    assert resp1.status_code == 200

    # Omitted X-Admin-Actor with forged body actor -> still records authenticated sub.
    resp2 = await client.post(
        f"/api/v1/admin/auth-probe/{uuid4()}",
        headers={"Authorization": f"Bearer {token}"},
        json={"actor": "spoofed-in-body@heyditto.ai"},
    )
    assert resp2.status_code == 200

    # Forged X-Admin-Actor -> 403 and no AdminActivity row recorded.
    resp3 = await client.post(
        f"/api/v1/admin/auth-probe/{uuid4()}",
        headers={
            "Authorization": f"Bearer {token}",
            "X-Admin-Actor": "evil@heyditto.ai",
        },
        json={},
    )
    assert resp3.status_code == 403

    async with session_maker() as session:
        actors = list(
            await session.scalars(
                select(AdminActivity.actor).where(AdminActivity.source == "request")
            )
        )
    assert actors == ["alice@heyditto.ai", "alice@heyditto.ai"]


@pytest.mark.asyncio
async def test_operator_tokens_valid_expired_and_actor_spoof_rejected(
    app: FastAPI, client: httpx.AsyncClient
):
    future = datetime.now(UTC) + timedelta(days=30)
    past = datetime.now(UTC) - timedelta(seconds=5)
    app.state.config = replace(
        app.state.config,
        admin_api_token=None,
        admin_signing_keys={},
        admin_operator_tokens=(
            AdminOperatorToken(
                actor="alice@heyditto.ai",
                token=OPERATOR_TOKEN_ALICE,
                expires_at=future,
            ),
            AdminOperatorToken(
                actor="old@heyditto.ai",
                token=OPERATOR_TOKEN_EXPIRED,
                expires_at=past,
            ),
        ),
    )
    _install_test_routes(app)

    ok = await client.get(
        "/api/v1/admin/auth-probe",
        headers={
            "Authorization": f"Bearer {OPERATOR_TOKEN_ALICE}",
            "X-Admin-Actor": "alice@heyditto.ai",
        },
    )
    assert ok.status_code == 200
    assert ok.json() == {"actor": "alice@heyditto.ai", "method": "operator_token"}

    spoofed = await client.get(
        "/api/v1/admin/auth-probe",
        headers={
            "Authorization": f"Bearer {OPERATOR_TOKEN_ALICE}",
            "X-Admin-Actor": "bob@heyditto.ai",
        },
    )
    assert spoofed.status_code == 403

    expired = await client.get(
        "/api/v1/admin/auth-probe",
        headers={"Authorization": f"Bearer {OPERATOR_TOKEN_EXPIRED}"},
    )
    assert expired.status_code == 401


@pytest.mark.asyncio
async def test_non_ascii_bearer_token_returns_401_not_500(
    app: FastAPI, client: httpx.AsyncClient
):
    app.state.config = replace(
        app.state.config,
        admin_api_token=LEGACY_TOKEN,
        admin_legacy_bearer_enabled=True,
        admin_signing_keys={},
        admin_operator_tokens=(
            AdminOperatorToken(
                actor="alice@heyditto.ai",
                token=OPERATOR_TOKEN_ALICE,
            ),
        ),
    )
    _install_test_routes(app)

    # Raw Latin-1 header bytes decode in Starlette to a non-ASCII str.
    resp = await client.get(
        "/api/v1/admin/auth-probe",
        headers=[(b"authorization", b"Bearer \xe9non-ascii-token")],
    )
    assert resp.status_code == 401
    assert resp.json()["message"] == "invalid admin bearer token"
    assert (
        is_valid_admin_authorization("Bearer \xe9non-ascii-token", app.state.config)
        is False
    )


@pytest.mark.asyncio
async def test_legacy_bearer_coexistence_and_kill_switch(
    app: FastAPI, client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
):
    app.state.config = replace(
        app.state.config,
        admin_api_token=LEGACY_TOKEN,
        admin_legacy_bearer_enabled=True,
        admin_signing_keys={"primary": SIGNING_KEY_V1},
    )
    _install_test_routes(app)

    with caplog.at_level(logging.WARNING, logger="ditto.api_server.admin_auth"):
        ok = await client.get(
            "/api/v1/admin/auth-probe",
            headers={
                "Authorization": f"Bearer {LEGACY_TOKEN}",
                "X-Admin-Actor": "freeform@heyditto.ai",
            },
        )
    assert ok.status_code == 200
    assert ok.json() == {"actor": None, "method": "legacy_bearer"}
    assert any("legacy shared bearer" in rec.message for rec in caplog.records)

    # Disabling legacy bearer rejects it with 401 even though admin_api_token stays set.
    app.state.config = replace(app.state.config, admin_legacy_bearer_enabled=False)
    rejected = await client.get(
        "/api/v1/admin/auth-probe",
        headers={"Authorization": f"Bearer {LEGACY_TOKEN}"},
    )
    assert rejected.status_code == 401

    # Signed token still works after legacy bearer is disabled.
    signed = mint_signed_admin_token(
        secret=SIGNING_KEY_V1, key_id="primary", actor="alice@heyditto.ai"
    )
    assert (
        await client.get(
            "/api/v1/admin/auth-probe",
            headers={"Authorization": f"Bearer {signed}"},
        )
    ).status_code == 200

    # Admission gate bypass also respects signed tokens and legacy kill switch.
    assert is_valid_admin_authorization(f"Bearer {signed}", app.state.config) is True
    assert (
        is_valid_admin_authorization(f"Bearer {LEGACY_TOKEN}", app.state.config)
        is False
    )


@pytest.mark.asyncio
async def test_ip_allowlist_enforced_before_token_for_ipv4_and_ipv6(app: FastAPI):
    app.state.config = replace(
        app.state.config,
        admin_api_token=None,
        admin_signing_keys={"primary": SIGNING_KEY_V1},
        admin_allowed_cidrs=(
            ipaddress.ip_network("10.20.0.0/16"),
            ipaddress.ip_network("2001:db8:abcd::/48"),
        ),
    )
    _install_test_routes(app)

    signed = mint_signed_admin_token(
        secret=SIGNING_KEY_V1, key_id="primary", actor="alice@heyditto.ai"
    )
    headers = {
        "Authorization": f"Bearer {signed}",
        "X-Admin-Actor": "alice@heyditto.ai",
    }

    async with _client_with_ip(app, "10.20.3.4") as allowed_v4:
        resp = await allowed_v4.get("/api/v1/admin/auth-probe", headers=headers)
        assert resp.status_code == 200

    async with _client_with_ip(app, "::ffff:10.20.3.4") as allowed_mapped:
        resp = await allowed_mapped.get("/api/v1/admin/auth-probe", headers=headers)
        assert resp.status_code == 200

    async with _client_with_ip(app, "2001:db8:abcd::42") as allowed_v6:
        resp = await allowed_v6.get("/api/v1/admin/auth-probe", headers=headers)
        assert resp.status_code == 200

    # Non-matching IP is rejected with 403 even with a valid token.
    async with _client_with_ip(app, "198.51.100.7") as denied_v4:
        resp = await denied_v4.get("/api/v1/admin/auth-probe", headers=headers)
        assert resp.status_code == 403
        assert resp.json()["message"] == "admin API access denied from this IP"

        # Rejected with 403 before token validation even when no token is presented.
        no_tok = await denied_v4.get("/api/v1/admin/auth-probe")
        assert no_tok.status_code == 403

    async with _client_with_ip(app, "2001:db8:9999::1") as denied_v6:
        resp = await denied_v6.get("/api/v1/admin/auth-probe", headers=headers)
        assert resp.status_code == 403


@pytest.mark.asyncio
async def test_batch_preview_signing_works_with_signing_keys_only(
    app: FastAPI, client: httpx.AsyncClient, session_maker
):
    app.state.config = replace(
        app.state.config,
        admin_api_token=None,
        admin_signing_keys={"primary": SIGNING_KEY_V1},
    )
    app.state.session_maker = session_maker
    app.state.admin_activity_session_maker = session_maker

    async def _session():
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session

    secret = admin_internal_signing_secret(app.state.config)
    assert len(secret) == 64

    actor = "alice@heyditto.ai"
    token = mint_signed_admin_token(
        secret=SIGNING_KEY_V1, key_id="primary", actor=actor
    )
    headers = {"Authorization": f"Bearer {token}", "X-Admin-Actor": actor}
    decision = {
        "quarantine_id": str(uuid4()),
        "expected_agent_id": str(uuid4()),
        "expected_artifact_sha256": "a" * 64,
        "resolution": "reject",
        "reason": "test batch preview with signing keys only",
    }

    preview = await client.post(
        "/api/v1/admin/screening-quarantines/batch-preview",
        headers=headers,
        json={"decisions": [decision]},
    )
    assert preview.status_code == 200
    body = preview.json()
    assert body["preview_token"]
    assert body["blocked_count"] == 1

    # Also confirm operator-token-only configs produce a deterministic signing secret.
    op_only = replace(
        app.state.config,
        admin_api_token=None,
        admin_signing_keys={},
        admin_operator_tokens=(
            AdminOperatorToken(actor=actor, token=OPERATOR_TOKEN_ALICE),
        ),
    )
    assert len(admin_internal_signing_secret(op_only)) == 64
