"""Tests for KOTH+ATH knob parsing/validation in the validator config."""

from __future__ import annotations

from dataclasses import replace

import pytest

from ditto.validator.config import parse_validator_config_from_env
from ditto.validator.errors import ValidatorConfigError

_HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"


def _base_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Minimal env under which parse succeeds (mock scoring + wallet + Pylon)."""
    monkeypatch.setenv("VALIDATOR_DITTOBENCH_MOCK", "true")
    monkeypatch.setenv("VALIDATOR_HOTKEY", _HOTKEY)
    monkeypatch.setenv("VALIDATOR_WALLET_NAME", "coldkey")
    monkeypatch.setenv("VALIDATOR_WALLET_HOTKEY", "hotkey")
    monkeypatch.setenv("PYLON_IDENTITY_NAME", "ditto")
    monkeypatch.setenv("PYLON_TOKEN", "tok")


class TestKothConfig:
    def test_liveness_watchdog_stays_under_treasury_freshness(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _base_env(monkeypatch)
        monkeypatch.delenv("VALIDATOR_LIVENESS_WATCHDOG_SECONDS", raising=False)
        assert parse_validator_config_from_env().liveness_watchdog_seconds == 600
        monkeypatch.setenv("VALIDATOR_LIVENESS_WATCHDOG_SECONDS", "0")
        assert parse_validator_config_from_env().liveness_watchdog_seconds == 0
        # 15 minutes would let Platform's treasury gate fire before the restart.
        for invalid in ("900", "60", "nan"):
            monkeypatch.setenv("VALIDATOR_LIVENESS_WATCHDOG_SECONDS", invalid)
            with pytest.raises(ValidatorConfigError, match="LIVENESS_WATCHDOG"):
                parse_validator_config_from_env()

    def test_crn_block_binding_posture_is_an_explicit_opt_in(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _base_env(monkeypatch)
        monkeypatch.setenv("VALIDATOR_CRN_BLOCK_BINDING_POSTURE", " Enforce ")
        assert parse_validator_config_from_env().crn_block_binding_posture == "enforce"
        # A consensus knob never silently falls back to either posture.
        monkeypatch.setenv("VALIDATOR_CRN_BLOCK_BINDING_POSTURE", "shadow")
        with pytest.raises(ValidatorConfigError, match="CRN_BLOCK_BINDING_POSTURE"):
            parse_validator_config_from_env()

    @pytest.mark.parametrize(
        "network", ["localhost", "127.0.0.1", "ws://127.0.0.1:9944", "ws://[::1]:9944"]
    )
    def test_local_endpoint_burns_to_local_owner_validator(
        self, monkeypatch: pytest.MonkeyPatch, network: str
    ) -> None:
        _base_env(monkeypatch)
        monkeypatch.setenv("SUBTENSOR_NETWORK", network)
        assert parse_validator_config_from_env().burn_hotkey == _HOTKEY


class TestMinStakeConfig:
    def test_default_disabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _base_env(monkeypatch)
        monkeypatch.delenv("VALIDATOR_MIN_STAKE_TAO", raising=False)
        assert parse_validator_config_from_env().min_stake_tao == 0.0

    @pytest.mark.parametrize("val", ["nan", "inf", "-1", "abc"])
    def test_bad_min_stake_rejected(
        self, monkeypatch: pytest.MonkeyPatch, val: str
    ) -> None:
        _base_env(monkeypatch)
        monkeypatch.setenv("VALIDATOR_MIN_STAKE_TAO", val)
        with pytest.raises(ValidatorConfigError):
            parse_validator_config_from_env()


class TestLongMemCapacity:
    @pytest.mark.parametrize(
        ("benchmark_capacity", "longmem_capacity"),
        [(1, 2), (2, 2), (4, 4), (8, 5), (8, -1)],
    )
    def test_rejects_unsafe_independent_capacity(
        self,
        monkeypatch: pytest.MonkeyPatch,
        benchmark_capacity: int,
        longmem_capacity: int,
    ) -> None:
        _base_env(monkeypatch)
        monkeypatch.setenv("VALIDATOR_BENCHMARK_CAPACITY", str(benchmark_capacity))
        monkeypatch.setenv("VALIDATOR_LONGMEM_CAPACITY", str(longmem_capacity))

        with pytest.raises(ValidatorConfigError, match="VALIDATOR_LONGMEM_CAPACITY"):
            parse_validator_config_from_env()


class TestRequiredConfig:
    """Every validator both scores and sets weights, so all of it is required."""

    def test_pylon_token_required(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _base_env(monkeypatch)
        monkeypatch.delenv("PYLON_TOKEN", raising=False)
        with pytest.raises(ValidatorConfigError):
            parse_validator_config_from_env()

    def test_pylon_identity_name_required(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _base_env(monkeypatch)
        monkeypatch.delenv("PYLON_IDENTITY_NAME", raising=False)
        with pytest.raises(ValidatorConfigError):
            parse_validator_config_from_env()

    def test_dittobench_url_required_without_mock(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _base_env(monkeypatch)
        monkeypatch.delenv("VALIDATOR_DITTOBENCH_MOCK", raising=False)
        monkeypatch.delenv("VALIDATOR_DITTOBENCH_API_URL", raising=False)
        with pytest.raises(ValidatorConfigError):
            parse_validator_config_from_env()


class TestCompatibilityEpoch:
    @pytest.mark.parametrize("value", ["0", "1", "invalid", ""])
    def test_mismatch_fails_closed(
        self, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        _base_env(monkeypatch)
        monkeypatch.setenv("VALIDATOR_EXPECTED_COMPATIBILITY_EPOCH", value)
        with pytest.raises(ValidatorConfigError, match="compatibility epoch mismatch"):
            parse_validator_config_from_env()


class TestRouterRankSharesValidation:
    """``__post_init__`` fails loud at boot on a misconfigured router split.

    ``router_rank_shares`` is compiled-only, so we exercise the validation by
    ``dataclasses.replace``-ing a parsed config (which re-runs ``__post_init__``)
    rather than via env. The default parsed config must pass."""

    @pytest.mark.parametrize(
        "bad",
        [
            (),  # empty
            (0.6, 0.0),  # zero share
            (0.6, -0.1),  # negative share
            (0.6, float("nan")),  # non-finite
            (float("inf"), 0.4),  # non-finite
        ],
    )
    def test_bad_router_rank_shares_fail_at_boot(
        self, monkeypatch: pytest.MonkeyPatch, bad: tuple[float, ...]
    ) -> None:
        _base_env(monkeypatch)
        cfg = parse_validator_config_from_env()
        with pytest.raises(ValidatorConfigError, match="router_rank_shares"):
            replace(cfg, router_rank_shares=bad)


class TestGeneratorEligibilityRequiresTheLedger:
    def test_disabling_the_ledger_read_refuses_to_boot(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _base_env(monkeypatch)
        monkeypatch.setenv("VALIDATOR_GENERATOR_LEDGER_READ_ENABLED", "false")
        with pytest.raises(ValidatorConfigError, match="generator_ledger_read_enabled"):
            parse_validator_config_from_env()


class TestModelContextTrackConfig:
    def test_eligibility_without_the_ledger_read_fails_at_boot(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _base_env(monkeypatch)
        cfg = parse_validator_config_from_env()
        with pytest.raises(
            ValidatorConfigError, match="model_context_ledger_read_enabled"
        ):
            replace(
                cfg,
                model_context_weight_eligible=True,
                model_context_ledger_read_enabled=False,
            )
        # Shadow (ineligible) may switch the read off.
        replace(cfg, model_context_ledger_read_enabled=False)

    @pytest.mark.parametrize("bad", [(), (0.5, 0.0), (float("nan"),)])
    def test_bad_fallback_rank_shares_fail_at_boot(
        self, monkeypatch: pytest.MonkeyPatch, bad: tuple[float, ...]
    ) -> None:
        _base_env(monkeypatch)
        cfg = parse_validator_config_from_env()
        with pytest.raises(ValidatorConfigError, match="model_context_rank_shares"):
            replace(cfg, model_context_rank_shares=bad)
