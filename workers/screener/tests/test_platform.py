"""Tests for the screener platform HTTP client (mocked transport)."""

from __future__ import annotations

import asyncio
import fcntl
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
from ditto_screening_protocol import (
    SCREENING_POLICY_VERSION,
    ScreenResultOutcome,
    seal_review_lineage_packet,
)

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

    async def missing_key(_capability: str | None = None) -> dict[str, str]:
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


async def _submit_infra_verdict(client: PlatformClient):
    return await client.submit_result(
        _AGENT,
        signature="ab" * 64,
        passed=False,
        policy_version=SCREENING_POLICY_VERSION,
        attempt_id=UUID("550e8400-e29b-41d4-a716-446655440001"),
        outcome=ScreenResultOutcome.RETRYABLE_INFRA,
    )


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

    async def auth_headers(_capability: str | None = None) -> dict[str, str]:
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


async def test_platform_client_sends_exact_capability_tokens_per_route(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    credential_file = tmp_path / "node.json"
    master_token = "master-node-token-at-least-43-characters-xxxxxxxx"
    cap_tokens = {
        "queue": "ditto-scr-cap-v1.queue-token-secret",
        "download": "ditto-scr-cap-v1.download-token-secret",
        "verdict": "ditto-scr-cap-v1.verdict-token-secret",
        "image_upload": "ditto-scr-cap-v1.image-upload-token-secret",
        "heartbeat": "ditto-scr-cap-v1.heartbeat-token-secret",
    }
    store_node_credential(
        credential_file,
        NodeCredential(
            environment="test",
            node_id="ditto-screener-test",
            provider="test",
            provider_resource_id="resource-test",
            screener_hotkey=make_config().screener_hotkey,
            mnemonic=(
                "bottom drive obey lake curtain smoke basket hold race lonely fit walk"
            ),
            api_token=master_token,
            capability_tokens=cap_tokens,
            expires_at=datetime.now(UTC) + timedelta(hours=6),
        ),
    )
    observed: list[tuple[str, str]] = []
    attempt_id = uuid4()
    canary_id = uuid4()
    archive = tmp_path / "image.tar"
    archive.write_bytes(b"image-bytes")

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method != "PUT":
            observed.append((path, request.headers["Authorization"]))
        if path.endswith("/queue"):
            return httpx.Response(
                200,
                json={
                    "items": [],
                    "count": 0,
                    "required_policy_version": SCREENING_POLICY_VERSION,
                },
            )
        if path.endswith("/review-settings"):
            return httpx.Response(
                200,
                json=bootstrap_review_settings(make_config()).model_dump(mode="json"),
            )
        if path.endswith("/claim"):
            return httpx.Response(
                200,
                json={
                    "items": [],
                    "count": 0,
                    "required_policy_version": SCREENING_POLICY_VERSION,
                },
            )
        if path.endswith("/artifact"):
            return httpx.Response(
                200,
                json={
                    "agent_id": str(_AGENT),
                    "sha256": "de" * 32,
                    "download_url": "https://storage.test/a.tar.gz",
                    "expires_at": datetime.now(UTC).isoformat(),
                },
            )
        if path.endswith("/review-lineage"):
            now = datetime.now(UTC)
            parent = {
                "agent_id": UUID("11111111-2222-4333-8444-555555555555"),
                "version": 1,
                "artifact_sha256": "ab" * 32,
                "status": "screening_failed",
                "screening_policy_version": SCREENING_POLICY_VERSION,
                "submitted_at": now,
            }
            packet = seal_review_lineage_packet(
                {
                    "agent_id": _AGENT,
                    "attempt_id": attempt_id,
                    "artifact_sha256": "de" * 32,
                    "policy_version": SCREENING_POLICY_VERSION,
                    "parent": parent,
                    "history": [parent],
                    "scope": "full",
                    "full_review_reasons": ["build-surface-changed"],
                    "changes": [],
                    "changed_file_count": 0,
                    "unchanged_file_count": 1,
                    "changed_line_count": 0,
                    "rulings": [],
                    "prior_findings": [],
                }
            )
            return httpx.Response(200, json=packet.model_dump(mode="json"))
        if path.endswith("/verification-receipts"):
            return httpx.Response(204)
        if path.endswith("/result"):
            return httpx.Response(
                200,
                json={
                    "agent_id": str(_AGENT),
                    "status": "screening_failed",
                    "accepted": True,
                },
            )
        if path.endswith("/l2-report-canaries/claim"):
            return httpx.Response(200, content=b"null")
        if path.endswith(f"/l2-report-canaries/{canary_id}/complete"):
            return httpx.Response(200)
        if path.endswith("/heartbeat"):
            return httpx.Response(
                200,
                json={"accepted": True, "seen_at": datetime.now(UTC).isoformat()},
            )
        if path.endswith("/screened-image-upload"):
            return httpx.Response(
                200,
                json={
                    "image_upload_id": json.loads(request.content)["image_upload_id"],
                    "storage_upload_id": "storage-upload",
                    "part_size_bytes": 5 * 1024**2,
                    "expires_at": datetime.now(UTC).isoformat(),
                },
            )
        if path.endswith("/part"):
            return httpx.Response(
                200,
                json={
                    "upload_url": "https://storage.test/image.part",
                    "expires_at": datetime.now(UTC).isoformat(),
                    "required_headers": {},
                },
            )
        if request.method == "PUT":
            return httpx.Response(200, headers={"ETag": '"etag-1"'})
        if path.endswith("/complete"):
            return httpx.Response(200, json={"verified": True})
        raise AssertionError(path)

    cfg = make_config(node_credential_file=str(credential_file))
    client, http = _make_client(cfg, handler)
    async with http:
        await client.get_required_policy_version()
        settings = await client.get_review_settings("worker-1")
        await client.claim_next(
            policy_version=SCREENING_POLICY_VERSION,
            review_settings=settings,
            instance_id="worker-1",
        )
        await client.claim_l2_report_canary(
            instance_id="worker-1",
            settings_revision=settings.revision,
            settings_checksum=settings.checksum,
        )
        await client.get_artifact(_AGENT, attempt_id=attempt_id)
        await client.get_review_lineage(
            _AGENT, attempt_id=attempt_id, artifact_sha256="de" * 32
        )
        await client.record_verification_receipt(
            _AGENT,
            attempt_id=attempt_id,
            artifact_sha256="de" * 32,
            policy_version=SCREENING_POLICY_VERSION,
            check_code="archive_sha",
            evidence_sha256="cd" * 32,
        )
        await client.complete_l2_report_canary(
            canary_id,
            lease_token="tok",
            lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            status="incomplete",
            report={},
            error_code=None,
        )
        await _submit_infra_verdict(client)
        await _upload(client, archive)
        await client.submit_heartbeat(
            ScreenerHeartbeatRequest(
                screener_hotkey=cfg.screener_hotkey,
                software_version="0.21.2",
                protocol_version=1,
                policy_version=SCREENING_POLICY_VERSION,
                state="polling",
                timestamp=1,
                signature="ab" * 64,
            )
        )

    by_path = dict(observed)
    assert by_path["/api/v1/screener/queue"] == f"Bearer {cap_tokens['queue']}"
    assert (
        by_path["/api/v1/screener/review-settings"] == f"Bearer {cap_tokens['queue']}"
    )
    assert by_path["/api/v1/screener/claim"] == f"Bearer {cap_tokens['queue']}"
    assert (
        by_path["/api/v1/screener/l2-report-canaries/claim"]
        == f"Bearer {cap_tokens['queue']}"
    )
    assert (
        by_path[f"/api/v1/screener/agent/{_AGENT}/artifact"]
        == f"Bearer {cap_tokens['download']}"
    )
    assert (
        by_path[f"/api/v1/screener/agent/{_AGENT}/review-lineage"]
        == f"Bearer {cap_tokens['download']}"
    )
    assert (
        by_path[f"/api/v1/screener/agent/{_AGENT}/verification-receipts"]
        == f"Bearer {cap_tokens['verdict']}"
    )
    assert (
        by_path[f"/api/v1/screener/l2-report-canaries/{canary_id}/complete"]
        == f"Bearer {cap_tokens['verdict']}"
    )
    assert (
        by_path[f"/api/v1/screener/agent/{_AGENT}/result"]
        == f"Bearer {cap_tokens['verdict']}"
    )
    assert (
        by_path[f"/api/v1/screener/agent/{_AGENT}/screened-image-upload"]
        == f"Bearer {cap_tokens['image_upload']}"
    )
    assert by_path["/api/v1/screener/heartbeat"] == f"Bearer {cap_tokens['heartbeat']}"
    for path, auth in observed:
        if "screened-image-upload" in path and (
            path.endswith("/part") or path.endswith("/complete")
        ):
            assert auth == f"Bearer {cap_tokens['image_upload']}"


async def test_refresh_uses_master_token_and_rotates_capability_tokens_atomically(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    credential_file = tmp_path / "node.json"
    old_master = "old-master-token-at-least-43-characters-xxxxxxxx"
    new_master = "new-master-token-at-least-43-characters-xxxxxxxx"
    old_caps = {
        "queue": "ditto-scr-cap-v1.old-queue",
        "download": "ditto-scr-cap-v1.old-download",
    }
    new_caps = {
        "queue": "ditto-scr-cap-v1.new-queue",
        "download": "ditto-scr-cap-v1.new-download",
        "verdict": "ditto-scr-cap-v1.new-verdict",
    }
    store_node_credential(
        credential_file,
        NodeCredential(
            environment="test",
            node_id="ditto-screener-test",
            provider="test",
            provider_resource_id="resource-test",
            screener_hotkey=make_config().screener_hotkey,
            mnemonic=(
                "bottom drive obey lake curtain smoke basket hold race lonely fit walk"
            ),
            api_token=old_master,
            capability_tokens=old_caps,
            expires_at=datetime.now(UTC) + timedelta(minutes=1),
        ),
    )
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.headers["Authorization"]))
        if request.url.path.endswith("/nodes/refresh"):
            return httpx.Response(
                200,
                json={
                    "api_token": new_master,
                    "expires_at": (datetime.now(UTC) + timedelta(hours=6)).isoformat(),
                    "capability_tokens": new_caps,
                },
            )
        if request.url.path.endswith("/queue"):
            return httpx.Response(
                200,
                json={
                    "items": [],
                    "count": 0,
                    "required_policy_version": SCREENING_POLICY_VERSION,
                },
            )
        if request.url.path.endswith("/heartbeat"):
            return httpx.Response(
                200,
                json={"accepted": True, "seen_at": datetime.now(UTC).isoformat()},
            )
        raise AssertionError(request.url)

    class Keypair:
        def sign(self, _message: bytes) -> bytes:
            return b"a" * 64

    cfg = make_config(node_credential_file=str(credential_file))
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = PlatformClient(cfg, http, keypair=Keypair())
    async with http:
        await client.get_required_policy_version()
        # heartbeat is absent from non-empty new_caps -> must fail closed rather
        # than escalating back to the master api_token.
        with pytest.raises(
            PlatformAuthUnavailable, match="no capability token issued for 'heartbeat'"
        ):
            await client.submit_heartbeat(
                ScreenerHeartbeatRequest(
                    screener_hotkey=cfg.screener_hotkey,
                    software_version="0.21.2",
                    protocol_version=1,
                    policy_version=SCREENING_POLICY_VERSION,
                    state="polling",
                    timestamp=1,
                    signature="ab" * 64,
                )
            )

    assert seen == [
        ("/api/v1/screener/nodes/refresh", f"Bearer {old_master}"),
        ("/api/v1/screener/queue", f"Bearer {new_caps['queue']}"),
    ]
    stored = load_node_credential(credential_file)
    assert stored.api_token == new_master
    assert stored.capability_tokens == new_caps
    assert stored.pending_refresh_id is None


async def test_empty_capability_map_falls_back_to_master_token_for_older_platform(
    make_config: Callable[..., ScreenerConfig], tmp_path: Path
) -> None:
    credential_file = tmp_path / "node.json"
    master = "legacy-node-token-at-least-43-characters-xxxxxxxx"
    store_node_credential(
        credential_file,
        NodeCredential(
            environment="test",
            node_id="ditto-screener-test",
            provider="test",
            provider_resource_id="resource-test",
            screener_hotkey=make_config().screener_hotkey,
            mnemonic=(
                "bottom drive obey lake curtain smoke basket hold race lonely fit walk"
            ),
            api_token=master,
            capability_tokens={},
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        ),
    )
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.headers["Authorization"]))
        return httpx.Response(
            200,
            json={
                "items": [],
                "count": 0,
                "required_policy_version": SCREENING_POLICY_VERSION,
            },
        )

    cfg = make_config(node_credential_file=str(credential_file))
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = PlatformClient(cfg, http)
    async with http:
        await client.get_required_policy_version()

    assert seen == [("/api/v1/screener/queue", f"Bearer {master}")]


@pytest.mark.parametrize("revoked_status", [401, 403])
async def test_revoked_node_refresh_fails_closed_without_retrying(
    make_config: Callable[..., ScreenerConfig],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    revoked_status: int,
) -> None:
    credential_file = tmp_path / "node.json"
    store_node_credential(
        credential_file,
        NodeCredential(
            environment="test",
            node_id="ditto-screener-test",
            provider="test",
            provider_resource_id="resource-test",
            screener_hotkey=make_config().screener_hotkey,
            mnemonic=(
                "bottom drive obey lake curtain smoke basket hold race lonely fit walk"
            ),
            api_token="revoked-node-token-at-least-43-characters-xxxxxxxx",
            expires_at=datetime.now(UTC) + timedelta(minutes=1),
        ),
    )
    refresh_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal refresh_calls
        assert request.url.path.endswith("/nodes/refresh")
        refresh_calls += 1
        return httpx.Response(revoked_status, text="node revoked")

    class Keypair:
        def sign(self, _message: bytes) -> bytes:
            return b"a" * 64

    slept: list[float] = []

    async def record_sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    cfg = make_config(node_credential_file=str(credential_file))
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = PlatformClient(cfg, http, keypair=Keypair())
    async with http:
        with pytest.raises(PlatformAuthUnavailable, match="revoked or unauthorized"):
            await client.get_artifact(_AGENT, attempt_id=uuid4())
        with pytest.raises(PlatformAuthOnlyFailure) as raised:
            await _submit_infra_verdict(client)
        assert isinstance(raised.value.__cause__, PlatformAuthUnavailable)

    assert refresh_calls == 2
    assert slept == []
