"""Unit tests for :mod:`ditto.api_server.__main__`."""

from __future__ import annotations

import argparse
from unittest.mock import patch

import pytest

from ditto.api_server.__main__ import (
    _config_from_args,
    _config_to_log_dict,
    _redact,
    _resolve_commit_hash,
)


def _make_args(**overrides: object) -> argparse.Namespace:
    """Build an argparse-like namespace for ``_config_from_args``."""
    base = {"host": "127.0.0.1", "port": 9000, "log_level": "debug"}
    base.update(overrides)
    return argparse.Namespace(**base)


class TestResolveCommitHash:
    """Boot-time resolution delegates to the shared revision helper.

    The subprocess behaviour itself is covered in
    :mod:`ditto.tests.api_server.test_revision`; what matters here is that the
    commit stamped onto the process comes from the same resolver ``/health``
    compares against.
    """

    def test_delegates_to_revision_module(self):
        with patch(
            "ditto.api_server.revision.resolve_commit_hash",
            return_value="abcdef1234567890",
        ):
            assert _resolve_commit_hash() == "abcdef1234567890"


class TestConfigFromArgs:
    """argparse Namespace overlay on env-resolved config."""

    def test_dev_flag_overrides_subtensor_network(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        from ditto.api_server.__main__ import DEV_SUBTENSOR_ENDPOINT

        monkeypatch.setenv("POSTGRES_USER", "u")
        monkeypatch.setenv("POSTGRES_PASSWORD", "p")
        monkeypatch.setenv("POSTGRES_DB", "d")
        monkeypatch.setenv(
            "PYLON_OPEN_ACCESS_TOKEN", "test-pylon-token-at-least-32-chars"
        )
        monkeypatch.setenv(
            "DITTO_UPLOAD_PAYMENT_ADDRESS",
            "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
        )
        monkeypatch.setenv("STORAGE_ENDPOINT_URL", "http://minio:9000")
        monkeypatch.setenv("STORAGE_BUCKET", "ditto-agents")
        monkeypatch.setenv("STORAGE_ACCESS_KEY", "minio")
        monkeypatch.setenv("STORAGE_SECRET_KEY", "miniominio")
        # Default path should resolve finney; --dev should override it.
        monkeypatch.delenv("SUBTENSOR_NETWORK", raising=False)

        with patch("ditto.api_server.__main__._resolve_commit_hash", return_value="x"):
            default_cfg = _config_from_args(_make_args())
            dev_cfg = _config_from_args(_make_args(dev=True))

        assert default_cfg.chain.subtensor_network == "finney"
        assert dev_cfg.chain.subtensor_network == DEV_SUBTENSOR_ENDPOINT


class TestRedact:
    """Redaction helper for boot-time logging."""

    def test_short_strings_fully_masked(self):
        assert _redact("abc") == "***"
        assert _redact("abcd") == "***"


class TestConfigToLogDict:
    """Boot-time config echo redacts secrets but exposes wiring."""

    def test_open_access_token_redacted(self):
        from ditto.tests.api_server.conftest import make_api_server_config

        config = make_api_server_config()
        echo = _config_to_log_dict(config)
        assert echo["chain"]["open_access_token"].startswith("***")
