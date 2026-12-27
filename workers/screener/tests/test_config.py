"""Tests for the screener env-driven config."""

from __future__ import annotations

import pytest

from ditto_screener.config import parse_screener_config_from_env
from ditto_screener.errors import ScreenerConfigError

_HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
_MNEMONIC = "bottom drive obey lake curtain smoke basket hold race lonely fit walk"


def _base_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCREENER_HOTKEY", _HOTKEY)
    monkeypatch.setenv(
        "SCREENER_API_TOKEN", "test-screener-token-at-least-32-characters"
    )
    monkeypatch.setenv("SCREENER_MNEMONIC", _MNEMONIC)
    monkeypatch.setenv("SCREENER_SOURCE_REVIEW_API_KEY_FILE", "/run/secrets/luna")
    for k in (
        "SCREENER_WALLET_NAME",
        "SCREENER_WALLET_HOTKEY",
        "SCREENER_MNEMONIC_FILE",
        "SCREENER_NODE_CREDENTIAL_FILE",
        "SCREENER_GH_TOKEN_FILE",
        "SCREENER_DOCKER_HOST",
        "SCREENER_REQUIRE_ROOTLESS_DOCKER",
        "SCREENER_BUILD_TIMEOUT_SECONDS",
        "SCREENER_REMOTE_BUILD_MODE",
        "SCREENER_BUILD_MEMORY",
        "SCREENER_IMAGE_BUILD_MEMORY",
        "SCREENER_V13_RUNTIME_RECEIPTS_MODE",
        "SCREENER_REQUIRE_SIGNED_RUNTIME_LEASE",
        "SCREENER_SIGNED_RUNTIME_LEASE_MAX_AGE_SECONDS",
        "SCREENER_L2_MAX_COMPLETION_REQUEST_SECONDS",
        "SCREENER_IDLE_EXIT_SECONDS",
        "NETUID",
    ):
        monkeypatch.delenv(k, raising=False)


def test_signed_runtime_lease_requires_explicit_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("SCREENER_REQUIRE_SIGNED_RUNTIME_LEASE", "true")
    assert parse_screener_config_from_env().require_signed_runtime_lease is True


def test_signed_runtime_lease_max_age_is_configurable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _base_env(monkeypatch)
    assert parse_screener_config_from_env().signed_runtime_lease_max_age_seconds == 300
    monkeypatch.setenv("SCREENER_SIGNED_RUNTIME_LEASE_MAX_AGE_SECONDS", "600")
    assert parse_screener_config_from_env().signed_runtime_lease_max_age_seconds == 600
    monkeypatch.setenv("SCREENER_SIGNED_RUNTIME_LEASE_MAX_AGE_SECONDS", "0")
    with pytest.raises(ScreenerConfigError, match="MAX_AGE_SECONDS"):
        parse_screener_config_from_env()


def test_v13_runtime_receipts_require_explicit_shadow_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("SCREENER_V13_RUNTIME_RECEIPTS_MODE", "shadow")
    assert parse_screener_config_from_env().v13_runtime_receipts_mode == "shadow"
    monkeypatch.setenv("SCREENER_V13_RUNTIME_RECEIPTS_MODE", "enforce")
    with pytest.raises(ValueError, match="SCREENER_V13_RUNTIME_RECEIPTS_MODE"):
        parse_screener_config_from_env()


@pytest.mark.parametrize(
    ("name", "value", "match"),
    [
        (
            "SCREENER_STATIC_PREFLIGHT_V2_MODE",
            "always",
            "off, shadow, or enforce",
        ),
        ("SCREENER_L2_REVIEW_MODE", "always", "off, shadow, or enforce"),
        ("SCREENER_L2_REVIEW_MODEL", "openai/other", "gpt-5.6-terra"),
        ("SCREENER_REVIEW_INFERENCE_PROVIDER", "azure", "must be openrouter or ditto"),
        (
            "SCREENER_L2_REVIEW_PROVIDER",
            "ditto",
            "must match SCREENER_REVIEW_INFERENCE_PROVIDER",
        ),
        (
            "SCREENER_L2_FALLBACK_MODELS",
            "openai/gpt-5.6-luna",
            "must be z-ai/glm-5.2",
        ),
        ("SCREENER_L3_REVIEW_MODEL", "openai/gpt-5.6-terra", "gpt-5.6-sol"),
        (
            "SCREENER_L3_REVIEW_PROVIDER",
            "ditto",
            "must match SCREENER_REVIEW_INFERENCE_PROVIDER",
        ),
        ("SCREENER_L2_MAX_INPUT_TOKENS", "5000001", "5000000"),
        ("SCREENER_L2_MAX_COST_USD", "25.01", r"in \(0, 25\]"),
        ("SCREENER_L2_ANALYST_REASONING_EFFORT", "high", "model_default"),
        ("SCREENER_L2_CRITIC_REASONING_EFFORT", "none", "low, medium, or high"),
        (
            "SCREENER_REMOTE_BUILD_MODE",
            "require",
            "is retired",
        ),
    ],
)
def test_l2_safety_configuration_is_bounded(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, match: str
) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv(name, value)
    with pytest.raises(ScreenerConfigError, match=match):
        parse_screener_config_from_env()


def test_rootless_executor_config(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("SCREENER_DOCKER_HOST", "unix:///run/user/1001/docker.sock")
    cfg = parse_screener_config_from_env()
    assert cfg.docker_host == "unix:///run/user/1001/docker.sock"
    assert cfg.require_rootless_docker

    monkeypatch.setenv("SCREENER_REQUIRE_ROOTLESS_DOCKER", "false")
    assert not parse_screener_config_from_env().require_rootless_docker


def test_rootless_analyzer_workspace_must_be_shared_at_an_absolute_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("SCREENER_L2_WORKSPACE_ROOT", "/var/tmp/ditto-screener-l2")
    assert parse_screener_config_from_env().l2_workspace_root == (
        "/var/tmp/ditto-screener-l2"
    )

    monkeypatch.setenv("SCREENER_L2_WORKSPACE_ROOT", "relative-workspace")
    with pytest.raises(ScreenerConfigError, match="must be absolute"):
        parse_screener_config_from_env()


def test_smoke_env_bad_pair_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("SCREENER_SMOKE_ENV", "NOEQUALS")
    with pytest.raises(ScreenerConfigError, match="K=V pairs"):
        parse_screener_config_from_env()


def test_missing_signing_key_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.delenv("SCREENER_MNEMONIC", raising=False)
    monkeypatch.delenv("SCREENER_WALLET_NAME", raising=False)
    monkeypatch.delenv("SCREENER_WALLET_HOTKEY", raising=False)
    with pytest.raises(ScreenerConfigError, match="no signing key"):
        parse_screener_config_from_env()


def test_missing_hotkey_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.delenv("SCREENER_HOTKEY", raising=False)
    with pytest.raises(ScreenerConfigError, match="SCREENER_HOTKEY"):
        parse_screener_config_from_env()


def test_missing_api_token_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.delenv("SCREENER_API_TOKEN")
    with pytest.raises(ScreenerConfigError, match="SCREENER_API_TOKEN"):
        parse_screener_config_from_env()


def test_missing_source_review_key_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.delenv("SCREENER_SOURCE_REVIEW_API_KEY_FILE")
    with pytest.raises(ScreenerConfigError, match="required by screening policy v8"):
        parse_screener_config_from_env()


def test_short_api_token_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("SCREENER_API_TOKEN", "too-short")
    with pytest.raises(ScreenerConfigError, match="at least 32 characters"):
        parse_screener_config_from_env()


def test_bad_numeric_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("SCREENER_BUILD_TIMEOUT_SECONDS", "soon")
    with pytest.raises(ScreenerConfigError, match="must be a number"):
        parse_screener_config_from_env()


@pytest.mark.parametrize("mode", ["off", "shadow", "enforce"])
def test_static_preflight_rollout_configuration(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("SCREENER_STATIC_PREFLIGHT_V2_MODE", mode)
    monkeypatch.setenv(
        "SCREENER_STATIC_PREFLIGHT_AUDIT_FILE",
        "/opt/ditto/screener/state/static-preflight.jsonl",
    )

    config = parse_screener_config_from_env()

    assert config.static_preflight_v2_mode == mode
    assert config.static_preflight_audit_file == (
        "/opt/ditto/screener/state/static-preflight.jsonl"
    )


def test_static_preflight_shadow_requires_audit_journal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("SCREENER_STATIC_PREFLIGHT_V2_MODE", "shadow")

    with pytest.raises(
        ScreenerConfigError,
        match="SCREENER_STATIC_PREFLIGHT_AUDIT_FILE is required in shadow mode",
    ):
        parse_screener_config_from_env()


def test_review_base_url_override_wins_over_the_provider_default(monkeypatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("SCREENER_REVIEW_INFERENCE_PROVIDER", "ditto")
    monkeypatch.setenv(
        "SCREENER_SOURCE_REVIEW_BASE_URL", "https://inference.example.test/v1"
    )
    cfg = parse_screener_config_from_env()
    assert cfg.source_review_base_url == "https://inference.example.test/v1"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SCREENER_L2_MAX_STEPS", "257"),
        ("SCREENER_L2_MAX_OUTPUT_TOKENS", "1000001"),
        ("SCREENER_L2_MAX_COST_USD", "25.01"),
        ("SCREENER_L2_TIMEOUT_SECONDS", "3601"),
        ("SCREENER_L2_MAX_COMPLETION_REQUEST_SECONDS", "29"),
        ("SCREENER_L2_MAX_COMPLETION_REQUEST_SECONDS", "601"),
        ("SCREENER_L2_MAX_COMPLETION_REQUEST_SECONDS", "soon"),
    ],
)
def test_review_budgets_remain_bounded(monkeypatch, name, value):
    _base_env(monkeypatch)
    monkeypatch.setenv(name, value)
    with pytest.raises(ScreenerConfigError):
        parse_screener_config_from_env()


def test_l2_turn_timeout_override_is_parsed(monkeypatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("SCREENER_L2_MAX_COMPLETION_REQUEST_SECONDS", "240")
    assert parse_screener_config_from_env().l2_max_completion_request_seconds == 240


def test_idle_exit_is_opt_in_and_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    assert parse_screener_config_from_env().idle_exit_seconds is None
    monkeypatch.setenv("SCREENER_IDLE_EXIT_SECONDS", "600")
    assert parse_screener_config_from_env().idle_exit_seconds == 600
    for invalid in ("30", "90000"):
        monkeypatch.setenv("SCREENER_IDLE_EXIT_SECONDS", invalid)
        with pytest.raises(ScreenerConfigError, match="IDLE_EXIT_SECONDS"):
            parse_screener_config_from_env()


def test_mnemonic_file_and_node_credential_file_satisfy_signing_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _base_env(monkeypatch)
    monkeypatch.delenv("SCREENER_MNEMONIC")
    monkeypatch.setenv("SCREENER_MNEMONIC_FILE", "/opt/ditto/secrets/screener.mnemonic")
    cfg = parse_screener_config_from_env()
    assert cfg.screener_mnemonic is None
    assert cfg.screener_mnemonic_file == "/opt/ditto/secrets/screener.mnemonic"
    assert cfg.signing_source_present()

    monkeypatch.delenv("SCREENER_MNEMONIC_FILE")
    monkeypatch.setenv(
        "SCREENER_NODE_CREDENTIAL_FILE", "/opt/ditto/screener/state/node.json"
    )
    cfg = parse_screener_config_from_env()
    assert cfg.node_credential_file == "/opt/ditto/screener/state/node.json"
    assert cfg.signing_source_present()


def test_legacy_mnemonic_env_logs_deprecation_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _base_env(monkeypatch)
    with caplog.at_level("WARNING", logger="ditto_screener.config"):
        cfg = parse_screener_config_from_env()
    assert cfg.screener_mnemonic == _MNEMONIC
    assert "SCREENER_MNEMONIC environment variable is deprecated" in caplog.text
    assert _MNEMONIC not in caplog.text
