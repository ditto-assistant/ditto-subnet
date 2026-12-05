"""Tests for the screener platform HTTP client (mocked transport)."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest

from ditto_screener import platform as platform_module
from ditto_screener.config import ScreenerConfig
from ditto_screener.enrollment import (
    NodeCredential,
    load_node_credential,
    store_node_credential,
)
from ditto_screener.errors import (
    PlatformAuthOnlyFailure,
    PlatformAuthUnavailable,
    PlatformError,
    PlatformRejected,
    ScreenedImageUploadUnavailable,
)
from ditto_screener.heartbeat import ScreenerHeartbeatRequest
from ditto_screener.platform import (
    _IMAGE_INIT_RETRY_DELAYS,
    _TRANSIENT_PLATFORM_RETRY_DELAYS,
    ClaimResponseInvalid,
    PlatformClient,
)
from ditto_screener.review_settings import bootstrap_review_settings
from ditto_screening_protocol import SCREENING_POLICY_VERSION, ScreenResultOutcome

_AGENT = UUID("550e8400-e29b-41d4-a716-446655440000")
_MINER = "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"
_TOKEN = "test-screener-token-at-least-32-characters"


def _assert_auth(request: httpx.Request) -> None:
    assert request.headers["Authorization"] == f"Bearer {_TOKEN}"
    assert request.headers["X-Screener-Hotkey"]


def _make_client(
    cfg: ScreenerConfig, handler: Callable[[httpx.Request], httpx.Response]
) -> tuple[PlatformClient, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return PlatformClient(cfg, http), http


async def test_l2_canary_completion_retries_identical_body_after_502(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    canary_id = uuid4()
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        _assert_auth(request)
        assert request.url.path.endswith(f"/l2-report-canaries/{canary_id}/complete")
        bodies.append(json.loads(request.content))
        return httpx.Response(502 if len(bodies) == 1 else 200)

    client, http = _make_client(make_config(), handler)
    async with http:
        await client.complete_l2_report_canary(
            canary_id,
            lease_token="same-token",
            lease_expires_at=datetime.now(UTC) + timedelta(minutes=1),
            status="incomplete",
            report={"authority": "none"},
            error_code="l2-model-tool-contract",
        )
    assert len(bodies) == 2
    assert bodies[0] == bodies[1]


async def test_l2_canary_claim_declares_pinned_posture_support(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    """Platform leases a pinned canary only to a worker that applies the pin."""
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        _assert_auth(request)
        assert request.url.path.endswith("/l2-report-canaries/claim")
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200, content=b"null", headers={"content-type": "application/json"}
        )

    client, http = _make_client(make_config(), handler)
    async with http:
        claimed = await client.claim_l2_report_canary(
            instance_id="subnet-screener-1-worker-1",
            settings_revision=124,
            settings_checksum="d" * 64,
        )
    assert claimed is None
    assert bodies == [
        {
            "instance_id": "subnet-screener-1-worker-1",
            "settings_revision": 124,
            "settings_checksum": "d" * 64,
            "accepts_review_settings_override": True,
        }
    ]


async def test_l2_canary_completion_does_not_retry_expired_or_conflicting_lease(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(409)

    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(PlatformError, match=r"rejected \(409\)"):
            await client.complete_l2_report_canary(
                uuid4(),
                lease_token="token",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=1),
                status="incomplete",
                report={"authority": "none"},
                error_code="l2-model-tool-contract",
            )
    assert calls == 1


async def test_mechanical_receipt_posts_only_digest_and_exact_binding(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    attempt_id = uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        _assert_auth(request)
        assert request.url.path == (
            f"/api/v1/screener/agent/{_AGENT}/verification-receipts"
        )
        assert json.loads(request.content) == {
            "attempt_id": str(attempt_id),
            "artifact_sha256": "ab" * 32,
            "policy_version": 13,
            "check_code": "archive_sha",
            "evidence_sha256": "cd" * 32,
            "image_sha256": None,
        }
        return httpx.Response(204)

    client, http = _make_client(make_config(), handler)
    async with http:
        await client.record_verification_receipt(
            _AGENT,
            attempt_id=attempt_id,
            artifact_sha256="ab" * 32,
            policy_version=13,
            check_code="archive_sha",
            evidence_sha256="cd" * 32,
        )


async def test_claim_next_parses_leased_item(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    review_settings = bootstrap_review_settings(make_config())
    checksum = review_settings.checksum

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/v1/screener/claim"
        assert request.url.params["policy_version"] == str(SCREENING_POLICY_VERSION)
        assert request.url.params["canary_policy_version"] == str(
            SCREENING_POLICY_VERSION
        )
        assert request.url.params["renewable_lease"] == "true"
        assert request.url.params["review_settings_revision"] == "0"
        assert request.url.params["review_settings_instance_id"] == "worker-1"
        assert request.url.params["review_settings_scope"] == review_settings.scope
        assert request.url.params["review_settings_checksum"] == checksum
        _assert_auth(request)
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "agent_id": str(_AGENT),
                        "bench_version": 12,
                        "miner_hotkey": _MINER,
                        "name": "alpha",
                        "sha256": "de" * 32,
                        "status": "screening",
                        "created_at": "2026-07-06T12:00:00Z",
                        "attempt_id": "550e8400-e29b-41d4-a716-446655440001",
                        "lease_deadline": "2026-07-06T12:30:00Z",
                        "policy_version": SCREENING_POLICY_VERSION,
                    }
                ],
                "count": 1,
                "required_policy_version": SCREENING_POLICY_VERSION,
            },
        )

    client, http = _make_client(make_config(), handler)
    async with http:
        resp = await client.claim_next(
            policy_version=SCREENING_POLICY_VERSION,
            review_settings=review_settings,
            instance_id="worker-1",
        )
    assert resp.count == 1
    assert resp.items[0].agent_id == _AGENT
    assert resp.items[0].bench_version == 12
    assert resp.items[0].sha256 == "de" * 32


async def test_claim_next_parses_strict_v13_runtime_lease_from_json_wire(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    review_settings = bootstrap_review_settings(make_config())
    source_revision = "ab" * 20
    injected_keys = ["OPENAI_API_KEY"]
    env_sha = hashlib.sha256(
        f"scored-runtime-env-v1\n13\n{source_revision}\nOPENAI_API_KEY".encode()
    ).hexdigest()
    attempt_id = uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/screener/claim"
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "agent_id": str(_AGENT),
                        "bench_version": 13,
                        "miner_hotkey": _MINER,
                        "name": "v13-agent",
                        "sha256": "de" * 32,
                        "status": "screening",
                        "created_at": "2026-09-25T01:52:23Z",
                        "attempt_id": str(attempt_id),
                        "lease_deadline": "2026-09-25T02:02:28Z",
                        "policy_version": 13,
                        "scored_runtime_evidence": {
                            "attempt_id": str(attempt_id),
                            "artifact_sha256": "de" * 32,
                            "policy_version": 13,
                            "bench_version": 13,
                            "scorer_source_revision": source_revision,
                            "release_descriptor_digest": "sha256:" + "cd" * 32,
                            "scorer_image_digest": "sha256:" + "ef" * 32,
                            "scorer_env_sha256": env_sha,
                            "injected_keys": injected_keys,
                            "validator_count": 3,
                            "observed_at": 1_790_300_000,
                        },
                    }
                ],
                "count": 1,
                "required_policy_version": 13,
            },
        )

    client, http = _make_client(make_config(), handler)
    async with http:
        response = await client.claim_next(
            policy_version=13,
            review_settings=review_settings,
            instance_id="worker-1",
        )
    assert response.items[0].scored_runtime_evidence is not None
    assert response.items[0].scored_runtime_evidence.attempt_id == attempt_id


async def test_invalid_claim_response_keeps_the_committed_attempt_ids(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    """A wire-contract skew must not lose the leases Platform already committed."""
    attempt_id = uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/screener/claim"
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "agent_id": str(_AGENT),
                        "bench_version": 13,
                        "miner_hotkey": _MINER,
                        "name": "v13-agent",
                        "sha256": "de" * 32,
                        "status": "screening",
                        "created_at": "2026-09-25T01:52:23Z",
                        "attempt_id": str(attempt_id),
                        "lease_deadline": "2026-09-25T02:02:28Z",
                        "policy_version": 13,
                        "build_only": True,
                        "deferred_source_review": True,
                        # A nested shape this build does not understand.
                        "scored_runtime_evidence": {"lease": [str(attempt_id)]},
                    }
                ],
                "count": 1,
                "required_policy_version": 13,
            },
        )

    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(ClaimResponseInvalid) as raised:
            await client.claim_next(
                policy_version=13,
                review_settings=bootstrap_review_settings(make_config()),
                instance_id="worker-1",
            )
    assert isinstance(raised.value, PlatformError)
    assert "scored_runtime_evidence" in str(raised.value)
    [ref] = raised.value.attempts
    assert ref.agent_id == _AGENT
    assert ref.attempt_id == attempt_id
    assert ref.policy_version == 13
    assert ref.build_only is True
    assert ref.deferred_source_review is True
    assert ref.policy_only is False
    assert ref.review_settings_override is None


async def test_unrecoverable_claim_response_logs_only_ids(
    make_config: Callable[..., ScreenerConfig], caplog: pytest.LogCaptureFixture
) -> None:
    attempt_id = uuid4()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "items": [{"attempt_id": str(attempt_id), "name": "secret-name"}],
                "count": 1,
                "required_policy_version": 13,
            },
        )

    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(ClaimResponseInvalid) as raised:
            await client.claim_next(
                policy_version=13,
                review_settings=bootstrap_review_settings(make_config()),
                instance_id="worker-1",
            )
    assert raised.value.attempts == ()
    assert str(attempt_id) in caplog.text
    assert "secret-name" not in caplog.text


async def test_policy_preflight_is_read_only(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/v1/screener/queue"
        # The policy read never asks Platform to build the queue.
        assert request.url.params["policy_only"] == "true"
        _assert_auth(request)
        return httpx.Response(
            200,
            json={
                "items": [],
                "count": 0,
                "required_policy_version": SCREENING_POLICY_VERSION,
            },
        )

    client, http = _make_client(make_config(), handler)
    async with http:
        required = await client.get_required_policy_version()
    assert required == SCREENING_POLICY_VERSION


async def test_enrolled_node_refresh_failure_is_single_shot(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    credential_file = tmp_path / "node.json"
    old_token = "old-node-token-at-least-43-characters-xxxxxxxx"
    new_token = "new-node-token-at-least-43-characters-xxxxxxxx"
    credential = NodeCredential(
        environment="test",
        node_id="ditto-screener-test",
        provider="test",
        provider_resource_id="resource-test",
        screener_hotkey=make_config().screener_hotkey,
        mnemonic=(
            "bottom drive obey lake curtain smoke basket hold race lonely fit walk"
        ),
        api_token=old_token,
        expires_at=datetime.now(UTC) + timedelta(minutes=1),
    )
    store_node_credential(credential_file, credential)
    calls: list[str] = []
    refresh_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal refresh_attempts
        calls.append(request.url.path)
        if request.url.path.endswith("/nodes/refresh"):
            refresh_attempts += 1
            assert request.headers["Authorization"] == f"Bearer {old_token}"
            body = json.loads(request.content)
            assert body["refresh_id"]
            if refresh_attempts == 1:
                raise httpx.ReadError("response lost", request=request)
            return httpx.Response(
                200,
                json={
                    "node_id": credential.node_id,
                    "screener_hotkey": credential.screener_hotkey,
                    "api_token": new_token,
                    "expires_at": (datetime.now(UTC) + timedelta(hours=6)).isoformat(),
                },
            )
        assert request.headers["Authorization"] == f"Bearer {new_token}"
        return httpx.Response(
            200,
            json={
                "items": [],
                "count": 0,
                "required_policy_version": SCREENING_POLICY_VERSION,
            },
        )

    class Keypair:
        def sign(self, _message: bytes) -> bytes:
            return b"a" * 64

    cfg = make_config(node_credential_file=str(credential_file))
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = PlatformClient(cfg, http, keypair=Keypair())
    async with http:
        with pytest.raises(PlatformError, match="credential refresh failed"):
            await client.get_required_policy_version()
    assert calls == ["/api/v1/screener/nodes/refresh"]
    stored = load_node_credential(credential_file)
    assert stored.api_token == old_token
    assert stored.pending_refresh_id is not None


def _open_fd_count() -> int | None:
    # Linux exposes descriptor counts through procfs. Keep the lock/cancellation
    # assertions running on macOS even though this extra leak check is unavailable.
    descriptors = Path("/proc/self/fd")
    return len(list(descriptors.iterdir())) if descriptors.is_dir() else None


def _stored_node_credential(
    path: Path, cfg: ScreenerConfig, *, expires_at: datetime
) -> NodeCredential:
    credential = NodeCredential(
        environment="test",
        node_id="ditto-screener-test",
        provider="test",
        provider_resource_id="resource-test",
        screener_hotkey=cfg.screener_hotkey,
        mnemonic=(
            "bottom drive obey lake curtain smoke basket hold race lonely fit walk"
        ),
        api_token="stored-node-token-at-least-43-characters-xxxxxxxx",
        expires_at=expires_at,
    )
    store_node_credential(path, credential)
    return credential


def _observe_credential_lock_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> asyncio.Event:
    waiting = asyncio.Event()
    loop = asyncio.get_running_loop()
    flock = fcntl.flock

    def observed_flock(descriptor: int, operation: int) -> None:
        if operation & fcntl.LOCK_EX:
            loop.call_soon_threadsafe(waiting.set)
        flock(descriptor, operation)

    monkeypatch.setattr(platform_module.fcntl, "flock", observed_flock)
    return waiting


async def test_cancelled_auth_wait_does_not_leak_flock(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    credential_file = tmp_path / "node.json"
    cfg = make_config(node_credential_file=str(credential_file))
    _stored_node_credential(
        credential_file, cfg, expires_at=datetime.now(UTC) + timedelta(minutes=1)
    )
    lock_path = tmp_path / ".node.json.refresh.lock"
    holder = os.open(lock_path, os.O_WRONLY | os.O_CREAT, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)
    waiting = _observe_credential_lock_wait(monkeypatch)

    def handler(_request: httpx.Request) -> httpx.Response:
        pytest.fail("a cancelled lock waiter must not send a Platform request")

    client, http = _make_client(cfg, handler)
    try:
        async with http:
            fd_count = _open_fd_count()
            task = asyncio.create_task(client.get_required_policy_version())
            try:
                await asyncio.wait_for(waiting.wait(), timeout=2)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=2)
            assert _open_fd_count() == fd_count
    finally:
        os.close(holder)
    probe = os.open(lock_path, os.O_WRONLY)
    try:
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(probe)


@pytest.mark.parametrize("hold_lock", [False, True])
async def test_auth_fast_path_skips_lock_when_not_expiring(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path, hold_lock: bool
) -> None:
    credential_file = tmp_path / "node.json"
    cfg = make_config(node_credential_file=str(credential_file))
    credential = _stored_node_credential(
        credential_file, cfg, expires_at=datetime.now(UTC) + timedelta(hours=6)
    )
    lock_path = tmp_path / ".node.json.refresh.lock"
    holder = None
    if hold_lock:
        holder = os.open(lock_path, os.O_WRONLY | os.O_CREAT, 0o600)
        fcntl.flock(holder, fcntl.LOCK_EX)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/screener/queue"
        assert request.headers["Authorization"] == f"Bearer {credential.api_token}"
        return httpx.Response(
            200,
            json={
                "items": [],
                "count": 0,
                "required_policy_version": SCREENING_POLICY_VERSION,
            },
        )

    client, http = _make_client(cfg, handler)
    try:
        async with http:
            assert (
                await asyncio.wait_for(client.get_required_policy_version(), timeout=2)
                == SCREENING_POLICY_VERSION
            )
        assert lock_path.exists() == hold_lock
    finally:
        if holder is not None:
            os.close(holder)


async def test_auth_lock_wait_is_bounded(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    credential_file = tmp_path / "node.json"
    cfg = make_config(
        node_credential_file=str(credential_file), http_timeout_seconds=0.1
    )
    _stored_node_credential(
        credential_file, cfg, expires_at=datetime.now(UTC) + timedelta(minutes=1)
    )
    monkeypatch.setattr(platform_module, "_CREDENTIAL_LOCK_GRACE_SECONDS", 0)
    lock_path = tmp_path / ".node.json.refresh.lock"
    holder = os.open(lock_path, os.O_WRONLY | os.O_CREAT, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)

    def handler(_request: httpx.Request) -> httpx.Response:
        pytest.fail("a timed-out lock waiter must not send a Platform request")

    client, http = _make_client(cfg, handler)
    try:
        async with http:
            fd_count = _open_fd_count()
            with pytest.raises(PlatformError, match="credential lock timed out"):
                await asyncio.wait_for(client.get_required_policy_version(), timeout=2)
            assert _open_fd_count() == fd_count
    finally:
        os.close(holder)


async def test_auth_rechecks_expiry_after_acquiring_lock(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    credential_file = tmp_path / "node.json"
    cfg = make_config(node_credential_file=str(credential_file))
    credential = _stored_node_credential(
        credential_file, cfg, expires_at=datetime.now(UTC) + timedelta(minutes=1)
    )
    rotated = credential.model_copy(
        update={
            "api_token": "peer-rotated-token-at-least-43-characters-xxxxxxxx",
            "expires_at": datetime.now(UTC) + timedelta(hours=6),
        }
    )
    lock_path = tmp_path / ".node.json.refresh.lock"
    holder = os.open(lock_path, os.O_WRONLY | os.O_CREAT, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)
    waiting = _observe_credential_lock_wait(monkeypatch)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.headers["Authorization"] == f"Bearer {rotated.api_token}"
        return httpx.Response(
            200,
            json={
                "items": [],
                "count": 0,
                "required_policy_version": SCREENING_POLICY_VERSION,
            },
        )

    client, http = _make_client(cfg, handler)
    try:
        async with http:
            task = asyncio.create_task(client.get_required_policy_version())
            try:
                await asyncio.wait_for(waiting.wait(), timeout=2)
                store_node_credential(credential_file, rotated)
                fcntl.flock(holder, fcntl.LOCK_UN)
                assert (
                    await asyncio.wait_for(task, timeout=2) == SCREENING_POLICY_VERSION
                )
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    finally:
        os.close(holder)
    assert calls == ["/api/v1/screener/queue"]


async def test_cancelled_refresh_releases_flock_and_preserves_refresh_id(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    credential_file = tmp_path / "node.json"
    cfg = make_config(node_credential_file=str(credential_file))
    _stored_node_credential(
        credential_file, cfg, expires_at=datetime.now(UTC) + timedelta(minutes=1)
    )
    refresh_started = asyncio.Event()
    refresh_ids: list[str] = []
    new_token = "rotated-node-token-at-least-43-characters-xxxxxxxx"

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/nodes/refresh"):
            refresh_ids.append(json.loads(request.content)["refresh_id"])
            if len(refresh_ids) == 1:
                refresh_started.set()
                await asyncio.Event().wait()
            return httpx.Response(
                200,
                json={
                    "api_token": new_token,
                    "expires_at": (datetime.now(UTC) + timedelta(hours=6)).isoformat(),
                },
            )
        assert request.headers["Authorization"] == f"Bearer {new_token}"
        return httpx.Response(
            200,
            json={
                "items": [],
                "count": 0,
                "required_policy_version": SCREENING_POLICY_VERSION,
            },
        )

    class Keypair:
        def sign(self, _message: bytes) -> bytes:
            return b"a" * 64

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = PlatformClient(cfg, http, keypair=Keypair())
        fd_count = _open_fd_count()
        task = asyncio.create_task(client.get_required_policy_version())
        try:
            await asyncio.wait_for(refresh_started.wait(), timeout=2)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2)
        assert _open_fd_count() == fd_count
        probe = os.open(tmp_path / ".node.json.refresh.lock", os.O_WRONLY)
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(probe)
        assert (
            await asyncio.wait_for(client.get_required_policy_version(), timeout=2)
            == SCREENING_POLICY_VERSION
        )
    assert len(refresh_ids) == 2
    assert refresh_ids[0] == refresh_ids[1]
    stored = load_node_credential(credential_file)
    assert stored.api_token == new_token
    assert stored.pending_refresh_id is None


async def test_submit_heartbeat_matches_open_platform_contract(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/v1/screener/heartbeat"
        _assert_auth(request)
        return httpx.Response(
            200,
            json={"accepted": True, "seen_at": datetime.now(UTC).isoformat()},
        )

    client, http = _make_client(make_config(), handler)
    heartbeat = ScreenerHeartbeatRequest(
        screener_hotkey=make_config().screener_hotkey,
        software_version="0.1.0",
        protocol_version=1,
        policy_version=SCREENING_POLICY_VERSION,
        state="polling",
        timestamp=1,
        signature="ab" * 64,
    )
    async with http:
        response = await client.submit_heartbeat(heartbeat)
    assert response.accepted


async def test_get_artifact_parses_url(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    attempt_id = uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/api/v1/screener/agent/{_AGENT}/artifact"
        assert request.url.params.get("attempt_id") == str(attempt_id)
        _assert_auth(request)
        return httpx.Response(
            200,
            json={
                "agent_id": str(_AGENT),
                "sha256": "de" * 32,
                "download_url": "https://storage.test/a.tar.gz",
                "expires_at": datetime.now(UTC).isoformat(),
            },
        )

    client, http = _make_client(make_config(), handler)
    async with http:
        art = await client.get_artifact(_AGENT, attempt_id=attempt_id)
    assert str(art.download_url).startswith("https://storage.test/")


async def test_get_artifact_waits_out_a_platform_restart(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Production 2026-12-05: a Platform deploy reloaded the single ditto-api
    # process 111ms before an in-flight claim returned 200; nginx answered 502
    # with an empty body for ~29s and get_artifact failed the screen on try 1.
    attempt_id = uuid4()
    calls = 0
    slept: list[float] = []

    async def record_sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    restart_502s = 5

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        assert request.url.path == f"/api/v1/screener/agent/{_AGENT}/artifact"
        assert request.url.params.get("attempt_id") == str(attempt_id)
        _assert_auth(request)
        calls += 1
        if calls <= restart_502s:
            return httpx.Response(502, text="")
        return httpx.Response(
            200,
            json={
                "agent_id": str(_AGENT),
                "sha256": "de" * 32,
                "download_url": "https://storage.test/a.tar.gz",
                "expires_at": datetime.now(UTC).isoformat(),
            },
        )

    client, http = _make_client(make_config(), handler)
    async with http:
        art = await client.get_artifact(_AGENT, attempt_id=attempt_id)
    assert str(art.download_url) == "https://storage.test/a.tar.gz"
    assert calls == restart_502s + 1
    assert slept == list(_TRANSIENT_PLATFORM_RETRY_DELAYS[:restart_502s])


async def test_get_artifact_exhausts_retries_on_transport_error(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    slept: list[float] = []

    async def record_sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(asyncio, "sleep", record_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("connection refused", request=request)

    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(PlatformError, match="artifact fetch failed") as raised:
            await client.get_artifact(_AGENT, attempt_id=uuid4())
    assert isinstance(raised.value.__cause__, httpx.ConnectError)
    assert calls == len(_TRANSIENT_PLATFORM_RETRY_DELAYS) + 1
    assert slept == list(_TRANSIENT_PLATFORM_RETRY_DELAYS)


@pytest.mark.parametrize("status_code", [401, 404, 409, 422])
async def test_get_artifact_does_not_retry_non_transient_status(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    calls = 0
    slept: list[float] = []

    async def record_sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(asyncio, "sleep", record_sleep)

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status_code, text="rejected")

    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(
            PlatformError, match=rf"artifact rejected \({status_code}\)"
        ):
            await client.get_artifact(_AGENT, attempt_id=uuid4())
    assert calls == 1
    assert slept == []


async def test_get_artifact_does_not_retry_missing_signing_key(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200)

    client, http = _make_client(make_config(), handler)

    async def missing_key() -> dict[str, str]:
        raise PlatformAuthUnavailable(
            "enrolled node cannot rotate without its signing key"
        )

    monkeypatch.setattr(client, "_auth_headers", missing_key)
    async with http:
        with pytest.raises(PlatformAuthUnavailable):
            await client.get_artifact(_AGENT, attempt_id=uuid4())
    assert calls == 0


async def test_post_claim_reads_and_receipts_retry_502_but_not_409(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slept: list[float] = []

    async def record_sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    revision_calls = 0
    receipt_calls = 0
    lineage_calls = 0
    expected_settings = bootstrap_review_settings(make_config()).model_copy(
        update={"revision": 41}
    )

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal revision_calls, receipt_calls, lineage_calls
        if request.url.path.endswith("/review-settings/revisions/41"):
            revision_calls += 1
            if revision_calls == 1:
                return httpx.Response(502, text="")
            return httpx.Response(200, json=expected_settings.model_dump(mode="json"))
        if request.url.path.endswith("/verification-receipts"):
            receipt_calls += 1
            if receipt_calls == 1:
                return httpx.Response(502, text="")
            return httpx.Response(204)
        if request.url.path.endswith("/review-lineage"):
            lineage_calls += 1
            if lineage_calls == 1:
                return httpx.Response(502, text="")
            return httpx.Response(409, text="no lineage parent")
        raise AssertionError(request.url)

    client, http = _make_client(make_config(), handler)
    async with http:
        received = await client.get_review_settings_revision(41)
        await client.record_verification_receipt(
            _AGENT,
            attempt_id=uuid4(),
            artifact_sha256="ab" * 32,
            policy_version=14,
            check_code="archive_sha",
            evidence_sha256="cd" * 32,
        )
        with pytest.raises(PlatformError, match=r"lineage packet rejected \(409\)"):
            await client.get_review_lineage(
                _AGENT, attempt_id=uuid4(), artifact_sha256="ab" * 32
            )

    assert received == expected_settings
    assert revision_calls == 2
    assert receipt_calls == 2
    assert lineage_calls == 2
    assert slept == [_TRANSIENT_PLATFORM_RETRY_DELAYS[0]] * 3


async def test_submit_result_posts_signed_verdict(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == f"/api/v1/screener/agent/{_AGENT}/result"
        _assert_auth(request)
        import json

        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={"agent_id": str(_AGENT), "status": "evaluating", "accepted": True},
        )

    client, http = _make_client(make_config(), handler)
    async with http:
        resp = await client.submit_result(
            _AGENT,
            signature="ab" * 64,
            passed=True,
            policy_version=SCREENING_POLICY_VERSION,
            detail="ok",
            attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
            outcome=ScreenResultOutcome.PASS,
            image_sha256="12" * 32,
            image_size_bytes=123,
            image_id="sha256:" + "34" * 32,
            image_ref=f"ditto-screen/{_AGENT}:latest",
            image_upload_id=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
        )
    assert resp.accepted is True
    assert resp.status.value == "evaluating"
    assert captured["passed"] is True
    assert captured["signature"] == "ab" * 64
    assert captured["detail"] == "ok"
    assert captured["policy_version"] == SCREENING_POLICY_VERSION
    assert captured["attempt_id"] == "550e8400-e29b-41d4-a716-446655440001"


async def test_submit_result_retries_transient_server_failure(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            return httpx.Response(502, text="temporary gateway failure")
        return httpx.Response(
            200,
            json={"agent_id": str(_AGENT), "status": "evaluating", "accepted": True},
        )

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    client, http = _make_client(make_config(), handler)
    async with http:
        response = await client.submit_result(
            _AGENT,
            signature="ab" * 64,
            passed=False,
            policy_version=SCREENING_POLICY_VERSION,
            attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
            outcome=ScreenResultOutcome.RETRYABLE_INFRA,
        )

    assert response.accepted is True
    assert calls == 3


async def test_submit_result_does_not_retry_conflict(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(409, text="attempt already closed")

    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(PlatformError, match="409"):
            await client.submit_result(
                _AGENT,
                signature="ab" * 64,
                passed=False,
                policy_version=SCREENING_POLICY_VERSION,
                attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
                outcome=ScreenResultOutcome.RETRYABLE_INFRA,
            )

    assert calls == 1


async def _submit_infra_verdict(client: PlatformClient):
    return await client.submit_result(
        _AGENT,
        signature="ab" * 64,
        passed=False,
        policy_version=SCREENING_POLICY_VERSION,
        attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
        outcome=ScreenResultOutcome.RETRYABLE_INFRA,
    )


@pytest.mark.parametrize("status_code", [400, 409, 413, 422])
async def test_submit_result_raises_bounded_platform_rejection(
    make_config: Callable[..., ScreenerConfig], status_code: int
) -> None:
    requests: list[httpx.Request] = []
    body = "validation refused: " + "x" * 600

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status_code, text=body)

    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(PlatformRejected) as raised:
            await _submit_infra_verdict(client)

    assert len(requests) == 1
    assert raised.value.status_code == status_code
    assert raised.value.body == body[:500]
    assert str(raised.value) == f"verdict rejected ({status_code}): {body[:500]}"


@pytest.mark.parametrize("status_code", [400, 413, 422])
async def test_submit_result_rejection_after_lost_response_remains_ambiguous(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            raise httpx.ReadError("accepted response lost", request=request)
        return httpx.Response(status_code, text="retry rejected")

    async def no_sleep(_delay: float) -> None:
        pass

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(PlatformError) as raised:
            await _submit_infra_verdict(client)

    assert type(raised.value) is PlatformError
    assert "uncertain dispatch" in str(raised.value)
    assert len(requests) == 2
    assert requests[0].content == requests[1].content


@pytest.mark.parametrize("status_code", [408, 425, 429, 500, 503, None])
async def test_submit_result_exhausted_transient_failure_remains_ambiguous(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
    status_code: int | None,
) -> None:
    requests: list[httpx.Request] = []
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if status_code is None:
            raise httpx.ReadError("response lost", request=request)
        return httpx.Response(status_code, text="temporary failure")

    async def no_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(PlatformError) as raised:
            await _submit_infra_verdict(client)

    assert type(raised.value) is PlatformError
    assert len(requests) == len(_TRANSIENT_PLATFORM_RETRY_DELAYS) + 1
    assert delays == list(_TRANSIENT_PLATFORM_RETRY_DELAYS)
    assert all(request.content == requests[0].content for request in requests)


@pytest.mark.parametrize("previous_dispatch", [False, True])
@pytest.mark.parametrize("permanent", [False, True])
async def test_submit_result_auth_exhaustion_tracks_any_previous_dispatch(
    make_config: Callable[..., ScreenerConfig],
    monkeypatch: pytest.MonkeyPatch,
    previous_dispatch: bool,
    permanent: bool,
) -> None:
    auth_calls = 0
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        raise httpx.ReadError("response lost", request=request)

    client, http = _make_client(make_config(), handler)

    async def auth_headers() -> dict[str, str]:
        nonlocal auth_calls
        auth_calls += 1
        if previous_dispatch and auth_calls == 1:
            return {}
        if permanent:
            raise PlatformAuthUnavailable("signing key missing")
        raise PlatformError("credential refresh rejected (503)")

    async def no_sleep(_delay: float) -> None:
        pass

    monkeypatch.setattr(client, "_auth_headers", auth_headers)
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    async with http:
        with pytest.raises(PlatformError) as raised:
            await _submit_infra_verdict(client)

    assert auth_calls == (
        1 + int(previous_dispatch)
        if permanent
        else len(_TRANSIENT_PLATFORM_RETRY_DELAYS) + 1
    )
    assert len(requests) == int(previous_dispatch)
    if previous_dispatch:
        assert type(raised.value) is PlatformError
    else:
        assert isinstance(raised.value, PlatformAuthOnlyFailure)
        assert "no verdict request was sent" in str(raised.value)


@pytest.mark.parametrize("missing_keypair", [False, True])
async def test_submit_result_retries_real_credential_refresh_unless_key_missing(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    missing_keypair: bool,
) -> None:
    credential_file = tmp_path / "node.json"
    credential = NodeCredential(
        environment="test",
        node_id="ditto-screener-test",
        provider="test",
        provider_resource_id="resource-test",
        screener_hotkey=make_config().screener_hotkey,
        mnemonic=(
            "bottom drive obey lake curtain smoke basket hold race lonely fit walk"
        ),
        api_token="old-node-token-at-least-43-characters-xxxxxxxx",
        expires_at=datetime.now(UTC) + timedelta(minutes=1),
    )
    store_node_credential(credential_file, credential)
    refresh_ids: list[str] = []
    verdicts: list[httpx.Request] = []
    delays: list[float] = []
    new_token = "new-node-token-at-least-43-characters-xxxxxxxx"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/nodes/refresh"):
            refresh_ids.append(json.loads(request.content)["refresh_id"])
            if len(refresh_ids) == 1:
                return httpx.Response(503, text="temporary refresh failure")
            return httpx.Response(
                200,
                json={
                    "api_token": new_token,
                    "expires_at": (datetime.now(UTC) + timedelta(hours=6)).isoformat(),
                },
            )
        assert request.headers["Authorization"] == f"Bearer {new_token}"
        verdicts.append(request)
        return httpx.Response(
            200,
            json={
                "agent_id": str(_AGENT),
                "status": "screening_failed",
                "accepted": True,
            },
        )

    class Keypair:
        def sign(self, _message: bytes) -> bytes:
            return b"a" * 64

    async def no_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    cfg = make_config(node_credential_file=str(credential_file))
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = PlatformClient(cfg, http, keypair=None if missing_keypair else Keypair())
    async with http:
        if missing_keypair:
            with pytest.raises(PlatformAuthOnlyFailure) as raised:
                await _submit_infra_verdict(client)
            assert isinstance(raised.value.__cause__, PlatformAuthUnavailable)
            assert delays == []
            assert refresh_ids == []
            assert verdicts == []
        else:
            response = await _submit_infra_verdict(client)
            assert response.status.value == "screening_failed"
            assert len(verdicts) == 1
            assert len(refresh_ids) == 2
            assert refresh_ids[0] == refresh_ids[1]
            assert delays == [_TRANSIENT_PLATFORM_RETRY_DELAYS[0]]
            assert load_node_credential(credential_file).pending_refresh_id is None


async def test_upload_screened_image_streams_exact_metadata_and_bytes(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    archive = tmp_path / "image.tar"
    archive.write_bytes(b"docker-image")
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.extensions["timeout"]["read"] == 300.0
        if request.url.path.endswith("/screened-image-upload"):
            seen["image_upload_id"] = json.loads(request.content)["image_upload_id"]
            return httpx.Response(
                200,
                json={
                    "image_upload_id": seen["image_upload_id"],
                    "storage_upload_id": "storage-upload",
                    "part_size_bytes": 5 * 1024**2,
                    "expires_at": datetime.now(UTC).isoformat(),
                },
            )
        if request.url.path.endswith("/part"):
            return httpx.Response(
                200,
                json={
                    "upload_url": "https://storage.test/image.part",
                    "expires_at": datetime.now(UTC).isoformat(),
                    "required_headers": {
                        "Content-Type": "application/x-tar",
                        "Content-Length": str(len(b"docker-image")),
                    },
                },
            )
        if request.method == "PUT":
            seen["body"] = request.content
            seen["content_type"] = request.headers["Content-Type"]
            return httpx.Response(200, headers={"ETag": '"part-etag"'})
        if request.url.path.endswith("/complete"):
            seen["complete"] = json.loads(request.content)
            return httpx.Response(200, json={"verified": True})
        raise AssertionError(request.url)

    client, http = _make_client(make_config(), handler)
    async with http:
        result = await client.upload_screened_image(
            _AGENT,
            attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
            path=str(archive),
            sha256="12" * 32,
            size_bytes=len(b"docker-image"),
            image_id="sha256:" + "34" * 32,
            image_ref=f"ditto-screen/{_AGENT}:latest",
        )
    assert result == UUID(str(seen["image_upload_id"]))
    assert seen["body"] == b"docker-image"
    assert seen["content_type"] == "application/x-tar"
    assert seen["complete"]["parts"] == [  # type: ignore[index]
        {"part_number": 1, "etag": '"part-etag"'}
    ]


async def test_upload_initiation_retries_502_with_one_idempotency_id(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    archive = tmp_path / "image.tar"
    archive.write_bytes(b"docker-image")
    requested_ids: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/screened-image-upload"):
            requested_id = json.loads(request.content)["image_upload_id"]
            requested_ids.append(requested_id)
            if len(requested_ids) == 1:
                return httpx.Response(502, text="transient gateway failure")
            return httpx.Response(
                200,
                json={
                    "image_upload_id": requested_id,
                    "storage_upload_id": "storage-upload",
                    "part_size_bytes": 5 * 1024**2,
                    "expires_at": datetime.now(UTC).isoformat(),
                },
            )
        if request.url.path.endswith("/part"):
            return httpx.Response(
                200,
                json={
                    "upload_url": "https://storage.test/image.part",
                    "expires_at": datetime.now(UTC).isoformat(),
                    "required_headers": {},
                },
            )
        if request.method == "PUT":
            return httpx.Response(200, headers={"ETag": '"part-etag"'})
        if request.url.path.endswith("/complete"):
            return httpx.Response(200, json={"verified": True})
        raise AssertionError(request.url)

    client, http = _make_client(make_config(), handler)
    async with http:
        result = await client.upload_screened_image(
            _AGENT,
            attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
            path=str(archive),
            sha256="12" * 32,
            size_bytes=archive.stat().st_size,
            image_id="sha256:" + "34" * 32,
            image_ref=f"ditto-screen/{_AGENT}:latest",
        )
    assert len(requested_ids) == 2
    assert requested_ids[0] == requested_ids[1] == str(result)


async def test_upload_completion_replays_after_gateway_502(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Production 2026-10-02/03: Platform verified the image but the gateway
    # answered 502, failing the screen as image-upload-failed.
    monkeypatch.setattr(platform_module, "_IMAGE_COMPLETE_RETRY_DELAYS", (0.0, 0.0))
    archive = tmp_path / "image.tar"
    archive.write_bytes(b"docker-image")
    completions = 0
    aborted = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal completions, aborted
        if request.url.path.endswith("/screened-image-upload"):
            return httpx.Response(
                200,
                json={
                    "image_upload_id": json.loads(request.content)["image_upload_id"],
                    "storage_upload_id": "storage-upload",
                    "part_size_bytes": 5 * 1024**2,
                    "expires_at": datetime.now(UTC).isoformat(),
                },
            )
        if request.url.path.endswith("/part"):
            return httpx.Response(
                200,
                json={
                    "upload_url": "https://storage.test/image.part",
                    "expires_at": datetime.now(UTC).isoformat(),
                    "required_headers": {},
                },
            )
        if request.method == "PUT":
            return httpx.Response(200, headers={"ETag": '"part-etag"'})
        if request.url.path.endswith("/complete"):
            completions += 1
            if completions == 1:
                return httpx.Response(502, text="")
            return httpx.Response(200, json={"verified": True})
        if request.url.path.endswith("/abort"):
            aborted = True
            return httpx.Response(200, json={"aborted": True})
        raise AssertionError(request.url)

    client, http = _make_client(make_config(), handler)
    async with http:
        await client.upload_screened_image(
            _AGENT,
            attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
            path=str(archive),
            sha256="12" * 32,
            size_bytes=archive.stat().st_size,
            image_id="sha256:" + "34" * 32,
            image_ref=f"ditto-screen/{_AGENT}:latest",
        )
    assert completions == 2
    assert not aborted


def _initiate_handler(
    initiate: Callable[[int], httpx.Response | None],
    *,
    complete_status: int = 200,
) -> tuple[Callable[[httpx.Request], httpx.Response], dict[str, int]]:
    """Upload handler whose initiation answers ``initiate(call_number)``.

    ``None`` from ``initiate`` means a normal session; the counters record how
    many initiations, completions and aborts Platform saw.
    """
    seen = {"initiate": 0, "complete": 0, "abort": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/screened-image-upload"):
            seen["initiate"] += 1
            answer = initiate(seen["initiate"])
            if answer is not None:
                return answer
            return httpx.Response(
                200,
                json={
                    "image_upload_id": json.loads(request.content)["image_upload_id"],
                    "storage_upload_id": "storage-upload",
                    "part_size_bytes": 5 * 1024**2,
                    "expires_at": datetime.now(UTC).isoformat(),
                },
            )
        if request.url.path.endswith("/part"):
            return httpx.Response(
                200,
                json={
                    "upload_url": "https://storage.test/image.part",
                    "expires_at": datetime.now(UTC).isoformat(),
                    "required_headers": {},
                },
            )
        if request.method == "PUT":
            return httpx.Response(200, headers={"ETag": '"part-etag"'})
        if request.url.path.endswith("/complete"):
            seen["complete"] += 1
            if complete_status != 200:
                return httpx.Response(complete_status, text="")
            return httpx.Response(200, json={"verified": True})
        if request.url.path.endswith("/abort"):
            seen["abort"] += 1
            return httpx.Response(200, json={"aborted": True})
        raise AssertionError(request.url)

    return handler, seen


async def _upload(client: PlatformClient, archive: Path) -> UUID:
    return await client.upload_screened_image(
        _AGENT,
        attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
        path=str(archive),
        sha256="12" * 32,
        size_bytes=archive.stat().st_size,
        image_id="sha256:" + "34" * 32,
        image_ref=f"ditto-screen/{_AGENT}:latest",
    )


async def test_upload_initiation_waits_out_a_platform_restart(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Production 2026-11-01: a deploy reloaded the single ditto-api process and
    # nginx answered 502 with an empty body for about 22 seconds; the old
    # 1.5 second initiation budget failed the screen as image-upload-failed.
    archive = tmp_path / "image.tar"
    archive.write_bytes(b"docker-image")
    slept: list[float] = []

    async def record_sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    restart_502s = 5
    handler, seen = _initiate_handler(
        lambda call: httpx.Response(502, text="") if call <= restart_502s else None
    )
    client, http = _make_client(make_config(), handler)
    async with http:
        await _upload(client, archive)
    assert seen["initiate"] == restart_502s + 1
    assert seen["complete"] == 1
    assert slept == list(_IMAGE_INIT_RETRY_DELAYS[:restart_502s])
    assert sum(_IMAGE_INIT_RETRY_DELAYS) >= 45.0


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(lambda: httpx.Response(502, text=""), id="502"),
        pytest.param(lambda: httpx.Response(503, text="unavailable"), id="503"),
        pytest.param(lambda: httpx.ConnectError("connection refused"), id="refused"),
    ],
)
async def test_upload_initiation_outage_is_fleet_owned(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: Callable[[], httpx.Response | httpx.TransportError],
) -> None:
    archive = tmp_path / "image.tar"
    archive.write_bytes(b"docker-image")

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    def initiate(_call: int) -> httpx.Response:
        result = answer()
        if isinstance(result, httpx.TransportError):
            raise result
        return result

    handler, seen = _initiate_handler(initiate)
    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(ScreenedImageUploadUnavailable, match="image upload"):
            await _upload(client, archive)
    assert seen["initiate"] == len(_IMAGE_INIT_RETRY_DELAYS) + 1
    assert seen["complete"] == 0


@pytest.mark.parametrize("status", [400, 409, 413, 422])
async def test_upload_initiation_4xx_stays_operator_owned(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    status: int,
) -> None:
    # A 4xx can come from the submission (an oversized image) or its lease;
    # it is never retried and never reaches the automatic infra retry.
    archive = tmp_path / "image.tar"
    archive.write_bytes(b"docker-image")
    handler, seen = _initiate_handler(
        lambda _call: httpx.Response(status, text="image too large")
    )
    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(PlatformError) as raised:
            await _upload(client, archive)
    assert not isinstance(raised.value, ScreenedImageUploadUnavailable)
    assert f"({status})" in str(raised.value)
    assert seen["initiate"] == 1


async def test_upload_completion_5xx_stays_operator_owned(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Completion hashes the whole stored image, so its cost scales with the
    # submission: a gateway timeout there stays on the operator retry.
    monkeypatch.setattr(platform_module, "_IMAGE_COMPLETE_RETRY_DELAYS", (0.0,))
    archive = tmp_path / "image.tar"
    archive.write_bytes(b"docker-image")
    handler, seen = _initiate_handler(lambda _call: None, complete_status=504)
    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(PlatformError) as raised:
            await _upload(client, archive)
    assert not isinstance(raised.value, ScreenedImageUploadUnavailable)
    assert seen["complete"] == 2
    assert seen["abort"] == 1


async def test_upload_initiation_rejects_platform_that_ignores_idempotency_id(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    archive = tmp_path / "image.tar"
    archive.write_bytes(b"docker-image")
    requested_id: str | None = None
    aborted = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requested_id, aborted
        if request.url.path.endswith("/screened-image-upload"):
            requested_id = json.loads(request.content)["image_upload_id"]
            return httpx.Response(
                200,
                json={
                    "image_upload_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    "storage_upload_id": "storage-upload",
                    "part_size_bytes": 5 * 1024**2,
                    "expires_at": datetime.now(UTC).isoformat(),
                },
            )
        if request.url.path.endswith("/abort"):
            aborted = True
            return httpx.Response(200, json={"aborted": True})
        raise AssertionError(request.url)

    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(PlatformError, match="did not honor the idempotency ID"):
            await client.upload_screened_image(
                _AGENT,
                attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
                path=str(archive),
                sha256="12" * 32,
                size_bytes=archive.stat().st_size,
                image_id="sha256:" + "34" * 32,
                image_ref=f"ditto-screen/{_AGENT}:latest",
            )
    assert requested_id != "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    assert aborted


async def test_non_200_raises_platform_error(
    make_config: Callable[..., ScreenerConfig],
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, text="agent past screening")

    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(PlatformError, match="409"):
            await client.submit_result(
                _AGENT,
                signature="ab" * 64,
                passed=False,
                policy_version=SCREENING_POLICY_VERSION,
                attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
                outcome=ScreenResultOutcome.DETERMINISTIC_REJECT,
            )


async def test_multipart_part_failure_exhausts_retries_and_aborts(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = tmp_path / "image.tar"
    archive.write_bytes(b"retry-me")
    put_calls = 0
    aborted = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal aborted, put_calls
        if request.url.path.endswith("/screened-image-upload"):
            return httpx.Response(
                200,
                json={
                    "image_upload_id": json.loads(request.content)["image_upload_id"],
                    "storage_upload_id": "storage-upload",
                    "part_size_bytes": 5 * 1024**2,
                    "expires_at": datetime.now(UTC).isoformat(),
                },
            )
        if request.url.path.endswith("/part"):
            return httpx.Response(
                200,
                json={
                    "upload_url": "https://storage.test/image.part",
                    "expires_at": datetime.now(UTC).isoformat(),
                    "required_headers": {},
                },
            )
        if request.method == "PUT":
            put_calls += 1
            return httpx.Response(503, text="temporary")
        if request.url.path.endswith("/abort"):
            aborted = True
            return httpx.Response(200, json={"aborted": True})
        if request.url.path.endswith("/complete"):
            return httpx.Response(200, json={"verified": True})
        raise AssertionError(request.url)

    client, http = _make_client(make_config(), handler)

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    async with http:
        # Object storage refusing a fixed-size part is fleet-owned.
        with pytest.raises(ScreenedImageUploadUnavailable, match="503"):
            await client.upload_screened_image(
                _AGENT,
                attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
                path=str(archive),
                sha256="12" * 32,
                size_bytes=archive.stat().st_size,
                image_id="sha256:" + "34" * 32,
                image_ref=f"ditto-screen/{_AGENT}:latest",
            )
    assert put_calls == len(_TRANSIENT_PLATFORM_RETRY_DELAYS) + 1
    assert aborted


async def test_multipart_part_mint_retries_transient_502(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = tmp_path / "image.tar"
    archive.write_bytes(b"retry-mint")
    upload_id: UUID | None = None
    mint_calls = 0
    put_calls = 0

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal mint_calls, put_calls, upload_id
        if request.url.path.endswith("/screened-image-upload"):
            upload_id = UUID(json.loads(request.content)["image_upload_id"])
            return httpx.Response(
                200,
                json={
                    "image_upload_id": str(upload_id),
                    "storage_upload_id": "storage-upload",
                    "part_size_bytes": 5 * 1024**2,
                    "expires_at": datetime.now(UTC).isoformat(),
                },
            )
        if request.url.path.endswith("/part"):
            mint_calls += 1
            if mint_calls == 1:
                return httpx.Response(502)
            return httpx.Response(
                200,
                json={
                    "upload_url": "https://storage.test/image.part",
                    "expires_at": datetime.now(UTC).isoformat(),
                    "required_headers": {},
                },
            )
        if request.method == "PUT":
            put_calls += 1
            return httpx.Response(200, headers={"ETag": '"part-etag"'})
        if request.url.path.endswith("/complete"):
            return httpx.Response(200, json={"verified": True})
        raise AssertionError(request.url)

    client, http = _make_client(make_config(), handler)
    async with http:
        result = await client.upload_screened_image(
            _AGENT,
            attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
            path=str(archive),
            sha256="12" * 32,
            size_bytes=archive.stat().st_size,
            image_id="sha256:" + "34" * 32,
            image_ref=f"ditto-screen/{_AGENT}:latest",
        )

    assert result == upload_id
    assert mint_calls == 2
    assert put_calls == 1


async def test_multipart_failure_aborts_upload(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    archive = tmp_path / "image.tar"
    archive.write_bytes(b"cannot-upload")
    aborted = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal aborted
        if request.url.path.endswith("/screened-image-upload"):
            return httpx.Response(
                200,
                json={
                    "image_upload_id": json.loads(request.content)["image_upload_id"],
                    "storage_upload_id": "storage-upload",
                    "part_size_bytes": 5 * 1024**2,
                    "expires_at": datetime.now(UTC).isoformat(),
                },
            )
        if request.url.path.endswith("/part"):
            return httpx.Response(
                200,
                json={
                    "upload_url": "https://storage.test/image.part",
                    "expires_at": datetime.now(UTC).isoformat(),
                    "required_headers": {},
                },
            )
        if request.method == "PUT":
            return httpx.Response(403, text="expired")
        if request.url.path.endswith("/abort"):
            aborted = True
            return httpx.Response(200, json={"aborted": True})
        raise AssertionError(request.url)

    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(PlatformError, match=r"part 1 upload rejected \(403\)"):
            await client.upload_screened_image(
                _AGENT,
                attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
                path=str(archive),
                sha256="12" * 32,
                size_bytes=archive.stat().st_size,
                image_id="sha256:" + "34" * 32,
                image_ref=f"ditto-screen/{_AGENT}:latest",
            )
    assert aborted


async def test_multipart_mint_rejection_does_not_upload_or_abort(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    archive = tmp_path / "image.tar"
    archive.write_bytes(b"not-owned")
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(409, text="wrong owner")

    client, http = _make_client(make_config(), handler)
    async with http:
        with pytest.raises(PlatformError, match=r"initiate rejected \(409\)"):
            await client.upload_screened_image(
                _AGENT,
                attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
                path=str(archive),
                sha256="12" * 32,
                size_bytes=archive.stat().st_size,
                image_id="sha256:" + "34" * 32,
                image_ref=f"ditto-screen/{_AGENT}:latest",
            )
    assert calls == 1
