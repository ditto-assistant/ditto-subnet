from __future__ import annotations

import logging
import os
import stat
from base64 import b64encode
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from ditto_screener import enrollment
from ditto_screener.enrollment import (
    NodeCredential,
    apply_node_credential,
    load_node_credential,
    store_node_credential,
)
from ditto_screener.errors import ScreenerConfigError


@pytest.fixture(autouse=True)
def _restore_screener_logger_state() -> Iterator[None]:
    """Keep bittensor's import-time logger clamp from leaking across tests."""

    prefix = "ditto_screener"
    names = {
        prefix,
        *(
            name
            for name in logging.Logger.manager.loggerDict
            if name.startswith(f"{prefix}.")
        ),
    }
    before = {
        name: (
            logging.getLogger(name).level,
            logging.getLogger(name).disabled,
            logging.getLogger(name).propagate,
        )
        for name in names
    }
    yield
    for name, (level, disabled, propagate) in before.items():
        logger = logging.getLogger(name)
        logger.setLevel(level)
        logger.disabled = disabled
        logger.propagate = propagate


def _credential() -> NodeCredential:
    return NodeCredential(
        environment="test",
        node_id="ditto-screener-test",
        provider="test",
        provider_resource_id="resource-test",
        screener_hotkey="5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
        mnemonic=(
            "bottom drive obey lake curtain smoke basket hold race lonely fit walk"
        ),
        api_token="test-node-token-at-least-43-characters-xxxxxxxx",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


def test_enrollment_intent_survives_response_loss_mode_0600(tmp_path: Path) -> None:
    target = tmp_path / ".node.json.enrollment"
    first = enrollment._load_or_create_enrollment_intent(target)
    second = enrollment._load_or_create_enrollment_intent(target)
    assert second == first
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


async def test_source_review_secret_leaves_environment_immediately(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    credential = tmp_path / "credential.json"
    monkeypatch.setenv("SCREENER_NODE_CREDENTIAL_FILE", str(credential))
    monkeypatch.setenv("SCREENER_SOURCE_REVIEW_API_KEY", "sk-private-test-value")
    await enrollment._materialize_source_review_secret()
    secret_file = Path(os.environ["SCREENER_SOURCE_REVIEW_API_KEY_FILE"])
    assert "SCREENER_SOURCE_REVIEW_API_KEY" not in os.environ
    assert secret_file.read_text().strip() == "sk-private-test-value"
    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600


async def test_source_review_secret_uses_short_lived_gcp_bootstrap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    credential = tmp_path / "credential.json"
    monkeypatch.setenv("SCREENER_NODE_CREDENTIAL_FILE", str(credential))
    monkeypatch.setenv("SCREENER_GCP_BOOTSTRAP_ACCESS_TOKEN", "oauth-short-lived")
    monkeypatch.setenv(
        "SCREENER_SOURCE_REVIEW_SECRET_RESOURCE",
        "projects/test/secrets/source-review",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer oauth-short-lived"
        assert request.url.path.endswith(
            "/projects/test/secrets/source-review/versions/latest:access"
        )
        return httpx.Response(
            200,
            json={"payload": {"data": b64encode(b"sk-private-test-value").decode()}},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(enrollment.httpx, "AsyncClient", lambda **_kwargs: client)
    await enrollment._materialize_source_review_secret()

    secret_file = Path(os.environ["SCREENER_SOURCE_REVIEW_API_KEY_FILE"])
    assert "SCREENER_GCP_BOOTSTRAP_ACCESS_TOKEN" not in os.environ
    assert "SCREENER_SOURCE_REVIEW_SECRET_RESOURCE" not in os.environ
    assert secret_file.read_text().strip() == "sk-private-test-value"
    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600


def test_apply_node_credential_does_not_expose_mnemonic_in_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SCREENER_MNEMONIC", "stale-mnemonic-from-parent-env")
    cred = _credential()
    apply_node_credential(cred)
    assert "SCREENER_MNEMONIC" not in os.environ
    assert os.environ["SCREENER_HOTKEY"] == cred.screener_hotkey
    assert os.environ["SCREENER_API_TOKEN"] == cred.api_token
    assert os.environ["SCREENER_NODE_ID"] == cred.node_id


def test_load_node_credential_rejects_world_or_group_readable_file(
    tmp_path: Path,
) -> None:
    cred_path = tmp_path / "node.json"
    store_node_credential(cred_path, _credential())
    assert stat.S_IMODE(cred_path.stat().st_mode) == 0o600
    assert load_node_credential(cred_path).node_id == "ditto-screener-test"

    cred_path.chmod(0o644)
    with pytest.raises(ScreenerConfigError, match="credential file is invalid"):
        load_node_credential(cred_path)


async def test_enrollment_persists_capability_tokens_and_hides_mnemonic_from_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    credential_file = tmp_path / "node.json"
    token_file = tmp_path / "reg.token"
    token_file.write_text("bootstrap-token-" + "x" * 32 + "\n")
    token_file.chmod(0o600)

    monkeypatch.setenv("SCREENER_NODE_CREDENTIAL_FILE", str(credential_file))
    monkeypatch.setenv("SCREENER_NODE_ENVIRONMENT", "prod")
    monkeypatch.setenv("SCREENER_NODE_ID", "ditto-screener-1")
    monkeypatch.setenv("SCREENER_NODE_PROVIDER", "hetzner")
    monkeypatch.setenv("SCREENER_NODE_PROVIDER_RESOURCE_ID", "srv-1")
    monkeypatch.setenv("SCREENER_PLATFORM_API_URL", "https://platform.test")
    monkeypatch.setenv("SCREENER_REGISTRATION_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("SCREENER_MNEMONIC", "must-be-cleared-from-env")

    cap_tokens = {
        "queue": "ditto-scr-cap-v1.queue-token",
        "download": "ditto-scr-cap-v1.download-token",
        "verdict": "ditto-scr-cap-v1.verdict-token",
        "image_upload": "ditto-scr-cap-v1.upload-token",
        "heartbeat": "ditto-scr-cap-v1.heartbeat-token",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/screener/nodes/register"
        body = request.read()
        import json

        parsed = json.loads(body)
        return httpx.Response(
            200,
            json={
                "environment": "prod",
                "node_id": "ditto-screener-1",
                "screener_hotkey": parsed["screener_hotkey"],
                "api_token": "master-node-token-at-least-43-characters-xxxxxxxx",
                "expires_at": (datetime.now(UTC) + timedelta(hours=6)).isoformat(),
                "capability_tokens": cap_tokens,
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(enrollment.httpx, "AsyncClient", lambda **_kwargs: client)

    await enrollment.ensure_node_credentials_from_env()

    assert "SCREENER_MNEMONIC" not in os.environ
    assert not token_file.exists()
    assert stat.S_IMODE(credential_file.stat().st_mode) == 0o600
    stored = load_node_credential(credential_file)
    assert stored.capability_tokens == cap_tokens
    assert os.environ["SCREENER_HOTKEY"] == stored.screener_hotkey
    assert os.environ["SCREENER_API_TOKEN"] == stored.api_token


async def test_enrollment_rejects_non_string_capability_tokens(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    credential_file = tmp_path / "node.json"
    token_file = tmp_path / "reg.token"
    token_file.write_text("bootstrap-token-" + "x" * 32 + "\n")
    token_file.chmod(0o600)

    monkeypatch.setenv("SCREENER_NODE_CREDENTIAL_FILE", str(credential_file))
    monkeypatch.setenv("SCREENER_NODE_ENVIRONMENT", "prod")
    monkeypatch.setenv("SCREENER_NODE_ID", "ditto-screener-1")
    monkeypatch.setenv("SCREENER_NODE_PROVIDER", "hetzner")
    monkeypatch.setenv("SCREENER_NODE_PROVIDER_RESOURCE_ID", "srv-1")
    monkeypatch.setenv("SCREENER_PLATFORM_API_URL", "https://platform.test")
    monkeypatch.setenv("SCREENER_REGISTRATION_TOKEN_FILE", str(token_file))

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        parsed = json.loads(request.read())
        return httpx.Response(
            200,
            json={
                "environment": "prod",
                "node_id": "ditto-screener-1",
                "screener_hotkey": parsed["screener_hotkey"],
                "api_token": "master-node-token-at-least-43-characters-xxxxxxxx",
                "expires_at": (datetime.now(UTC) + timedelta(hours=6)).isoformat(),
                "capability_tokens": ["not-a-dict"],
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(enrollment.httpx, "AsyncClient", lambda **_kwargs: client)

    with pytest.raises(ScreenerConfigError, match="response is invalid"):
        await enrollment.ensure_node_credentials_from_env()
    assert not credential_file.exists()
