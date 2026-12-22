"""Tests for capability-scoped screener tokens and admin node revocation (#444)."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import bittensor
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.dependencies import (
    get_chain_client,
    get_session,
    get_storage_client,
)
from ditto.api_server.endpoints.screener import (
    SCREENER_CAPABILITY_SCOPES,
    _mint_screener_capability_tokens,
)
from ditto.api_server.middleware.error_envelope import ERROR_CODE_SCREENER_AUTH
from ditto.db.models import (
    Agent,
    ScreenerCapacityEvent,
    ScreenerNode,
    ScreenerNodeChannelSettingsRevision,
)
from ditto_screening_protocol import (
    SCREENING_FLOOR_POLICY_VERSION as SCREENING_POLICY_VERSION,
)

pytestmark = pytest.mark.asyncio

_ADMIN_TOKEN = "admin-token-for-capability-revocation-tests-32chars"
_CONTROLLER_TOKEN = "controller-token-for-capability-tests-at-least-32-chars"
_SIGNING_KEY = "test-cap-key-" + ("a" * 32)
_SHA256 = "a" * 64
_SOURCE_SHA = "1" * 40


def _install_db(app: FastAPI, session_maker: async_sessionmaker[AsyncSession]) -> None:
    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _override_session


def _install_storage(app: FastAPI) -> None:
    storage = AsyncMock()
    storage.presigned_get_url = AsyncMock(
        return_value="https://storage.example/agent.tar.gz"
    )
    storage.create_multipart_upload = AsyncMock(return_value="upload-1")
    storage.presigned_upload_part_url = AsyncMock(
        return_value="https://storage.example/part-1"
    )
    app.dependency_overrides[get_storage_client] = lambda: storage


def _install_chain(app: FastAPI) -> None:
    chain = AsyncMock()
    app.dependency_overrides[get_chain_client] = lambda: chain


def _capacity_payload(epoch: str) -> dict[str, object]:
    return {
        "environment": "prod",
        "controller_epoch": epoch,
        "controller_source_sha": _SOURCE_SHA,
        "provider_settings_revision": 0,
        "provider_ready": True,
        "runnable_backlog": 0,
        "active_leases": 0,
        "desired_slots": 1,
        "global_cap": 4,
        "targon_capability": "nogo",
        "targon_available": 0,
        "targon_healthy": 0,
        "targon_pending": 0,
        "targon_draining": 0,
        "gce_target": 0,
        "gce_healthy": 0,
        "gce_pending": 0,
        "gce_draining": 0,
        "events": [],
    }


async def _enroll_node(
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    *,
    node_id: str,
    uri: str = "//Bob",
    epoch: str = "prod:cap-epoch-1",
    screening_concurrency: int = 2,
) -> tuple[bittensor.Keypair, dict[str, Any]]:
    controller_headers = {"Authorization": f"Bearer {_CONTROLLER_TOKEN}"}
    cap_resp = await client.put(
        "/api/v1/screener/controller/capacity",
        headers=controller_headers,
        json=_capacity_payload(epoch),
    )
    assert cap_resp.status_code == 200, cap_resp.text

    resource_id = f"hetzner-{node_id}"
    grant = await client.post(
        "/api/v1/screener/controller/bootstrap-grants",
        headers=controller_headers,
        json={
            "environment": "prod",
            "node_id": node_id,
            "provider": "hetzner",
            "provider_resource_id": resource_id,
            "controller_epoch": epoch,
            "image_reference": (
                "us-central1-docker.pkg.dev/ditto-app-dev/"
                "ditto-public-runtime/screener@sha256:" + "b" * 64
            ),
        },
    )
    assert grant.status_code == 200, grant.text

    keypair = bittensor.Keypair.create_from_uri(uri)
    registration_id = uuid4()
    timestamp = int(datetime.now(UTC).timestamp())
    message = (
        "ditto-screener-node-register:v1:"
        f"prod:{node_id}:hetzner:{resource_id}:"
        f"{keypair.ss58_address}:{timestamp}:{registration_id}"
    )
    reg = await client.post(
        "/api/v1/screener/nodes/register",
        headers={"Authorization": f"Bootstrap {grant.json()['registration_token']}"},
        json={
            "environment": "prod",
            "node_id": node_id,
            "provider": "hetzner",
            "provider_resource_id": resource_id,
            "screener_hotkey": keypair.ss58_address,
            "timestamp": timestamp,
            "signature": keypair.sign(message.encode()).hex(),
            "registration_id": str(registration_id),
        },
    )
    assert reg.status_code == 200, reg.text

    async with session_maker() as session, session.begin():
        session.add(
            ScreenerNodeChannelSettingsRevision(
                environment="prod",
                node_id=node_id,
                parent_revision=0,
                settings={
                    "screening_concurrency": screening_concurrency,
                    "sandbox_slots": 1,
                    "build_concurrency": 1,
                    "runtime_concurrency": 1,
                    "source_review_concurrency": 1,
                    "canary_concurrency": 1,
                },
                reason="Enable test node capacity for capability auth tests",
                actor="test",
            )
        )

    return keypair, reg.json()


async def _seed_uploaded_agent(
    session_maker: async_sessionmaker[AsyncSession],
) -> UUID:
    agent_id = uuid4()
    async with session_maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey="5MinerHotkeyCapTestXXXXXXXXXXXXXXXXXXXXXXXXXXXX",
                name="cap-test-agent",
                sha256=_SHA256,
                status=AgentStatus.UPLOADED,
                created_at=datetime.now(UTC),
            )
        )
    return agent_id


def _heartbeat_body(keypair: bittensor.Keypair, node_id: str) -> dict[str, object]:
    timestamp = int(datetime.now(UTC).timestamp())
    message = (
        "ditto-screener-heartbeat:v3:"
        f"{keypair.ss58_address}:0.9.0:3:{SCREENING_POLICY_VERSION}:"
        f"polling::{node_id}:-:-:{timestamp}"
    ).encode()
    return {
        "screener_hotkey": keypair.ss58_address,
        "software_version": "0.9.0",
        "protocol_version": 3,
        "policy_version": SCREENING_POLICY_VERSION,
        "state": "polling",
        "instance_id": node_id,
        "timestamp": timestamp,
        "signature": keypair.sign(message).hex(),
    }


def _headers(hotkey: str, token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "X-Screener-Hotkey": hotkey,
    }


async def test_register_and_refresh_mint_capability_tokens_and_invalidate_old_ones(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install_db(app, session_maker)
    _install_storage(app)
    app.state.config = replace(
        app.state.config,
        screener_auth=replace(
            app.state.config.screener_auth,
            controller_api_token=_CONTROLLER_TOKEN,
            capability_signing_key=_SIGNING_KEY,
        ),
    )

    node_id = "cap-node-rotate"
    keypair, reg_body = await _enroll_node(client, session_maker, node_id=node_id)
    old_api_token = str(reg_body["api_token"])
    old_caps: dict[str, str] = dict(reg_body["capability_tokens"])

    assert set(old_caps.keys()) == set(SCREENER_CAPABILITY_SCOPES)
    for token in old_caps.values():
        assert token.startswith("ditto-scr-cap-v1.")

    # Queue capability works before refresh.
    ok_queue = await client.get(
        "/api/v1/screener/queue",
        headers=_headers(keypair.ss58_address, old_caps["queue"]),
    )
    assert ok_queue.status_code == 200, ok_queue.text

    # Capability token cannot be used on /nodes/refresh (master bearer required).
    refresh_id = uuid4()
    ts = int(datetime.now(UTC).timestamp())
    refresh_msg = (
        "ditto-screener-node-refresh:v1:"
        f"{node_id}:{keypair.ss58_address}:{ts}:{refresh_id}"
    ).encode()
    refresh_payload = {
        "node_id": node_id,
        "screener_hotkey": keypair.ss58_address,
        "timestamp": ts,
        "signature": keypair.sign(refresh_msg).hex(),
        "refresh_id": str(refresh_id),
    }
    cap_refresh = await client.post(
        "/api/v1/screener/nodes/refresh",
        headers=_headers(keypair.ss58_address, old_caps["queue"]),
        json=refresh_payload,
    )
    assert cap_refresh.status_code == 401
    assert cap_refresh.json()["error_code"] == ERROR_CODE_SCREENER_AUTH

    # Master bearer refreshes and mints a fresh set of capability tokens.
    refreshed = await client.post(
        "/api/v1/screener/nodes/refresh",
        headers=_headers(keypair.ss58_address, old_api_token),
        json=refresh_payload,
    )
    assert refreshed.status_code == 200, refreshed.text
    refreshed_body = refreshed.json()
    assert refreshed_body["api_token"] != old_api_token
    new_caps = refreshed_body["capability_tokens"]
    assert set(new_caps.keys()) == set(SCREENER_CAPABILITY_SCOPES)
    for scope in SCREENER_CAPABILITY_SCOPES:
        assert new_caps[scope] != old_caps[scope]

    # Old capability tokens are immediately invalidated because node.token_hash rotated.
    stale_queue = await client.get(
        "/api/v1/screener/queue",
        headers=_headers(keypair.ss58_address, old_caps["queue"]),
    )
    assert stale_queue.status_code == 401
    assert stale_queue.json()["error_code"] == ERROR_CODE_SCREENER_AUTH

    stale_hb = await client.post(
        "/api/v1/screener/heartbeat",
        headers=_headers(keypair.ss58_address, old_caps["heartbeat"]),
        json=_heartbeat_body(keypair, node_id),
    )
    assert stale_hb.status_code == 401

    # New capability tokens work immediately.
    fresh_queue = await client.get(
        "/api/v1/screener/queue",
        headers=_headers(keypair.ss58_address, new_caps["queue"]),
    )
    assert fresh_queue.status_code == 200, fresh_queue.text
    fresh_hb = await client.post(
        "/api/v1/screener/heartbeat",
        headers=_headers(keypair.ss58_address, new_caps["heartbeat"]),
        json=_heartbeat_body(keypair, node_id),
    )
    assert fresh_hb.status_code == 200, fresh_hb.text


async def test_capability_scope_enforcement_across_routes_even_in_compat_mode(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install_db(app, session_maker)
    _install_storage(app)
    _install_chain(app)
    app.state.config = replace(
        app.state.config,
        screener_auth=replace(
            app.state.config.screener_auth,
            controller_api_token=_CONTROLLER_TOKEN,
            capability_auth_mode="compat",
        ),
    )

    node_id = "cap-node-scopes"
    keypair, reg_body = await _enroll_node(client, session_maker, node_id=node_id)
    caps: dict[str, str] = reg_body["capability_tokens"]
    hotkey = keypair.ss58_address
    agent_id = await _seed_uploaded_agent(session_maker)

    # Queue scope: works on /queue, /nodes/channel-settings, /claim; 403 on wrong scope.
    assert (
        await client.get(
            "/api/v1/screener/queue", headers=_headers(hotkey, caps["queue"])
        )
    ).status_code == 200
    assert (
        await client.get(
            "/api/v1/screener/nodes/channel-settings",
            headers=_headers(hotkey, caps["queue"]),
        )
    ).status_code == 200
    assert (
        await client.get(
            "/api/v1/screener/queue", headers=_headers(hotkey, caps["download"])
        )
    ).status_code == 403
    assert (
        await client.get(
            "/api/v1/screener/queue", headers=_headers(hotkey, caps["verdict"])
        )
    ).status_code == 403
    assert (
        await client.get(
            "/api/v1/screener/queue", headers=_headers(hotkey, caps["heartbeat"])
        )
    ).status_code == 403

    claim_resp = await client.post(
        f"/api/v1/screener/claim?limit=1&policy_version={SCREENING_POLICY_VERSION}",
        headers=_headers(hotkey, caps["queue"]),
    )
    assert claim_resp.status_code == 200, claim_resp.text
    attempt_id = claim_resp.json()["items"][0]["attempt_id"]

    # Heartbeat scope: works on /heartbeat; wrong scope gets 403.
    hb_body = _heartbeat_body(keypair, node_id)
    assert (
        await client.post(
            "/api/v1/screener/heartbeat",
            headers=_headers(hotkey, caps["heartbeat"]),
            json=hb_body,
        )
    ).status_code == 200
    wrong_hb = await client.post(
        "/api/v1/screener/heartbeat",
        headers=_headers(hotkey, caps["queue"]),
        json=hb_body,
    )
    assert wrong_hb.status_code == 403
    assert "heartbeat" in wrong_hb.json()["message"]

    # Download scope: works on /agent/{id}/artifact; wrong scope gets 403.
    art_ok = await client.get(
        f"/api/v1/screener/agent/{agent_id}/artifact?attempt_id={attempt_id}",
        headers=_headers(hotkey, caps["download"]),
    )
    assert art_ok.status_code == 200, art_ok.text
    art_forbidden = await client.get(
        f"/api/v1/screener/agent/{agent_id}/artifact?attempt_id={attempt_id}",
        headers=_headers(hotkey, caps["queue"]),
    )
    assert art_forbidden.status_code == 403
    assert "download" in art_forbidden.json()["message"]

    # Runtime-smoke claim requires download; runtime-smoke result requires verdict.
    smoke_wrong = await client.post(
        "/api/v1/screener/nodes/jobs/submission-runtime-smokes/claim",
        headers=_headers(hotkey, caps["queue"]),
        json={"environment": "prod"},
    )
    assert smoke_wrong.status_code == 403
    smoke_ok = await client.post(
        "/api/v1/screener/nodes/jobs/submission-runtime-smokes/claim",
        headers=_headers(hotkey, caps["download"]),
        json={"environment": "prod"},
    )
    assert smoke_ok.status_code == 200

    # Image upload scope: works on /screened-image-upload; wrong scope gets 403.
    upload_payload = {
        "attempt_id": attempt_id,
        "image_upload_id": str(uuid4()),
        "image_ref": f"ditto-screen/{agent_id}:latest",
        "image_id": "sha256:" + "c" * 64,
        "sha256": "d" * 64,
        "size_bytes": 1024,
        "part_size_bytes": 1024,
    }
    img_forbidden = await client.post(
        f"/api/v1/screener/agent/{agent_id}/screened-image-upload",
        headers=_headers(hotkey, caps["download"]),
        json=upload_payload,
    )
    assert img_forbidden.status_code == 403
    assert "image_upload" in img_forbidden.json()["message"]
    img_ok = await client.post(
        f"/api/v1/screener/agent/{agent_id}/screened-image-upload",
        headers=_headers(hotkey, caps["image_upload"]),
        json=upload_payload,
    )
    assert img_ok.status_code == 200, img_ok.text

    # Verdict scope: wrong scope gets 403 on /result and /verification-receipts.
    verdict_forbidden = await client.post(
        f"/api/v1/screener/agent/{agent_id}/verification-receipts",
        headers=_headers(hotkey, caps["download"]),
        json={
            "attempt_id": attempt_id,
            "artifact_sha256": _SHA256,
            "policy_version": SCREENING_POLICY_VERSION,
            "check_code": "archive_sha",
            "evidence_sha256": "e" * 64,
        },
    )
    assert verdict_forbidden.status_code == 403
    assert "verdict" in verdict_forbidden.json()["message"]

    # Auxiliary screener routers also enforce capability scopes.
    canary_forbidden = await client.post(
        "/api/v1/screener/l2-report-canaries/claim",
        headers=_headers(hotkey, caps["verdict"]),
        json={
            "instance_id": node_id,
            "settings_revision": 0,
            "settings_checksum": "0" * 64,
        },
    )
    assert canary_forbidden.status_code == 403
    conv_forbidden = await client.post(
        "/api/v1/screener/conversation-assessments/claim",
        headers=_headers(hotkey, caps["verdict"]),
    )
    assert conv_forbidden.status_code == 403
    replay_forbidden = await client.post(
        "/api/v1/screener/verification-replays/claim",
        headers=_headers(hotkey, caps["download"]),
    )
    assert replay_forbidden.status_code == 403


async def test_enforce_mode_rejects_unscoped_node_and_legacy_bearers(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install_db(app, session_maker)
    app.state.config = replace(
        app.state.config,
        screener_auth=replace(
            app.state.config.screener_auth,
            controller_api_token=_CONTROLLER_TOKEN,
            capability_auth_mode="enforce",
        ),
    )

    node_id = "cap-node-enforce"
    keypair, reg_body = await _enroll_node(client, session_maker, node_id=node_id)
    api_token = str(reg_body["api_token"])
    caps: dict[str, str] = reg_body["capability_tokens"]

    # Legacy shared fleet bearer is rejected in enforce mode.
    legacy_resp = await client.get("/api/v1/screener/queue")
    assert legacy_resp.status_code == 401
    assert legacy_resp.json()["error_code"] == ERROR_CODE_SCREENER_AUTH

    # Unscoped per-node master bearer is rejected in enforce mode.
    unscoped_resp = await client.get(
        "/api/v1/screener/queue",
        headers=_headers(keypair.ss58_address, api_token),
    )
    assert unscoped_resp.status_code == 401
    assert unscoped_resp.json()["error_code"] == ERROR_CODE_SCREENER_AUTH

    # Scoped capability token succeeds in enforce mode.
    scoped_resp = await client.get(
        "/api/v1/screener/queue",
        headers=_headers(keypair.ss58_address, caps["queue"]),
    )
    assert scoped_resp.status_code == 200, scoped_resp.text

    # Master bearer still rotates credentials on /nodes/refresh in enforce mode.
    refresh_id = uuid4()
    ts = int(datetime.now(UTC).timestamp())
    refresh_msg = (
        "ditto-screener-node-refresh:v1:"
        f"{node_id}:{keypair.ss58_address}:{ts}:{refresh_id}"
    ).encode()
    refreshed = await client.post(
        "/api/v1/screener/nodes/refresh",
        headers=_headers(keypair.ss58_address, api_token),
        json={
            "node_id": node_id,
            "screener_hotkey": keypair.ss58_address,
            "timestamp": ts,
            "signature": keypair.sign(refresh_msg).hex(),
            "refresh_id": str(refresh_id),
        },
    )
    assert refreshed.status_code == 200, refreshed.text


async def test_capability_token_tampering_expiry_and_hotkey_mismatch_rejected(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install_db(app, session_maker)
    app.state.config = replace(
        app.state.config,
        screener_auth=replace(
            app.state.config.screener_auth,
            controller_api_token=_CONTROLLER_TOKEN,
            capability_signing_key=_SIGNING_KEY,
        ),
    )

    node_id = "cap-node-tamper"
    keypair, reg_body = await _enroll_node(client, session_maker, node_id=node_id)
    api_token = str(reg_body["api_token"])
    caps: dict[str, str] = reg_body["capability_tokens"]
    queue_tok = caps["queue"]

    # Wrong hotkey header.
    other = bittensor.Keypair.create_from_uri("//Charlie")
    assert (
        await client.get(
            "/api/v1/screener/queue",
            headers=_headers(other.ss58_address, queue_tok),
        )
    ).status_code == 401

    # Tampered signature.
    tampered_sig = queue_tok[:-2] + ("AA" if not queue_tok.endswith("AA") else "BB")
    assert (
        await client.get(
            "/api/v1/screener/queue",
            headers=_headers(keypair.ss58_address, tampered_sig),
        )
    ).status_code == 401

    # Non-ASCII MAC or payload header bytes return 401 (never 500 TypeError).
    prefix, payload_b64, sig_b64 = queue_tok.split(".")
    for raw_auth in (
        f"Bearer {prefix}.{payload_b64}.".encode("ascii") + b"\xe9badmac",
        f"Bearer {prefix}.".encode("ascii")
        + b"\xe9badpayload."
        + sig_b64.encode("ascii"),
    ):
        non_ascii_resp = await client.get(
            "/api/v1/screener/queue",
            headers=[
                (b"authorization", raw_auth),
                (b"x-screener-hotkey", keypair.ss58_address.encode("ascii")),
            ],
        )
        assert non_ascii_resp.status_code == 401
        assert non_ascii_resp.json()["error_code"] == ERROR_CODE_SCREENER_AUTH

    # Tampered payload claiming a different scope with original signature.
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    decoded = json.loads(base64.urlsafe_b64decode(padded))
    decoded["cap"] = "verdict"
    forged_b64 = (
        base64.urlsafe_b64encode(
            json.dumps(decoded, separators=(",", ":"), sort_keys=True).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    assert (
        await client.get(
            "/api/v1/screener/queue",
            headers=_headers(keypair.ss58_address, f"{prefix}.{forged_b64}.{sig_b64}"),
        )
    ).status_code == 401

    # Token signed with wrong key (controller token instead of dedicated signing key).
    wrong_key_caps = _mint_screener_capability_tokens(
        signing_key=_CONTROLLER_TOKEN,
        node_id=node_id,
        screener_hotkey=keypair.ss58_address,
        token_hash=hashlib.sha256(api_token.encode()).hexdigest(),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    assert (
        await client.get(
            "/api/v1/screener/queue",
            headers=_headers(keypair.ss58_address, wrong_key_caps["queue"]),
        )
    ).status_code == 401

    # Expired capability token.
    expired_caps = _mint_screener_capability_tokens(
        signing_key=_SIGNING_KEY,
        node_id=node_id,
        screener_hotkey=keypair.ss58_address,
        token_hash=hashlib.sha256(api_token.encode()).hexdigest(),
        expires_at=datetime.now(UTC) - timedelta(seconds=5),
    )
    assert (
        await client.get(
            "/api/v1/screener/queue",
            headers=_headers(keypair.ss58_address, expired_caps["queue"]),
        )
    ).status_code == 401


async def test_admin_revoke_immediately_invalidates_bearer_and_all_capability_tokens(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install_db(app, session_maker)
    app.state.config = replace(
        app.state.config,
        admin_api_token=_ADMIN_TOKEN,
        screener_auth=replace(
            app.state.config.screener_auth,
            controller_api_token=_CONTROLLER_TOKEN,
        ),
    )

    node_id = "cap-node-revoke"
    keypair, reg_body = await _enroll_node(client, session_maker, node_id=node_id)
    first_token = str(reg_body["api_token"])

    # Rotate once so previous_token_hash is populated on the ScreenerNode row.
    refresh_id = uuid4()
    ts = int(datetime.now(UTC).timestamp())
    refresh_msg = (
        "ditto-screener-node-refresh:v1:"
        f"{node_id}:{keypair.ss58_address}:{ts}:{refresh_id}"
    ).encode()
    refreshed = await client.post(
        "/api/v1/screener/nodes/refresh",
        headers=_headers(keypair.ss58_address, first_token),
        json={
            "node_id": node_id,
            "screener_hotkey": keypair.ss58_address,
            "timestamp": ts,
            "signature": keypair.sign(refresh_msg).hex(),
            "refresh_id": str(refresh_id),
        },
    )
    assert refreshed.status_code == 200, refreshed.text
    current_token = str(refreshed.json()["api_token"])
    caps: dict[str, str] = refreshed.json()["capability_tokens"]

    # Unauthenticated admin revoke is rejected.
    unauth = await client.post(
        f"/api/v1/admin/screener-nodes/{node_id}/revoke",
        json={"reason": "Compromised worker host", "actor": "ops@ditto.ai"},
    )
    assert unauth.status_code == 401

    admin_headers = {
        "Authorization": f"Bearer {_ADMIN_TOKEN}",
        "X-Admin-Actor": "secops@ditto.ai",
    }

    # Unknown node returns 404.
    missing = await client.post(
        "/api/v1/admin/screener-nodes/does-not-exist/revoke",
        headers=admin_headers,
        json={"reason": "Compromised worker host"},
    )
    assert missing.status_code == 404

    # Whitespace-only or too-short-after-strip reasons return 422 without revoking.
    for blank_reason in ("        ", "   abc   "):
        blank_resp = await client.post(
            f"/api/v1/admin/screener-nodes/{node_id}/revoke",
            headers=admin_headers,
            json={"reason": blank_reason},
        )
        assert blank_resp.status_code == 422
    async with session_maker() as session:
        still_active = await session.get(ScreenerNode, node_id)
        assert still_active is not None
        assert still_active.status == "active"

    # Revoke the enrolled node.
    revoked = await client.post(
        f"/api/v1/admin/screener-nodes/{node_id}/revoke",
        headers=admin_headers,
        json={"reason": "Suspected host compromise during incident H5"},
    )
    assert revoked.status_code == 200, revoked.text
    view = revoked.json()
    assert view["node_id"] == node_id
    assert view["status"] == "revoked"
    assert view["revoked_at"] is not None
    assert view["status_reason"] == "Suspected host compromise during incident H5"

    # DB state: status revoked, previous_token_hash cleared, audit event logged.
    async with session_maker() as session:
        node_row = await session.get(ScreenerNode, node_id)
        assert node_row is not None
        assert node_row.status == "revoked"
        assert node_row.revoked_at is not None
        assert node_row.previous_token_hash is None
        assert node_row.previous_token_expires_at is None
        events = list(
            await session.scalars(
                select(ScreenerCapacityEvent).where(
                    ScreenerCapacityEvent.node_id == node_id,
                    ScreenerCapacityEvent.event_type == "node_revoked",
                )
            )
        )
        assert len(events) == 1
        assert "secops@ditto.ai" in events[0].detail
        assert "Suspected host compromise during incident H5" in events[0].detail

    # Both the master node bearer and EVERY capability token fail immediately with 401.
    assert (
        await client.get(
            "/api/v1/screener/queue",
            headers=_headers(keypair.ss58_address, current_token),
        )
    ).status_code == 401
    for scope, token in caps.items():
        if scope == "heartbeat":
            resp = await client.post(
                "/api/v1/screener/heartbeat",
                headers=_headers(keypair.ss58_address, token),
                json=_heartbeat_body(keypair, node_id),
            )
        else:
            resp = await client.get(
                "/api/v1/screener/queue",
                headers=_headers(keypair.ss58_address, token),
            )
        assert resp.status_code == 401, f"scope={scope} was not revoked: {resp.text}"

    # Refresh with either current or prior bearer is also rejected.
    retry_refresh_id = uuid4()
    retry_ts = int(datetime.now(UTC).timestamp())
    retry_msg = (
        "ditto-screener-node-refresh:v1:"
        f"{node_id}:{keypair.ss58_address}:{retry_ts}:{retry_refresh_id}"
    ).encode()
    for bearer in (current_token, first_token):
        resp = await client.post(
            "/api/v1/screener/nodes/refresh",
            headers=_headers(keypair.ss58_address, bearer),
            json={
                "node_id": node_id,
                "screener_hotkey": keypair.ss58_address,
                "timestamp": retry_ts,
                "signature": keypair.sign(retry_msg).hex(),
                "refresh_id": str(retry_refresh_id),
            },
        )
        assert resp.status_code == 401

    # Re-calling revoke is idempotent and does not append a duplicate audit event.
    revoked_again = await client.post(
        f"/api/v1/admin/screener-nodes/{node_id}/revoke",
        headers=admin_headers,
        json={"reason": "Suspected host compromise during incident H5"},
    )
    assert revoked_again.status_code == 200
    assert revoked_again.json()["revoked_at"] == view["revoked_at"]
    async with session_maker() as session:
        events = list(
            await session.scalars(
                select(ScreenerCapacityEvent).where(
                    ScreenerCapacityEvent.node_id == node_id,
                    ScreenerCapacityEvent.event_type == "node_revoked",
                )
            )
        )
        assert len(events) == 1
