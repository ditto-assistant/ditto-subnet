"""Unit tests for ditto.chain.models.

Scope is real logic: ``__post_init__`` validation on ``ChainConfig`` and the
``from_pylon`` adapters on each result model. Tests of language behavior
(frozen, default values matching declarations, kwargs override) are
intentionally absent - Python guarantees those.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from ditto.chain.models import (
    ChainConfig,
    ExtrinsicInfo,
    NeuronInfo,
    parse_chain_config_from_env,
)


def make_pylon_arg(name: str, value: Any) -> MagicMock:
    """Build a Pylon ``ExtrinsicCallArg``-shaped object.

    ``MagicMock(name=...)`` sets repr-name not the ``.name`` attribute, so
    we assign after construction.
    """
    arg = MagicMock()
    arg.name = name
    arg.type = "u64"
    arg.value = value
    return arg


# --- ChainConfig.__post_init__ validation ---


class TestChainConfigValidation:
    """Tests for ChainConfig.__post_init__ auth-mode validation."""

    def test_no_auth_at_all_raises(self):
        with pytest.raises(ValueError, match="open_access_token or"):
            ChainConfig(pylon_url="http://pylon:8000", netuid=118)

    def test_identity_name_without_token_raises(self):
        with pytest.raises(ValueError, match="must be provided together"):
            ChainConfig(
                pylon_url="http://pylon:8000",
                netuid=118,
                identity_name="validator",
            )

    @pytest.mark.parametrize(
        "bad_token",
        [
            "dev-open-access",
            "DEV-OPEN-ACCESS",
            "changeme",
            "placeholder",
            "REPLACE_WITH_PYLON_OPEN_ACCESS_TOKEN",
            "replace-with-a-real-secret-token-value-123456",
            "short-token-under-32-chars",
        ],
    )
    def test_non_local_network_rejects_weak_open_access_token(
        self, bad_token: str
    ) -> None:
        with pytest.raises(ValueError, match="open_access_token"):
            ChainConfig(
                pylon_url="http://pylon:8000",
                netuid=118,
                open_access_token=bad_token,
                subtensor_network="finney",
            )

    def test_non_local_network_rejects_weak_identity_token(self) -> None:
        with pytest.raises(ValueError, match="identity_token"):
            ChainConfig(
                pylon_url="http://pylon:8000",
                netuid=118,
                identity_name="validator",
                identity_token="dev-open-access",
                subtensor_network="test",
            )

    def test_local_network_accepts_dev_token(self) -> None:
        cfg = ChainConfig(
            pylon_url="http://pylon:8000",
            netuid=118,
            open_access_token="dev-open-access",
            subtensor_network="local",
        )
        assert cfg.open_access_token == "dev-open-access"

    def test_non_local_network_accepts_32_char_token(self) -> None:
        token = "a" * 32
        cfg = ChainConfig(
            pylon_url="http://pylon:8000",
            netuid=118,
            open_access_token=token,
            subtensor_network="finney",
        )
        assert cfg.open_access_token == token


# --- NeuronInfo.from_pylon ---


class TestNeuronInfoFromPylon:
    """Tests for NeuronInfo.from_pylon adapter."""

    def test_active_and_permit_carried_through_as_bool(self):
        """Pylon's ``Neuron.active`` / ``.validator_permit`` reach us as the
        ``is_active`` / ``validator_permit`` fields. Both directions tested."""
        raw_on = MagicMock(active=True, validator_permit=True)
        raw_off = MagicMock(active=False, validator_permit=False)
        assert NeuronInfo.from_pylon(raw_on).is_active is True
        assert NeuronInfo.from_pylon(raw_on).validator_permit is True
        assert NeuronInfo.from_pylon(raw_off).is_active is False
        assert NeuronInfo.from_pylon(raw_off).validator_permit is False

    def test_none_axon_info_becomes_empty_dict(self):
        """Pylon may return ``axon_info=None`` for unserved neurons; adapter
        must not propagate ``None`` into the dataclass."""
        raw = MagicMock(axon_info=None)
        assert NeuronInfo.from_pylon(raw).axon_info == {}


# --- ExtrinsicInfo.from_pylon ---


class TestExtrinsicInfoFromPylon:
    """Tests for ExtrinsicInfo.from_pylon adapter."""

    def test_already_flat_dict_call_args_passes_through(self):
        """Defensive: some Pylon shapes (or tests) hand call_args as a dict.
        Adapter accepts either."""
        raw = MagicMock(
            block_number=1,
            extrinsic_index=0,
            extrinsic_hash="0x",
            address="5",
            call=MagicMock(
                call_module="X",
                call_function="y",
                call_args={"a": 1, "b": 2},
            ),
        )
        assert ExtrinsicInfo.from_pylon(raw).call_args == {"a": 1, "b": 2}

    def test_none_call_args_becomes_empty_dict(self):
        raw = MagicMock(
            block_number=1,
            extrinsic_index=0,
            extrinsic_hash="0x",
            address="5",
            call=MagicMock(call_module="X", call_function="y", call_args=None),
        )
        assert ExtrinsicInfo.from_pylon(raw).call_args == {}

    def test_args_with_missing_name_are_skipped(self):
        """Defensive: an arg whose ``name`` is ``None`` cannot be keyed into
        the dict and must be dropped rather than blowing up on ``str(None)``."""
        unnamed = MagicMock()
        unnamed.name = None
        unnamed.value = "ignored"
        named = make_pylon_arg("real", 1)
        raw = MagicMock(
            block_number=1,
            extrinsic_index=0,
            extrinsic_hash="0x",
            address="5",
            call=MagicMock(
                call_module="X",
                call_function="y",
                call_args=[unnamed, named],
            ),
        )
        assert ExtrinsicInfo.from_pylon(raw).call_args == {"real": 1}


# --- BlockInfo.from_pylon ---


# --- parse_chain_config_from_env ---


class TestParseChainConfigFromEnv:
    def test_explicit_taostats_archive_reuses_existing_key(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv(
            "PYLON_OPEN_ACCESS_TOKEN", "test-pylon-token-at-least-32-chars"
        )
        monkeypatch.setenv("SUBTENSOR_NETWORK", "finney")
        monkeypatch.setenv("DITTO_TAOSTATS_API_KEY", "existing-key")
        monkeypatch.setenv(
            "SUBTENSOR_ARCHIVE_RPC_URL",
            "wss://api.taostats.io/api/v1/rpc/ws/finney_archive",
        )
        monkeypatch.delenv("SUBTENSOR_ARCHIVE_RPC_API_KEY", raising=False)

        config = parse_chain_config_from_env()

        assert config.archive_rpc_url == (
            "wss://api.taostats.io/api/v1/rpc/ws/finney_archive"
        )
        assert config.archive_rpc_api_key == "existing-key"

    def test_invalid_archive_auth_mode_raises(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv(
            "PYLON_OPEN_ACCESS_TOKEN", "test-pylon-token-at-least-32-chars"
        )
        monkeypatch.setenv("SUBTENSOR_ARCHIVE_RPC_AUTH_MODE", "header")

        with pytest.raises(ValueError, match="archive_rpc_auth_mode"):
            parse_chain_config_from_env()

    def test_archive_timeout_must_be_positive(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv(
            "PYLON_OPEN_ACCESS_TOKEN", "test-pylon-token-at-least-32-chars"
        )
        monkeypatch.setenv("SUBTENSOR_ARCHIVE_RPC_TIMEOUT_SECONDS", "0")

        with pytest.raises(ValueError, match="archive_rpc_timeout_seconds"):
            parse_chain_config_from_env()
